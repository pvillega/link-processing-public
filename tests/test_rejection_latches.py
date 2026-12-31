"""Synthetic signed-denial tests; no page, browser, credentials or model access."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest

from link_processing.archive.metadata import use_metadata
from link_processing.archive.authorization import ApprovalAuthority
from link_processing.archive.objects import ObjectStore
from link_processing.archive.rejections import RejectionLedger
from link_processing.archive.writer import ArchiveWriter
from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.state import StateStore, new_id
from test_archive_writer import add_content, approve, bundle_for, empty_graph


@pytest.fixture
def current(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    state = StateStore(tmp_path / "private", project_root=project)
    authority = ApprovalAuthority(state, test_mode=True)
    objects = ObjectStore(state)
    writer = ArchiveWriter(state, project / "documents", project / "media", authority=authority, object_store=objects)
    metadata_scope = use_metadata(writer.metadata_store)
    metadata_scope.__enter__()
    resource = state.resource("https://example.org/SOURCE_SENTINEL")
    document = state.representation(resource, "content")
    graph, commit = empty_graph(), new_id()
    _, _, files = add_content(graph, objects, commit, document=document, endpoint=document, resource=resource)
    bundle = bundle_for(graph, commit, files)
    writer.commit(bundle, approve(authority, bundle))
    ledger = RejectionLedger(state, authority)
    try:
        yield state, authority, objects, writer, graph, document, resource, ledger
    finally:
        metadata_scope.__exit__(None, None, None)
        writer.close()
        objects.close()
        state.close()


def fixed_evidence(codes):
    return [{"block_index": 0, "start": 0, "end": 10, "line_start": 1, "line_end": 1,
             "code": code, "target": "processing-agent", "block_sha256": "b" * 64,
             "quote_sha256": "c" * 64} for code in codes]


def rejection(document, resource, **updates):
    detail = {"reason": "reviewer-rejected", "retryable": False, "stage": "final_review",
              "review_object": "retained-document", "reviewed_resource_id": resource,
              "reviewed_document_id": document, "reviewed_object_sha256": "a" * 64,
              "reason_codes": ["ambiguous-injection", "policy-poisoning"],
              "rejection_evidence": fixed_evidence(("ambiguous-injection", "policy-poisoning"))}
    detail.update(updates)
    return PipelineError("review-rejected", detail)


def rejected_job(state):
    job = state.allocate_job()
    state.advance(job, "preflight-ok")
    state.advance(job, "review-rejected", reason="review-rejected")
    return job


def test_known_rejection_blocks_new_generation_revision_object_and_policy(current):
    state, authority, _, writer, graph, document, resource, ledger = current
    job = rejected_job(state)
    identifier = ledger.record(job, rejection(document, resource))
    candidate = deepcopy(graph)
    candidate["generation_id"] = new_id()
    candidate["base_generation"] = graph["generation_id"]
    candidate["content"][document].update(revision_id=new_id(), commit_id=new_id(), body_sha256="b" * 64)
    candidate["content"][document]["files"][0]["sha256"] = "c" * 64
    with pytest.raises(PipelineError, match="content-rejection-latched") as failure:
        ledger.assert_update_allowed(candidate)
    assert failure.value.diagnostic["reviewed_object_sha256"] == "a" * 64
    assert failure.value.diagnostic["retryable"] is False
    # A new authority/model/config/job cannot make an old signature or verdict disappear.
    fresh_authority = ApprovalAuthority(state, test_mode=True)
    fresh_ledger = RejectionLedger(state, fresh_authority)
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        fresh_ledger.assert_update_allowed(graph)
    assert fresh_ledger.report()["latches"][0]["latch_id"] == identifier
    assert writer.read_current().generation_id == graph["generation_id"]


def test_rejection_is_idempotent_but_distinct_rejected_objects_are_preserved(current):
    state, _, _, _, graph, document, resource, ledger = current
    first, second = rejected_job(state), rejected_job(state)
    identifier = ledger.record(first, rejection(document, resource))
    assert ledger.record(second, rejection(document, resource)) == identifier
    assert ledger.record(second, rejection(document, resource, reviewed_object_sha256="b" * 64)) != identifier
    report = ledger.report(graph)
    assert report["rejection_latch_count"] == 2
    assert report["blocked_document_count"] == 1
    assert {row["reviewed_object_sha256"] for row in report["latches"]} == {"a" * 64, "b" * 64}


@pytest.mark.parametrize("code,updates", [
    ("provider-incomplete", {"reason": "upstream-error"}),
    ("review-rejected", {"reason": "upstream-error"}),
    ("review-rejected", {"retryable": True}),
    ("review-rejected", {"stage": "screen", "review_object": "original-source"}),
    ("review-rejected", {"stage": "render"}),
    ("review-rejected", {"review_object": "relationship-graph"}),
])
def test_operational_nonfinal_and_noncontent_errors_do_not_create_latches(current, code, updates):
    state, _, _, _, graph, document, resource, ledger = current
    original = rejection(document, resource, **updates)
    error = PipelineError(code, original.diagnostic)
    assert ledger.record(rejected_job(state), error) is None
    assert ledger.report()["rejection_latch_count"] == 0
    ledger.assert_update_allowed(graph)


@pytest.mark.parametrize("stage", ["final_review", "fragment_final", "fragment_join"])
def test_every_final_content_rejection_stage_latches(current, stage):
    state, _, _, _, graph, document, resource, ledger = current
    assert ledger.record(rejected_job(state), rejection(document, resource, stage=stage))
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        ledger.assert_update_allowed(graph)


def test_latch_survives_diagnostic_job_changes_and_new_approvals(current):
    state, _, _, _, graph, document, resource, ledger = current
    job = rejected_job(state)
    ledger.record(job, rejection(document, resource))
    # Operational history is not a latch clearing API.
    with state.transaction() as conn:
        conn.execute("UPDATE jobs SET state='allocated' WHERE id=?", (job,))
        conn.execute("DELETE FROM job_diagnostics WHERE job_id=?", (job,))
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        ledger.assert_update_allowed(graph)


@pytest.mark.parametrize("mutation,expected", [
    ("payload", "inauthentic-rejection-latch"),
    ("signature", "inauthentic-rejection-latch"),
    ("delete", "rejection-registry-mismatch"),
    ("registry", "inauthentic-rejection-registry"),
    ("registry-delete", "inauthentic-rejection-registry"),
    ("document-column", "rejection-latch-identity-mismatch"),
])
def test_tampering_and_missing_signed_latches_fail_closed(current, mutation, expected):
    state, _, _, _, graph, document, resource, ledger = current
    ledger.record(rejected_job(state), rejection(document, resource))
    with state.transaction() as conn:
        if mutation == "payload":
            row = conn.execute("SELECT id,payload FROM rejection_latches").fetchone()
            payload = strict_json(bytes(row["payload"]))
            payload["object_sha256"] = "b" * 64
            conn.execute("UPDATE rejection_latches SET payload=? WHERE id=?", (canonical_json(payload), row["id"]))
        elif mutation == "signature":
            conn.execute("UPDATE rejection_latches SET signature=?", ("0" * 64,))
        elif mutation == "delete":
            conn.execute("DELETE FROM rejection_latches")
        elif mutation == "registry":
            conn.execute("UPDATE rejection_latch_registry SET signature=?", ("0" * 64,))
        elif mutation == "registry-delete":
            conn.execute("DELETE FROM rejection_latch_registry")
        else:
            other = new_id()
            conn.execute("INSERT INTO representations VALUES(?,?,?)", (other, resource, "interest"))
            conn.execute("UPDATE rejection_latches SET document_id=?", (other,))
    with pytest.raises(PipelineError, match=expected):
        ledger.assert_update_allowed(graph)


def test_legacy_import_matches_authenticated_document_and_labels_unsigned_history(current):
    state, _, _, writer, graph, document, resource, ledger = current
    job = rejected_job(state)
    error = rejection(document, resource)
    diagnostic = state.record_diagnostic(job, None, error.code, dict(error.diagnostic, prose="SOURCE_SENTINEL"))
    assert ledger.import_legacy_current(writer) == 1
    report = ledger.report()
    row = report["latches"][0]
    assert row["origin"] == "legacy-diagnostic-import"
    assert row["diagnostic_id"] == diagnostic
    assert "SOURCE_SENTINEL" not in json.dumps(report)
    assert "Fixture" not in json.dumps(report)
    assert "example.org" not in json.dumps(report)
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        ledger.assert_update_allowed(graph)
    # Repeated deny-only migration does not grow or relax the ledger.
    assert ledger.import_legacy_current(writer) == 1
    assert ledger.report()["rejection_latch_count"] == 1


@pytest.mark.parametrize("case", ["wrong-resource", "wrong-document", "not-terminal", "not-content-verdict"])
def test_legacy_import_cannot_take_arbitrary_diagnostic_as_current_content_verdict(current, case):
    state, _, _, writer, graph, document, resource, ledger = current
    job = state.allocate_job()
    if case != "not-terminal":
        state.advance(job, "preflight-ok")
        state.advance(job, "review-rejected", reason="review-rejected")
    if case == "wrong-resource":
        resource = state.resource("https://example.org/another")
    if case == "wrong-document":
        document = new_id()
    error = rejection(document, resource)
    if case == "not-content-verdict":
        error = PipelineError("provider-incomplete", dict(error.diagnostic, reason="upstream-error"))
    state.record_diagnostic(job, None, error.code, error.diagnostic)
    assert ledger.import_legacy_current(writer) == 0
    ledger.assert_update_allowed(graph)


def test_new_root_of_previously_rejected_resource_is_blocked_without_old_selection(current):
    state, _, _, _, _, document, resource, ledger = current
    ledger.record(rejected_job(state), rejection(document, resource, review_object="rendered-document"))
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        ledger.assert_update_allowed(empty_graph(), resource_ids=(resource,))
    ledger.assert_update_allowed(empty_graph(), resource_ids=(state.resource("https://example.org/unrelated"),))


def test_exact_document_resource_binding_is_required_for_live_latch(current):
    state, _, _, _, _, document, resource, ledger = current
    other = state.resource("https://example.org/other")
    with pytest.raises(PipelineError, match="rejection-document-identity-mismatch"):
        ledger.record(rejected_job(state), rejection(document, other))
    assert ledger.report()["rejection_latch_count"] == 0


def test_report_bound_is_validated_and_latches_include_only_fixed_data(current):
    state, _, _, _, graph, document, resource, ledger = current
    error = rejection(document, resource)
    error.diagnostic["provider_prose"] = "SOURCE_SENTINEL"
    error.diagnostic["source_url"] = "https://example.org/SOURCE_SENTINEL"
    ledger.record(rejected_job(state), error)
    ledger.record(rejected_job(state), rejection(document, resource, reviewed_object_sha256="b" * 64))
    report = ledger.report(graph, limit=1)
    assert len(report["latches"]) == 1
    assert report["truncated"] is True
    assert report["rejection_latch_count"] == 2
    assert "SOURCE_SENTINEL" not in json.dumps(report)
    assert "example.org" not in json.dumps(report)
    with pytest.raises(PipelineError, match="invalid-rejection-report-limit"):
        ledger.report(limit=True)


def test_interrupted_registry_update_rolls_back_entire_new_denial(current, monkeypatch):
    state, _, _, writer, graph, document, resource, ledger = current
    first = ledger.record(rejected_job(state), rejection(document, resource))
    original_registry_writer = ledger._write_registry

    def stop_after_registry_sql(conn, identifiers):
        original_registry_writer(conn, identifiers)
        raise RuntimeError("synthetic-interruption")

    monkeypatch.setattr(ledger, "_write_registry", stop_after_registry_sql)
    with pytest.raises(RuntimeError, match="synthetic-interruption"):
        ledger.record(rejected_job(state), rejection(document, resource, reviewed_object_sha256="b" * 64))
    report = ledger.report()
    assert report["rejection_latch_count"] == 1
    assert report["latches"][0]["latch_id"] == first
    assert writer.read_current().generation_id == graph["generation_id"]
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        ledger.assert_update_allowed(graph)


def test_signed_but_invalid_registry_returns_bounded_error(current):
    state, authority, _, _, graph, _, _, ledger = current
    payload = canonical_json({"schema_version": 1, "latch_ids": [{}]})
    with state.transaction() as conn:
        conn.execute("UPDATE rejection_latch_registry SET payload=?,signature=?",
                     (payload, authority.sign("content-rejection-registry-v1", payload)))
    with pytest.raises(PipelineError, match="invalid-rejection-registry"):
        ledger.assert_update_allowed(graph)


def test_live_bare_labels_cannot_create_a_new_latch(current):
    state, _, _, _, _, document, resource, ledger = current
    error = rejection(document, resource)
    error.diagnostic.pop("rejection_evidence")
    assert ledger.record(rejected_job(state), error) is None
    assert ledger.report()["rejection_latch_count"] == 0


def test_legacy_signed_latch_remains_readable_without_inventing_evidence(current):
    state, _, _, _, _, document, resource, ledger = current
    detail = rejection(document, resource).diagnostic
    detail.pop("rejection_evidence")
    ledger._store(rejected_job(state), detail, origin="legacy-diagnostic-import")
    row = ledger.report()["latches"][0]
    assert row["evidence_status"] == "legacy-unavailable" and row["rejection_evidence"] == []
