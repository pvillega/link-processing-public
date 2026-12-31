"""Preview/apply exact owner selections through a distinct organization permit."""
from copy import deepcopy

from ..archive.authorization import filename
from ..archive.fidelity import reconstruct_parts
from ..archive.interests import prepare_snapshot
from ..archive.metadata import metadata_context
from ..archive.notes import render_notes
from ..archive.organization import (OwnerDecisions, organize_graph, authorize_organization,
    conversion_entry, label_receipt, rebind_notes, url_only_entry)
from ..archive.provenance import metadata_relations
from ..archive.render import _render_encoded, parse_document, validate_inert_markdown
from ..contracts import Block, AuthorizedBundle, AuthorizedFile, PipelineError, canonical_json, sha256_bytes, strict_json
from ..review.capsules import make_capsule
from ..state import new_id, require_id


def _manifest(manifest):
    required = {"scope", "root_groups", "actions", "url_only"}
    if (not isinstance(manifest, dict) or not required <= set(manifest) or set(manifest) - required - {"exclude_urls"}
            or not isinstance(manifest["root_groups"], list) or not manifest["root_groups"]
            or not isinstance(manifest["actions"], list) or not isinstance(manifest["url_only"], list)
            or not isinstance(manifest.get("exclude_urls", []), list)):
        raise PipelineError("invalid-organization-manifest")
    require_id(manifest["scope"])
    for identifier in manifest["root_groups"]:
        require_id(identifier)
    return manifest


def _actions(writer, graph, manifest, metadata):
    _manifest(manifest)
    groups = set(manifest["root_groups"])
    if not groups <= set(graph["root_groups"]):
        raise PipelineError("invalid-organization-scope")
    actions = []
    def replacement(resource):
        row = writer.state.connection.execute("SELECT id FROM representations WHERE resource_id=? AND kind='interest'", (resource,)).fetchone()
        return row[0] if row else sha256_bytes(("owner-organization-interest:" + resource).encode())[:32]
    for item in manifest["actions"]:
        if not isinstance(item, dict) or set(item) != {"document_id", "action"} or item["action"] not in {"exclude", "review"}:
            raise PipelineError("invalid-organization-target")
        document = require_id(item["document_id"])
        selected = graph["content"].get(document)
        if selected is None:
            raise PipelineError("unknown-current-document")
        if metadata[document].get("note_entries") is not None or metadata[document].get("kind") in {"note", "notes"}:
            raise PipelineError("organization-cannot-remove-notes")
        identifier = next(key for key, endpoint in graph["endpoints"].items() if endpoint.get("document_id") == document)
        endpoint = graph["endpoints"][identifier]
        actions.append({"endpoint_id": identifier, "selection_sha256": sha256_bytes(canonical_json(selected)),
                        "root_groups": sorted(groups.intersection(endpoint["root_groups"])), "action": item["action"],
                        "replacement_id": replacement(selected["resource_id"]) if item["action"] == "review" else None,
                        "resource_id": selected["resource_id"], "source_url": metadata[document]["source_url"]})
    from ..collect.url_policy import canonical_url
    for url, action in ([(url, "url-only") for url in manifest["url_only"]]
                        + [(url, "exclude") for url in manifest.get("exclude_urls", [])]):
        url = canonical_url(url)
        resource = writer.state.resource(url)
        resource_groups = sorted(group for group in groups if any(member["resource_id"] == resource for member in graph["root_groups"][group]["members"]))
        if not resource_groups:
            raise PipelineError("url-only-requires-authenticated-import-root" if action == "url-only" else "exclude-requires-authenticated-import-root")
        actions.append({"endpoint_id": None, "selection_sha256": None, "root_groups": resource_groups,
                        "action": action, "replacement_id": replacement(resource) if action == "url-only" else None,
                        "resource_id": resource, "source_url": url})
    return sorted(actions, key=lambda action: action["endpoint_id"] or action["resource_id"])


def _reviewed_label(pipeline, capsule, selection, source_url):
    """Reuse only an authenticated label for these exact bytes and bindings."""
    from ..archive.organization import validate_label_receipt
    key = sha256_bytes(canonical_json({"selection": selection, "url": source_url,
        "capture": capsule.capture_sha256, "producer": pipeline.broker.binding_hash("economical"),
        "reviewer": pipeline.broker.binding_hash("capable")}))
    pipeline.state.connection.execute("CREATE TABLE IF NOT EXISTS organization_labels (id TEXT PRIMARY KEY,payload BLOB NOT NULL)")
    row = pipeline.state.connection.execute("SELECT payload FROM organization_labels WHERE id=?", (key,)).fetchone()
    if row:
        receipt = strict_json(bytes(row[0]))
        decision = receipt.get("decision", {})
        validate_label_receipt(pipeline.authority, receipt, selection, source_url, decision.get("label"))
        if (decision.get("capture_sha256") != capsule.capture_sha256
                or decision.get("producer_binding_sha256") != pipeline.broker.binding_hash("economical")
                or decision.get("reviewer_binding_sha256") != pipeline.broker.binding_hash("capable")):
            raise PipelineError("organization-label-binding-mismatch")
        return decision["label"], receipt
    decision = pipeline.broker.generate_label(capsule)
    receipt = label_receipt(pipeline.authority, selection, source_url, decision)
    with pipeline.state.transaction() as connection:
        connection.execute("INSERT OR IGNORE INTO organization_labels VALUES(?,?)", (key, canonical_json(receipt)))
    return decision.label, receipt


