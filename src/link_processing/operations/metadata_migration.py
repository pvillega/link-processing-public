"""Native-YAML metadata migration over one authenticated archive snapshot.

The operation rewraps each existing part separately. It never repartitions or
rewrites the saved Markdown body, and the writer independently proves that fact
against the authenticated base generation before activating the result.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256

from ..archive.authorization import filename
from ..archive.composition import authorize_metadata_migration, detach_endpoints
from ..archive.manual_review import ManualReviewQueue
from ..archive.provenance import metadata_relations
from ..archive.fidelity import reconstruct_parts
from ..archive.metadata import metadata_context
from ..archive.render import _render_encoded, parse_document, validate_inert_markdown
from ..archive.relations import validate_graph
from ..contracts import AuthorizedBundle, AuthorizedFile, PipelineError, canonical_json, sha256_bytes, strict_json
from ..diagnostics import error_diagnostic
from ..pipeline import bounded_code
from ..state import new_id


def _body(data: bytes) -> str:
    marker = data.find(b"\n---\n\n", 4)
    if not data.startswith(b"---\n") or marker < 0:
        raise PipelineError("invalid-frontmatter")
    return data[marker + 6:].decode("utf-8", "strict")


@metadata_context
def migrate_metadata(pipeline, *, publication_updates: dict[str, str] | None = None,
                     job_id: str | None = None, restored_from: dict[str, str] | None = None) -> dict:
    """Validate mechanical changes over approved bytes; never reroll content review."""
    pipeline.preflight()
    updates = dict(publication_updates or {})
    job = job_id or pipeline.state.allocate_job()
    if pipeline.state.job_state(job) != "allocated":
        raise PipelineError("invalid-job-handoff")
    objects = []
    with pipeline.state.job_lock(job):
        try:
            pipeline.state.advance(job, "preflight-ok")
            pipeline.state.advance(job, "input-normalized")
            pipeline.rejections.import_legacy_current(pipeline.writer)
            base, parts_by_document, old_snapshot = pipeline.writer.read_archive_for_review()
            if base.graph_manifest is None:
                raise PipelineError("migration-requires-current-generation")
            actual_base = strict_json(base.graph_manifest)
            from ..archive.restoration import restoration_base
            old_graph = restoration_base(pipeline.writer, actual_base, restored_from or {})
            for document in restored_from or {}:
                parts_by_document[document] = pipeline.writer._read_content(old_graph["content"][document])
            if not set(updates) <= set(old_graph["content"]):
                raise PipelineError("invalid-publication-updates")
            generation_id, bundle_id = new_id(), new_id()
            revisions = {document: new_id() for document in parts_by_document}
            queue = ManualReviewQueue(pipeline.state, pipeline.authority, pipeline.settings.project_root)
            old_metadata = {document: reconstruct_parts(parts)[0] for document, parts in parts_by_document.items()}
            old_interest = parse_document(old_snapshot)[0] if old_snapshot is not None else None
            source_urls = {endpoint_id: (old_metadata[endpoint["document_id"]].get("source_url")
                if endpoint["kind"] == "content" else next(entry["source_url"] for entry in old_interest["entries"]
                if entry["entry_id"] == endpoint["entry_id"])) for endpoint_id, endpoint in old_graph["endpoints"].items()}
            failed: dict[str, str] = {}
            unresolved_resources = set(pipeline.rejections.unresolved_resources(old_graph))
            for document, selection in old_graph["content"].items():
                if selection["resource_id"] in unresolved_resources:
                    failed[document] = queue.record(old_metadata[document]["source_url"],
                        resource_id=selection["resource_id"],
                        document_id=document, reason_code="content-rejection-latched", job_id=job)
                elif document not in failed:
                    metadata = old_metadata[document]
                    candidates = (metadata.get("source_url"), metadata.get("resolved_url"),
                        *(visit.get("url") for visit in metadata.get("visited_urls", []) if isinstance(visit, dict)))
                    for url in candidates:
                        if not url:
                            continue
                        pending = queue.pending_for_url(url)
                        matched = next((entry for entry in pending
                            if entry["document_id"] in (None, document)
                            and entry["resource_id"] in (None, selection["resource_id"])), None)
                        if matched is not None:
                            failed[document] = matched["queue_id"]
                            break
            pipeline.state.advance(job, "collecting")
            for stage in ("captured", "parsed", "route-pending", "route-resolved", "review-pending", "reviewed", "rendered-logical"):
                pipeline.state.advance(job, stage)
            removed_endpoint_ids = tuple(sorted(endpoint_id for endpoint_id, endpoint in old_graph["endpoints"].items()
                if endpoint["kind"] == "content" and endpoint["document_id"] in failed))
            graph = (detach_endpoints(old_graph, removed_endpoint_ids, generation_id=generation_id).graph
                if removed_endpoint_ids else deepcopy(old_graph))
            graph.update(generation_id=generation_id, base_generation=base.generation_id)
            files, review_digests, outcomes = [], [], []
            for document in sorted(graph["content"]):
                old_parts = parts_by_document[document]
                original_metadata, old_body = reconstruct_parts(old_parts)
                revised_metadata = deepcopy(original_metadata)
                revised_metadata.update(revision_id=revisions[document], generation_id=generation_id)
                endpoint_id = next(identifier for identifier, endpoint in graph["endpoints"].items()
                    if endpoint["kind"] == "content" and endpoint["document_id"] == document)
                revised_metadata.update(metadata_relations(graph, endpoint_id))
                for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                    if field in revised_metadata:
                        revised_metadata[field] = [source_urls[other] for other in graph["endpoints"][endpoint_id][relation]]
                if document in updates:
                    source = revised_metadata.get("source_metadata")
                    if not isinstance(source, dict):
                        raise PipelineError("invalid-publication-updates")
                    source["published_at"] = updates[document]
                proposed_parts = []
                for old_part in old_parts:
                    part_metadata, _ = parse_document(old_part)
                    part_fields = {key: part_metadata[key] for key in
                        ("part", "part_count", "previous_part", "next_part")}
                    part_metadata = dict(deepcopy(revised_metadata), **part_fields)
                    new_part = _render_encoded(part_metadata, _body(old_part))
                    if _body(new_part).encode("utf-8") != _body(old_part).encode("utf-8"):
                        raise PipelineError("migration-body-change")
                    validate_inert_markdown(new_part)
                    proposed_parts.append(new_part)
                _, new_body = reconstruct_parts(tuple(proposed_parts))
                if new_body != old_body:
                    raise PipelineError("migration-body-change")
                # Exact body/provenance/date/relationship checks are repeated
                # independently by the writer before activation. Previously
                # approved safety records are data, not a new model prompt.
                review_digests.append(sha256_bytes(canonical_json({
                    "validation": "exact-metadata-maintenance-v2",
                    "previous": old_graph["content"][document],
                    "proposed": [sha256_bytes(part) for part in proposed_parts]})))
                selected_files = []
                for index, part in enumerate(proposed_parts, 1):
                    obj = pipeline.objects.put(part, role="markdown", policy_bindings=pipeline.policy_bindings, job_id=job)
                    objects.append(obj)
                    file = AuthorizedFile("markdown", obj.path, obj.sha256, obj.size, document,
                        original_metadata["capture_id"], original_metadata["kind"], part=index)
                    files.append(file)
                    selected_files.append({"name": filename(file), "sha256": obj.sha256})
                graph["content"][document] = {"commit_id": bundle_id, "revision_id": revised_metadata["revision_id"],
                    "resource_id": old_graph["content"][document]["resource_id"], "files": selected_files,
                    "body_sha256": old_graph["content"][document]["body_sha256"]}
                outcomes.append({"document_id": document, "status": "metadata-migrated"})
            updates = {document: date for document, date in updates.items() if document in graph["content"]}
            outcomes.extend({"document_id": document, "status": "manual-review-queued"} for document in sorted(failed))
            snapshot = aggregate_digest = None
            if old_snapshot is not None:
                old_meta, old_body = parse_document(old_snapshot)
                interest = graph["interest"]
                if interest is None:
                    raise PipelineError("migration-interest-change")
                revision = new_id()
                new_meta = deepcopy(old_meta)
                new_meta.update(revision_id=revision, generation_id=generation_id)
                if failed or restored_from:
                    entries = {entry["entry_id"]: entry for entry in new_meta["entries"]}
                    for endpoint_id, endpoint in graph["endpoints"].items():
                        if endpoint["kind"] != "interest":
                            continue
                        entry = entries[endpoint["entry_id"]]
                        entry.update(metadata_relations(graph, endpoint_id))
                        for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                            if field in entry:
                                entry[field] = [source_urls[other] for other in endpoint[relation]]
                snapshot = _render_encoded(new_meta, _body(old_snapshot))
                if _body(snapshot) != old_body:
                    raise PipelineError("migration-interest-body-change")
                validate_inert_markdown(snapshot)
                aggregate_digest = sha256(snapshot).hexdigest()
                interest.update(revision_id=revision, commit_id=bundle_id, snapshot_sha256=aggregate_digest)
            validate_graph(canonical_json(graph))
            pipeline.rejections.assert_update_allowed(graph)
            review_digests.append(sha256_bytes(canonical_json(graph)))
            bundle = AuthorizedBundle(bundle_id, base.generation_id, pipeline.policy_bindings,
                tuple(files), canonical_json(graph), snapshot, base.interest_revision, aggregate_digest)
            pipeline.state.advance(job, "final-semantic-review")
            pipeline.state.advance(job, "output-constructed")
            approval = pipeline.authority.authorize(bundle,
                final_review_digest=sha256_bytes(canonical_json(review_digests)),
                full_list_review_digest=aggregate_digest, test_only=pipeline.test_mode)
            queue_ids = tuple(failed[old_graph["endpoints"][endpoint]["document_id"]] for endpoint in removed_endpoint_ids)
            permit = authorize_metadata_migration(pipeline.authority, bundle, approval, actual_base, updates,
                removed_endpoint_ids=removed_endpoint_ids, queue_record_ids=queue_ids,
                restored_from=restored_from or {}, restored_base=old_graph)
            for stage in ("bundle-authorized", "ready", "committing"):
                pipeline.state.advance(job, stage)
            if failed:
                queue.publish()
            receipt = pipeline.writer.commit(bundle, approval, metadata_migration_permit=permit)
            pipeline.state.advance(job, "committed")
            pipeline.state.advance(job, "raw-cleaned")
            return {"job_id": job, "state": "raw-cleaned", "paths": list(receipt.paths),
                "outcomes": outcomes, "document_count": len(graph["content"]),
                "interest_count": len(graph["interest"]["entry_ids"]) if graph["interest"] else 0,
                "generation_id": receipt.generation_id}
        except KeyboardInterrupt:
            pipeline.state.advance(job, "cancelled", reason="cancelled")
            raise
        except Exception as error:
            pipeline.rejections.record(job, error)
            code = bounded_code(error)
            pipeline.state.advance(job, "review-rejected" if code == "review-rejected" else "operational-failed", reason=code)
            pipeline.state.record_diagnostic(job, None, code, error_diagnostic(error))
            raise PipelineError(code, error_diagnostic(error)) from None
        finally:
            pipeline.objects.discard(tuple(objects))
