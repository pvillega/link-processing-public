"""Existing Codex subscription runtime proxy, owned solely by trusted broker.

No API-key billing fallback, ordinary tool-agent, source-chosen endpoint, proxy
environment inheritance, redirects, credential output, or automatic refresh.
The selected runtime registration is read once and fixed for this adapter.
"""
from dataclasses import dataclass, field
import ipaddress
import os
import re
import tomllib
import time
import socket
from urllib.error import HTTPError, URLError
from typing import Mapping
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from ..contracts import PipelineError, canonical_json, strict_json
from .policy import ReviewCode, ReviewError
from .provider import InferenceRequest, ProviderReply


def _upstream_code_diagnostic(value: object) -> dict:
    """Read fixed machine codes from at most four explicit error wrappers.

    Only object-valued ``error`` fields are wrappers. Service message/body/detail
    strings, serialized JSON, arrays and source-bearing collections never supply
    a code. Unknown values expose their shape and location, never their content.
    A recognized outer code retains precedence over any nested code.
    """
    codes = {
        "rate_limit_exceeded": "rate-limit", "rate_limit_error": "rate-limit",
        "insufficient_quota": "quota", "server_error": "server-error",
        "internal_server_error": "server-error", "overloaded_error": "overloaded",
        "context_length_exceeded": "context-length", "invalid_request_error": "invalid-request",
        "invalid_api_key": "authentication", "authentication_error": "authentication",
        "permission_denied": "permission",
    }
    fallback = None
    item = value
    for depth in range(5):
        if not isinstance(item, dict):
            break
        location = "root" if depth == 0 else "nested"
        for field_name in ("code", "type"):
            if field_name not in item:
                continue
            candidate = item[field_name]
            shape = "string" if isinstance(candidate, str) else "null" if candidate is None else "object" if isinstance(candidate, dict) else "array" if isinstance(candidate, list) else "other"
            detail = {"upstream_code": "unknown", "upstream_code_field": field_name,
                      "upstream_code_shape": shape, "upstream_code_location": location,
                      "upstream_error_depth": depth}
            if isinstance(candidate, str) and candidate in codes:
                return {**detail, "upstream_code": codes[candidate]}
            if fallback is None:
                fallback = detail
        item = item.get("error")
    return fallback or {"upstream_code": "unknown", "upstream_code_field": "none",
                        "upstream_code_shape": "absent", "upstream_code_location": "none"}


def _upstream_code(value: object) -> str:
    return _upstream_code_diagnostic(value)["upstream_code"]


def _upstream_error_diagnostic(value: object) -> dict:
    """Bounded message features are hints, never reasons to retry or approve.

    A service message may echo hostile source text. Only fixed feature names and
    the envelope shape leave this function; no message, code, URL or excerpt does.
    """
    shape = "object" if isinstance(value, dict) else "string" if isinstance(value, str) else "array" if isinstance(value, list) else "null" if value is None else "other"
    messages = []
    remaining = 65_536

    def visit(item, depth=0):
        nonlocal remaining
        if depth > 4 or remaining <= 0:
            return
        if isinstance(item, str):
            excerpt = item[:remaining]
            remaining -= len(excerpt)
            messages.append(excerpt.lower())
        elif isinstance(item, dict):
            # Never walk a response's source-bearing input/output collections.
            for key in ("message", "error", "detail", "body"):
                if key in item:
                    visit(item[key], depth + 1)

    visit(value)
    text = "\n".join(messages)
    patterns = {
        "schema": r"\bschema\b", "enum": r"\benums?\b",
        "context": r"\bcontext\b", "input-tokens": r"\binput[_ -]?tokens?\b",
        "output-tokens": r"\b(?:max_)?output[_ -]?tokens?\b",
        "response-format": r"\bresponse[_ -]?format\b|\btext\.format\b",
        "structured-output": r"\bstructured[_ -]?outputs?\b", "json": r"\bjson\b",
        "rate-limit": r"\brate[_ -]?limit(?:ed|ing)?\b",
        "authentication": r"\bauthentication\b|\bunauthorized\b|\bapi[_ -]?key\b",
        "content-filter": r"\bcontent[_ -]?filter\b|\bmoderation\b",
        "tool": r"\btools?\b", "invalid-request": r"\binvalid[_ -]?request\b",
    }
    return {"upstream_error_shape": shape,
            "upstream_message_features": sorted(name for name, pattern in patterns.items() if re.search(pattern, text))}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ReviewError(ReviewCode.PROVIDER_FAILED)


@dataclass(frozen=True)
class SessionRegistration:
    endpoint: str
    headers: dict[str, str] = field(repr=False)
    selected_provider: str


