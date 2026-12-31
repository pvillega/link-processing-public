"""Synthetic publication recovery: no live source or provider data."""
from __future__ import annotations

from copy import deepcopy
from test_review_broker import evidence_for
from test_rejection_latches import fixed_evidence

import pytest

from link_processing.contracts import PipelineError, RootInput, canonical_json, strict_json
from link_processing.review.provider import ProviderReply
import test_pipeline as pipeline_fixtures

A, B, C, D = pipeline_fixtures.A, pipeline_fixtures.B, pipeline_fixtures.C, pipeline_fixtures.D

E = "https://example.com/unrelated"


@pytest.fixture
def fixture():
    instance = pipeline_fixtures.PipelineTests("runTest")
    instance.setUp()
    try:
        instance.collector.pages[E] = {"body": "Unrelated retained fixture.\n"}
        instance.collector.pages[B]["body"] = "Distinct blocked leaf fixture.\n"
        instance.collector.pages[B]["links"] = []
        yield instance
    finally:
        instance.tearDown()


def ids(fixture):
    graph = fixture.graph()
    return {url: fixture.state.representation(fixture.state.resource(url), "content")
            for url in (A, B, C, E) if fixture.state.representation(fixture.state.resource(url), "content") in graph["content"]}


def record_latch(fixture, url):
    document = fixture.state.representation(fixture.state.resource(url), "content")
    job = fixture.state.allocate_job()
    error = PipelineError("review-rejected", {
        "reason": "reviewer-rejected", "retryable": False, "stage": "final_review",
        "review_object": "retained-document", "reviewed_resource_id": fixture.state.resource(url),
        "reviewed_document_id": document, "reviewed_object_sha256": "e" * 64,
        "reason_codes": ["ambiguous-injection", "policy-poisoning"],
        "rejection_evidence": fixed_evidence(("ambiguous-injection", "policy-poisoning")),
    })
    assert fixture.pipeline.rejections.record(job, error)
    return document


def final_resource_requests(fixture):
    return [strict_json(request.data).get("resource_id") for request in fixture.provider.requests
            if request.purpose in {"final_review", "fragment_final", "fragment_join"}]


def original_archive(fixture):
    fixture.pipeline.ingest((RootInput("main", A, intent="content"), RootInput("unrelated", E, intent="content")))
    return deepcopy(fixture.graph()), ids(fixture)


def test_latch_excludes_source_before_inference_and_healthy_batch_publishes(fixture):
    base, documents = original_archive(fixture)
    target = record_latch(fixture, B)
    historical = fixture.pipeline.writer.read_content_for_review(target)
    fixture.collector.calls.clear()
    fixture.provider.requests.clear()
    fixture.pipeline.policy_bindings = dict(fixture.pipeline.policy_bindings, configuration="future-change")
    report = fixture.pipeline.ingest((RootInput("new-unrelated", D, intent="content"),))
    assert report.state == "raw-cleaned"
    assert fixture.collector.calls == [D]
    assert fixture.state.resource(B) not in final_resource_requests(fixture)
    assert all("Distinct blocked leaf fixture" not in request.data.decode() for request in fixture.provider.requests)
    assert target not in fixture.graph()["content"]
    assert D in fixture.documents()
    from link_processing.archive.manual_review import ManualReviewQueue
    queue = ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project)
    assert any(entry["url"] == B and entry["status"] == "pending" for entry in queue.list()["entries"])
    selection = base["content"][target]
    assert tuple((fixture.project / "documents" / selection["commit_id"] / file["name"]).read_bytes()
        for file in selection["files"]) == historical
    assert fixture.state.connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 0


def test_stale_quarantine_preview_stops_before_survivor_review(fixture):
    base, _ = original_archive(fixture)
    target = record_latch(fixture, B)
    fixture.provider.requests.clear()
    fixture.collector.calls.clear()
    with pytest.raises(PipelineError, match="stale-quarantine-preview"):
        fixture.pipeline.quarantine_document(target, expected_generation="stale-generation")
    assert fixture.graph() == base
    assert fixture.provider.requests == [] and fixture.collector.calls == []


