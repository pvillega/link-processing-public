from dataclasses import dataclass, field

from ..contracts import Block, canonical_json, sha256_bytes
from .capsules import Capsule
from .policy import ReviewCode, ReviewError


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    core_block_ids: tuple[str, ...]
    overlap_block_ids: tuple[str, ...]
    block_ids_digest: str
    blocks: tuple[Block, ...] = field(repr=False)


def chunks(capsule: Capsule, max_bytes: int, overlap_blocks: int = 1) -> tuple[Chunk, ...]:
    """Never truncate a block; caller must deterministically subdivide and rebind."""
    if max_bytes <= 0 or overlap_blocks < 0 or overlap_blocks > 8:
        raise ReviewError(ReviewCode.NEEDS_REVIEW_CAPACITY)
    ranges = []
    start = 0
    size = 0
    for index, block in enumerate(capsule.blocks):
        block_size = len(canonical_json({"block_id": block.block_id, "kind": block.kind, "text": block.text}))
        if block_size > max_bytes:
            raise ReviewError(ReviewCode.NEEDS_REVIEW_CAPACITY)
        # Bound granted deletion IDs independently of bytes, including sources
        # containing many tiny blocks. Overlap supplies context only.
        if index > start and (size + block_size > max_bytes or index - start >= 128):
            ranges.append((start, index))
            start, size = index, 0
        size += block_size
    ranges.append((start, len(capsule.blocks)))
    result = []
    for index, (start, end) in enumerate(ranges):
        left, right = max(0, start - overlap_blocks), min(len(capsule.blocks), end + overlap_blocks)
        core = tuple(b.block_id for b in capsule.blocks[start:end])
        overlap = tuple(b.block_id for b in (*capsule.blocks[left:start], *capsule.blocks[end:right]))
        digest = sha256_bytes(canonical_json({"capture_sha256": capsule.capture_sha256, "transform_version": capsule.transform_version, "core": core, "overlap": overlap}))
        result.append(Chunk(f"chunk-{index:06d}", core, overlap, digest, capsule.blocks[left:right]))
    if tuple(identifier for chunk in result for identifier in chunk.core_block_ids) != capsule.block_ids:
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    return tuple(result)