def session_registration(environment: Mapping[str, str] | None = None) -> SessionRegistration:
    environment = os.environ if environment is None else environment
    raw = environment.get("CODEX_MULTI_AUTH_APP_SERVER_CONFIG_ARGS_JSON")
    if raw is None:
        raise ReviewError(ReviewCode.PROVIDER_UNAVAILABLE)
    try:
        args = strict_json(raw, max_bytes=65536, max_depth=4)
        if not isinstance(args, list) or len(args) > 100 or len(args) % 2:
            raise ValueError
        configuration = {}
        for index in range(0, len(args), 2):
            if args[index] not in ("--config", "-c") or not isinstance(args[index + 1], str):
                raise ValueError
            parsed = tomllib.loads(args[index + 1])
            # Merge trusted dotted TOML overrides without evaluating strings.
            def merge(dest, source):
                for key, value in source.items():
                    if isinstance(value, dict):
                        merge(dest.setdefault(key, {}), value)
                    elif key in dest:
                        raise ValueError
                    else:
                        dest[key] = value
            merge(configuration, parsed)
        selected = configuration["model_provider"]
        provider = configuration["model_providers"][selected]
        if selected != "codex-multi-auth-runtime-proxy" or provider.get("wire_api") != "responses":
            raise ValueError
        endpoint = provider["base_url"].rstrip("/")
        parts = urlsplit(endpoint)
        if parts.scheme != "http" or parts.username or parts.password or parts.query or parts.fragment or not ipaddress.ip_address(parts.hostname).is_loopback or not parts.port:
            raise ValueError
        key_name = provider["env_key"]
        token = environment[key_name]
        headers = provider.get("http_headers", {})
        if not isinstance(headers, dict) or not isinstance(token, str) or not token or any(not isinstance(k, str) or not isinstance(v, str) or "\r" in k + v or "\n" in k + v for k, v in headers.items()):
            raise ValueError
        headers = {**headers, "Authorization": "Bearer " + token, "Content-Type": "application/json", "Accept": "text/event-stream"}
        return SessionRegistration(endpoint + "/responses", headers, selected)
    except (PipelineError, ValueError, KeyError, TypeError):
        raise ReviewError(ReviewCode.PROVIDER_UNAVAILABLE) from None


class CodexSessionProvider:
    test_only = False

    def __init__(self, registration: SessionRegistration | None = None, *, timeout_seconds: float = 90, max_response_bytes: int = 2 * 1024 * 1024):
        self._registration = registration or session_registration()
        self._timeout = timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    def complete(self, request: InferenceRequest) -> ProviderReply:
        if request.binding.provider != "codex-subscription":
            raise ReviewError(ReviewCode.BINDING_UNVERIFIED)
        payload = request.responses_payload()
        # Existing Codex subscription backend uses streaming Responses and does
        # not accept the paid API's max_output_tokens parameter. Host byte/time
        # ceilings and reserved per-request token budgets remain enforced.
        payload["stream"] = True
        payload.pop("max_output_tokens")
        if request.binding.reasoning_effort:
            payload["reasoning"] = {"effort": request.binding.reasoning_effort}
        req = Request(self._registration.endpoint, data=canonical_json(payload), headers=self._registration.headers, method="POST")
        started = time.monotonic()
        try:
            deadline = time.monotonic() + self._timeout
            with self._opener.open(req, timeout=self._timeout) as response:
                # The selected runtime proxy can strip Content-Type. Streaming
                # is mandatory on this transport; framing is validated directly.
                reply = parse_sse(response, self._max_response_bytes, deadline)
                if reply.input_tokens is None or reply.output_tokens is None or reply.output_tokens > request.max_output_tokens:
                    raise ReviewError(ReviewCode.NEEDS_REVIEW_BUDGET)
                return reply
        except ReviewError as error:
            error.diagnostic["elapsed_ms"] = int((time.monotonic() - started) * 1000)
            raise
        except HTTPError as error:
            status = error.code
            error.close()
            raise ReviewError(ReviewCode.PROVIDER_FAILED, {"reason": "http-error", "http_status": status,
                "retryable": status == 429 or 500 <= status <= 599,
                "elapsed_ms": int((time.monotonic() - started) * 1000)}) from None
        except (TimeoutError, socket.timeout):
            raise ReviewError(ReviewCode.PROVIDER_INCOMPLETE, {"reason": "socket-timeout", "retryable": True,
                "elapsed_ms": int((time.monotonic() - started) * 1000)}) from None
        except (URLError, ConnectionError, OSError):
            raise ReviewError(ReviewCode.PROVIDER_FAILED, {"reason": "connection-error", "retryable": True,
                "elapsed_ms": int((time.monotonic() - started) * 1000)}) from None
        except Exception:
            raise ReviewError(ReviewCode.PROVIDER_FAILED) from None


