"""Manual URL appendix preserves archived bodies and exact historic selections."""
from dataclasses import replace
from unittest.mock import patch

import pytest
import test_pipeline as fixtures
from test_pipeline import A, B, C, RootInput

from link_processing.archive.metadata import use_metadata
from link_processing.archive.render import parse_document
from link_processing.archive.review_followups import validate_followups
from link_processing.contracts import PipelineError
from link_processing.operations.review_followups import apply_review_followups, preview_review_followups
from link_processing.state import new_id


@pytest.fixture
def fixture():
    value = fixtures.PipelineTests()
    value.setUp()
    value.collector.pages[A] = {"body": "Original source preserved.\n", "links": []}
    value.collector.pages[B] = {"body": "POINTER useful service.\n", "links": []}
    value.collector.pages[C] = {"body": "Another original source preserved.\n", "links": []}
    value.pipeline.ingest((RootInput("article", A, intent="content", note="Literal user note."), RootInput("pointer", B, intent="interest")))
    yield value
    value.tearDown()


def targets(value):
    graph = value.graph()
    document = next(identifier for identifier, selected in graph["content"].items() if selected["resource_id"] == value.state.resource(A))
    pointer = next(identifier for identifier, endpoint in graph["endpoints"].items() if endpoint["kind"] == "interest")
    return document, pointer


def test_manual_appendix_preserves_all_prior_selections_and_deduplicates_urls(fixture):
    value = fixture
    document, pointer = targets(value)
    before = value.graph()
    with use_metadata(value.pipeline.writer.metadata_store):
        original_snapshot = value.pipeline.writer.read_interest_for_review()
        original_meta, original_body = parse_document(original_snapshot)
    preview = preview_review_followups(value.pipeline.writer, expected_generation=before["generation_id"],
        document_ids=(document, document), pointer_ids=(pointer, pointer))
    assert preview["selected_unique_urls"] == 2
    # Exact unchanged retained selections are valid across a later policy/runtime.
    value.pipeline.policy_bindings["reviewer"] = "later-compatible-policy"
    value.pipeline.policy_bindings["parser_runtime_sha256"] = "later-runtime"
    result = apply_review_followups(value.pipeline, expected_generation=before["generation_id"],
        document_ids=(document, document), pointer_ids=(pointer, pointer))
    assert result["total_followup_urls"] == 2
    after = value.graph()
    assert after["content"] == before["content"]
    assert after["endpoints"] == before["endpoints"]
    assert after["root_groups"] == before["root_groups"]
    assert after["interest"]["entry_ids"] == before["interest"]["entry_ids"]
    with use_metadata(value.pipeline.writer.metadata_store):
        metadata, body = parse_document(value.pipeline.writer.read_interest_for_review())
    assert metadata["entries"] == original_meta["entries"]
    assert body.startswith(original_body)
    assert body.count("<" + A + ">") == 1
    assert body.count("<" + B + ">") == 1
    assert "[Existing saved link " + pointer + "](#" + pointer + ")" in body
    assert "Unresolved content comparisons" in body and "Pointer-only comparisons" in body
    assert len(metadata["manual_followups"]) == 2
    value.pipeline.writer.recover()


def test_repeated_selection_keeps_one_manual_row_per_url(fixture):
    value = fixture
    document, pointer = targets(value)
    for _ in range(2):
        result = apply_review_followups(value.pipeline, expected_generation=value.graph()["generation_id"], document_ids=(document,), pointer_ids=(pointer,))
        assert result["total_followup_urls"] == 2
    with use_metadata(value.pipeline.writer.metadata_store):
        metadata, body = parse_document(value.pipeline.writer.read_interest_for_review())
    assert len(metadata["manual_followups"]) == 2
    assert body.count("# Manual comparison follow-ups") == 1