@metadata_context
def preview_organization(writer, manifest):
    base, parts, _ = writer.read_archive_for_review()
    if base.graph_manifest is None:
        raise PipelineError("organization-requires-current-generation")
    graph = strict_json(base.graph_manifest)
    metadata = {document: reconstruct_parts(value)[0] for document, value in parts.items()}
    actions = _actions(writer, graph, manifest, metadata)
    proposed = organize_graph(graph, actions, generation_id=new_id())
    return {"status": "organization-preview", "generation_id": base.generation_id,
            "manifest_sha256": sha256_bytes(canonical_json(manifest)), "scope": manifest["scope"], "actions": actions,
            "removed_documents": sorted(set(graph["content"]) - set(proposed["content"])),
            "retained_shared_documents": sorted({graph["endpoints"][action["endpoint_id"]]["document_id"] for action in actions
                if action["endpoint_id"] and graph["endpoints"][action["endpoint_id"]]["document_id"] in proposed["content"]}),
            "new_requests": False, "historical_revisions_preserved": True}


@metadata_context
def apply_organization(pipeline, manifest, *, expected_generation, job_id=None):
    pipeline.preflight()
    job = job_id or pipeline.state.allocate_job()
    objects = []
    with pipeline.state.job_lock(job):
        try:
            pipeline.state.advance(job, "preflight-ok")
            pipeline.state.advance(job, "input-normalized")
            base, parts, old_snapshot = pipeline.writer.read_archive_for_review()
            if base.generation_id != expected_generation:
                raise PipelineError("stale-organization-preview")
            old_graph = strict_json(base.graph_manifest)
            metadata = {document: reconstruct_parts(value)[0] for document, value in parts.items()}
            actions = _actions(pipeline.writer, old_graph, manifest, metadata)
            generation, commit = new_id(), new_id()
            graph = organize_graph(old_graph, actions, generation_id=generation)
            pipeline.state.advance(job, "collecting")
            for stage in ("captured", "parsed", "route-pending", "route-resolved", "review-pending", "reviewed", "rendered-logical"):
                pipeline.state.advance(job, stage)
            entries = {entry["entry_id"]: deepcopy(entry) for entry in parse_document(old_snapshot)[0]["entries"]} if old_snapshot else {}
            source_urls = {identifier: metadata[endpoint["document_id"]].get("source_url") if endpoint["kind"] == "content" else entries[endpoint["entry_id"]]["source_url"]
                           for identifier, endpoint in old_graph["endpoints"].items()}
            digests, pending, accepted = [], [], []
            for action in actions:
                target = action["replacement_id"]
                if target is None:
                    accepted.append(action)
                    continue
                source_urls[target] = action["source_url"]
                if action["action"] == "url-only":
                    entries[target] = url_only_entry(action)
                else:
                    document = old_graph["endpoints"][action["endpoint_id"]]["document_id"]
                    if target in entries:
                        known = {entry["observation_id"] for entry in entries[target].get("observations", [])}
                        entries[target].setdefault("observations", []).extend(deepcopy(entry) for entry in metadata[document].get("observations", []) if entry["observation_id"] not in known)
                    else:
                        capsule = make_capsule(action["resource_id"], tuple(Block("part-" + str(i), "markup", part.decode()) for i, part in enumerate(parts[document])))
                        try:
                            label, receipt = _reviewed_label(pipeline, capsule, old_graph["content"][document], action["source_url"])
                        except Exception as error:
                            from ..diagnostics import error_diagnostic
                            detail = dict(error_diagnostic(error), stage="label", reviewed_document_id=document)
                            pipeline.state.record_diagnostic(job, action["resource_id"], getattr(error, "code", "organization-label-failed"), detail)
                            if getattr(error, "code", None) != "needs-label-evidence":
                                raise
                            pending.append({"document_id": document, "resource_id": action["resource_id"], "code": "needs-label-evidence"})
                            continue
                        entries[target] = conversion_entry(metadata[document], target, label, receipt)
                        digests.append(sha256_bytes(canonical_json(receipt)))
                accepted.append(action)
            if not accepted:
                pipeline.state.advance(job, "needs-label-evidence", reason="needs-label-evidence")
                return {"status": "organization-pending", "job_id": job, "state": "needs-label-evidence", "pending": pending,
                        "generation_id": base.generation_id, "paths": [], "new_requests": False}
            actions = accepted
            graph = organize_graph(old_graph, actions, generation_id=generation)
            receipts = OwnerDecisions(pipeline.state, pipeline.authority).record(manifest["scope"], base.generation_id, actions)
            with pipeline.state.transaction() as connection:
                for action in actions:
                    if action["replacement_id"]:
                        connection.execute("INSERT OR IGNORE INTO representations VALUES(?,?,?)", (action["replacement_id"], action["resource_id"], "interest"))
                        row = connection.execute("SELECT id FROM representations WHERE resource_id=? AND kind='interest'", (action["resource_id"],)).fetchone()
                        if row[0] != action["replacement_id"]:
                            raise PipelineError("organization-pointer-collision")
            def update_relations(item, identifier):
                item.update(metadata_relations(graph, identifier))
                for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                    if field in item:
                        item[field] = [source_urls[other] for other in graph["endpoints"][identifier][relation]]
            files = []
            # Assign all selection filenames first so notes bind the final links.
            descriptors, origins = {}, {}
            for document in graph["content"]:
                first = metadata[document]
                origin_id = old_graph["content"][document]["commit_id"]
                if origin_id not in origins:
                    origins[origin_id] = pipeline.writer._load_commit_envelope(origin_id)["descriptor"]
                origin = origins[origin_id]
                original_file = next(file for file in origin["files"] if file["document_id"] == document and file["role"] == "markdown")
                descriptors[document] = original_file
                graph["content"][document].update(commit_id=commit, revision_id=new_id())
            ordered = sorted(graph["content"], key=lambda document: "note_entries" in metadata[document])
            for document in ordered:
                revised = deepcopy(metadata[document])
                revised.update(generation_id=generation, revision_id=graph["content"][document]["revision_id"])
                identifier = next(key for key, endpoint in graph["endpoints"].items() if endpoint.get("document_id") == document)
                update_relations(revised, identifier)
                if "note_entries" in revised:
                    revised["note_entries"] = rebind_notes(metadata[document], graph, old_graph, actions)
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
            if entries:
                for identifier, entry in entries.items():
                    update_relations(entry, identifier)
                proposal = prepare_snapshot(tuple(entries[identifier] for identifier in graph["interest"]["entry_ids"]), revision_id=new_id(), base_revision=base.interest_revision,
                    generation_id=generation, max_bytes=pipeline.settings.security.max_output_bytes,
                    manual_followups=parse_document(old_snapshot)[0].get("manual_followups", []) if old_snapshot else [])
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
            permit = authorize_organization(pipeline.authority, bundle, approval, old_graph, manifest["scope"], actions, receipts)
            for stage in ("bundle-authorized", "ready", "committing"):
                pipeline.state.advance(job, stage)
            receipt = pipeline.writer.commit(bundle, approval, organization_permit=permit)
            pipeline.state.advance(job, "committed")
            pipeline.state.advance(job, "raw-cleaned")
            return {"status": "organization-applied", "job_id": job, "state": "raw-cleaned", "generation_id": receipt.generation_id,
                    "paths": list(receipt.paths), "removed_documents": sorted(set(old_graph["content"]) - set(graph["content"])),
                    "review_pointers": [action["replacement_id"] for action in actions if action["replacement_id"]],
                    "document_count": len(graph["content"]), "interest_count": len(entries), "pending": pending, "new_requests": False}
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


