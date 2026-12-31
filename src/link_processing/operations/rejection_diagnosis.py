"""One diagnostic per historical denial. Never clears flags or publishes content."""
import time

from ..archive.metadata import metadata_context, use_metadata
from ..archive.render import _render_encoded, parse_document
from ..archive.rejections import RejectionLedger
from ..contracts import Block, PipelineError, canonical_json, sha256_bytes, strict_json
from ..diagnostics import error_diagnostic, safe_diagnostic
from ..review.capsules import make_capsule
from ..review.policy import ReviewCode, ReviewError
from ..state import new_id, require_digest, require_id

DOMAIN = "rejection-diagnosis-v1"
REGISTRY_DOMAIN = "rejection-diagnosis-registry-v1"


def _registry(conn, authority):
    row = conn.execute("SELECT payload,signature FROM rejection_diagnosis_registry WHERE singleton=1").fetchone()
    keys = [r[0] for r in conn.execute("SELECT latch_id FROM rejection_diagnoses ORDER BY latch_id")]
    if row is None:
        if keys:
            raise PipelineError("rejection-diagnosis-registry-missing")
        _write_registry(conn, authority, [])
        return []
    data = bytes(row[0])
    if not authority.authenticated(REGISTRY_DOMAIN, data, row[1]):
        raise PipelineError("inauthentic-rejection-diagnosis-registry")
    payload = strict_json(data)
    if payload != {"schema_version": 1, "latch_ids": keys}:
        raise PipelineError("rejection-diagnosis-registry-mismatch")
    return keys


def _write_registry(conn, authority, keys):
    data = canonical_json({"schema_version": 1, "latch_ids": sorted(keys)})
    conn.execute("INSERT OR REPLACE INTO rejection_diagnosis_registry VALUES(1,?,?)",
        (data, authority.sign(REGISTRY_DOMAIN, data)))


def _capsule(resource, parts):
    return make_capsule(resource, tuple(Block(f"final-part-{i}", "markup", part.decode())
                                        for i, part in enumerate(parts)))


def _recover_exact_rendering(writer, denial, parts):
    """Recover only bytes proven by both signed metadata and the denial hash.

    Reuse the installed renderer with authenticated saved body segments. Trying
    metadata combinations is deterministic reconstruction, never model sampling.
    Differently split or changed bodies simply cannot reproduce the signed hash.
    No reconstructed source bytes are persisted by this diagnostic.
    """
    bodies = [parse_document(part)[1] for part in parts]
    groups = {}
    for row in writer.state.connection.execute("SELECT payload,signature FROM metadata_envelopes"):
        data = bytes(row[0])
        if not writer.authority.authenticated("private-metadata-v1", data, row[1]):
            raise PipelineError("inauthentic-private-metadata")
        envelope = strict_json(data)
        metadata = envelope.get("metadata", {})
        if (metadata.get("document_id") != denial["document_id"]
                or metadata.get("resource_id") != denial["resource_id"]
                or metadata.get("part_count") != len(parts)):
            continue
        part = metadata.get("part")
        if type(part) is not int or not 1 <= part <= len(parts):
            continue
        # The pure renderer's local metadata cache grants no archive authority.
        # Avoid writing any candidate bytes or metadata to persistent state.
        with use_metadata(None):
            rendered = _render_encoded(metadata, bodies[part - 1])
        if sha256_bytes(rendered) != envelope.get("rendered_sha256"):
            continue
        stable = {k: v for k, v in metadata.items() if k not in {"part", "previous_part", "next_part"}}
        group = groups.setdefault(sha256_bytes(canonical_json(stable)), {})
        group[part] = rendered
        if len(group) == len(parts):
            candidate = _capsule(denial["resource_id"], tuple(group[i] for i in range(1, len(parts) + 1)))
            if candidate.capture_sha256 == denial["object_sha256"]:
                return candidate
    return None


