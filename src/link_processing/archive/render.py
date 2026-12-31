"""Inert Markdown with human YAML and separately authenticated private metadata."""
from __future__ import annotations

import hashlib
from collections import OrderedDict
from copy import deepcopy
import unicodedata
from typing import Any

from link_processing.contracts import PipelineError, strict_json
from .text_encoding import encode_representation
from .inert_syntax import fence_line, inspect_body
from .metadata_projection import project_metadata, dump_human_yaml, parse_human_yaml

# Pure renderer consumers can reconstruct their just-created bytes without an
# installation. This bounded cache grants no publication authority; installed
# pipelines always resolve authenticated persistent records instead.
_LOCAL_METADATA: OrderedDict[str, dict[str, Any]] = OrderedDict()


def _metadata_store():
    from .metadata import current_metadata
    return current_metadata()


def _remember_metadata(data: bytes, metadata: dict[str, Any]) -> None:
    key = hashlib.sha256(data).hexdigest()
    _LOCAL_METADATA[key] = deepcopy(metadata)
    _LOCAL_METADATA.move_to_end(key)
    while len(_LOCAL_METADATA) > 1024:
        _LOCAL_METADATA.popitem(last=False)


def _check_strings(value: Any) -> None:
    if isinstance(value, str):
        if any((unicodedata.category(c) == "Cc" and c not in "\n\t") or unicodedata.category(c) == "Cf" for c in value):
            raise PipelineError("invisible-control-in-output")
    elif isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise PipelineError("invalid-frontmatter-key")
            _check_strings(key)
            _check_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_strings(item)
    elif value is not None and type(value) not in {bool, int, float}:
        raise PipelineError("invalid-frontmatter-value")


def render_document(metadata: dict[str, Any], body: str) -> bytes:
    """Represent screened text before review; never transform authorized bytes."""
    if not isinstance(metadata, dict) or not isinstance(body, str):
        raise PipelineError("invalid-render-input")
    metadata, body = encode_representation(metadata, body)
    return _render_encoded(metadata, body)


def _render_encoded(metadata: dict[str, Any], body: str) -> bytes:
    _check_strings(metadata)
    _check_strings(body)
    frontmatter = dump_human_yaml(project_metadata(metadata))
    data = ("---\n" + frontmatter + "\n---\n\n" + body).encode("utf-8")
    store = _metadata_store()
    if store is not None:
        store.put(data, metadata)
    else:
        _remember_metadata(data, metadata)
    return data


def parse_document(data: bytes) -> tuple[dict[str, Any], str]:
    if not isinstance(data, bytes) or not data.startswith(b"---\n"):
        raise PipelineError("invalid-frontmatter")
    split = data.find(b"\n---\n\n", 4)
    if split < 0 or split > 2 * 1024 * 1024:
        raise PipelineError("invalid-frontmatter")
    raw = data[4:split]
    if raw.lstrip().startswith(b"{"):
        metadata = strict_json(raw, max_bytes=2 * 1024 * 1024)
    else:
        human = parse_human_yaml(raw)
        store = _metadata_store()
        if store is not None:
            metadata = store.get(data)
        else:
            metadata = deepcopy(_LOCAL_METADATA.get(hashlib.sha256(data).hexdigest()))
        if metadata is None:
            raise PipelineError("missing-private-metadata")
        if project_metadata(metadata) != human:
            raise PipelineError("human-metadata-binding-mismatch")
    if not isinstance(metadata, dict):
        raise PipelineError("invalid-frontmatter")
    try:
        body = data[split+6:].decode("utf-8", "strict")
    except UnicodeError:
        raise PipelineError("invalid-markdown-encoding") from None
    _check_strings(metadata)
    _check_strings(body)
    return metadata, body


def validate_inert_markdown(data: bytes) -> tuple[dict[str, Any], str]:
    metadata, body = parse_document(data)
    inspection = inspect_body(body)
    if inspection.counts:
        raise PipelineError("active-markdown-output", {
            "syntax_counts": inspection.counts, "stage": "render", "retryable": False})
    if inspection.unbalanced_fence:
        raise PipelineError("unbalanced-code-fence")
    return metadata, body


def split_body(body: str, *, max_bytes: int) -> tuple[str, ...]:
    """Split only complete paragraphs outside code fences/tables, retaining bytes."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise PipelineError("invalid-part-limit")
    boundaries, offset, fence = [], 0, None
    for line in body.splitlines(keepends=True):
        offset += len(line)
        fence, _ = fence_line(line, fence)
        if not line.strip() and fence is None:
            boundaries.append(offset)
    if fence is not None:
        raise PipelineError("unbalanced-code-fence")
    boundaries.append(len(body))
    parts, start, last_fit = [], 0, None
    for boundary in boundaries:
        if len(body[start:boundary].encode("utf-8")) <= max_bytes:
            last_fit = boundary
        else:
            if last_fit is None or last_fit <= start:
                raise PipelineError("unsplittable-part")
            parts.append(body[start:last_fit])
            start, last_fit = last_fit, None
            if len(body[start:boundary].encode("utf-8")) > max_bytes:
                raise PipelineError("unsplittable-part")
            last_fit = boundary
    if start < len(body) or not parts:
        parts.append(body[start:])
    return tuple(parts)


def render_parts(metadata: dict[str, Any], body: str, *, max_bytes: int) -> tuple[bytes, ...]:
    metadata, body = encode_representation(metadata, body)
    parts = split_body(body, max_bytes=max_bytes)
    document_id, kind = metadata["document_id"], metadata["kind"]
    result = []
    for number, text in enumerate(parts, 1):
        fields = dict(metadata, part=number, part_count=len(parts),
                      previous_part=f"{document_id}-{kind}-part{number-1}.md" if number > 1 else None,
                      next_part=f"{document_id}-{kind}-part{number+1}.md" if number < len(parts) else None)
        result.append(_render_encoded(fields, text))
    return tuple(result)
