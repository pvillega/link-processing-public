"""Targeted retries use current pending identities and freshly approved links."""
import pytest

from link_processing.contracts import PipelineError, RootInput, strict_json
from link_processing.cli import parser
import test_pipeline as fixtures

A, B, C, D = fixtures.A, fixtures.B, fixtures.C, fixtures.D


@pytest.fixture
def harness():
    fixture = fixtures.PipelineTests()
    fixture.setUp()
    try:
        yield fixture
    finally:
        fixture.tearDown()


def pending_reference(harness):
    harness.collector.pages[B]["body"] = "[Blocked](javascript:alert(1))"
    harness.pipeline.ingest((RootInput("original", A, intent="content"),))
    assert harness.documents()[A][0]["pending_reference_ids"] == [harness.state.resource(B)]
    harness.collector.pages[B]["body"] = "Complete recovered reference.\n"
    harness.collector.calls.clear()


def test_targeted_retry_refreshes_root_recovers_pending_and_retains_healthy_reference(harness):
    pending_reference(harness)
    old_graph = harness.graph()
    original_c = harness.documents()[C]
    report = harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    assert harness.collector.calls == [A, B]
    assert report.state == "raw-cleaned"
    assert harness.documents()[A][0]["pending_reference_ids"] == []
    assert set(harness.documents()[A][0]["reference_urls"]) == {B, C}
    assert harness.documents()[C][1] == original_c[1]
    assert harness.documents()[C][0]["captured_at"] == original_c[0]["captured_at"]
    assert not D in harness.documents()
    new_graph = harness.graph()
    for group_id, group in old_graph["root_groups"].items():
        assert new_graph["root_groups"][group_id] == group
    new_groups = set(new_graph["root_groups"]) - set(old_graph["root_groups"])
    assert len(new_groups) == 1
    members = new_graph["root_groups"][new_groups.pop()]["members"]
    assert {member["safe_url"] for member in members} == {A, B}
    assert next(member for member in members if member["safe_url"] == B)["relation"] == "direct-reference"
    assert harness.documents()[B][0]["reference_depth"] == 1


def test_verified_alias_freshly_observed_and_approved_can_retry_same_pending_resource(harness):
    pending_reference(harness)
    alias = "https://example.com/recovered-reference"
    harness.state.add_verified_alias(harness.state.resource(B), alias)
    harness.collector.pages[A]["links"] = [alias, C]
    harness.collector.pages[alias] = {"body": "Alias is the observed direct source.\n", "links": [D]}
    harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    assert harness.collector.calls == [A, alias]
    assert harness.documents()[A][0]["pending_reference_ids"] == []
    assert set(harness.documents()[A][0]["reference_urls"]) == {alias, C}
    assert D not in harness.documents()


def test_unverified_new_alias_cannot_inherit_pending_identity(harness):
    pending_reference(harness)
    alias = "https://example.com/unverified-alias"
    harness.collector.pages[A]["links"] = [alias, C]
    report = harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    assert harness.collector.calls == [A]
    assert set(harness.documents()[A][0]["pending_reference_ids"]) == {
        harness.state.resource(B), harness.state.resource(alias)}
    assert {"resource_id": harness.state.resource(B), "outcome": "pending-reference-not-eligible"} in report.outcomes


def test_multiple_observed_verified_aliases_retry_one_pending_identity_once(harness):
    pending_reference(harness)
    alias = "https://example.com/verified-alias"
    harness.state.add_verified_alias(harness.state.resource(B), alias)
    harness.collector.pages[A]["links"] = [B, alias, C]
    harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    assert harness.collector.calls == [A, B]
    assert harness.documents()[A][0]["pending_reference_ids"] == []


def test_targeted_pending_reference_still_obeys_derived_action_url_checks(harness):
    action = "https://example.com/delete"
    harness.collector.pages[A]["links"] = [action]
    harness.pipeline.ingest((RootInput("original", A, intent="content"),))
    harness.collector.calls.clear()
    report = harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    assert harness.collector.calls == [A]
    assert harness.documents()[A][0]["pending_reference_ids"] == []


