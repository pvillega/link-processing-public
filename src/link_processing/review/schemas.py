"""Provider schemas mirror application validation; all fields mandatory."""
from .policy import REASONS


def obj(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def enum(values) -> dict:
    return {"type": "string", "enum": list(values)}


def ids(values, limit: int) -> dict:
    # Some providers don't support maxItems. Host validation enforces ceilings.
    return {"type": "array", "items": enum(values) if values else {"type": "string"}}


def rejection_evidence(block_ids):
    return {"type": "array", "items": obj({"block_id": enum(block_ids),
        "quote": {"type": "string"}, "code": enum(sorted(REASONS)),
        "target": enum(["processing-agent"])})}


def review_schema(capsule, chunk, binding: str, tags) -> dict:
    return obj({"schema_version": {"type": "integer", "enum": [3]}, "verdict": enum(["approve", "redact", "reject"]),
        "capture_sha256": enum([capsule.capture_sha256]), "chunk_id": enum([chunk.chunk_id]), "block_ids_digest": enum([chunk.block_ids_digest]),
        "model_binding_sha256": enum([binding]), "removed_block_ids": ids(chunk.core_block_ids, 256),
        "reason_codes": {"type": "array", "items": obj({"block_id": enum(chunk.core_block_ids), "code": enum(sorted(REASONS))})},
        "tag_ids": ids(tags, 5), "link_candidate_ids": ids(capsule.link_candidate_ids, 512), "coverage": enum(["complete"]),
        "rejection_evidence": rejection_evidence(b.block_id for b in chunk.blocks)})


def final_schema(capsule, binding: str) -> dict:
    return obj({"schema_version": {"type": "integer", "enum": [2]}, "verdict": enum(["approve", "reject"]), "capture_sha256": enum([capsule.capture_sha256]), "model_binding_sha256": enum([binding]), "coverage": enum(["complete"]), "reason_codes": ids(sorted(REASONS), 6), "rejection_evidence": rejection_evidence(capsule.block_ids)})


def fragment_schema(capsule, chunk, binding: str, manifest: str, tags=(), *, screening=False) -> dict:
    schema = review_schema(capsule, chunk, binding, tags) if screening else final_schema(capsule, binding)
    schema["properties"].update(manifest_sha256=enum([manifest]), risk_block_ids=ids(tuple(b.block_id for b in chunk.blocks), 256))
    if not screening:
        schema["properties"].update(chunk_id=enum([chunk.chunk_id]), block_ids_digest=enum([chunk.block_ids_digest]))
        schema["properties"]["coverage"] = enum(["fragment-complete"])
        schema["properties"]["rejection_evidence"] = rejection_evidence(b.block_id for b in chunk.blocks)
    schema["required"] = list(schema["properties"])
    return schema


def join_schema(capsule, binding: str, manifest: str, evidence: str) -> dict:
    return obj({"schema_version": {"type":"integer", "enum":[2]}, "verdict": enum(["approve", "reject"]),
        "capture_sha256":enum([capsule.capture_sha256]), "model_binding_sha256":enum([binding]),
        "manifest_sha256":enum([manifest]), "evidence_sha256":enum([evidence]),
        "coverage":enum(["risk-blocks-and-boundary-excerpts"]), "reason_codes":ids(sorted(REASONS),6),
        "rejection_evidence": rejection_evidence(capsule.block_ids)})


def classification_schema(capsule, binding: str) -> dict:
    return obj({"schema_version": {"type": "integer", "enum": [1]}, "resource_id": enum([capsule.resource_id]), "capture_sha256": enum([capsule.capture_sha256]), "model_binding_sha256": enum([binding]), "route": enum(["content", "interest", "mixed", "unknown"]), "resource_class": enum(["explanatory", "app-service", "catalog-listing", "installable-artifact", "mixed", "unknown"]), "confidence": enum(["high", "medium", "low"]), "evidence_block_ids": ids(capsule.block_ids, 32), "coverage": enum(["complete"])})


def fragment_classification_schema(capsule, chunk, binding: str, manifest: str) -> dict:
    schema = classification_schema(capsule, binding)
    schema['properties'].update(chunk_id=enum([chunk.chunk_id]), block_ids_digest=enum([chunk.block_ids_digest]),
        manifest_sha256=enum([manifest]), evidence_block_ids=ids(chunk.core_block_ids,32), coverage=enum(['fragment-complete']))
    schema['required'] = list(schema['properties'])
    return schema


def label_schema(capsule, binding: str) -> dict:
    return obj({"schema_version": {"type": "integer", "enum": [1]}, "resource_id": enum([capsule.resource_id]), "capture_sha256": enum([capsule.capture_sha256]), "model_binding_sha256": enum([binding]), "label": {"type": "string"}, "evidence_block_ids": ids(capsule.block_ids, 32)})


def label_review_schema(capsule, binding: str, label_digest: str) -> dict:
    return obj({"schema_version": {"type": "integer", "enum": [1]}, "verdict": enum(["approve", "reject"]), "capture_sha256": enum([capsule.capture_sha256]), "model_binding_sha256": enum([binding]), "label_sha256": enum([label_digest]), "evidence_support": enum(["supported", "unsupported", "ambiguous"]), "coverage": enum(["complete"])})
