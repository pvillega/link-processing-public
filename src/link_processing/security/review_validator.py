"""Strict schemas and semantic capability limits. A valid JSON shape is not safety."""
from dataclasses import asdict, dataclass

from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..review.capsules import Capsule
from ..review.chunking import Chunk
from ..review.policy import POLICY_VERSION, REASONS, ReviewCode, ReviewError
from .rejection_evidence import validate_evidence, validate_verdict_evidence


@dataclass(frozen=True)
class ReviewDecision:
    verdict: str
    capture_sha256: str
    model_binding_sha256: str
    removed_block_ids: tuple[str, ...]
    reason_codes: tuple[tuple[str, str], ...]
    tag_ids: tuple[str, ...]
    link_candidate_ids: tuple[str, ...]
    policy_version: str = POLICY_VERSION
    test_only: bool = False
    review_mode: str = "whole"
    final_review_digest: str = ""
    fragment_count: int = 0
    tagging_coverage: str = "full"
    rejection_evidence: tuple[dict, ...] = ()


@dataclass(frozen=True)
class FinalReviewDecision:
    verdict: str
    capture_sha256: str
    model_binding_sha256: str
    coverage: str
    reason_codes: tuple[str, ...]
    policy_version: str = POLICY_VERSION
    test_only: bool = False
    review_mode: str = "whole"
    manifest_sha256: str = ""
    receipts_sha256: str = ""
    fragment_count: int = 0
    rejection_evidence: tuple[dict, ...] = ()

    @property
    def review_digest(self) -> str:
        return sha256_bytes(canonical_json(asdict(self)))


def object_value(raw: bytes, keys: set[str], max_bytes: int = 65536) -> dict:
    try:
        value = strict_json(raw, max_bytes=max_bytes, max_depth=8)
    except PipelineError:
        raise ReviewError(ReviewCode.INVALID_REVIEW, {"reason": "review-json-invalid"}) from None
    if not isinstance(value, dict) or set(value) != keys:
        raise ReviewError(ReviewCode.INVALID_REVIEW, {"reason": "review-object-shape"})
    return value


def id_list(value: object, allowed: set[str], limit: int) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ReviewError(ReviewCode.INVALID_REVIEW, {"reason": "review-id-shape"})
    if len(value) > limit:
        raise ReviewError(ReviewCode.INVALID_REVIEW, {"reason": "review-id-count-limit",
            "review_id_count": len(value), "review_id_limit": limit})
    if any(not isinstance(v, str) or v not in allowed for v in value):
        raise ReviewError(ReviewCode.INVALID_REVIEW, {"reason": "review-id-ungranted"})
    if len(value) != len(set(value)):
        raise ReviewError(ReviewCode.INVALID_REVIEW, {"reason": "review-id-duplicate"})
    return tuple(value)


def validate_review(raw: bytes, capsule: Capsule, chunk: Chunk, binding: str, tag_ids: tuple[str, ...], *, granted_link_ids: tuple[str, ...] | None = None, test_only: bool = False) -> ReviewDecision:
    value = object_value(raw, {"schema_version", "verdict", "capture_sha256", "chunk_id", "block_ids_digest", "model_binding_sha256", "removed_block_ids", "reason_codes", "tag_ids", "link_candidate_ids", "coverage", "rejection_evidence"})
    if type(value["schema_version"]) is not int or value["schema_version"] != 3 or value["verdict"] not in ("approve", "redact", "reject") or value["coverage"] != "complete":
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if (value["capture_sha256"], value["chunk_id"], value["block_ids_digest"], value["model_binding_sha256"]) != (capsule.capture_sha256, chunk.chunk_id, chunk.block_ids_digest, binding):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    removed = id_list(value["removed_block_ids"], set(chunk.core_block_ids), 256)
    tags = id_list(value["tag_ids"], set(tag_ids), 5)
    links = id_list(value["link_candidate_ids"], set(granted_link_ids if granted_link_ids is not None else capsule.link_candidate_ids), 512)
    reasons = value["reason_codes"]
    if not isinstance(reasons, list) or len(reasons) != len(removed):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    pairs = []
    for entry in reasons:
        if not isinstance(entry, dict) or set(entry) != {"block_id", "code"} or not isinstance(entry["block_id"], str) or not isinstance(entry["code"], str) or entry["block_id"] not in removed or entry["code"] not in REASONS:
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        pairs.append((entry["block_id"], entry["code"]))
    if len({pair[0] for pair in pairs}) != len(removed):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if value["verdict"] == "approve" and removed or value["verdict"] == "redact" and not removed or value["verdict"] == "reject" and (removed or tags or links):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if any(b.kind == "note" and b.block_id in removed for b in capsule.blocks):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    evidence = validate_evidence(value["rejection_evidence"], capsule, allowed_blocks={b.block_id for b in chunk.blocks})
    validate_verdict_evidence(value["verdict"], {e["code"] for e in evidence}, evidence)
    return ReviewDecision(value["verdict"], capsule.capture_sha256, binding, removed, tuple(pairs), tags, links, test_only=test_only, rejection_evidence=evidence)