def parse_sse(stream, max_bytes: int, deadline: float) -> ProviderReply:
    """Parse only framed provider events; never parse approval JSON from source."""
    count = 0
    lines = []
    completed = None
    seen = 0
    done_items = {}
    def fail(reason: str, **details) -> None:
        raise ReviewError(ReviewCode.PROVIDER_INCOMPLETE, {"reason": reason,
            "event_count": seen, "response_bytes": count,
            "retryable": reason in {"stream-ended", "deadline"}, **details})
    def event(raw: bytes) -> None:
        nonlocal completed, seen
        seen += 1
        if seen > 10000:
            fail("event-count-limit")
        try:
            value = strict_json(raw, max_bytes=max_bytes, max_depth=20)
        except PipelineError:
            fail("invalid-event-json")
        if not isinstance(value, dict):
            fail("invalid-event-shape")
        kind = value.get("type", "")
        if kind in ("response.failed", "response.incomplete", "error"):
            response = value.get("response")
            error = value.get("error") if kind == "error" else response.get("error") if isinstance(response, dict) else None
            if error is None and kind == "error":
                error = value
            code_diagnostic = _upstream_code_diagnostic(error)
            code = code_diagnostic["upstream_code"]
            if kind == "response.incomplete" and isinstance(response, dict):
                details = response.get("incomplete_details")
                if isinstance(details, dict) and details.get("reason") == "max_output_tokens":
                    code = "output-token-limit"
            fail({"error": "upstream-error", "response.failed": "upstream-failed",
                  "response.incomplete": "upstream-incomplete"}[kind], provider_event=kind,
                 **{**code_diagnostic, "upstream_code": code},
                 retryable=code in {"rate-limit", "server-error", "overloaded"},
                 **_upstream_error_diagnostic(error))
        if kind in ("response.output_item.added", "response.output_item.done"):
            item = value.get("item", {})
            if not isinstance(item, dict) or item.get("type") not in ("reasoning", "message"):
                raise ReviewError(ReviewCode.FORBIDDEN_TOOL)
            if kind == "response.output_item.done":
                index = value.get("output_index")
                if type(index) is not int or not 0 <= index < 32 or index in done_items:
                    fail("duplicate-output-index")
                done_items[index] = item
        if "refusal" in kind:
            raise ReviewError(ReviewCode.PROVIDER_REFUSED)
        if kind == "response.completed":
            if completed is not None:
                fail("duplicate-completion")
            response = value.get("response")
            if not isinstance(response, dict):
                fail("missing-completion-payload")
            # Codex's streaming transport can omit output in the terminal event;
            # completed item events are authoritative framed provider results.
            if not response.get("output") and done_items:
                if sorted(done_items) != list(range(len(done_items))):
                    fail("output-index-gap")
                response = {**response, "output": [done_items[i] for i in sorted(done_items)]}
            try:
                completed = parse_responses(response)
            except ReviewError as error:
                error.diagnostic.update(provider_event="response.completed", event_count=seen, response_bytes=count)
                raise
    while True:
        if time.monotonic() >= deadline:
            fail("deadline")
        # Assemble a complete protocol line with bounded reads. A transport
        # read boundary is not an SSE framing boundary. Total response bytes
        # bound both a single event and all accumulated multi-line events.
        pieces = []
        while True:
            if time.monotonic() >= deadline:
                fail("deadline")
            piece = stream.readline(min(65536, max_bytes - count + 1))
            if not piece:
                break
            count += len(piece)
            if count > max_bytes:
                fail("response-byte-limit")
            pieces.append(piece)
            if piece.endswith(b"\n"):
                break
        line = b"".join(pieces)
        if not line:
            break
        if line.strip() == b"":
            if lines:
                event(b"\n".join(lines))
                lines = []
                if completed is not None:
                    return completed
        elif line.startswith(b"data:"):
            payload = line[5:].strip()
            if payload != b"[DONE]":
                lines.append(payload)
    if lines:
        event(b"\n".join(lines))
    if completed is None:
        fail("stream-ended")
    return completed


def parse_responses(value: object) -> ProviderReply:
    def fail(reason):
        raise ReviewError(ReviewCode.PROVIDER_INCOMPLETE, {"reason": reason, "retryable": False})
    if not isinstance(value, dict) or value.get("status") != "completed":
        fail("invalid-completion-status")
    output = value.get("output")
    if not isinstance(output, list) or len(output) > 32:
        fail("invalid-output-shape")
    text = []
    for item in output:
        if not isinstance(item, dict):
            fail("invalid-output-shape")
        kind = item.get("type")
        if kind == "reasoning":
            continue
        if kind != "message" or item.get("role") != "assistant" or item.get("status") != "completed":
            raise ReviewError(ReviewCode.FORBIDDEN_TOOL)
        content = item.get("content")
        if not isinstance(content, list):
            fail("invalid-output-shape")
        for part in content:
            if not isinstance(part, dict):
                fail("invalid-output-shape")
            if part.get("type") == "refusal":
                raise ReviewError(ReviewCode.PROVIDER_REFUSED)
            if part.get("type") != "output_text" or not isinstance(part.get("text"), str):
                raise ReviewError(ReviewCode.FORBIDDEN_TOOL)
            text.append(part["text"])
    if len(text) != 1:
        fail("missing-output-text")
    usage = value.get("usage")
    input_tokens = output_tokens = None
    if usage is not None:
        if not isinstance(usage, dict) or any(type(usage.get(key)) is not int or usage[key] < 0 for key in ("input_tokens", "output_tokens")):
            fail("invalid-usage")
        input_tokens, output_tokens = usage["input_tokens"], usage["output_tokens"]
    return ProviderReply(text[0].encode(), input_tokens=input_tokens, output_tokens=output_tokens)
