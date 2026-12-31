"""Shared offline fixture settings and exact coverage checks; no private config."""
from __future__ import annotations

import argparse
from collections import Counter

from link_processing.contracts import canonical_json
from link_processing.review.policy import ModelBinding, ReviewSettings
from link_processing.review.provider import ProviderReply


def bounded_int(maximum: int):
    def parse(value: str) -> int:
        number = int(value)
        if not 1 <= number <= maximum:
            raise argparse.ArgumentTypeError(f"must be between 1 and {maximum}")
        return number
    return parse


def settings(**changes) -> ReviewSettings:
    # Unknown tokenizer uses the installed conservative UTF-8 byte upper bound.
    # These fixture limits do not represent a catalog model or production policy.
    binding = ModelBinding(
        role="capable", provider="synthetic", model="offline-fixture",
        context_tokens=100_000_000, max_output_tokens=4096,
        max_requests=100_000, max_total_tokens=10**12,
        configuration_version="synthetic-v1", evaluation_version="synthetic-v1",
        tokenizer_encoding="utf8-upper-bound",
    )
    return ReviewSettings((binding,), production=False, **changes)


def fixture_reply(request) -> ProviderReply:
    """Test-only schema reply for request accounting, never publication authority."""
    properties = request.schema["properties"]
    value = {key: prop["enum"][0] for key, prop in properties.items() if "enum" in prop}
    value.update({key: [] for key, prop in properties.items() if prop.get("type") == "array"})
    value["verdict"] = "approve"
    return ProviderReply(canonical_json(value))


def no_inference(request):
    raise AssertionError("fragment planning must not request inference")


def coverage(source, windows, *, overlap_blocks: int = 1) -> dict:
    """Verify ordered, exactly-once cores, exact Unicode and real neighbours."""
    core_ids = tuple(identifier for chunk in windows for identifier in chunk.core_block_ids)
    if core_ids != source.block_ids:
        raise AssertionError("missing, duplicated or reordered core blocks")
    cursor = 0
    core_text = []
    for chunk in windows:
        end = cursor + len(chunk.core_block_ids)
        left, right = max(0, cursor - overlap_blocks), min(len(source.blocks), end + overlap_blocks)
        if chunk.blocks != source.blocks[left:right]:
            raise AssertionError("window blocks differ from original neighbours")
        expected_overlap = source.block_ids[left:cursor] + source.block_ids[end:right]
        if chunk.overlap_block_ids != expected_overlap:
            raise AssertionError("overlap differs from original neighbours")
        core = set(chunk.core_block_ids)
        core_text.extend(block.text for block in chunk.blocks if block.block_id in core)
        cursor = end
    if "".join(core_text) != "".join(block.text for block in source.blocks):
        raise AssertionError("core text differs from original Unicode")
    return {
        "ordered_core_coverage": True, "exact_text_coverage": True,
        "exact_overlap": True, "core_blocks": len(core_ids),
        "max_core_blocks": max(len(chunk.core_block_ids) for chunk in windows),
        "overlap_block_occurrences": sum(len(chunk.overlap_block_ids) for chunk in windows),
    }


def request_metrics(requests) -> dict:
    return {
        "request_count": len(requests),
        "requests_by_purpose": dict(Counter(request.purpose for request in requests)),
        "data_bytes_total": sum(len(request.data) for request in requests),
        "data_bytes_max": max((len(request.data) for request in requests), default=0),
        "schema_bytes_total": sum(len(canonical_json(request.schema)) for request in requests),
        "schema_bytes_max": max((len(canonical_json(request.schema)) for request in requests), default=0),
    }
