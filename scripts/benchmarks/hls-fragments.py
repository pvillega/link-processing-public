#!/usr/bin/env python3
"""Measure installed caption evidence projection and fragment plans offline.

  .venv/bin/python scripts/benchmarks/hls-fragments.py --cues 140 2160
Plans both screen/final passes; never requests inference or emits a decision.
Token counts use the conservative UTF-8 byte upper bound, not model pricing.
Plans use synthetic model limits and exclude the supplementary join request;
these metrics do not establish real model or end-to-end review capacity.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from time import perf_counter

from link_processing.collect.scope import ScopeError, project_scope
from link_processing.contracts import Block, Capture, canonical_json
from link_processing.review.broker import FRAGMENT_FINAL_INSTRUCTIONS, ReviewBroker
from link_processing.review.capsules import from_capture
from link_processing.review.fragments import fragment_data, validate_plan
from link_processing.review.policy import ReviewError
from link_processing.review.provider import FakeProvider
from link_processing.review.schemas import fragment_schema

from _synthetic import bounded_int, coverage, no_inference, settings


def fixture(count: int) -> dict:
    cues = []
    for index in range(count):
        stamp = f"{index // 3600:02d}:{index // 60 % 60:02d}:{index % 60:02d}.000"
        end = stamp[:-3] + "900"
        cues.append({"text": "Synthetic café 😀 caption words.", "start_seconds": index,
                     "end_seconds": index + 0.9, "timestamp": stamp, "identifier": "",
                     "settings": "", "source_segment_sequence": 0,
                     "source_start_timestamp": stamp, "source_end_timestamp": end})
    proofs = [{"role": role, "sha256": "a" * 64, "size": 1, "content_type": kind}
              for role, kind in [("master-playlist", "application/vnd.apple.mpegurl"),
                                 ("subtitle-playlist", "application/vnd.apple.mpegurl"),
                                 ("subtitle-segment", "text/vtt")]]
    hls = {"status": "available", "kind": "subtitles", "label": "Synthetic subtitles",
           "language": "en", "automatic_captions": None, "cues": cues, "timeline_basis": "local",
           "evidence": {"expected_segments": 1, "observed_segments": 1, "ordered_sequences": [0],
                        "total_duration_seconds": count, "timestamp_maps": [], "complete": True,
                        "media_kind": "amplify_video", "media_id": "123", "rendition_count": 1,
                        "rendition_selection": "publisher-default-autoselect-order", "files": proofs}}
    url = "https://x.com/synthetic/status/1"  # Identity validation only; never fetched.
    post = {"post_id": "1", "author_id": "synthetic", "url": url, "text": "Synthetic post.",
            "timestamp": "2026", "reply_to_id": None, "quote_id": None, "expanded": True,
            "end_observed": True, "videos": [{"video_index": 0, "tracks": [], "hls_captions": hls}]}
    return {"platform": "x", "url": url, "root_post_id": "1", "title": "Synthetic captions",
            "posts": [post], "observation": {"response_complete": True, "thread_end_observed": True}}


def plan_metrics(broker, source, *, screening: bool) -> dict:
    plan = broker._fragment_plan(source, screening=screening)
    validate_plan(source, plan)
    checked = coverage(source, plan.windows)
    binding_hash = broker.binding_hash("capable")
    data_sizes, schema_sizes, capacity = [], [], []
    for window in plan.windows:
        data = fragment_data(source, window, plan.manifest_sha256, screening=screening)
        schema = (broker._screen_schema(source, window, binding_hash, plan.manifest_sha256)
                  if screening else fragment_schema(source, window, binding_hash, plan.manifest_sha256))
        instructions = broker._screen_instructions(True) if screening else FRAGMENT_FINAL_INSTRUCTIONS
        _, needed = broker._request_capacity("capable", instructions, data, schema)
        data_sizes.append(len(data))
        schema_sizes.append(len(canonical_json(schema)))
        capacity.append(needed)
    return {"window_count": len(plan.windows), "manifest_bytes": len(plan.manifest), "coverage": checked,
            "data_bytes_total": sum(data_sizes), "data_bytes_max": max(data_sizes),
            "schema_bytes_total": sum(schema_sizes), "schema_bytes_max": max(schema_sizes),
            "required_tokens_total": sum(capacity), "required_tokens_max": max(capacity)}


def benchmark(count: int, target: int, max_fragments: int) -> dict:
    started = perf_counter()
    data = fixture(count)
    output = project_scope(data)
    cues = data["posts"][0]["videos"][0]["hls_captions"]["cues"]
    caption_blocks = [block for block in output["blocks"] if block["kind"] == "caption"]
    records = [json.loads(block["text"]) for block in caption_blocks]
    if records != [{"cue_index": index, "cue": cue} for index, cue in enumerate(cues)]:
        raise AssertionError("caption projection changed cue fields, order or repetitions")
    blocks = tuple(Block(b["block_id"], b["kind"], b["text"], b["source_item_id"], b["emit"])
                   for b in output["blocks"])
    meta = dict(output["metadata"], completeness_evidence=output["completeness_evidence"])
    source = from_capture(Capture("synthetic-capture", "synthetic-hls", data["url"], data["url"],
                                 output["body_markdown"], output["title"], output["kind"],
                                 blocks, metadata=meta, complete=output["complete"]))
    by_id = {block.block_id: block for block in source.blocks}
    for original in blocks:
        children = [by_id[child].text for child, parent, _, _ in source.block_origins if parent == original.block_id]
        if "".join(children) != original.text:
            raise AssertionError("capsule subdivision changed projection text")
    provider = FakeProvider(no_inference)
    broker = ReviewBroker(settings(large_document_mode="fragments-v1", fragment_input_tokens=target,
                                  max_fragments=max_fragments), provider)
    screen = plan_metrics(broker, source, screening=True)
    final = plan_metrics(broker, source, screening=False)
    if provider.requests:
        raise AssertionError("planning invoked provider")
    lengths = Counter()
    for block in source.blocks:
        lengths[block.kind] += len(block.text.encode())
    return {"benchmark": "hls-fragments", "mode": "fragment-planning-only", "status": "ok",
            "capacity_basis": "synthetic-binding-utf8-upper-bound", "supplementary_join_included": False,
            "cue_count": count, "fragment_input_tokens": target, "tokenizer": "utf8-upper-bound",
            "model_requests": 0, "cue_fields_exact": True, "projection_text_exact": True,
            "cue_payload_bytes": sum(len(canonical_json(cue)) for cue in cues),
            "caption_evidence_bytes": sum(len(block["text"].encode()) for block in caption_blocks),
            "projected_blocks": len(blocks), "normalized_blocks": len(source.blocks),
            "block_kinds": dict(Counter(block.kind for block in source.blocks)),
            "text_bytes_by_kind": dict(lengths), "source_bytes": len(source.data_bytes()),
            "emitted_text_bytes": sum(len(block.text.encode()) for block in source.blocks if block.emit),
            "screen_plan": screen, "final_plan": final,
            "planned_fragment_pass_requests": screen["window_count"] + final["window_count"],
            "elapsed_seconds": perf_counter() - started}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cues", type=bounded_int(10_000), nargs="+", default=[2160],
                        help="synthetic cue counts, each <=10000, sum <=20000 (default: 2160)")
    parser.add_argument("--fragment-input-tokens", type=bounded_int(1_000_000), nargs="+", default=[32_000],
                        help="UTF-8 bound targets, <=1000000 (default: 32000)")
    parser.add_argument("--max-fragments", type=bounded_int(1024), default=1024)
    args = parser.parse_args()
    if sum(args.cues) > 20_000:
        parser.error("sum of cue counts must be at most 20000")
    if len(args.cues) * len(args.fragment_input_tokens) > 16:
        parser.error("at most 16 cue/target combinations per run")
    failed = False
    for count in args.cues:
        for target in args.fragment_input_tokens:
            try:
                result = benchmark(count, target, args.max_fragments)
            except (ReviewError, ScopeError) as error:
                code = error.code.value if isinstance(error, ReviewError) else error.code
                result = {"benchmark": "hls-fragments", "status": "capacity-error", "error_code": code,
                          "cue_count": count, "fragment_input_tokens": target, "model_requests": 0}
            print(json.dumps(result, sort_keys=True))
            failed |= result["status"] != "ok"
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
