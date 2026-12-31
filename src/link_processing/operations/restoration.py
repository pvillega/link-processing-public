"""Explicit owner restoration of quarantined, previously saved documents."""
from ..archive.fidelity import reconstruct_parts
from ..archive.manual_review import ManualReviewQueue
from ..archive.metadata import metadata_context
from ..archive.rejections import RejectionLedger
from ..contracts import PipelineError, strict_json
from ..state import require_id
from .metadata_migration import migrate_metadata


@metadata_context
def plan_restoration(writer, document_ids=()):
    """Return identities/hashes only; historical source payload stays private."""
    base = writer.read_current()
    graph = strict_json(base.graph_manifest) if base.graph_manifest else None
    if graph is None:
        raise PipelineError("restoration-requires-current-generation")
    queue = ManualReviewQueue(writer.state, writer.authority, writer.documents.path.parent)
    # A failed publication may already have recorded exact owner decisions.
    # Include those for safe idempotent resume; URL approval alone is insufficient.
    pending = queue._entries()
    ledger = RejectionLedger(writer.state, writer.authority)
    selected = set(require_id(document) for document in document_ids) if document_ids else {
        entry["document_id"] for entry in pending
        if entry["document_id"] is not None and entry["document_id"] not in graph["content"]}
    result = {}
    for row in writer.state.connection.execute("SELECT envelope FROM generations WHERE acknowledged=1 ORDER BY rowid DESC"):
        envelope = strict_json(bytes(row[0]))
        historical = envelope["manifest"]
        matches = (selected - set(result)) & set(historical["content"]) - set(graph["content"])
        if not matches:
            continue
        writer._verify_envelope(envelope)
        for document in sorted(matches):
            selection = historical["content"][document]
            # Use the generation that actually created the selected revision.
            origin = writer._load_commit_envelope(selection["commit_id"])["manifest"]
            if origin["content"].get(document) != selection:
                raise PipelineError("unapproved-retained-selection")
            parts = writer._read_content(selection)
            writer._check_metadata(origin, document, parts)
            metadata, _ = reconstruct_parts(parts)
            if not any(entry["document_id"] == document and entry["resource_id"] == selection["resource_id"]
                    and entry["url"] == metadata["source_url"]
                    and (entry["status"] == "pending" or ledger.owner_approved(metadata, selection["body_sha256"]))
                    for entry in pending):
                continue
            result[document] = {"document_id": document, "commit_id": selection["commit_id"],
                "body_sha256": selection["body_sha256"], "source_url": metadata["source_url"]}
        if set(result) == selected:
            break
    return {"status": "historical-restoration-preview", "base_generation": base.generation_id,
        "documents": [result[document] for document in sorted(result)],
        "unavailable_document_ids": sorted(selected - set(result)),
        "unsaved_pending_urls": sorted({entry["url"] for entry in pending
            if entry["document_id"] is None and entry["status"] == "pending"})}


def restore_reviewed(pipeline, *, expected_generation, document_ids=()):
    """Trusted CLI action after the owner approves the named historical captures."""
    pipeline.preflight()
    plan = plan_restoration(pipeline.writer, document_ids)
    if plan["base_generation"] != expected_generation:
        raise PipelineError("stale-owner-review-generation")
    if not plan["documents"]:
        raise PipelineError("no-restorable-pending-documents")
    queue = ManualReviewQueue(pipeline.state, pipeline.authority, pipeline.settings.project_root)
    for item in plan["documents"]:
        pipeline.rejections.approve_current(pipeline.writer, item["document_id"], expected_generation,
            historical_commit=item["commit_id"])
        queue.mark_owner_approved(document_id=item["document_id"])
    queue.publish()
    result = migrate_metadata(pipeline, restored_from={item["document_id"]: item["commit_id"] for item in plan["documents"]})
    result.update(restored_document_count=len(plan["documents"]),
        unavailable_document_ids=plan["unavailable_document_ids"], unsaved_pending_urls=plan["unsaved_pending_urls"])
    return result
