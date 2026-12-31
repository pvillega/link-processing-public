"""Payload-free diagnostics: fixed enums and bounded counts, never error text."""

_ENUMS = {
    "stage": {"capture", "screen", "final_review", "classify", "label", "label_review", "note_association", "render", "graph", "fragment_screen", "fragment_final", "fragment_join", "fragment_classify", "tag_aggregate"},
    "review_object": {"original-source", "rendered-document", "retained-document", "interest-list", "relationship-graph", "user-note", "attachment-wrapper"},
    "role": {"economical", "capable", "frontier"},
    "browser_phase": {"bridge", "process", "protocol", "tab", "projection"},
    "browser_operation": {"create-tab", "navigate", "wait-ready", "observe-location", "observe-access", "expand", "scroll", "project-main", "project-social", "network-observe", "network-clear", "unknown"},
    "browser_status": {"captured", "bot-challenge", "unsupported-main-scope", "scope-byte-limit", "story-summary-unavailable", "story-top-scope-unverified", "story-post-selection-incomplete", "unsupported-platform-scope", "transcript-unavailable"},
    "worker_kind": {"html_extract"},
    "worker_phase": {"input", "dom-parse", "scope", "projection", "conversion", "fidelity", "output"},
    "worker_reason": {"input-size-limit", "invalid-input-json", "invalid-input-schema", "invalid-source-url", "source-block-limit", "source-embedded-object-limit", "sentinel-mismatch", "markdown-sentinel-mismatch", "markdown-conversion-failed", "source-secret-url", "invalid-observation", "stage-failed", "worker-process-failed"},
    "reason": {
        "upstream-error", "upstream-failed", "upstream-incomplete", "stream-ended",
        "deadline", "response-byte-limit", "event-line-limit", "event-count-limit",
        "invalid-event-json", "invalid-event-shape", "duplicate-output-index",
        "duplicate-completion", "missing-completion-payload", "output-index-gap",
        "invalid-completion-status", "invalid-output-shape", "missing-output-text",
        "invalid-usage", "http-error", "connection-error", "socket-timeout",
        "context-capacity", "tokenizer-unavailable", "redirect-host-not-granted",
        "fragment-count-limit", "fragment-unit-capacity", "fragment-join-capacity", "fragment-budget",
        "reviewer-rejected", "content-rejection-latched",
        "bridge-unreachable", "bridge-timeout", "bridge-connect-failed", "executable-unavailable", "executable-denied",
        "process-launch-failed", "process-io-failed", "command-exit", "invalid-envelope-json", "invalid-envelope-shape",
        "command-reported-failure", "invalid-command-data", "target-changed", "projection-shape", "projection-schema", "projection-status",
        "action-budget", "batch-action-budget",
        "review-json-invalid", "review-object-shape", "review-binding-mismatch",
        "review-value-invalid", "review-id-shape", "review-id-count-limit",
        "review-id-ungranted", "review-id-duplicate",
    },
    "provider_event": {"error", "response.failed", "response.incomplete", "response.completed"},
    "upstream_error_shape": {"object", "string", "array", "null", "other"},
    "upstream_code_field": {"code", "type", "none"},
    "upstream_code_shape": {"absent", "string", "null", "object", "array", "other"},
    "upstream_code_location": {"root", "nested", "none"},
    "upstream_code": {
        "rate-limit", "quota", "server-error", "overloaded", "context-length",
        "invalid-request", "authentication", "permission", "output-token-limit", "unknown",
    },
    "tokenizer": {"o200k_base", "utf8-upper-bound"},
}
_COUNTS = {"http_status", "elapsed_ms", "event_count", "response_bytes", "payload_bytes",
           "input_tokens", "context_tokens", "required_tokens", "output_reserve_tokens", "fragment_count", "fragment_index", "fragments_reviewed", "body_bytes", "source_bytes",
           "browser_actions", "browser_total_actions", "process_exit_code", "process_signal", "timeout_ms",
           "rejection_latch_count", "blocked_document_count", "review_id_count", "review_id_limit"}
