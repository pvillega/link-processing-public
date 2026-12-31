#!/usr/bin/env python3
"""Measure installed screen chunking and test-only broker requests, entirely offline.

Run with the project's installed interpreter, e.g.:
  .venv/bin/python scripts/benchmarks/screen-chunks.py --chunk-bytes 12000 64000
JSON goes to stdout; no input files, private settings, network or real models.
"""
from __future__ import annotations

import argparse
import json
from time import perf_counter

from link_processing.contracts import Block
from link_processing.review.broker import ReviewBroker
from link_processing.review.capsules import make_capsule
from link_processing.review.chunking import chunks
from link_processing.review.policy import ReviewError
from link_processing.review.provider import FakeProvider

from _synthetic import bounded_int, coverage, fixture_reply, request_metrics, settings


def benchmark(name: str, blocks: tuple[Block, ...], budget: int, overlap: int) -> dict:
    started = perf_counter()
    source = make_capsule("synthetic-screen", blocks)
    if "".join(block.text for block in source.blocks) != "".join(block.text for block in blocks):
        raise AssertionError("capsule subdivision changed fixture Unicode")
    base = {
        "benchmark": "screen-chunks", "fixture": name, "chunk_bytes": budget,
        "overlap_blocks": overlap, "input_blocks": len(blocks),
        "normalized_blocks": len(source.blocks), "source_bytes": len(source.data_bytes()),
        "input_text_bytes": sum(len(block.text.encode()) for block in blocks),
        "tokenizer": "utf8-upper-bound", "test_only": True, "model_requests": 0,
    }
    provider = FakeProvider(fixture_reply)
    try:
        windows = chunks(source, budget, overlap)
        checked = coverage(source, windows, overlap_blocks=overlap)
        decision = ReviewBroker(settings(chunk_bytes=budget, overlap_blocks=overlap), provider).screen(source)
    except ReviewError as error:
        return dict(base, status="capacity-error", error_code=error.code.value,
                    requests=request_metrics(provider.requests), elapsed_seconds=perf_counter() - started)
    if not decision.test_only or decision.review_mode != "whole":
        raise AssertionError("fixture review unexpectedly has production authority")
    if provider.requests[-1].purpose != "final_review" or provider.requests[-1].data != source.data_bytes():
        raise AssertionError("independent final review lacks exact whole-source data")
    if any(request.responses_payload()["tools"] for request in provider.requests):
        raise AssertionError("fixture request enabled tools")
    screen_requests = [request for request in provider.requests if request.purpose == "screen"]
    payloads = [json.loads(request.data) for request in screen_requests]
    if tuple(identifier for payload in payloads for identifier in payload["core_block_ids"]) != source.block_ids:
        raise AssertionError("actual screening requests lack ordered complete core coverage")
    if len(payloads) != len(windows):
        raise AssertionError("actual screening request count differs from chunk count")
    for payload, window in zip(payloads, windows):
        if payload["overlap_block_ids"] != list(window.overlap_block_ids) or payload["blocks"] != [
            {"block_id": block.block_id, "kind": block.kind, "text": block.text} for block in window.blocks
        ]:
            raise AssertionError("actual screening requests differ from exact chunk evidence")
    return dict(base, status="ok", window_count=len(windows), coverage=checked,
                independent_final_exact_source=True,
                screen_requests=request_metrics(screen_requests),
                requests=request_metrics(provider.requests), elapsed_seconds=perf_counter() - started)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--body-bytes", type=bounded_int(4_000_000), nargs="+", default=[40_000, 128_000, 256_000],
                        help="ASCII body sizes, each <=4000000, sum <=16000000 (default: 40000 128000 256000)")
    parser.add_argument("--tiny-blocks", type=bounded_int(10_000), default=900,
                        help="short Unicode metadata blocks, <=10000 (default: 900)")
    parser.add_argument("--chunk-bytes", type=bounded_int(1_000_000), nargs="+", default=[12_000, 64_000],
                        help="installed chunk byte budgets, <=1000000 (default: 12000 64000)")
    parser.add_argument("--overlap-blocks", type=int, choices=range(9), default=1)
    args = parser.parse_args()
    if sum(args.body_bytes) > 16_000_000:
        parser.error("sum of body bytes must be at most 16000000")
    if (len(args.body_bytes) + 1) * len(args.chunk_bytes) > 32:
        parser.error("at most 32 fixture/budget combinations per run")
    fixtures = [(f"body-{size}", (Block("body-000001", "body", "x" * size),)) for size in args.body_bytes]
    fixtures.append(("tiny-unicode-metadata", tuple(
        Block(f"tiny-{index:06d}", "metadata", "Synthetic café 😀 metadata.") for index in range(args.tiny_blocks))))
    failed = False
    for name, blocks in fixtures:
        for budget in args.chunk_bytes:
            result = benchmark(name, blocks, budget, args.overlap_blocks)
            print(json.dumps(result, sort_keys=True))
            failed |= result["status"] != "ok"
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
