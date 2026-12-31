"""Synthetic writer barriers for signed denials and exact retained policies."""
from __future__ import annotations

from copy import deepcopy
import multiprocessing

import pytest

from link_processing.archive.rejections import RejectionLedger
from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.state import new_id
from test_archive_quarantine import archive, initial, proposal
from test_archive_writer import POLICY, add_content, add_interest, approve, bundle_for, empty_graph
from test_rejection_latches import current, rejected_job, rejection


def _record_competing_denial(private, document, resource, ready, begin, attempting, done):
    # Separate connection/process exercises the actual OS writer lock.
    from link_processing.archive.authorization import ApprovalAuthority
    from link_processing.state import StateStore
    with StateStore(private) as state:
        authority = ApprovalAuthority(state, test_mode=True)
        ledger = RejectionLedger(state, authority)
        job = rejected_job(state)
        ready.set()
        if not begin.wait(5):
            return
        attempting.set()
        ledger.record(job, rejection(document, resource))
        done.set()


def retained_update(graph):
    candidate = deepcopy(graph)
    candidate.update(generation_id=new_id(), base_generation=graph["generation_id"])
    return bundle_for(candidate, new_id(), ())


def test_authentic_approval_cannot_publish_after_concurrent_content_rejection(current):
    state, authority, _, writer, graph, document, resource, ledger = current
    bundle = retained_update(graph)
    approval = approve(authority, bundle)
    # A competing source job records its verdict after this bundle was approved.
    ledger.record(rejected_job(state), rejection(document, resource))
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        writer.commit(bundle, approval)
    assert writer.read_current().generation_id == graph["generation_id"]
    assert state.connection.execute("SELECT 1 FROM intents WHERE commit_id=?", (bundle.bundle_id,)).fetchone() is None
    assert not (writer.documents.path / bundle.bundle_id).exists()


def test_latch_inserted_during_prelock_object_loading_is_seen_under_writer_lock(current, monkeypatch):
    state, authority, objects, writer, graph, document, resource, ledger = current
    candidate = deepcopy(graph)
    candidate.update(generation_id=new_id(), base_generation=graph["generation_id"])
    commit = new_id()
    _, _, files = add_content(candidate, objects, commit, document=document, endpoint=document, resource=resource)
    bundle = bundle_for(candidate, commit, files)
    approval = approve(authority, bundle)
    ordinary_read = objects.read
    inserted = False

    def intervening_job(*args, **kwargs):
        nonlocal inserted
        if not inserted:
            inserted = True
            ledger.record(rejected_job(state), rejection(document, resource))
        return ordinary_read(*args, **kwargs)

    monkeypatch.setattr(objects, "read", intervening_job)
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        writer.commit(bundle, approval)
    assert inserted
    assert writer.read_current().generation_id == graph["generation_id"]


def test_atomic_guard_authenticates_catalog_even_for_unrelated_update(current):
    state, authority, _, writer, graph, _, _, ledger = current
    bundle = retained_update(graph)
    approval = approve(authority, bundle)
    with state.transaction() as conn:
        conn.execute("UPDATE rejection_latch_registry SET signature=?", ("0" * 64,))
    with pytest.raises(PipelineError, match="inauthentic-rejection-registry"):
        writer.commit(bundle, approval)
    assert writer.read_current().generation_id == graph["generation_id"]


def test_competing_denial_cannot_enter_after_guard_before_activation(current):
    state, authority, _, writer, graph, document, resource, ledger = current
    ctx = multiprocessing.get_context("fork")
    ready, begin, attempting, done = (ctx.Event() for _ in range(4))
    competing = ctx.Process(target=_record_competing_denial,
        args=(str(state._path), document, resource, ready, begin, attempting, done))
    competing.start()
    try:
        assert ready.wait(5)
        bundle = retained_update(graph)
        approval = approve(authority, bundle)

        def during_activation(event):
            if event == "intent-durable":
                begin.set()
                assert attempting.wait(5)
                assert not done.wait(0.05)
                assert state.connection.execute("SELECT COUNT(*) FROM rejection_latches").fetchone()[0] == 0

        writer._fault = during_activation
        receipt = writer.commit(bundle, approval)
        assert done.wait(5)
        competing.join(5)
        assert competing.exitcode == 0
        assert writer.read_current().generation_id == receipt.generation_id
        # The later denial is durable and prevents the next publication.
        next_bundle = retained_update(strict_json(writer.read_current().graph_manifest))
        with pytest.raises(PipelineError, match="content-rejection-latched"):
            writer.commit(next_bundle, approve(authority, next_bundle))
    finally:
        writer._fault = lambda _: None
        if competing.is_alive():
            competing.terminate()
        competing.join(5)


