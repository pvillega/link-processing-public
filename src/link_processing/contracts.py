"""Small shared contracts; hostile strings never become commands or paths."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from typing import Any


class PipelineError(Exception):
    """An operational enum, safe to return through the coordinator interface."""

    def __init__(self, code: str, diagnostic: dict | None = None) -> None:
        from .diagnostics import safe_diagnostic
        if not code or len(code) > 80 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in code):
            code = "operational-failed"
        self.code = code
        self.diagnostic = safe_diagnostic(diagnostic)
        super().__init__(code)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def strict_json(data: bytes | str, *, max_bytes: int = 16 * 1024 * 1024, max_depth: int = 32) -> Any:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > max_bytes:
        raise PipelineError("json-size-limit")

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in items:
            if key in out:
                raise PipelineError("duplicate-json-key")
            out[key] = value
        return out

    def nonfinite(_: str) -> None:
        raise PipelineError("nonfinite-json")

    try:
        value = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=pairs, parse_constant=nonfinite)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise PipelineError("invalid-json") from None
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > max_depth:
            raise PipelineError("json-depth-limit")
        if isinstance(item, dict):
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)
    return value


@dataclass(frozen=True)
class RootInput:
    request_id: str
    url: str
    note: str | None = None
    intent: str = "auto"
    observations: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Block:
    block_id: str
    kind: str
    text: str
    source_item_id: str | None = None
    emit: bool = True


@dataclass(frozen=True)
class LinkCandidate:
    candidate_id: str
    url: str
    block_id: str
    label: str = ""
    eligible: bool = True
    purpose: str = "document"
    context: str = ""


@dataclass(frozen=True)
class Capture:
    capture_id: str
    resource_id: str
    source_url: str
    resolved_url: str
    body_markdown: str
    title: str
    kind: str
    blocks: tuple[Block, ...] = ()
    link_candidates: tuple[LinkCandidate, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    media: tuple[dict[str, Any], ...] = ()
    complete: bool = False
    capture_limitations: tuple[str, ...] = ()
    visited_urls: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class AuthorizedFile:
    role: str
    object_handle: Path
    sha256: str
    size: int
    document_id: str
    capture_id: str
    kind: str
    part: int = 1
    attachment_index: int = 0
    extension: str = "md"


@dataclass(frozen=True)
class AuthorizedBundle:
    bundle_id: str
    expected_generation: str | None
    policy_bindings: dict[str, str]
    files: tuple[AuthorizedFile, ...]
    graph_manifest: bytes
    interest_snapshot: bytes | None = None
    expected_interest_revision: str | None = None
    aggregate_review_digest: str | None = None


@dataclass(frozen=True)
class AuthenticatedApproval:
    bundle_sha256: str
    final_review_digest: str
    signature: str
    test_only: bool = False
