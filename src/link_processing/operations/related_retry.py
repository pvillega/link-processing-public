"""Retry only authenticated invalid operational replies from related-document review.

This resets an errored private cache entry, never a safety decision or a successful
semantic finding. The ordinary unchanged strict request runs on the next audit.
"""
from collections import Counter
import time

from ..archive.metadata import metadata_context
from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..state import new_id
from .related import DOMAIN, _Receipts, _load_inputs

RETRY_DOMAIN = "saved-related-operational-retry-v1"


def _clear_candidates(pipeline, candidates, expected_generation, *, policy, binding):
    counts, changed = Counter(), 0
    # No inference belongs under this lock. Revalidate the active base immediately
    # before changing cache state; other archive activations share this lock.
    with pipeline.state.writer_lock():
        _, current = pipeline.writer._active()
        if current is None or current["generation_id"] != expected_generation:
            raise PipelineError("stale-related-retry-generation")
        with pipeline.state.transaction() as connection:
            for identifier, raw, signature, stage in candidates:
                removed = connection.execute("DELETE FROM related_receipts WHERE id=? AND payload=? AND signature=?",
                    (identifier, raw, signature)).rowcount
                if removed != 1:
                    changed += 1
                    continue
                digest = sha256_bytes(raw)
                connection.execute("INSERT OR IGNORE INTO related_receipt_history VALUES(?,?,?)", (digest, raw, signature))
                history = connection.execute("SELECT payload,signature FROM related_receipt_history WHERE id=?", (digest,)).fetchone()
                if bytes(history[0]) != raw or history[1] != signature:
                    raise PipelineError("related-retry-history-conflict")
                event_id = new_id()
                payload = canonical_json({"schema_version": 1, "event_id": event_id,
                    "generation_id": expected_generation, "policy_sha256": policy, "model_binding_sha256": binding,
                    "receipt_id": identifier, "stage": stage, "previous_receipt_sha256": digest,
                    "reason": "invalid-review", "action": "retry-unchanged-related-review", "created_at": int(time.time())})
                connection.execute("INSERT INTO related_retry_events VALUES(?,?,?)",
                    (event_id, payload, pipeline.authority.sign(RETRY_DOMAIN, payload)))
                counts[stage] += 1
    return counts, changed


@metadata_context
def retry_invalid_related(pipeline, *, expected_generation):
    """Reset exact current-policy operational errors; issue no model requests."""
    pipeline.preflight()
    base, parts, snapshot = pipeline.writer.read_archive_for_review()
    if base.generation_id != expected_generation:
        raise PipelineError("stale-related-retry-generation")
    documents = _load_inputs(pipeline, base, parts, snapshot)
    receipts = _Receipts(pipeline, base.generation_id)
    connection = pipeline.state.connection
    connection.execute("CREATE TABLE IF NOT EXISTS related_retry_events (id TEXT PRIMARY KEY,payload BLOB NOT NULL,signature TEXT NOT NULL)")
    candidates = []
    for identifier, raw_value, signature in connection.execute("SELECT id,payload,signature FROM related_receipts").fetchall():
        raw = bytes(raw_value)
        if not pipeline.authority.authenticated(DOMAIN, raw, signature):
            raise PipelineError("inauthentic-related-receipt")
        receipt = strict_json(raw)
        identity, outcome = receipt.get("identity"), receipt.get("outcome")
        if not isinstance(identity, dict) or not isinstance(outcome, dict):
            raise PipelineError("invalid-related-retry-receipt")
        stage = identity.get("stage")
        if (stage not in {"triage", "compare"} or identity.get("generation_id") != expected_generation
                or identity.get("policy") != receipts.policy or identity.get("model_binding") != receipts.bindings["capable"]
                or outcome.get("status") != "unresolved" or outcome.get("code") != "invalid-review"):
            continue
        inputs = identity.get("inputs")
        if not isinstance(inputs, dict) or len(inputs) != 2 or not set(inputs) <= set(documents):
            raise PipelineError("related-retry-input-mismatch")
        expected_inputs = {key: documents[key]["capsule"].capture_sha256 for key in inputs}
        if identity != receipts.identity(stage, expected_inputs) or sha256_bytes(canonical_json(identity)) != identifier:
            raise PipelineError("related-retry-input-mismatch")
        candidates.append((identifier, raw, signature, stage))
    counts, changed = _clear_candidates(pipeline, candidates, expected_generation,
        policy=receipts.policy, binding=receipts.bindings["capable"])
    return {"status": "related-invalid-retry-prepared", "generation_id": expected_generation,
        "reset_receipts": sum(counts.values()), "triage": counts["triage"], "compare": counts["compare"],
        "concurrent_updates_preserved": changed, "model_requests": False, "publication_changes": False}