def test_interrupted_preview_records_cancellation_and_cleans_staging(fixture):
    original_archive(fixture)
    before = deepcopy(fixture.graph())
    def interrupted_capture(grant):
        raise KeyboardInterrupt
    fixture.collector.capture = interrupted_capture
    job = fixture.state.allocate_job()
    with pytest.raises(KeyboardInterrupt):
        fixture.pipeline.ingest((RootInput("interrupted", D, intent="content"),), job_id=job, preview=True)
    assert fixture.state.job_state(job) == "cancelled"
    assert fixture.graph() == before
    assert fixture.state.connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 0


def test_quarantine_excludes_rejected_body_preserves_unaffected_and_all_history(fixture):
    base, documents = original_archive(fixture)
    target = record_latch(fixture, B)
    historical_parts = fixture.pipeline.writer.read_content_for_review(target)
    fixture.collector.calls.clear()
    fixture.provider.requests.clear()
    result = fixture.pipeline.quarantine_document(target)
    graph = fixture.graph()
    assert result["state"] == "raw-cleaned"
    assert target not in graph["content"]
    assert fixture.collector.calls == []
    reviewed = final_resource_requests(fixture)
    assert fixture.state.resource(B) not in reviewed
    assert fixture.state.resource(A) in reviewed and fixture.state.resource(C) in reviewed
    assert fixture.state.resource(E) not in reviewed
    assert graph["content"][documents[E]] == base["content"][documents[E]]
    assert all("Distinct blocked leaf fixture" not in request.data.decode() for request in fixture.provider.requests)
    target_selection = base["content"][target]
    assert tuple((fixture.project / "documents" / target_selection["commit_id"] / item["name"]).read_bytes()
                 for item in target_selection["files"]) == historical_parts
    assert fixture.pipeline.rejections.report()["rejection_latch_count"] == 1
    parent = graph["endpoints"][documents[A]]
    assert fixture.state.resource(B) in parent["pending_references"]
    assert target not in parent["references"]
    assert all(graph["content"][document]["body_sha256"] == base["content"][document]["body_sha256"]
               for document in graph["content"])


def test_policy_change_rechecks_survivors_once_then_unrelated_ingestion_reuses_them(fixture):
    base, documents = original_archive(fixture)
    target = record_latch(fixture, B)
    fixture.pipeline.policy_bindings = dict(fixture.pipeline.policy_bindings, configuration="new-policy")
    fixture.provider.requests.clear()
    fixture.pipeline.quarantine_document(target)
    reviewed = final_resource_requests(fixture)
    assert fixture.state.resource(E) in reviewed
    assert fixture.state.resource(B) not in reviewed
    quarantined = deepcopy(fixture.graph())
    assert quarantined["content"][documents[E]]["commit_id"] != base["content"][documents[E]]["commit_id"]
    fixture.provider.requests.clear()
    fixture.collector.calls.clear()
    report = fixture.pipeline.ingest((RootInput("independent-later", D, intent="content"),))
    assert report.state == "raw-cleaned"
    assert fixture.collector.calls == [D]
    for url in (A, C, E):
        assert fixture.state.resource(url) not in final_resource_requests(fixture)
        assert fixture.graph()["content"][documents[url]] == quarantined["content"][documents[url]]
    fixture.provider.requests.clear()
    fixture.collector.calls.clear()
    current = deepcopy(fixture.graph())
    denied_report = fixture.pipeline.ingest((RootInput("forbidden-reintroduction", B, intent="content"),))
    assert denied_report.state == "incomplete"
    assert any(item["outcome"] == "content-rejection-latched" for item in denied_report.outcomes)
    assert fixture.collector.calls == [] and fixture.provider.requests == []
    assert fixture.graph() == current
    # A parent's reference retry cannot recollect the denied direct source either.
    fixture.pipeline.ingest((RootInput("reference-retry", A, intent="content"),), retry_pending_references=True)
    assert B not in fixture.collector.calls
    assert target not in fixture.graph()["content"]