def test_future_ingest_preserves_manual_appendix(fixture):
    value = fixture
    document, pointer = targets(value)
    apply_review_followups(value.pipeline, expected_generation=value.graph()["generation_id"], document_ids=(document,), pointer_ids=(pointer,))
    with use_metadata(value.pipeline.writer.metadata_store):
        old_meta, _ = parse_document(value.pipeline.writer.read_interest_for_review())
    value.pipeline.ingest((RootInput("new article", C, intent="content"),))
    with use_metadata(value.pipeline.writer.metadata_store):
        metadata, body = parse_document(value.pipeline.writer.read_interest_for_review())
    assert metadata["manual_followups"] == old_meta["manual_followups"]
    assert "# Manual comparison follow-ups" in body


def test_stale_unknown_empty_and_flagged_selections_fail_closed(fixture):
    from link_processing.archive.manual_review import ManualReviewQueue
    value = fixture
    document, pointer = targets(value)
    before = value.graph()
    with pytest.raises(PipelineError, match="stale-review-followups-preview"):
        preview_review_followups(value.pipeline.writer, expected_generation=new_id(), document_ids=(document,))
    with pytest.raises(PipelineError, match="unknown-current-document"):
        preview_review_followups(value.pipeline.writer, expected_generation=before["generation_id"], document_ids=(new_id(),))
    with pytest.raises(PipelineError, match="empty-review-followups-selection"):
        preview_review_followups(value.pipeline.writer, expected_generation=before["generation_id"])
    ManualReviewQueue(value.state, value.pipeline.authority, value.project).record(A, resource_id=value.state.resource(A), document_id=document)
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        apply_review_followups(value.pipeline, expected_generation=before["generation_id"], document_ids=(document,))
    assert value.graph() == before


def test_writer_rejects_unrequested_appendix_url_even_with_valid_authorization(fixture):
    from link_processing.operations import review_followups
    value = fixture
    document, pointer = targets(value)
    before = value.graph()
    original = review_followups.updated_snapshot
    def tamper(*args, **kwargs):
        from link_processing.archive.render import _render_encoded
        snapshot, records = original(*args, **kwargs)
        metadata, body = parse_document(snapshot)
        return _render_encoded(metadata, body + "Unrequested source text.\n"), records
    with patch.object(review_followups, "updated_snapshot", side_effect=tamper):
        with pytest.raises(PipelineError, match="review-followups-list-change"):
            apply_review_followups(value.pipeline, expected_generation=before["generation_id"], document_ids=(document,), pointer_ids=(pointer,))
    assert value.graph() == before


def test_writer_rejects_content_graph_change_even_with_valid_authorization(fixture):
    value = fixture
    document, pointer = targets(value)
    before = value.graph()
    commit = value.pipeline.writer.commit
    def tamper(bundle, approval, **kwargs):
        from link_processing.contracts import strict_json, canonical_json, sha256_bytes
        from link_processing.archive.review_followups import authorize_followups
        graph = strict_json(bundle.graph_manifest)
        graph["content"][document]["revision_id"] = new_id()
        changed = replace(bundle, graph_manifest=canonical_json(graph))
        revised_approval = value.pipeline.authority.authorize(changed,
            final_review_digest=sha256_bytes(b"trusted fixture"), full_list_review_digest=bundle.aggregate_review_digest, test_only=True)
        permit = authorize_followups(value.pipeline.authority, changed, revised_approval, before, (document,), (pointer,))
        return commit(changed, revised_approval, review_followups_permit=permit)
    with patch.object(value.pipeline.writer, "commit", side_effect=tamper):
        with pytest.raises(PipelineError, match="invalid-review-followups-graph"):
            apply_review_followups(value.pipeline, expected_generation=before["generation_id"], document_ids=(document,), pointer_ids=(pointer,))
    assert value.graph() == before


def test_followup_schema_forbids_arbitrary_prose():
    with pytest.raises(PipelineError, match="invalid-review-followups"):
        validate_followups([{"kind": "content", "identifier": new_id(), "source_url": A, "reason": "Invented prose"}])


