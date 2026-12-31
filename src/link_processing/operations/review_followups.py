"""Managed manual follow-up appendix without recapture or content mutation."""
from copy import deepcopy

from ..archive.metadata import metadata_context
from ..archive.review_followups import authorize_followups, select_followups, updated_snapshot
from ..contracts import AuthorizedBundle, Block, PipelineError, canonical_json, sha256_bytes, strict_json
from ..review.capsules import make_capsule
from ..state import new_id


@metadata_context
def preview_review_followups(writer, *, expected_generation, document_ids=(), pointer_ids=()):
    base = writer.read_current()
    if base.generation_id != expected_generation:
        raise PipelineError("stale-review-followups-preview")
    graph = strict_json(base.graph_manifest)
    selected = select_followups(writer, graph, document_ids, pointer_ids)
    _, records = updated_snapshot(writer, graph, selected, revision_id=new_id(), generation_id=new_id())
    return {"status": "review-followups-preview", "generation_id": base.generation_id,
        "selected_document_count": len(set(document_ids)), "selected_pointer_count": len(set(pointer_ids)),
        "selected_unique_urls": len({item["source_url"] for item in selected}), "total_followup_urls": len(records),
        "documents_preserved": len(graph["content"]), "new_requests": False}


@metadata_context
def apply_review_followups(pipeline, *, expected_generation, document_ids=(), pointer_ids=()):
    pipeline.preflight()
    job = pipeline.state.allocate_job()
    with pipeline.state.job_lock(job):
        try:
            pipeline.state.advance(job, "preflight-ok")
            pipeline.state.advance(job, "input-normalized")
            base = pipeline.writer.read_current()
            if base.generation_id != expected_generation:
                raise PipelineError("stale-review-followups-preview")
            old_graph = strict_json(base.graph_manifest)
            selected = select_followups(pipeline.writer, old_graph, document_ids, pointer_ids)
            generation, commit, revision = new_id(), new_id(), new_id()
            snapshot, records = updated_snapshot(pipeline.writer, old_graph, selected, revision_id=revision, generation_id=generation)
            if len(snapshot) > pipeline.settings.security.max_output_bytes:
                raise PipelineError("needs-aggregate-capacity")
            graph = deepcopy(old_graph)
            graph.update(generation_id=generation, base_generation=base.generation_id)
            digest = sha256_bytes(snapshot)
            graph["interest"].update(commit_id=commit, revision_id=revision, snapshot_sha256=digest)
            pipeline.state.advance(job, "collecting")
            for stage in ("captured", "parsed", "route-pending", "route-resolved", "review-pending", "reviewed", "rendered-logical"):
                pipeline.state.advance(job, stage)
            list_review = pipeline.broker.final_review(make_capsule("links-to-review", (Block("whole-interest-list", "markup", snapshot.decode()),)), representation="interest-list")
            graph_review = pipeline.broker.final_review(make_capsule("graph-generation", (Block("whole-graph", "metadata", canonical_json(graph).decode()),)), representation="relationship-graph")
            bundle = AuthorizedBundle(commit, base.generation_id, pipeline.policy_bindings, (), canonical_json(graph), snapshot, base.interest_revision, digest)
            pipeline.state.advance(job, "final-semantic-review")
            pipeline.state.advance(job, "output-constructed")
            approval = pipeline.authority.authorize(bundle, final_review_digest=sha256_bytes(canonical_json([list_review.review_digest, graph_review.review_digest])),
                full_list_review_digest=digest, test_only=pipeline.test_mode)
            permit = authorize_followups(pipeline.authority, bundle, approval, old_graph, document_ids, pointer_ids)
            for stage in ("bundle-authorized", "ready", "committing"):
                pipeline.state.advance(job, stage)
            receipt = pipeline.writer.commit(bundle, approval, review_followups_permit=permit)
            pipeline.state.advance(job, "committed")
            pipeline.state.advance(job, "raw-cleaned")
            return {"status": "review-followups-applied", "job_id": job, "state": "raw-cleaned", "generation_id": receipt.generation_id,
                "selected_document_count": len(set(document_ids)), "selected_pointer_count": len(set(pointer_ids)),
                "selected_unique_urls": len({item["source_url"] for item in selected}), "total_followup_urls": len(records),
                "documents_preserved": len(graph["content"]), "interest_entries_preserved": len(graph["interest"]["entry_ids"]),
                "path": "documents/links-to-review.md", "new_requests": False}
        except Exception as error:
            from ..pipeline import bounded_code
            from ..diagnostics import error_diagnostic
            pipeline.rejections.record(job, error)
            code = bounded_code(error)
            pipeline.state.advance(job, "operational-failed", reason=code)
            pipeline.state.record_diagnostic(job, None, code, error_diagnostic(error))
            raise PipelineError(code, error_diagnostic(error)) from None
