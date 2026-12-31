"""Immutable exact source-bearing representations, distinct from output approval."""
from dataclasses import dataclass, field
import re

from ..contracts import Block, Capture, canonical_json, sha256_bytes
from .policy import TRANSFORM_VERSION, ReviewCode, ReviewError

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")


@dataclass(frozen=True)
class Capsule:
    resource_id: str
    blocks: tuple[Block, ...] = field(repr=False)
    link_candidate_ids: tuple[str, ...]
    complete: bool
    whole_scope: bool
    transform_version: str
    capture_sha256: str
    _bytes: bytes = field(repr=False)
    candidates: tuple[tuple[str, str, str, str, bool, str, str], ...] = field(default=(), repr=False)
    block_origins: tuple[tuple[str, str, int, int], ...] = ()

    @property
    def block_ids(self) -> tuple[str, ...]:
        return tuple(block.block_id for block in self.blocks)

    def data_bytes(self) -> bytes:
        if sha256_bytes(self._bytes) != self.capture_sha256 or self._bytes != _serialize(self):
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        return self._bytes


def _serialize(capsule: Capsule) -> bytes:
    return canonical_json({"schema_version": 2, "resource_id": capsule.resource_id, "transform_version": capsule.transform_version,
        "blocks": [{"block_id": b.block_id, "kind": b.kind, "text": b.text, "source_item_id": b.source_item_id, "emit": b.emit} for b in capsule.blocks],
        "link_candidate_ids": capsule.link_candidate_ids,
        "candidates": [{"candidate_id":c[0],"block_id":c[1],"url":c[2],"label":c[3],"eligible":c[4],"purpose":c[5],"context":c[6]} for c in capsule.candidates],
        "block_origins":capsule.block_origins, "complete": capsule.complete, "whole_scope": capsule.whole_scope})


def make_capsule(resource_id: str, blocks: tuple[Block, ...], *, link_candidate_ids: tuple[str, ...] = (), candidates: tuple[tuple[str, str, str, str, bool, str, str], ...] = (), complete: bool = True, whole_scope: bool = True) -> Capsule:
    normalized = []
    origins = []
    first_child = {}
    # UTF-8-safe deterministic subdivision preserves exact Unicode code points,
    # code examples and ordering. It never summarizes or drops an oversized unit.
    for block in blocks:
        if len(block.text.encode()) <= 8000:
            normalized.append(block)
            origins.append((block.block_id, block.block_id, 0, len(block.text)))
            first_child[block.block_id] = block.block_id
            continue
        start = 0
        index = 0
        while start < len(block.text):
            end = start
            size = 0
            while end < len(block.text):
                width = len(block.text[end].encode())
                if size + width > 8000:
                    break
                size += width
                end += 1
            if end < len(block.text):
                # Prefer a paragraph or line boundary in the latter half of
                # the safe UTF-8 window; never discard the delimiter.
                boundary = block.text.rfind("\n\n", start + (end-start)//2, end)
                if boundary >= 0:
                    end = boundary + 2
                else:
                    boundary = block.text.rfind("\n", start + (end-start)//2, end)
                    if boundary >= 0:
                        end = boundary + 1
            child_id = f"split-{sha256_bytes(block.block_id.encode())[:20]}-{index:06d}"
            normalized.append(Block(child_id, block.kind, block.text[start:end], block.source_item_id, block.emit))
            origins.append((child_id, block.block_id, start, end))
            first_child.setdefault(block.block_id, child_id)
            start = end
            index += 1
    blocks = tuple(normalized)
    candidates = tuple((c[0], first_child.get(c[1], c[1]), *c[2:]) for c in candidates)
    ids = tuple(block.block_id for block in blocks)
    if not ID.fullmatch(resource_id) or not blocks or len(ids) != len(set(ids)) or len(link_candidate_ids) != len(set(link_candidate_ids)):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if any(not ID.fullmatch(i) for i in (*ids, *link_candidate_ids)) or any(not isinstance(b.text, str) or b.kind not in {"paragraph", "heading", "code", "quote", "caption", "metadata", "url", "comment", "hidden", "note", "label", "body", "markup", "link-label", "author", "post", "author-comment", "transcript-segment", "attribute"} for b in blocks):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if candidates and (tuple(c[0] for c in candidates) != link_candidate_ids or any(len(c) != 7 or c[1] not in ids or not isinstance(c[2], str) or not isinstance(c[3], str) or type(c[4]) is not bool or c[5] not in {"document", "source", "article", "transcript", "repository", "attachment"} or not isinstance(c[6], str) for c in candidates)):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    data = canonical_json({"schema_version": 2, "resource_id": resource_id, "transform_version": TRANSFORM_VERSION,
        "blocks": [{"block_id": b.block_id, "kind": b.kind, "text": b.text, "source_item_id": b.source_item_id, "emit": b.emit} for b in blocks],
        "link_candidate_ids": link_candidate_ids, "candidates": [{"candidate_id":c[0],"block_id":c[1],"url":c[2],"label":c[3],"eligible":c[4],"purpose":c[5],"context":c[6]} for c in candidates], "block_origins":origins, "complete": complete, "whole_scope": whole_scope})
    return Capsule(resource_id, blocks, link_candidate_ids, complete, whole_scope, TRANSFORM_VERSION, sha256_bytes(data), data, candidates, tuple(origins))


def from_capture(capture: Capture) -> Capsule:
    """Include every textual wrapper, not only the readable article body."""
    blocks = list(capture.blocks or (Block("body-000001", "body", capture.body_markdown),))
    used = {block.block_id for block in blocks}
    def add(kind: str, text: str, emit: bool = False) -> None:
        counter = len(blocks)
        identifier = f"wrapper-{counter:06d}"
        while identifier in used:
            counter += 1
            identifier = f"wrapper-{counter:06d}"
        used.add(identifier)
        blocks.append(Block(identifier, kind, text, emit=emit))
    add("metadata", capture.title)
    add("url", capture.source_url)
    add("url", capture.resolved_url)
    add("metadata", canonical_json({"metadata": capture.metadata, "visited_urls": capture.visited_urls, "media": capture.media, "capture_limitations": capture.capture_limitations}).decode())
    for candidate in capture.link_candidates:
        add("url", canonical_json({"candidate_id": candidate.candidate_id, "url": candidate.url, "label": candidate.label,
            "block_id": candidate.block_id, "eligible": candidate.eligible, "purpose": candidate.purpose,"context":candidate.context}).decode())
    return make_capsule(capture.resource_id, tuple(blocks), link_candidate_ids=tuple(c.candidate_id for c in capture.link_candidates), candidates=tuple((c.candidate_id,c.block_id,c.url,c.label,c.eligible,c.purpose,c.context) for c in capture.link_candidates), complete=capture.complete, whole_scope=True)


def redact(capsule: Capsule, removed_block_ids: tuple[str, ...]) -> Capsule:
    removed = set(removed_block_ids)
    if len(removed) != len(removed_block_ids) or not removed <= set(capsule.block_ids):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if any(b.block_id in removed and b.kind == "note" for b in capsule.blocks):
        # User notes are verbatim; deleting pieces would silently rewrite them.
        raise ReviewError(ReviewCode.REVIEW_REJECTED)
    kept = tuple(b for b in capsule.blocks if b.block_id not in removed)
    candidates = tuple(c for c in capsule.candidates if c[1] not in removed)
    return make_capsule(capsule.resource_id, kept, link_candidate_ids=tuple(c[0] for c in candidates) if capsule.candidates else capsule.link_candidate_ids, candidates=candidates, complete=capsule.complete, whole_scope=capsule.whole_scope)
