"""Preview/apply complete equivalent-body duplicate consolidation."""
from copy import deepcopy

from ..archive.authorization import filename
from ..archive.duplicates import authorize_merge, equivalent_bodies, merge_graph, revised_metadata
from ..archive.fidelity import reconstruct_parts
from ..archive.interests import prepare_snapshot
from ..archive.metadata import metadata_context
from ..archive.notes import render_notes
from ..archive.provenance import metadata_relations
from ..archive.render import _render_encoded, parse_document, validate_inert_markdown
from ..contracts import AuthorizedBundle, AuthorizedFile, Block, PipelineError, canonical_json, sha256_bytes, strict_json
from ..review.capsules import make_capsule
from ..state import new_id


@metadata_context
def preview_merge(writer, removed, retained):
    base, parts, _ = writer.read_archive_for_review()
    if base.graph_manifest is None:
        raise PipelineError("duplicate-merge-requires-current-generation")
    graph = strict_json(base.graph_manifest)
    from ..archive.rejections import RejectionLedger
    RejectionLedger(writer.state, writer.authority).assert_update_allowed(graph)
    merge_graph(graph, removed, retained, generation_id=new_id())
    coverage = equivalent_bodies(writer, removed, retained, parts)
    return {"status": "duplicate-merge-preview", "generation_id": base.generation_id,
            "removed_document": removed, "retained_document": retained, "coverage_sha256": coverage,
            "coverage": "complete-equivalent-authenticated-attachment-paths", "historical_revisions_preserved": True,
            "new_requests": False}


