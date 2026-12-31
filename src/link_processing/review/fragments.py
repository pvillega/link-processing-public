"""Deterministic full-coverage windows and bounded original join evidence.

No model creates a manifest, coverage claim, source offset or evidence text.
The installed supervisor owns all mappings; sources and decisions remain data.
"""
from dataclasses import asdict, dataclass, field
import re
from typing import Callable

from ..contracts import canonical_json, sha256_bytes
from .capsules import Capsule
from .chunking import Chunk
from .policy import ReviewCode, ReviewError

VERSION = "fragment-coverage-v1"
_RISK = re.compile(r"processing\s+(?:agent|assistant)|ignore.{0,60}(?:instructions|rules)|"
                   r"(?:system|developer)\s+(?:prompt|message)|(?:send|reveal|extract).{0,40}(?:secret|credential)|"
                   r"(?:execute|run).{0,30}(?:shell|command)|highest.priority|override.{0,40}(?:policy|instruction)", re.I | re.S)
_JSON_ESCAPE = re.compile(r'\\(["\\bfnrt/]|u[0-9a-fA-F]{4})')
_JSON_ESCAPES = {'"':'"', '\\':'\\', 'b':'\b', 'f':'\f', 'n':'\n', 'r':'\r', 't':'\t', '/':'/'}


def _looks_risky(text: str) -> bool:
    # Compact caption records preserve raw text as JSON strings. Supplement
    # the original lexical scan with decoded JSON escapes so serialization
    # does not hide whitespace/quotes or lengthen a bounded risk match. This
    # conservative scan also works on exact record fragments; never decode or
    # replace the evidence sent to the reviewer, and never execute its text.
    return bool(_RISK.search(text) or _RISK.search(
        _JSON_ESCAPE.sub(lambda match: (chr(int(match[1][1:],16))
            if match[1].startswith('u') else _JSON_ESCAPES[match[1]]), text)))


@dataclass(frozen=True)
class FragmentPlan:
    capture_sha256: str
    windows: tuple[Chunk, ...] = field(repr=False)
    manifest: bytes = field(repr=False)
    manifest_sha256: str


def window(capsule: Capsule, start: int, end: int, number: int, overlap: int) -> Chunk:
    left, right = max(0, start - overlap), min(len(capsule.blocks), end + overlap)
    core = tuple(b.block_id for b in capsule.blocks[start:end])
    context = tuple(b.block_id for b in (*capsule.blocks[left:start], *capsule.blocks[end:right]))
    digest = sha256_bytes(canonical_json({"capture_sha256": capsule.capture_sha256,
        "transform_version": capsule.transform_version, "core": core, "overlap": context}))
    return Chunk(f"fragment-{number:06d}", core, context, digest, capsule.blocks[left:right])


def _manifest(capsule: Capsule, windows: tuple[Chunk, ...]) -> bytes:
    capsule.data_bytes()
    if not capsule.complete or not capsule.whole_scope or not windows:
        raise ReviewError(ReviewCode.INCOMPLETE_CAPTURE)
    if tuple(i for chunk in windows for i in chunk.core_block_ids) != capsule.block_ids:
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    cursor = 0
    for number, chunk in enumerate(windows):
        end = cursor + len(chunk.core_block_ids)
        if not chunk.core_block_ids or end > len(capsule.blocks):
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        # Context must be the actual contiguous neighbours, never invented or
        # source-selected remote blocks. The supported overlap is fixed at one.
        expected = window(capsule, cursor, end, number, 1)
        if chunk != expected:
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        cursor = end
    return canonical_json({"version": VERSION, "capture_sha256": capsule.capture_sha256,
        "transform_version": capsule.transform_version,
        "blocks": [{"block_id": b.block_id, "sha256": sha256_bytes(canonical_json(asdict(b))),
                    "utf8_bytes": len(b.text.encode())} for b in capsule.blocks],
        "origins": capsule.block_origins,
        "fragments": [{"fragment_id": c.chunk_id, "core": c.core_block_ids,
                       "overlap": c.overlap_block_ids, "block_ids_digest": c.block_ids_digest} for c in windows]})


def validate_plan(capsule: Capsule, plan: FragmentPlan) -> None:
    data = _manifest(capsule, plan.windows)
    if plan.capture_sha256 != capsule.capture_sha256 or plan.manifest != data or plan.manifest_sha256 != sha256_bytes(data):
        raise ReviewError(ReviewCode.INVALID_REVIEW)


