"""Diagnostics preserve failed gates without revealing source or service prose."""
import io
import json
import time

import pytest

from link_processing.diagnostics import capture_evidence_diagnostic, safe_diagnostic
from link_processing.review.codex_provider import parse_sse
from link_processing.review.policy import ReviewError


@pytest.mark.parametrize("error,shape,features", [
    ({"message": "Invalid JSON schema enum: HOSTILE_SECRET https://private.example/?token=SECRET"}, "object", ["enum", "json", "schema"]),
    ("The input tokens exceed the context window HOSTILE_SECRET", "string", ["context", "input-tokens"]),
    ({"error": {"body": {"detail": "Invalid request response_format structured output HOSTILE_SECRET"}}}, "object", ["invalid-request", "response-format", "structured-output"]),
    (["HOSTILE_SECRET schema"], "array", []),
])
def test_error_features_never_expose_prose_or_grant_retry(error, shape, features):
    event = {"type": "error", "error": error}
    with pytest.raises(ReviewError) as caught:
        parse_sse(io.BytesIO(b"data: " + json.dumps(event).encode() + b"\n\n"), 65536, time.monotonic() + 5)
    diagnostic = caught.value.diagnostic
    assert diagnostic["upstream_code"] == "unknown"
    assert diagnostic["retryable"] is False
    assert diagnostic["upstream_error_shape"] == shape
    assert diagnostic.get("upstream_message_features", []) == features
    assert "SECRET" not in json.dumps(diagnostic)
    assert "private.example" not in json.dumps(diagnostic)


def test_echoed_source_or_claimed_error_code_cannot_choose_retryability():
    event = {"type": "error", "error": {"message": '{"code":"rate_limit_exceeded","message":"HOSTILE_SECRET"}', "input": "schema HOSTILE_SECRET"}}
    with pytest.raises(ReviewError) as caught:
        parse_sse(io.BytesIO(b"data: " + json.dumps(event).encode() + b"\n\n"), 65536, time.monotonic() + 5)
    assert caught.value.diagnostic["upstream_code"] == "unknown"
    assert caught.value.diagnostic["retryable"] is False
    assert "schema" not in caught.value.diagnostic.get("upstream_message_features", [])


def test_error_feature_work_is_bounded_and_ignores_response_input():
    from link_processing.review.codex_provider import _upstream_error_diagnostic
    diagnostic = _upstream_error_diagnostic({"message": "a" * 65536 + " schema SECRET", "input": "json SECRET"})
    assert diagnostic == {"upstream_error_shape": "object", "upstream_message_features": []}
    deep = "schema SECRET"
    for _ in range(6):
        deep = {"error": deep}
    assert _upstream_error_diagnostic(deep)["upstream_message_features"] == []


def test_completeness_diagnostics_accept_only_fixed_names_and_actual_booleans():
    diagnostic = capture_evidence_diagnostic(
        ["fidelity-mismatch", "SECRET", "end-unverified", "fidelity-mismatch", {"secret": "SECRET"}],
        {"body_preserved": False, "scope_selected": True, "text_preserved": True, "structure_preserved": False, "end_observed": "SECRET", "response_complete": 1, "SECRET": True},
    )
    assert diagnostic == {"capture_limitations": ["end-unverified", "fidelity-mismatch"],
                          "completeness_flags": {"body_preserved": False, "scope_selected": True, "text_preserved": True, "structure_preserved": False}}
    assert "SECRET" not in json.dumps(diagnostic)
    assert safe_diagnostic({"upstream_error_shape": "SECRET", "upstream_message_features": ["SECRET", "schema"]}) == {"upstream_message_features": ["schema"]}


@pytest.mark.parametrize("body,complete,expected", [
    ("",False,"incomplete-capture"),
    ("UNMAPPED_SOURCE_TEXT",False,"capture-body-mapping-mismatch"),
    ("",True,"capture-body-mapping-mismatch"),
])
def test_absent_transcript_keeps_unavailability_diagnostic_without_accepting_unmapped_body(body,complete,expected):
    from types import SimpleNamespace
    from link_processing.collect.adapters import ExtractionHandle
    from link_processing.contracts import PipelineError,canonical_json
    from link_processing.pipeline import capture_from_handle
    from link_processing.security.promotion import seal_bytes
    payload={"body_markdown":body,"title":"SECRET","kind":"podcast-transcript",
             "blocks":[],"candidates":[],"metadata":{},"complete":complete,
             "capture_limitations":["transcript-unavailable","SECRET"],
             "completeness_evidence":{"scope_selected":False,"SECRET":True}}
    worker=SimpleNamespace(ok=True,output=seal_bytes(canonical_json(payload),65536))
    handle=ExtractionHandle(worker,None,"podcast","html_extract")
    with pytest.raises(PipelineError) as caught:
        capture_from_handle(handle,"fixture","https://example.org/episode",maximum=65536)
    assert caught.value.code==expected
    if expected=="incomplete-capture":
        assert caught.value.diagnostic=={"capture_limitations":["transcript-unavailable"],
                                          "completeness_flags":{"scope_selected":False}}
    assert "SECRET" not in str(caught.value)