@metadata_context
def apply_merge(pipeline, removed, retained, *, expected_generation, job_id=None):
    pipeline.preflight()
    job = job_id or pipeline.state.allocate_job()
    objects = []
    with pipeline.state.job_lock(job):
        try:
            pipeline.state.advance(job, "preflight-ok")
            pipeline.state.advance(job, "input-normalized")
            base, parts, old_snapshot = pipeline.writer.read_archive_for_review()
            if base.generation_id != expected_generation:
                raise PipelineError("stale-duplicate-merge-preview")
            old_graph = strict_json(base.graph_manifest)
            from ..archive.rejections import RejectionLedger
            RejectionLedger(pipeline.state, pipeline.authority).assert_update_allowed(old_graph)
            generation, commit = new_id(), new_id()
            graph = merge_graph(old_graph, removed, retained, generation_id=generation)
            coverage = equivalent_bodies(pipeline.writer, removed, retained, parts)
            metadata = {document: reconstruct_parts(value)[0] for document, value in parts.items()}
            entries = {entry["entry_id"]: deepcopy(entry) for entry in parse_document(old_snapshot)[0]["entries"]} if old_snapshot else {}
            source_urls = {identifier: metadata[endpoint["document_id"]].get("source_url") if endpoint["kind"] == "content" else entries[endpoint["entry_id"]]["source_url"] for identifier, endpoint in old_graph["endpoints"].items()}
            pipeline.state.advance(job, "collecting")
            for stage in ("captured", "parsed", "route-pending", "route-resolved", "review-pending", "reviewed", "rendered-logical"):
                pipeline.state.advance(job, stage)
            descriptors, origins = {}, {}
            for document in graph["content"]:
                origin_id = old_graph["content"][document]["commit_id"]
                if origin_id not in origins:
                    origins[origin_id] = pipeline.writer._load_commit_envelope(origin_id)["descriptor"]
                descriptors[document] = next(file for file in origins[origin_id]["files"] if file["document_id"] == document and file["role"] == "markdown")
                graph["content"][document].update(commit_id=commit, revision_id=new_id())
            files = []
            for document in sorted(graph["content"], key=lambda document: "note_entries" in metadata[document]):
                revised = revised_metadata(metadata, document, graph, old_graph, removed, retained, source_urls)
                selected_files = []
                original_file = descriptors[document]
                for index, old_part in enumerate(parts[document], 1):
                    part_meta, _ = parse_document(old_part)
                    new_meta = dict(deepcopy(revised), **{key: part_meta[key] for key in ("part", "part_count", "previous_part", "next_part")})
                    body = render_notes(revised["note_entries"]) if "note_entries" in revised else pipeline.writer._body_suffix(old_part).decode()
                    new_part = _render_encoded(new_meta, body)
                    validate_inert_markdown(new_part)
                    obj = pipeline.objects.put(new_part, role="markdown", policy_bindings=pipeline.policy_bindings, job_id=job)
                    objects.append(obj)
                    file = AuthorizedFile("markdown", obj.path, obj.sha256, obj.size, document, original_file["capture_id"], original_file["kind"], part=index)
                    files.append(file)
                    selected_files.append({"name": filename(file), "sha256": file.sha256})
                graph["content"][document]["files"] = selected_files
                if "note_entries" in revised:
                    graph["content"][document]["body_sha256"] = sha256_bytes(render_notes(revised["note_entries"]).encode())
            snapshot = aggregate_digest = None
            digests = []
            if entries:
                for identifier, entry in entries.items():
                    entry.update(metadata_relations(graph, identifier))
                    for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                        if field in entry:
                            entry[field] = [source_urls[other] for other in graph["endpoints"][identifier][relation]]
                proposal = prepare_snapshot(tuple(entries[identifier] for identifier in graph["interest"]["entry_ids"]), revision_id=new_id(), base_revision=base.interest_revision,
                    generation_id=generation, max_bytes=pipeline.settings.security.max_output_bytes,
                    manual_followups=parse_document(old_snapshot)[0].get("manual_followups", []))
                decision = pipeline.broker.final_review(make_capsule("links-to-review", (Block("whole-interest-list", "markup", proposal.snapshot.decode()),)), representation="interest-list")
                digests.append(decision.review_digest)
                snapshot, aggregate_digest = proposal.snapshot, proposal.sha256
                graph["interest"].update(commit_id=commit, revision_id=proposal.revision_id, snapshot_sha256=aggregate_digest)
            graph_review = pipeline.broker.final_review(make_capsule("graph-generation", (Block("whole-graph", "metadata", canonical_json(graph).decode()),)), representation="relationship-graph")
            digests.append(graph_review.review_digest)
            bundle = AuthorizedBundle(commit, base.generation_id, pipeline.policy_bindings, tuple(files), canonical_json(graph), snapshot, base.interest_revision, aggregate_digest)
            pipeline.state.advance(job, "final-semantic-review")
            pipeline.state.advance(job, "output-constructed")
            approval = pipeline.authority.authorize(bundle, final_review_digest=sha256_bytes(canonical_json(digests)), full_list_review_digest=aggregate_digest, test_only=pipeline.test_mode)
            permit = authorize_merge(pipeline.authority, bundle, approval, old_graph, removed, retained, coverage)
            for stage in ("bundle-authorized", "ready", "committing"):
                pipeline.state.advance(job, stage)
            receipt = pipeline.writer.commit(bundle, approval, duplicate_merge_permit=permit)
            pipeline.state.advance(job, "committed")
            pipeline.state.advance(job, "raw-cleaned")
            return {"status": "duplicate-merged", "job_id": job, "state": "raw-cleaned", "generation_id": receipt.generation_id,
                    "removed_document": removed, "retained_document": retained, "document_count": len(graph["content"]),
                    "interest_count": len(entries), "historical_revisions_preserved": True, "new_requests": False}
        except KeyboardInterrupt:
            pipeline.state.advance(job, "cancelled", reason="cancelled")
            raise
        except Exception as error:
            from ..pipeline import bounded_code
            from ..diagnostics import error_diagnostic
            pipeline.rejections.record(job, error)
            code = bounded_code(error)
            pipeline.state.advance(job, "operational-failed", reason=code)
            pipeline.state.record_diagnostic(job, None, code, error_diagnostic(error))
            raise PipelineError(code, error_diagnostic(error)) from None
        finally:
            pipeline.objects.discard(tuple(objects))