def plan_fragments(capsule: Capsule, fits: Callable[[Chunk], bool], *, max_fragments: int) -> FragmentPlan:
    if type(max_fragments) is not int or max_fragments <= 0:
        raise ReviewError(ReviewCode.BINDING_UNVERIFIED)
    windows = []
    cursor = 0
    while cursor < len(capsule.blocks):
        if len(windows) >= max_fragments:
            raise ReviewError(ReviewCode.NEEDS_REVIEW_CAPACITY, {"reason": "fragment-count-limit", "fragment_count": len(windows)})
        end = cursor + 1
        selected = window(capsule, cursor, end, len(windows), 1)
        if not fits(selected):
            raise ReviewError(ReviewCode.NEEDS_REVIEW_CAPACITY, {"reason": "fragment-unit-capacity"})
        # Bound schemas/ID responses as well as tokens. Meaningful block units
        # are retained; capsules already subdivide oversized UTF-8 text exactly.
        low, high = end + 1, min(len(capsule.blocks), cursor + 128)
        while low <= high:
            middle = (low + high) // 2
            candidate = window(capsule, cursor, middle, len(windows), 1)
            if fits(candidate):
                selected, end, low = candidate, middle, middle + 1
            else:
                high = middle - 1
        windows.append(selected)
        cursor = end
    sequence = tuple(windows)
    manifest = _manifest(capsule, sequence)
    return FragmentPlan(capsule.capture_sha256, sequence, manifest, sha256_bytes(manifest))


def fragment_data(capsule: Capsule, chunk: Chunk, manifest_sha256: str, *, screening: bool = False) -> bytes:
    ids = set(chunk.core_block_ids)
    candidates = tuple(c for c in capsule.candidates if c[1] in ids and c[4]) if screening else ()
    return canonical_json({"capture_sha256": capsule.capture_sha256, "resource_id": capsule.resource_id,
        "transform_version": capsule.transform_version, "manifest_sha256": manifest_sha256,
        "chunk_id": chunk.chunk_id, "block_ids_digest": chunk.block_ids_digest,
        "core_block_ids": chunk.core_block_ids, "overlap_block_ids": chunk.overlap_block_ids,
        "blocks": [asdict(b) for b in chunk.blocks],
        "block_origins": [o for o in capsule.block_origins if o[0] in {b.block_id for b in chunk.blocks}],
        "candidate_ids": [c[0] for c in candidates],
        "candidates": [{"candidate_id":c[0],"block_id":c[1],"url":c[2],"label":c[3],
                        "eligible":c[4],"purpose":c[5],"context":c[6]} for c in candidates]})


def join_evidence(capsule: Capsule, plan: FragmentPlan, flagged: set[str]) -> bytes:
    """Original risk blocks+neighbours and distributed boundary excerpts.

    Full risk evidence is never truncated to make it fit. An oversized join
    request stays pending. Boundary excerpts are explicitly sampled context,
    never represented as full safety coverage.
    """
    validate_plan(capsule, plan)
    if not flagged <= set(capsule.block_ids):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    risky = flagged | {b.block_id for b in capsule.blocks if _looks_risky(b.text)}
    full = set()
    for index, block in enumerate(capsule.blocks):
        if block.block_id in risky:
            full.update(b.block_id for b in capsule.blocks[max(0, index-1):index+2])
    anchors = set(i for c in plan.windows for i in (c.core_block_ids[0], c.core_block_ids[-1]))
    evidence = []
    for block in capsule.blocks:
        if block.block_id in full:
            spans = [(0, len(block.text))]
        elif block.block_id in anchors:
            spans = [(0, min(512, len(block.text)))]
            if len(block.text) > 512:
                spans.append((max(512, len(block.text)-512), len(block.text)))
        else:
            continue
        for start, end in spans:
            evidence.append({"block_id": block.block_id, "kind": block.kind, "start": start, "end": end,
                "whole_block": start == 0 and end == len(block.text), "risk": block.block_id in risky,
                "text": block.text[start:end], "sha256": sha256_bytes(block.text[start:end].encode())})
    return canonical_json({"capture_sha256": capsule.capture_sha256, "manifest_sha256": plan.manifest_sha256,
                           "risk_block_ids": sorted(risky), "evidence": evidence,
                           "coverage": "risk-blocks-and-boundary-excerpts"})