@pytest.mark.parametrize("kind", ["error", "response.failed", "response.incomplete"])
@pytest.mark.parametrize("code,expected,retryable", [
    ("rate_limit_exceeded", "rate-limit", True),
    ("internal_server_error", "server-error", True),
    ("overloaded_error", "overloaded", True),
    ("insufficient_quota", "quota", False),
    ("invalid_api_key", "authentication", False),
    ("context_length_exceeded", "context-length", False),
])
def test_explicit_nested_error_machine_codes_have_bounded_diagnostics(kind, code, expected, retryable):
    error = {"error": {"error": {"code": code, "message": "HOSTILE_SECRET"}}}
    event = {"type": kind, "error": error} if kind == "error" else {"type": kind, "response": {"error": error}}
    with pytest.raises(ReviewError) as caught:
        parse_sse(io.BytesIO(b"data: " + json.dumps(event).encode() + b"\n\n"), 65536, time.monotonic() + 5)
    diagnostic = caught.value.diagnostic
    assert diagnostic["upstream_code"] == expected
    assert diagnostic["retryable"] is retryable
    assert diagnostic["upstream_code_field"] == "code"
    assert diagnostic["upstream_code_shape"] == "string"
    assert diagnostic["upstream_code_location"] == "nested"
    assert diagnostic["upstream_error_depth"] == 2
    assert "SECRET" not in json.dumps(diagnostic)


@pytest.mark.parametrize("field", ["message", "body", "detail", "input", "output", "response", "metadata"])
def test_machine_codes_cannot_be_supplied_by_other_fields(field):
    from link_processing.review.codex_provider import _upstream_code_diagnostic
    for value in ({"code": "rate_limit_exceeded"}, '{"error":{"code":"rate_limit_exceeded"}}'):
        diagnostic = _upstream_code_diagnostic({field: value})
        assert diagnostic == {"upstream_code": "unknown", "upstream_code_field": "none",
                              "upstream_code_shape": "absent", "upstream_code_location": "none"}


def test_nested_machine_code_work_is_bounded_and_preserves_outer_priority():
    from link_processing.review.codex_provider import _upstream_code_diagnostic
    error = {"code": "server_error"}
    for _ in range(4):
        error = {"error": error}
    assert _upstream_code_diagnostic(error)["upstream_error_depth"] == 4
    assert _upstream_code_diagnostic({"error": error})["upstream_code"] == "unknown"
    assert _upstream_code_diagnostic({"error": [error]})["upstream_code"] == "unknown"
    assert _upstream_code_diagnostic({"error": json.dumps(error)})["upstream_code"] == "unknown"
    outer = {"code": "insufficient_quota", "error": {"code": "rate_limit_exceeded"}}
    diagnostic = _upstream_code_diagnostic(outer)
    assert diagnostic["upstream_code"] == "quota"
    assert diagnostic["upstream_code_location"] == "root"
    assert diagnostic["upstream_error_depth"] == 0


@pytest.mark.parametrize("value,shape", [
    ("HOSTILE_SECRET", "string"), (None, "null"), ({"code": "server_error"}, "object"),
    (["server_error"], "array"), (503, "other"), (True, "other"),
])
def test_unknown_machine_code_reports_only_shape_and_location(value, shape):
    from link_processing.review.codex_provider import _upstream_code_diagnostic
    diagnostic = _upstream_code_diagnostic({"error": {"code": value}})
    assert diagnostic == {"upstream_code": "unknown", "upstream_code_field": "code",
                          "upstream_code_shape": shape, "upstream_code_location": "nested",
                          "upstream_error_depth": 1}
    assert safe_diagnostic(diagnostic) == diagnostic
    assert "SECRET" not in json.dumps(diagnostic)


def test_nested_unknown_type_is_visible_without_printing_it_and_enums_are_filtered():
    from link_processing.review.codex_provider import _upstream_code_diagnostic
    diagnostic = _upstream_code_diagnostic({"error": {"type": "SECRET"}})
    assert diagnostic["upstream_code_field"] == "type"
    assert diagnostic["upstream_code_shape"] == "string"
    assert diagnostic["upstream_code"] == "unknown"
    assert "SECRET" not in json.dumps(diagnostic)
    assert safe_diagnostic({"upstream_code_field": "SECRET", "upstream_code_shape": "SECRET",
                            "upstream_code_location": "SECRET"}) == {}
    assert safe_diagnostic({"upstream_error_depth": 5}) == {}
    assert safe_diagnostic({"upstream_error_depth": True}) == {}
    assert safe_diagnostic({"upstream_error_depth": -1}) == {}


def test_nested_error_type_can_classify_after_unknown_code_without_its_prose():
    from link_processing.review.codex_provider import _upstream_code_diagnostic
    diagnostic = _upstream_code_diagnostic({"error": {"code": "HOSTILE_SECRET", "type": "rate_limit_error"}})
    assert diagnostic == {"upstream_code": "rate-limit", "upstream_code_field": "type",
                          "upstream_code_shape": "string", "upstream_code_location": "nested",
                          "upstream_error_depth": 1}
    assert "SECRET" not in json.dumps(diagnostic)