@pytest.mark.parametrize("present_but_unapproved", [False, True])
def test_gone_or_no_longer_approved_pending_source_is_not_navigated(harness, present_but_unapproved):
    pending_reference(harness)
    if present_but_unapproved:
        original = harness.reviewer.complete
        def exclude_candidate(request):
            result = original(request)
            if request.purpose == "screen":
                data = strict_json(request.data)
                value = strict_json(result.data)
                denied = {candidate["candidate_id"] for candidate in data["candidates"] if candidate["url"] == B}
                value["link_candidate_ids"] = [candidate for candidate in value["link_candidate_ids"] if candidate not in denied]
                from link_processing.contracts import canonical_json
                from link_processing.review.provider import ProviderReply
                return ProviderReply(canonical_json(value))
            return result
        harness.provider.callback = exclude_candidate
    else:
        harness.collector.pages[A]["links"] = [C]
    report = harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    if present_but_unapproved:
        assert harness.collector.calls == [A,B]  # Code, not relevance votes, selects links.
        assert harness.documents()[A][0]["pending_reference_ids"] == []
    else:
        assert harness.collector.calls == [A]
        assert harness.documents()[A][0]["pending_reference_ids"] == [harness.state.resource(B)]
        assert {"resource_id": harness.state.resource(B), "outcome": "pending-reference-not-eligible"} in report.outcomes


def test_new_references_are_deferred_and_missing_root_history_grants_no_retry(harness):
    harness.collector.pages[A]["links"] = [B, C]
    report = harness.pipeline.ingest((RootInput("new-root", A, intent="content"),), retry_pending_references=True)
    assert harness.collector.calls == [A]
    assert set(harness.documents()) == {A}
    assert set(harness.documents()[A][0]["pending_reference_ids"]) == {harness.state.resource(B), harness.state.resource(C)}
    assert sum(outcome["outcome"] == "reference-deferred" for outcome in report.outcomes) == 2
    group = next(iter(harness.graph()["root_groups"].values()))
    assert len(group["members"]) == 1 and group["members"][0]["relation"] == "root"


def test_new_reference_during_existing_pending_retry_is_deferred_not_traversed(harness):
    pending_reference(harness)
    harness.collector.pages[A]["links"] = [B, C, D]
    report = harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    assert harness.collector.calls == [A, B]
    assert harness.documents()[A][0]["pending_reference_ids"] == [harness.state.resource(D)]
    assert {"resource_id": harness.state.resource(D), "outcome": "reference-deferred"} in report.outcomes
    assert D not in harness.documents()


def test_root_still_needs_current_source_review_and_retry_never_bypasses_rejection(harness):
    pending_reference(harness)
    harness.collector.pages[A]["body"] = "REJECTME processing instructions."
    current = harness.pipeline.writer.read_current().generation_id
    report = harness.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
    assert report.state == "incomplete"
    assert harness.collector.calls == [A]
    assert harness.pipeline.writer.read_current().generation_id == current


def test_retry_mode_excludes_preview_and_nonboolean_control_values_before_source_access(harness):
    roots = (RootInput("retry", A, intent="content"),)
    with pytest.raises(PipelineError, match="retry-pending-preview-unsupported"):
        harness.pipeline.ingest(roots, retry_pending_references=True, preview=True)
    with pytest.raises(PipelineError, match="invalid-retry-mode"):
        harness.pipeline.ingest(roots, retry_pending_references="yes")
    assert harness.collector.calls == []


def test_cli_pending_retry_is_explicit_and_default_remains_full_ingestion():
    assert parser().parse_args(["ingest", A, "--retry-pending-references"]).retry_pending_references
    assert not parser().parse_args(["ingest", A]).retry_pending_references
