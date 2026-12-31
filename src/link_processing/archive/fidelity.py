"""Deterministic exact-body and ordered-part checks, independent of semantic review."""
from __future__ import annotations

import hashlib
from typing import Any

from link_processing.contracts import PipelineError
from .render import validate_inert_markdown
from .text_encoding import restore_representation


def reconstruct_parts(parts: tuple[bytes, ...]) -> tuple[dict[str, Any], bytes]:
    if not parts:
        raise PipelineError("missing-document-parts")
    parsed = [validate_inert_markdown(part) for part in parts]
    base, _ = parsed[0]
    parts_count = len(parsed)
    for index, (metadata, body) in enumerate(parsed, 1):
        if metadata.get("document_id") != base.get("document_id") or metadata.get("kind") != base.get("kind"):
            raise PipelineError("part-document-mismatch")
        if type(metadata.get("part")) is not int or metadata["part"] != index or type(metadata.get("part_count")) is not int or metadata["part_count"] != parts_count:
            raise PipelineError("part-continuity-mismatch")
        previous = f"{base['document_id']}-{base['kind']}-part{index-1}.md" if index > 1 else None
        following = f"{base['document_id']}-{base['kind']}-part{index+1}.md" if index < parts_count else None
        if metadata.get("previous_part") != previous or metadata.get("next_part") != following:
            raise PipelineError("part-link-mismatch")
        stable_fields = {k: v for k, v in metadata.items() if k not in {"part", "part_count", "previous_part", "next_part"}}
        stable_base = {k: v for k, v in base.items() if k not in {"part", "part_count", "previous_part", "next_part"}}
        if stable_fields != stable_base:
            raise PipelineError("part-metadata-mismatch")
    body = "".join(body for _, body in parsed)
    # Validate the complete logical encoding without returning hidden controls.
    restore_representation(base, body)
    return base, body.encode("utf-8")


def verify_fidelity(parts: tuple[bytes, ...], reviewed_logical_body: bytes,
                    reviewed_metadata: dict[str, Any] | None = None) -> str:
    metadata, body = reconstruct_parts(parts)
    original_metadata, original_body = restore_representation(metadata, body.decode("utf-8"))
    if original_body.encode("utf-8") != reviewed_logical_body:
        raise PipelineError("logical-body-fidelity-mismatch")
    if reviewed_metadata is not None:
        for key, value in reviewed_metadata.items():
            if original_metadata.get(key) != value:
                raise PipelineError("reviewed-metadata-mismatch")
    return hashlib.sha256(body).hexdigest()
