"""Synthetic navigation identities cannot reroll a denied source through an alias."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from link_processing.contracts import PipelineError, RootInput
from test_rejection_latches import fixed_evidence

import test_pipeline as pipeline_fixtures


ALIAS = "https://example.com/new-short-link"
DENIED = "https://example.com/previously-denied"
UNRELATED = "https://example.com/other-destination"


@pytest.fixture
def fixture():
    instance = pipeline_fixtures.PipelineTests("runTest")
    instance.setUp()
    try:
        instance.collector.pages[ALIAS] = {"body": "Captured alias fixture content.\n"}
        resource = instance.state.resource(DENIED)
        document = instance.state.representation(resource, "content")
        job = instance.state.allocate_job()
        instance.pipeline.rejections.record(job, PipelineError("review-rejected", {
            "reason": "reviewer-rejected", "retryable": False, "stage": "final_review",
            "review_object": "rendered-document", "reviewed_resource_id": resource,
            "reviewed_document_id": document, "reviewed_object_sha256": "a" * 64,
            "reason_codes": ["instruction-override"],
            "rejection_evidence": fixed_evidence(("instruction-override",)),
        }))
        yield instance
    finally:
        instance.tearDown()


def observed_capture(fixture, *, browser, resolved, visited):
    ordinary = fixture.collector.capture

    def capture(grant):
        handle = ordinary(grant)
        if browser:
            return replace(handle, fetch_result=None, resolved_url=resolved,
                           visited_urls=visited, visit_roles=tuple("original" if i == 0 else "redirect"
                                                                 for i in range(len(visited))))
        fetched = SimpleNamespace(resolved_url=resolved, visited_urls=visited,
                                  redirect_edges=tuple(zip(visited, visited[1:])))
        return replace(handle, fetch_result=fetched)

    fixture.collector.capture = capture


@pytest.mark.parametrize("browser", [False, True])
@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize("denied_location", ["resolved", "intermediate", "visited-without-resolved"])
def test_observed_denied_navigation_stops_before_source_inference(fixture, browser, preview, denied_location):
    if denied_location == "resolved":
        resolved, visited = DENIED, (ALIAS, DENIED)
    elif denied_location == "intermediate":
        resolved, visited = UNRELATED, (ALIAS, DENIED, UNRELATED)
    else:
        resolved, visited = ALIAS, (ALIAS, DENIED)
    observed_capture(fixture, browser=browser, resolved=resolved, visited=visited)
    report = fixture.pipeline.ingest((RootInput("new-alias", ALIAS, intent="content"),), preview=preview)
    assert report.state == "incomplete"
    outcome = report.outcomes[0]
    assert outcome["outcome"] == "content-rejection-latched"
    assert outcome["diagnostic"]["reviewed_resource_id"] == fixture.state.resource(DENIED)
    assert outcome["diagnostic"]["retryable"] is False
    assert fixture.provider.requests == []
    assert fixture.pipeline.writer.read_current().generation_id is None
    # Observation denies this capture without asserting the two URLs are aliases.
    assert fixture.state.resource(ALIAS) != fixture.state.resource(DENIED)


def test_denied_navigation_as_reference_never_supplies_reference_text_to_reviewer(fixture):
    primary = pipeline_fixtures.A
    fixture.collector.pages[primary]["links"] = [ALIAS]
    ordinary = fixture.collector.capture

    def capture(grant):
        handle = ordinary(grant)
        if grant.url != ALIAS:
            return handle
        return replace(handle, fetch_result=SimpleNamespace(resolved_url=DENIED,
                            visited_urls=(ALIAS, DENIED), redirect_edges=((ALIAS, DENIED),)))

    fixture.collector.capture = capture
    report = fixture.pipeline.ingest((RootInput("primary", primary, intent="content"),))
    assert report.state == "raw-cleaned"
    assert len(fixture.graph()["content"]) == 1
    assert any(outcome["outcome"] == "content-rejection-latched" for outcome in report.outcomes)
    assert all("Captured alias fixture content" not in request.data.decode()
               for request in fixture.provider.requests)
    assert fixture.state.resource(ALIAS) != fixture.state.resource(DENIED)


def test_unrelated_observed_navigation_does_not_acquire_denied_identity(fixture):
    observed_capture(fixture, browser=True, resolved=UNRELATED, visited=(ALIAS, UNRELATED))
    report = fixture.pipeline.ingest((RootInput("unrelated-alias", ALIAS, intent="content"),))
    assert report.state == "raw-cleaned"
    assert len(fixture.graph()["content"]) == 1
    assert fixture.provider.requests
    assert fixture.state.resource(ALIAS) != fixture.state.resource(UNRELATED)