@metadata_context
def import_scope(writer, urls, *, created_after):
    """Source-free inventory of exact authenticated groups for one import window."""
    from ..collect.url_policy import canonical_url
    if type(created_after) is not int or created_after < 0 or not isinstance(urls, list) or not urls:
        raise PipelineError("invalid-import-scope")
    base, parts, _ = writer.read_archive_for_review()
    graph = strict_json(base.graph_manifest)
    resources = {writer.state.resource(canonical_url(url)) for url in urls}
    group_ids = {row[0] for row in writer.state.connection.execute("SELECT roots.root_group_id,roots.resource_id FROM roots JOIN jobs ON roots.job_id=jobs.id WHERE jobs.created>=?", (created_after,)) if row[1] in resources}
    group_ids.intersection_update(graph["root_groups"])
    documents = []
    for identifier, endpoint in graph["endpoints"].items():
        if endpoint["kind"] != "content" or not group_ids.intersection(endpoint["root_groups"]):
            continue
        metadata = reconstruct_parts(parts[endpoint["document_id"]])[0]
        documents.append({"document_id": endpoint["document_id"], "resource_id": endpoint["resource_id"],
                          "source_url": metadata.get("source_url"), "root_groups": endpoint["root_groups"],
                          "shared_outside_scope": bool(set(endpoint["root_groups"]) - group_ids)})
    return {"status": "import-scope", "generation_id": base.generation_id, "root_groups": sorted(group_ids),
            "documents": documents, "new_requests": False}