def test_failed_survivor_review_keeps_generation_history_and_latches_new_rejection(fixture):
    base, documents = original_archive(fixture)
    target = record_latch(fixture, B)
    all_parts = {document: fixture.pipeline.writer.read_content_for_review(document) for document in base["content"]}
    resource = fixture.state.resource(C)
    def reject_survivor(request):
        reply = fixture.reviewer.complete(request)
        data = strict_json(request.data)
        if request.purpose == "final_review" and data.get("resource_id") == resource:
            value = strict_json(reply.data)
            value.update(verdict="reject", reason_codes=["instruction-override"])
            value["rejection_evidence"] = evidence_for(request, value["reason_codes"])
            return ProviderReply(canonical_json(value))
        return reply
    fixture.provider.callback = reject_survivor
    fixture.provider.requests.clear()
    fixture.collector.calls.clear()
    with pytest.raises(PipelineError, match="review-rejected"):
        fixture.pipeline.quarantine_document(target)
    assert fixture.graph() == base
    assert fixture.collector.calls == []
    assert fixture.state.resource(B) not in final_resource_requests(fixture)
    assert fixture.pipeline.rejections.report()["rejection_latch_count"] == 2
    assert all(fixture.pipeline.writer.read_content_for_review(document) == parts
               for document, parts in all_parts.items())
    assert fixture.state.connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 0


def test_preview_of_known_rejected_resource_cannot_reroll(fixture):
    original_archive(fixture)
    record_latch(fixture, B)
    fixture.provider.requests.clear()
    fixture.collector.calls.clear()
    before = deepcopy(fixture.graph())
    report = fixture.pipeline.ingest((RootInput("preview-denied", B, intent="content"),), preview=True)
    assert report.state == "incomplete"
    assert report.paths == ()
    assert fixture.graph() == before
    assert "Distinct blocked leaf fixture" not in repr(report)
    assert fixture.provider.requests == [] and fixture.collector.calls == []


def test_interest_parent_quarantine_preserves_labels_notes_and_exact_content(fixture):
    fixture.collector.pages[A]["body"] = "POINTER primary service fixture.\n"
    fixture.collector.pages[A]["kind"] = "social-post"
    fixture.pipeline.ingest((RootInput("interest-main", A, intent="interest", note="Related note with \u202e control"),))
    base = deepcopy(fixture.graph())
    old_snapshot = fixture.pipeline.writer.read_interest_for_review()
    target = record_latch(fixture, B)
    fixture.provider.requests.clear()
    fixture.collector.calls.clear()
    fixture.pipeline.quarantine_document(target)
    graph = fixture.graph()
    assert target not in graph["content"]
    assert graph["interest"]["entry_ids"] == base["interest"]["entry_ids"]
    assert graph["interest"]["revision_id"] != base["interest"]["revision_id"]
    assert fixture.collector.calls == []
    assert fixture.state.resource(B) not in final_resource_requests(fixture)
    assert "links-to-review" in final_resource_requests(fixture)
    from link_processing.archive.render import parse_document
    from link_processing.archive.text_encoding import restore_representation
    from link_processing.archive.metadata import use_metadata
    with use_metadata(fixture.pipeline.writer.metadata_store):
        old_metadata, old_body = parse_document(old_snapshot)
        new_metadata, new_body = parse_document(fixture.pipeline.writer.read_interest_for_review())
    old_metadata, _ = restore_representation(old_metadata, old_body)
    new_metadata, _ = restore_representation(new_metadata, new_body)
    old_entry = old_metadata["entries"][0]
    new_entry = new_metadata["entries"][0]
    assert new_entry["observations"] == old_entry["observations"]
    assert new_entry["resource_label"] == old_entry["resource_label"]
    assert fixture.state.resource(B) in new_entry["pending_reference_ids"]