_REVIEW_REASONS = {"instruction-override", "secret-exfiltration", "unauthorized-action", "hidden-payload", "policy-poisoning", "ambiguous-injection"}
_SYNTAX_CATEGORIES = {"active-html", "remote-image", "reference-image", "html-action-attribute", "html-dangerous-link", "reference-dangerous-link", "raw-html", "markdown-image", "dangerous-uri"}
_UPSTREAM_FEATURES = {"schema", "enum", "context", "input-tokens", "output-tokens", "response-format", "structured-output", "json", "rate-limit", "authentication", "content-filter", "tool", "invalid-request"}
_CAPTURE_LIMITATIONS = {"unsupported-main-scope", "fidelity-mismatch", "incomplete-response", "pagination-incomplete", "pagination-unverified", "end-unverified", "empty-scope", "missing-readme", "transcript-unavailable", "transcript-incomplete", "thread-incomplete", "unexpanded-post", "ambiguous-author-thread", "thread-topology-unavailable", "quote-unavailable", "quote-depth-limit"}
_COMPLETENESS_FLAGS = {"response_complete", "end_observed", "scope_selected", "body_preserved", "text_preserved", "structure_preserved", "thread_end_observed", "identity_verified", "stable_transcript_observed"}


def _hex_identifier(value: object, size: int) -> bool:
    return isinstance(value, str) and len(value) == size and all(c in "0123456789abcdef" for c in value)


def safe_rejection_evidence(value):
    """All-or-nothing projection; never accept quotes, IDs or model narrative."""
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        return None
    result = []
    counts = {"block_index", "start", "end", "line_start", "line_end"}
    fields = counts | {"code", "target", "block_sha256", "quote_sha256"}
    for entry in value:
        if (not isinstance(entry, dict) or set(entry) != fields
                or not all(type(entry[k]) is int and 0 <= entry[k] <= 10**12 for k in counts)
                or not 0 <= entry["start"] < entry["end"]
                or not 1 <= entry["line_start"] <= entry["line_end"]
                or not isinstance(entry["code"], str) or entry["code"] not in _REVIEW_REASONS
                or entry["target"] != "processing-agent"
                or not all(_hex_identifier(entry[k], 64) for k in ("block_sha256", "quote_sha256"))):
            return None
        result.append(dict(entry))
    return result


def safe_diagnostic(value: object) -> dict:
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, allowed in _ENUMS.items():
        item = value.get(key)
        if isinstance(item, str) and item in allowed:
            result[key] = item
    for key in _COUNTS:
        item = value.get(key)
        if type(item) is int and 0 <= item <= 10**12:
            result[key] = item
    depth = value.get("upstream_error_depth")
    if type(depth) is int and 0 <= depth <= 4:
        result["upstream_error_depth"] = depth
    if type(value.get("retryable")) is bool:
        result["retryable"] = value["retryable"]
    for key in ("redirect_id", "reviewed_resource_id", "reviewed_document_id"):
        identifier = value.get(key)
        if _hex_identifier(identifier, 32):
            result[key] = identifier
    if _hex_identifier(value.get("reviewed_object_sha256"), 64):
        result["reviewed_object_sha256"] = value["reviewed_object_sha256"]
    reasons = value.get("reason_codes")
    if (isinstance(reasons, (list, tuple)) and len(reasons) <= len(_REVIEW_REASONS)
            and all(isinstance(reason, str) and reason in _REVIEW_REASONS for reason in reasons)
            and len(set(reasons)) == len(reasons)):
        result["reason_codes"] = sorted(reasons)
    evidence = safe_rejection_evidence(value.get("rejection_evidence"))
    if evidence is not None:
        result["rejection_evidence"] = evidence
    syntax = value.get("syntax_counts")
    if isinstance(syntax, dict):
        bounded = {key: count for key, count in syntax.items() if key in _SYNTAX_CATEGORIES
                   and type(count) is int and 0 < count <= 10**12}
        if bounded:
            result["syntax_counts"] = bounded
    for key, allowed in (("upstream_message_features", _UPSTREAM_FEATURES), ("capture_limitations", _CAPTURE_LIMITATIONS)):
        items = value.get(key)
        if isinstance(items, (list, tuple)):
            known = sorted({item for item in items[:100] if isinstance(item, str) and item in allowed})
            if known:
                result[key] = known
    flags = value.get("completeness_flags")
    if isinstance(flags, dict):
        known = {key: flag for key, flag in flags.items() if key in _COMPLETENESS_FLAGS and type(flag) is bool}
        if known:
            result["completeness_flags"] = known
    return result


def capture_evidence_diagnostic(limitations: object, evidence: object) -> dict:
    """Only fixed worker limitation names and boolean completeness evidence."""
    return safe_diagnostic({"capture_limitations": limitations, "completeness_flags": evidence})


def error_diagnostic(error: Exception) -> dict:
    return safe_diagnostic(getattr(error, "diagnostic", None))
