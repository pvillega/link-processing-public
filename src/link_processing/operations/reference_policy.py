"""Metadata-only preview/apply of owner-authorized reference scope exclusions."""
from ..archive.reference_dismissals import ReferenceDismissals
from ..contracts import PipelineError
from .inventory import _inventory


def reconcile_references(writer, policy, *, apply=False, expected_generation=None):
    base, records, _ = _inventory(writer)
    if apply and (not expected_generation or base.generation_id != expected_generation):
        raise PipelineError("reference-policy-generation-mismatch")
    excluded, retained = [], 0
    for record in records:
        if record.kind != "content":
            continue
        targets = record.endpoint["pending_references"]
        if not targets:
            continue
        if policy.platform(record.resolved_url or record.source_url):
            retained += len(targets)
        else:
            excluded.append({"document_id": record.identifier, "source_url": record.source_url,
                             "target_resources": list(targets), "count": len(targets)})
    if apply:
        decisions = ReferenceDismissals(writer.state, writer.authority)
        # One transaction makes the complete owner-selected scope change atomic.
        with writer.state.writer_lock(), writer.state.transaction() as connection:
            if writer.read_current().generation_id != expected_generation:
                raise PipelineError("reference-policy-generation-mismatch")
            for row in excluded:
                decisions.dismiss(writer, row["document_id"], row["target_resources"], _connection=connection, reason="scope-excluded")
    return {"status": "reference-policy-applied" if apply else "reference-policy-preview",
            "generation_id": base.generation_id, "policy": policy.digest,
            "excluded_count": sum(row["count"] for row in excluded),
            "retained_count": retained, "excluded": excluded, "new_requests": False,
            "historical_revisions_preserved": True}