def test_quarantine_target_latch_stays_durable_without_blocking_exact_removal(archive):
    _, state, _, authority, writer = archive
    graph, ids, _ = initial(archive)
    resource = graph["content"][ids["target"]]["resource_id"]
    # The generic archive fixture does not use ingress identity registration.
    # Register its synthetic authentic identities to mirror the real supervisor.
    with state.transaction() as conn:
        conn.execute("INSERT INTO resources VALUES(?,?,NULL)", (resource, "synthetic-target-url-key"))
        conn.execute("INSERT INTO representations VALUES(?,?,?)", (ids["target"], resource, "content"))
    ledger = RejectionLedger(state, authority)
    ledger.record(rejected_job(state), rejection(ids["target"], resource))
    plan, bundle, approval, permit = proposal(archive, graph, ids)
    writer.commit(bundle, approval, quarantine_permit=permit)
    current = strict_json(writer.read_current().graph_manifest)
    assert ids["target"] not in current["content"]
    assert ledger.report(current)["blocked_document_count"] == 0
    assert ledger.report()["rejection_latch_count"] == 1
    # Another URL submission for the same resource cannot restore it silently.
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        ledger.assert_update_allowed(current, resource_ids=(resource,))


def test_writer_blocks_denied_resource_republished_as_interest_pointer(archive):
    _, state, _, authority, writer = archive
    resource = state.resource("https://example.org/denied-resource")
    document = state.representation(resource, "content")
    ledger = RejectionLedger(state, authority)
    ledger.record(rejected_job(state), rejection(document, resource, review_object="rendered-document"))
    graph, commit = empty_graph(), new_id()
    snapshot = add_interest(graph, commit, resource=resource)
    bundle = bundle_for(graph, commit, (), snapshot=snapshot)
    approval = approve(authority, bundle)
    assert ledger.report(graph)["blocked_document_count"] == 1
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        writer.commit(bundle, approval)
    assert writer.read_current().generation_id is None
    assert state.connection.execute("SELECT 1 FROM intents WHERE commit_id=?", (commit,)).fetchone() is None


def test_exact_retained_selection_full_policy_compatibility_is_authenticated(current):
    _, _, _, writer, graph, document, _, _ = current
    selection = deepcopy(graph["content"][document])
    assert writer.selection_policy_matches(selection, dict(POLICY)) is True
    assert writer.selection_policy_matches(selection, dict(POLICY, review="different-policy")) is False
    selection["files"][0]["sha256"] = "0" * 64
    with pytest.raises(PipelineError, match="unapproved-retained-selection"):
        writer.selection_policy_matches(selection, dict(POLICY))


def test_policy_helper_does_not_clear_known_content_rejection(current):
    state, _, _, writer, graph, document, resource, ledger = current
    ledger.record(rejected_job(state), rejection(document, resource))
    assert writer.selection_policy_matches(graph["content"][document], dict(POLICY)) is True
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        ledger.assert_update_allowed(graph)


def test_interest_selection_compatibility_requires_authentic_exact_snapshot(current):
    _, authority, _, writer, base, _, _, _ = current
    graph = deepcopy(base)
    graph.update(generation_id=new_id(), base_generation=base["generation_id"])
    commit = new_id()
    snapshot = add_interest(graph, commit)
    bundle = bundle_for(graph, commit, (), snapshot=snapshot)
    writer.commit(bundle, approve(authority, bundle))
    selected = deepcopy(graph["interest"])
    assert writer.selection_policy_matches(selected, dict(POLICY))
    assert not writer.selection_policy_matches(selected, dict(POLICY, review="other"))
    selected["snapshot_sha256"] = "0" * 64
    with pytest.raises(PipelineError, match="unapproved-retained-selection"):
        writer.selection_policy_matches(selected, dict(POLICY))


def test_policy_helper_rejects_tampered_historical_authentication(current):
    state, _, _, writer, graph, document, _, _ = current
    selection = graph["content"][document]
    with state.transaction() as conn:
        row = conn.execute("SELECT envelope FROM generations WHERE commit_id=?", (selection["commit_id"],)).fetchone()
        envelope = strict_json(bytes(row["envelope"]))
        envelope["signature"] = "0" * 64
        conn.execute("UPDATE generations SET envelope=? WHERE commit_id=?", (canonical_json(envelope), selection["commit_id"]))
    with pytest.raises(PipelineError, match="inauthentic-active-generation"):
        writer.selection_policy_matches(selection, dict(POLICY))


def test_verification_pass_cache_rechecks_historical_envelopes(current):
    state, _, _, writer, graph, document, _, _ = current
    writer._verify_selected(graph)
    commit = graph["content"][document]["commit_id"]
    row = state.connection.execute("SELECT envelope FROM generations WHERE commit_id=?", (commit,)).fetchone()
    envelope = strict_json(bytes(row[0]))
    envelope["signature"] = "0" * 64
    state.connection.execute("UPDATE generations SET envelope=? WHERE commit_id=?", (canonical_json(envelope), commit))
    with pytest.raises(PipelineError, match="inauthentic-active-generation"):
        writer._verify_selected(graph)
