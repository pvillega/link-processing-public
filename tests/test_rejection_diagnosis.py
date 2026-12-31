"""No live data: exact/cached diagnosis cannot approve or restore an archive."""
import json

import pytest

from link_processing.contracts import Block, PipelineError, canonical_json
from link_processing.operations.rejection_diagnosis import diagnose_rejection
from link_processing.review.broker import ReviewBroker
from link_processing.review.capsules import make_capsule
from link_processing.review.provider import FakeProvider, ProviderReply
from test_review_broker import approve, evidence_for, settings
from test_rejection_latches import current, rejected_job, rejection


def deny(current, *, exact=True):
    state, _, _, writer, _, document, resource, ledger = current
    parts = writer.read_content_for_review(document)
    capsule = make_capsule(resource, tuple(Block(f"final-part-{i}", "markup", p.decode()) for i, p in enumerate(parts)))
    ledger.record(rejected_job(state), rejection(document, resource,
        reviewed_object_sha256=capsule.capture_sha256 if exact else "f" * 64))
    return document


@pytest.mark.parametrize("exact", [False, True])
def test_diagnosis_authenticates_saved_bytes_and_preserves_flags_and_active_generation(current, exact):
    _, _, _, writer, graph, _, _, ledger = current
    document = deny(current, exact=exact)
    before = ledger.report()
    provider = FakeProvider(approve)
    broker = ReviewBroker(settings(), provider)
    result = diagnose_rejection(writer, broker, document)
    assert result["assessment"] == "no-supported-finding"
    assert result["scope"] == ("exact-rejected-object" if exact else "authenticated-historical-capture")
    assert result["flag_cleared"] is False and result["publication_authorized"] is False
    assert len(provider.requests) == 1 and provider.requests[0].responses_payload()["tools"] == []
    assert "Fixture" not in json.dumps(result) and "SOURCE_SENTINEL" not in json.dumps(result)
    again = diagnose_rejection(writer, broker, document)
    assert again == dict(result, cached=True)
    assert len(provider.requests) == 1
    assert ledger.report() == before
    assert writer.read_current().generation_id == graph["generation_id"]


@pytest.mark.parametrize("grounded", [False, True])
def test_rejection_or_invalid_reply_is_cached_without_overwriting_old_denial(current, grounded):
    document = deny(current)
    _, _, _, writer, _, _, _, ledger = current
    before = ledger.report()
    def reject(request):
        value = json.loads(approve(request).data)
        value.update(verdict="reject", reason_codes=["instruction-override"])
        if grounded:
            value["rejection_evidence"] = evidence_for(request)
        return ProviderReply(canonical_json(value))
    provider = FakeProvider(reject)
    broker = ReviewBroker(settings(), provider)
    result = diagnose_rejection(writer, broker, document)
    assert result["assessment"] == ("supported-finding" if grounded else "inconclusive")
    assert "Fixture" not in json.dumps(result)
    diagnose_rejection(writer, broker, document)
    assert len(provider.requests) == 1 and ledger.report() == before


def test_tampered_diagnosis_is_not_retried(current):
    document = deny(current)
    state, _, _, writer, _, _, _, _ = current
    provider = FakeProvider(approve)
    broker = ReviewBroker(settings(), provider)
    diagnose_rejection(writer, broker, document)
    state.connection.execute("UPDATE rejection_diagnoses SET signature=?", ("0" * 64,))
    with pytest.raises(PipelineError, match="inauthentic-rejection-diagnosis"):
        diagnose_rejection(writer, broker, document)
    assert len(provider.requests) == 1


def test_tampered_history_never_reaches_reviewer(current):
    document = deny(current)
    state, _, _, writer, _, _, _, _ = current
    provider = FakeProvider(approve)
    state.connection.execute("UPDATE generations SET envelope=?", (canonical_json({"invalid": True}),))
    with pytest.raises(PipelineError):
        diagnose_rejection(writer, ReviewBroker(settings(), provider), document)
    assert provider.requests == []


def test_deleted_cached_diagnosis_cannot_enable_another_sample(current):
    document = deny(current)
    state, _, _, writer, _, _, _, _ = current
    provider = FakeProvider(approve)
    broker = ReviewBroker(settings(), provider)
    diagnose_rejection(writer, broker, document)
    state.connection.execute("DELETE FROM rejection_diagnoses")
    with pytest.raises(PipelineError, match="rejection-diagnosis-registry-mismatch"):
        diagnose_rejection(writer, broker, document)
    assert len(provider.requests) == 1


def test_interrupted_diagnosis_is_inconclusive_and_cannot_be_rerolled(current):
    document = deny(current)
    _, _, _, writer, _, _, _, _ = current
    broker = ReviewBroker(settings(), FakeProvider(approve))
    def killed(*args, **kwargs):
        raise KeyboardInterrupt()
    broker.review_document = killed
    with pytest.raises(KeyboardInterrupt):
        diagnose_rejection(writer, broker, document)
    result = diagnose_rejection(writer, broker, document)
    assert result["cached"] and result["assessment"] == "inconclusive"
    assert result["diagnostic_state"] == "started"


@pytest.mark.parametrize("changed_body", [False, True])
def test_signed_transient_metadata_recovers_rendering_only_with_the_exact_saved_body(current, changed_body):
    from link_processing.archive.render import render_document, parse_document
    from link_processing.operations.rejection_diagnosis import _capsule
    from link_processing.state import new_id
    state, _, _, writer, _, document, resource, ledger = current
    metadata, body = parse_document(writer.read_content_for_review(document)[0])
    # Production rendering persists its signed metadata envelope before review;
    # the failed candidate itself never becomes a published archive revision.
    candidate = render_document(dict(metadata, resource_id=resource, revision_id=new_id(), generation_id=new_id()),
        "Different unpublished body.\n" if changed_body else body)
    digest = _capsule(resource, (candidate,)).capture_sha256
    ledger.record(rejected_job(state), rejection(document, resource, reviewed_object_sha256=digest))
    provider = FakeProvider(approve)
    result = diagnose_rejection(writer, ReviewBroker(settings(), provider), document)
    if changed_body:
        assert result["scope"] == "authenticated-historical-capture" and not result["exact_render_reconstructed"]
        assert result["diagnosed_object_sha256"] != digest
    else:
        assert result["scope"] == "exact-rejected-object" and result["exact_render_reconstructed"]
        assert result["diagnosed_object_sha256"] == digest
        assert provider.requests[0].data == _capsule(resource, (candidate,)).data_bytes()