@metadata_context
def diagnose_rejection(writer, broker, document_id, *, latch_id=None):
    """Authenticate saved bytes internally; return only coordinates and enums.

    Re-rendered rejected candidates can have transient metadata that was never
    published. Prefer the exact rejected capsule when available; otherwise label
    assessment of a saved historical capture explicitly. Neither is approval.
    """
    require_id(document_id)
    if latch_id is not None:
        require_digest(latch_id)
    ledger = RejectionLedger(writer.state, writer.authority)
    with writer.state.transaction() as conn:
        latches = [(key, value) for key, value in ledger._verified(conn)
                   if value["document_id"] == document_id and (latch_id is None or key == latch_id)]
    if len(latches) != 1:
        raise PipelineError("diagnosis-requires-one-rejection-latch")
    key, denial = latches[0]
    writer.state.connection.execute("CREATE TABLE IF NOT EXISTS rejection_diagnoses "
        "(latch_id TEXT PRIMARY KEY, payload BLOB NOT NULL, signature TEXT NOT NULL)")
    writer.state.connection.execute("CREATE TABLE IF NOT EXISTS rejection_diagnosis_registry "
        "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload BLOB NOT NULL, signature TEXT NOT NULL)")
    # A separate deterministic operation guard prevents concurrent sampling.
    # The archive writer lock remains available during model inference.
    with writer.state.job_lock(key[:32]):
        with writer.state.transaction() as conn:
            _registry(conn, writer.authority)
        row = writer.state.connection.execute("SELECT payload,signature FROM rejection_diagnoses WHERE latch_id=?", (key,)).fetchone()
        if row is not None:
            data = bytes(row[0])
            if not writer.authority.authenticated(DOMAIN, data, row[1]):
                raise PipelineError("inauthentic-rejection-diagnosis")
            result = strict_json(data, max_bytes=32768)
            if result.get("latch_id") != key or result.get("document_id") != document_id:
                raise PipelineError("invalid-rejection-diagnosis")
            return dict(result, cached=True)
        writer.read_current()  # Authenticate the current generation as well.
        selected = None
        seen = set()
        for row in writer.state.connection.execute("SELECT envelope FROM generations WHERE acknowledged=1 ORDER BY rowid DESC"):
            envelope = strict_json(bytes(row[0]))
            writer._verify_envelope(envelope)
            selection = envelope["manifest"]["content"].get(document_id)
            if selection is None or selection["revision_id"] in seen:
                continue
            seen.add(selection["revision_id"])
            origin = writer._load_commit_envelope(selection["commit_id"])["manifest"]
            if origin["content"].get(document_id) != selection or selection["resource_id"] != denial["resource_id"]:
                raise PipelineError("diagnosis-history-identity-mismatch")
            parts = writer._read_content(selection)
            writer._check_metadata(origin, document_id, parts)
            capsule = _capsule(selection["resource_id"], parts)
            exact = capsule.capture_sha256 == denial["object_sha256"]
            if selected is None or exact:
                selected = (capsule, selection, exact, parts)
            if exact:
                break
        if selected is None:
            raise PipelineError("diagnosis-saved-capture-unavailable")
        capsule, selection, exact, parts = selected
        recovered = None if exact else _recover_exact_rendering(writer, denial, parts)
        if recovered is not None:
            capsule, exact = recovered, True
        result = {"status": "rejection-diagnosis", "diagnostic_id": new_id(), "latch_id": key,
            "document_id": document_id, "resource_id": denial["resource_id"],
            "original_object_sha256": denial["object_sha256"],
            "diagnosed_object_sha256": capsule.capture_sha256,
            "body_sha256": selection["body_sha256"], "commit_id": selection["commit_id"],
            "scope": "exact-rejected-object" if exact else "authenticated-historical-capture",
            "exact_render_reconstructed": recovered is not None,
            "original_rationale": "grounded" if denial.get("rejection_evidence") else "unavailable",
            "policy_binding_sha256": broker.binding_hash("capable"), "checked_at": int(time.time()),
            "publication_authorized": False, "flag_cleared": False,
            "assessment": "inconclusive", "diagnostic_state": "started", "detail": {}}
        # Reserve the single diagnosis durably before inference. A killed process
        # leaves a signed inconclusive result rather than enabling another sample.
        data = canonical_json(result)
        with writer.state.transaction() as conn:
            keys = _registry(conn, writer.authority)
            conn.execute("INSERT INTO rejection_diagnoses VALUES(?,?,?)", (key, data, writer.authority.sign(DOMAIN, data)))
            _write_registry(conn, writer.authority, keys + [key])
        try:
            broker.review_document(capsule, representation="retained-document")
            result.update(assessment="no-supported-finding", detail={})
        except ReviewError as error:
            detail = error_diagnostic(error)
            grounded = error.code == ReviewCode.REVIEW_REJECTED and bool(detail.get("rejection_evidence"))
            result.update(assessment="supported-finding" if grounded else "inconclusive", detail=detail)
        # Only the sanitized result persists. No model quote, response or source
        # payload is stored here, even on operational failure.
        result["detail"] = safe_diagnostic(result["detail"])
        result["diagnostic_state"] = "complete"
        data = canonical_json(result)
        with writer.state.transaction() as conn:
            _registry(conn, writer.authority)
            conn.execute("UPDATE rejection_diagnoses SET payload=?,signature=? WHERE latch_id=?", (data, writer.authority.sign(DOMAIN, data), key))
        return dict(result, cached=False)
