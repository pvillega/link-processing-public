"""Exact owner approvals restore metadata false positives without source replay."""
import pytest

from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.manual_review import ManualReviewQueue
from link_processing.archive.metadata import use_metadata
from link_processing.archive.render import parse_document
from link_processing.archive.restoration import restoration_base
from link_processing.contracts import PipelineError, RootInput, strict_json
from link_processing.operations.metadata_migration import migrate_metadata
from link_processing.operations.restoration import plan_restoration, restore_reviewed
import test_pipeline


@pytest.fixture
def capture():
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("restore", test_pipeline.A, intent="content"),))
        yield fixture
    finally:
        fixture.tearDown()


def saved(fixture):
    with use_metadata(fixture.pipeline.writer.metadata_store):
        base, parts, _ = fixture.pipeline.writer.read_archive_for_review()
        return strict_json(base.graph_manifest), {document: reconstruct_parts(content) for document, content in parts.items()}


@pytest.mark.parametrize("with_latch", [False, True])
@pytest.mark.parametrize("review_policy_changed", [False, True])
@pytest.mark.parametrize("with_interest", [False, True])
def test_restore_preserves_exact_bodies_and_relationships_without_model_or_browser(
        capture, with_latch, review_policy_changed, with_interest):
    fixture = capture
    if with_interest:
        fixture.pipeline.ingest((RootInput("pointer", test_pipeline.C, intent="interest"),))
    graph, original = saved(fixture)
    with use_metadata(fixture.pipeline.writer.metadata_store):
        original_interest = fixture.pipeline.writer.read_interest_for_review()
    target = next(document for document, (metadata, _) in original.items() if metadata["source_url"] == test_pipeline.B)
    selection = graph["content"][target]
    queue = ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project)
    queue.record(test_pipeline.B, document_id=target, resource_id=selection["resource_id"], reason_code="metadata-review-rejected")
    if with_latch:
        from test_rejection_latches import rejected_job, rejection
        fixture.pipeline.rejections.record(rejected_job(fixture.state), rejection(target, selection["resource_id"]))
    migrate_metadata(fixture.pipeline)
    current, _ = saved(fixture)
    assert target not in current["content"]
    assert plan_restoration(fixture.pipeline.writer)["documents"][0]["document_id"] == target
    with pytest.raises(PipelineError, match="restoration-requires-exact-owner-approval"):
        restoration_base(fixture.pipeline.writer, current, {target: selection["commit_id"]})

    def forbidden(*args, **kwargs):
        pytest.fail("Restoration of owner-approved exact saved bytes needs no source replay")

    fixture.pipeline.broker.review_document = forbidden
    fixture.pipeline.broker.final_review = forbidden
    fixture.collector.capture = forbidden
    if review_policy_changed:
        fixture.pipeline.policy_bindings["review"] = "fixture-new-review-policy"
    result = restore_reviewed(fixture.pipeline, expected_generation=current["generation_id"])
    restored, after = saved(fixture)
    assert result["restored_document_count"] == 1
    assert set(after) == set(original)
    assert restored["endpoints"] == graph["endpoints"]
    assert restored["root_groups"] == graph["root_groups"]
    assert not queue.pending_urls()
    assert not fixture.pipeline.rejections.unresolved_resources(restored)
    assert not plan_restoration(fixture.pipeline.writer)["documents"]
    assert not plan_restoration(fixture.pipeline.writer)["unavailable_document_ids"]
    for document, (metadata, body) in after.items():
        assert body == original[document][1]
        assert metadata["captured_at"] == original[document][0]["captured_at"]
        assert metadata["source_metadata"] == original[document][0]["source_metadata"]
        assert metadata["safety"] == original[document][0]["safety"]
    if original_interest is not None:
        with use_metadata(fixture.pipeline.writer.metadata_store):
            restored_interest = fixture.pipeline.writer.read_interest_for_review()
            assert parse_document(restored_interest)[1] == parse_document(original_interest)[1]
    fixture.pipeline.writer.recover()


def test_restore_refuses_stale_owner_decision(capture):
    fixture = capture
    graph, original = saved(fixture)
    target = next(iter(original))
    metadata, _ = original[target]
    queue = ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project)
    queue.record(metadata["source_url"], document_id=target, resource_id=graph["content"][target]["resource_id"])
    migrate_metadata(fixture.pipeline)
    with pytest.raises(PipelineError, match="stale-owner-review-generation"):
        restore_reviewed(fixture.pipeline, expected_generation=graph["generation_id"])
    assert queue.pending_urls()


def test_restore_resumes_after_exact_approval_precedes_failed_publication(capture, monkeypatch):
    fixture = capture
    graph, original = saved(fixture)
    target = next(iter(original))
    queue = ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project)
    queue.record(original[target][0]["source_url"], document_id=target,
        resource_id=graph["content"][target]["resource_id"], reason_code="metadata-review-invalid")
    migrate_metadata(fixture.pipeline)
    current = fixture.pipeline.writer.read_current().generation_id
    commit = fixture.pipeline.writer.commit

    def interrupted(*args, **kwargs):
        raise PipelineError("simulated-interruption")

    monkeypatch.setattr(fixture.pipeline.writer, "commit", interrupted)
    with pytest.raises(PipelineError, match="simulated-interruption"):
        restore_reviewed(fixture.pipeline, expected_generation=current)
    assert not queue.pending_urls()
    assert len(plan_restoration(fixture.pipeline.writer)["documents"]) == 1
    monkeypatch.setattr(fixture.pipeline.writer, "commit", commit)
    result = restore_reviewed(fixture.pipeline, expected_generation=current)
    assert result["restored_document_count"] == 1


def test_restore_multiple_related_roots_and_references(capture):
    fixture = capture
    graph, original = saved(fixture)
    queue = ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project)
    for document, (metadata, _) in original.items():
        queue.record(metadata["source_url"], document_id=document,
            resource_id=graph["content"][document]["resource_id"], reason_code="metadata-review-rejected")
    migrate_metadata(fixture.pipeline)
    current, _ = saved(fixture)
    assert not current["content"]
    result = restore_reviewed(fixture.pipeline, expected_generation=current["generation_id"])
    restored, after = saved(fixture)
    assert result["restored_document_count"] == len(original)
    assert restored["endpoints"] == graph["endpoints"]
    assert restored["root_groups"] == graph["root_groups"]
    assert all(body == original[document][1] for document, (_, body) in after.items())