def test_writer_rechecks_flag_added_after_whole_list_review(fixture):
    from link_processing.archive.manual_review import ManualReviewQueue
    value = fixture
    document, pointer = targets(value)
    before = value.graph()
    original_review = value.broker.final_review
    def review_then_flag(*args, **kwargs):
        decision = original_review(*args, **kwargs)
        ManualReviewQueue(value.state, value.pipeline.authority, value.project).record(
            A, resource_id=value.state.resource(A), document_id=document)
        return decision
    with patch.object(value.broker, "final_review", side_effect=review_then_flag):
        with pytest.raises(PipelineError, match="content-rejection-latched"):
            apply_review_followups(value.pipeline, expected_generation=before["generation_id"], document_ids=(document,), pointer_ids=(pointer,))
    assert value.graph() == before


def test_writer_cannot_change_existing_labels(fixture):
    from link_processing.operations import review_followups
    from link_processing.archive.render import _render_encoded
    value = fixture
    document, pointer = targets(value)
    before = value.graph()
    original = review_followups.updated_snapshot
    def tamper(*args, **kwargs):
        snapshot, records = original(*args, **kwargs)
        metadata, body = parse_document(snapshot)
        metadata["entries"][0]["resource_label"] = "Unrequested replacement label"
        return _render_encoded(metadata, body), records
    with patch.object(review_followups, "updated_snapshot", side_effect=tamper):
        with pytest.raises(PipelineError, match="review-followups-list-change"):
            apply_review_followups(value.pipeline, expected_generation=before["generation_id"], document_ids=(document,), pointer_ids=(pointer,))
    assert value.graph() == before


def test_existing_pointer_anchor_preserves_pending_url_flag_without_approval(fixture):
    from link_processing.archive.manual_review import ManualReviewQueue
    value = fixture
    document, pointer = targets(value)
    queue = ManualReviewQueue(value.state, value.pipeline.authority, value.project)
    queue.record(B, resource_id=value.state.resource(B))
    before = value.graph()
    apply_review_followups(value.pipeline, expected_generation=before["generation_id"], pointer_ids=(pointer,))
    assert queue.pending_for_url(B)
    assert value.graph()["endpoints"] == before["endpoints"]
    with use_metadata(value.pipeline.writer.metadata_store):
        _, body = parse_document(value.pipeline.writer.read_interest_for_review())
    assert body.count("<" + B + ">") == 1
    assert "[Existing saved link " + pointer + "](#" + pointer + ")" in body


def test_owner_url_only_pointer_followup_keeps_safety_decision_pending(fixture):
    from link_processing.operations.organization import apply_organization
    from link_processing.archive.manual_review import ManualReviewQueue
    value = fixture
    value.collector.pages[C] = {"body": "REJECTME"}
    value.pipeline.ingest((RootInput("flagged root", C, intent="content"),))
    graph = value.graph()
    request = {"scope": "owner-url-only-import", "root_groups": sorted(graph["root_groups"]),
        "actions": [], "url_only": [C]}
    result = apply_organization(value.pipeline, request, expected_generation=graph["generation_id"])
    pointer = result["review_pointers"][0]
    before = value.graph()
    apply_review_followups(value.pipeline, expected_generation=before["generation_id"], pointer_ids=(pointer,))
    queue = ManualReviewQueue(value.state, value.pipeline.authority, value.project)
    assert queue.pending_for_url(C)
    assert value.graph()["endpoints"] == before["endpoints"]
    with use_metadata(value.pipeline.writer.metadata_store):
        metadata, body = parse_document(value.pipeline.writer.read_interest_for_review())
    entry = next(entry for entry in metadata["entries"] if entry["entry_id"] == pointer)
    assert entry["owner_url_only"] is True
    assert body.count("<" + C + ">") == 1