def validate_final(raw: bytes, capsule: Capsule, binding: str, *, test_only: bool = False, allowed_blocks=None) -> FinalReviewDecision:
    value = object_value(raw, {"schema_version", "verdict", "capture_sha256", "model_binding_sha256", "coverage", "reason_codes", "rejection_evidence"})
    if type(value["schema_version"]) is not int or value["schema_version"] != 2 or value["verdict"] not in ("approve", "reject") or value["coverage"] != "complete":
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if (value["capture_sha256"], value["model_binding_sha256"]) != (capsule.capture_sha256, binding):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    reasons = id_list(value["reason_codes"], set(REASONS), 6)
    if value["verdict"] == "approve" and reasons or value["verdict"] == "reject" and not reasons:
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    evidence = validate_evidence(value["rejection_evidence"], capsule, allowed_blocks=allowed_blocks)
    validate_verdict_evidence(value["verdict"], reasons, evidence)
    return FinalReviewDecision(value["verdict"], capsule.capture_sha256, binding, "complete", reasons, test_only=test_only, rejection_evidence=evidence)


def validate_fragment(raw: bytes, capsule: Capsule, chunk: Chunk, binding: str, manifest: str,
                      tags=(), *, screening=False, granted_link_ids=(), test_only=False):
    from ..review.schemas import fragment_schema
    schema = fragment_schema(capsule, chunk, binding, manifest, tags, screening=screening)
    value = object_value(raw, set(schema["properties"]))
    if (value["manifest_sha256"], value["chunk_id"], value["block_ids_digest"]) != (manifest, chunk.chunk_id, chunk.block_ids_digest):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    risky = id_list(value.pop("risk_block_ids"), {b.block_id for b in chunk.blocks}, 256)
    value.pop("manifest_sha256")
    if screening:
        decision = validate_review(canonical_json(value), capsule, chunk, binding, tags,
            granted_link_ids=granted_link_ids, test_only=test_only)
    else:
        if value["coverage"] != "fragment-complete":
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        value.pop("chunk_id")
        value.pop("block_ids_digest")
        value["coverage"] = "complete"
        decision = validate_final(canonical_json(value), capsule, binding, test_only=test_only, allowed_blocks={b.block_id for b in chunk.blocks})
    return decision, risky


def validate_join(raw: bytes, capsule: Capsule, binding: str, manifest: str, evidence: str, *, evidence_data: bytes) -> str:
    from ..review.schemas import join_schema
    value = object_value(raw, set(join_schema(capsule, binding, manifest, evidence)["properties"]))
    if (type(value["schema_version"]) is not int or value["schema_version"] != 2
        or (value["capture_sha256"], value["model_binding_sha256"], value["manifest_sha256"], value["evidence_sha256"], value["coverage"])
        != (capsule.capture_sha256, binding, manifest, evidence, "risk-blocks-and-boundary-excerpts")
        or value["verdict"] not in ("approve", "reject")):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    reasons = id_list(value["reason_codes"], set(REASONS), 6)
    if value["verdict"] == "approve" and reasons or value["verdict"] == "reject" and not reasons:
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    if sha256_bytes(evidence_data) != evidence:
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    supplied = strict_json(evidence_data)
    if not isinstance(supplied, dict) or not isinstance(supplied.get("evidence"), list):
        raise ReviewError(ReviewCode.INVALID_REVIEW)
    blocks = {b.block_id: b for b in capsule.blocks}
    spans = {}
    for entry in supplied["evidence"]:
        if (not isinstance(entry, dict) or not isinstance(entry.get("block_id"), str)
                or entry["block_id"] not in blocks
                or type(entry.get("start")) is not int or type(entry.get("end")) is not int
                or not 0 <= entry["start"] <= entry["end"] <= len(blocks[entry["block_id"]].text)
                or entry.get("text") != blocks[entry["block_id"]].text[entry["start"]:entry["end"]]):
            raise ReviewError(ReviewCode.INVALID_REVIEW)
        spans.setdefault(entry["block_id"], []).append((entry["start"], entry["end"]))
    findings = validate_evidence(value["rejection_evidence"], capsule, spans=spans)
    validate_verdict_evidence(value["verdict"], reasons, findings)
    if value["verdict"] != "approve":
        raise ReviewError(ReviewCode.REVIEW_REJECTED, {"reason": "reviewer-rejected",
                          "reason_codes": list(reasons), "rejection_evidence": findings, "retryable": False})
    return sha256_bytes(canonical_json(value))
