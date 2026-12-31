"""Signed owner choices to stop pursuing a parent's optional references.

This changes the work queue, not source bytes, navigation grants or safety
decisions. Historical pending edges remain in their immutable generations.
An independently supplied root is unaffected by another parent's dismissal.
"""
from contextlib import nullcontext

from ..contracts import PipelineError, canonical_json, strict_json
from ..state import require_id


class ReferenceDismissals:
    DOMAIN = "owner-reference-dismissal-v1"

    def __init__(self, state, authority):
        self.state, self.authority = state, authority

    def targets(self, parent_document, parent_resource):
        table = self.state.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reference_dismissals'").fetchone()
        if table is None:
            return set()
        targets = set()
        for resource, raw, signature in self.state.connection.execute(
                "SELECT target_resource,payload,signature FROM reference_dismissals "
                "WHERE parent_document=? AND parent_resource=?", (parent_document, parent_resource)):
            payload = bytes(raw)
            decoded = strict_json(payload)
            expected = {"version": 1, "parent_document": parent_document,
                        "parent_resource": parent_resource, "target_resource": resource,
                        "decision": decoded.get("decision")}
            if (not self.authority.authenticated(self.DOMAIN, payload, signature)
                    or expected["decision"] not in {"owner-dismissed", "scope-excluded"}
                    or strict_json(payload) != expected or canonical_json(expected) != payload):
                raise PipelineError("inauthentic-reference-dismissal")
            targets.add(require_id(resource))
        return targets

    def pending(self, parent_document, endpoint):
        dismissed = self.targets(parent_document, endpoint["resource_id"])
        return [resource for resource in endpoint["pending_references"] if resource not in dismissed]

    def dismiss(self, writer, parent_document, resources, *, _connection=None, reason="owner-dismissed"):
        if reason not in {"owner-dismissed", "scope-excluded"}:
            raise PipelineError("invalid-reference-dismissal")
        parent_document = require_id(parent_document)
        resources = tuple(dict.fromkeys(require_id(resource) for resource in resources))
        if not resources:
            raise PipelineError("empty-reference-dismissal")
        base = writer.read_current()
        graph = strict_json(base.graph_manifest) if base.graph_manifest else None
        endpoint = next((entry for entry in graph["endpoints"].values()
                         if entry["kind"] == "content" and entry["document_id"] == parent_document), None) if graph else None
        if not endpoint or endpoint["kind"] != "content":
            raise PipelineError("unknown-current-document")
        if not set(resources) <= set(endpoint["pending_references"]):
            raise PipelineError("reference-not-pending")
        # Authenticate any existing decisions before accepting an idempotent call.
        self.targets(parent_document, endpoint["resource_id"])
        with (self.state.transaction() if _connection is None else nullcontext(_connection)) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS reference_dismissals "
                "(parent_document TEXT NOT NULL, parent_resource TEXT NOT NULL, "
                "target_resource TEXT NOT NULL, payload BLOB NOT NULL, signature TEXT NOT NULL, "
                "PRIMARY KEY(parent_document,parent_resource,target_resource))")
            for resource in resources:
                payload = canonical_json({"version": 1, "parent_document": parent_document,
                    "parent_resource": endpoint["resource_id"], "target_resource": resource,
                    "decision": reason})
                connection.execute("INSERT OR IGNORE INTO reference_dismissals VALUES(?,?,?,?,?)",
                    (parent_document, endpoint["resource_id"], resource, payload,
                     self.authority.sign(self.DOMAIN, payload)))
        return {"status": "references-dismissed", "document_id": parent_document,
                "resource_ids": list(resources), "count": len(resources),
                "generation_id": base.generation_id, "new_requests": False}
