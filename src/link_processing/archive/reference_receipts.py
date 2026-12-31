"""Private signed authority for historical eligible direct-reference reads.

Graph membership and SQLite URL aliases are never navigation authority. Records
are issued only after publication; readers authenticate exact current parent
capture/body and complete review bindings before returning data-only candidates.
"""
from dataclasses import asdict
from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..collect.url_policy import parse_url
from ..state import new_id, require_id, require_digest


class CandidateReceipts:
    DOMAIN = "eligible-candidate-receipt-v1"

    def __init__(self, state, authority, policy=None):
        from ..collect.reference_policy import ReferencePolicy
        self.state, self.authority = state, authority
        self.policy = policy or ReferencePolicy()
        with state.transaction() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS eligible_candidate_receipts (id TEXT PRIMARY KEY, parent_document TEXT NOT NULL, payload BLOB NOT NULL, signature TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS reference_repair_requests (job_id TEXT PRIMARY KEY, payload BLOB NOT NULL, signature TEXT NOT NULL)")

    def record_repair(self, job, generation, parent, candidates, *, intent="auto"):
        if intent not in {"auto", "content"}:
            raise PipelineError("invalid-repair-intent")
        data = canonical_json({"version": 1, "job_id": job, "generation_id": generation,
            "parent_document": parent, "candidate_receipts": [item["receipt_id"] for item in candidates],
            "target_resources": [item["target_resource"] for item in candidates], "depth": 1, "intent": intent})
        with self.state.transaction() as conn:
            conn.execute("INSERT INTO reference_repair_requests VALUES(?,?,?)", (job, data, self.authority.sign("reference-repair-request-v1", data)))

    def issue(self, writer, graph, parent, capture, decision, root_group, bindings):
        selection = graph["content"].get(parent)
        if not selection:
            return
        publication = writer.authenticated_receipt(selection["commit_id"])
        if publication.generation_id != graph["generation_id"]:
            raise PipelineError("candidate-publication-mismatch")
        proof = writer.authenticated_parent_provenance(selection["commit_id"], parent)
        if (proof["selection"] != selection or proof["capture_id"] != capture.capture_id or
                proof["source_review_digest"] != decision.final_review_digest or proof["policy_bindings"] != bindings):
            raise PipelineError("candidate-publication-mismatch")
        grant = self.state.connection.execute("SELECT job_id FROM roots WHERE root_group_id=? AND resource_id=? AND depth=0", (root_group, capture.resource_id)).fetchone()
        if grant is None:
            raise PipelineError("candidate-root-mismatch")
        if not self.policy.platform(capture.resolved_url):
            return
        allowed = set(decision.link_candidate_ids)
        removed = set(decision.removed_block_ids)
        for candidate in self.policy.candidates(capture, removed):
            if (candidate.candidate_id not in allowed or not candidate.eligible or
                    candidate.purpose != "document" or candidate.block_id in removed or candidate.url == capture.source_url):
                continue
            try:
                url = parse_url(candidate.url, derived=True).url
            except Exception:
                continue
            payload = {"version": 1, "receipt_id": new_id(), "parent_document": parent,
                "parent_resource": capture.resource_id, "capture_id": capture.capture_id,
                "capture_sha256": sha256_bytes(canonical_json(asdict(capture))),
                "body_sha256": selection["body_sha256"], "source_review_digest": decision.final_review_digest,
                "publication_commit": publication.commit_id, "publication_generation": publication.generation_id,
                "root_group": root_group, "root_resource": capture.resource_id, "root_job": grant[0],
                "candidate_id": candidate.candidate_id, "block_id": candidate.block_id,
                "url": url, "target_resource": self.state.resource(url), "depth": 1,
                "purpose": "document", "eligible": True, "bindings": bindings}
            data = canonical_json(payload)
            with self.state.transaction() as conn:
                conn.execute("INSERT INTO eligible_candidate_receipts VALUES(?,?,?,?)", (payload["receipt_id"], parent, data, self.authority.sign(self.DOMAIN, data)))

    def load(self, writer, graph, parent, metadata, bindings, targets=()):
        from .reference_dismissals import ReferenceDismissals
        if not self.policy.platform(metadata.get("resolved_url") or metadata["source_url"]):
            raise PipelineError("reference-policy-excluded")
        selection = graph["content"].get(parent)
        if not selection or not writer.selection_policy_matches(selection, bindings):
            raise PipelineError("candidate-parent-policy-mismatch")
        expected = {"version", "receipt_id", "parent_document", "parent_resource", "capture_id", "capture_sha256", "body_sha256", "source_review_digest", "publication_commit", "publication_generation", "root_group", "root_resource", "root_job", "candidate_id", "block_id", "url", "target_resource", "depth", "purpose", "eligible", "bindings"}
        valid = {}
        # Candidates from one capture share a publication. These authenticated
        # identity proofs are reusable only within this load; every receipt,
        # candidate/root binding and later publication gate still validates.
        publications = {}
        parent_proofs = {}
        dismissed = ReferenceDismissals(self.state, self.authority).targets(parent, selection["resource_id"])
        if set(targets) & dismissed:
            raise PipelineError("reference-owner-dismissed")
        rows = self.state.connection.execute("SELECT payload,signature FROM eligible_candidate_receipts WHERE parent_document=?", (parent,)).fetchall()
        for raw, signature in rows:
            data = bytes(raw)
            if not self.authority.authenticated(self.DOMAIN, data, signature):
                raise PipelineError("inauthentic-candidate-receipt")
            item = strict_json(data)
            if set(item) != expected or canonical_json(item) != data:
                raise PipelineError("invalid-candidate-receipt")
            if (item["version"] != 1 or item["depth"] != 1 or item["eligible"] is not True or item["purpose"] != "document"):
                raise PipelineError("invalid-candidate-receipt")
            for key in ("receipt_id", "parent_document", "parent_resource", "capture_id", "publication_commit", "publication_generation", "root_group", "root_resource", "root_job", "target_resource"):
                require_id(item[key])
            for key in ("capture_sha256", "body_sha256", "source_review_digest"):
                require_digest(item[key])
            if not isinstance(item["candidate_id"], str) or not isinstance(item["block_id"], str) or not item["candidate_id"] or not item["block_id"]:
                raise PipelineError("invalid-candidate-receipt")
            # Historical records for a previous capture are deliberately unusable.
            if (item["capture_id"] != metadata["capture_id"] or item["body_sha256"] != selection["body_sha256"] or
                    item["bindings"] != bindings or item["source_review_digest"] != metadata.get("safety", {}).get("source_review_digest")):
                continue
            if item["parent_document"] != parent or item["parent_resource"] != selection["resource_id"] or item["root_resource"] != selection["resource_id"]:
                raise PipelineError("candidate-parent-mismatch")
            commit = item["publication_commit"]
            if commit not in publications:
                publications[commit] = writer.authenticated_receipt(commit)
            publication = publications[commit]
            if publication.generation_id != item["publication_generation"] or parent not in publication.document_ids:
                raise PipelineError("candidate-publication-mismatch")
            proof_key = (commit, parent)
            if proof_key not in parent_proofs:
                parent_proofs[proof_key] = writer.authenticated_parent_provenance(commit, parent)
            proof = parent_proofs[proof_key]
            if (proof["capture_id"] != item["capture_id"] or proof["selection"]["body_sha256"] != item["body_sha256"] or
                    proof["source_review_digest"] != item["source_review_digest"] or proof["policy_bindings"] != bindings or
                    proof["generation_id"] != item["publication_generation"] or
                    item["root_group"] not in proof["endpoint"]["root_groups"]):
                raise PipelineError("candidate-publication-mismatch")
            grant = self.state.connection.execute("SELECT 1 FROM roots WHERE job_id=? AND root_group_id=? AND resource_id=? AND depth=0", (item["root_job"], item["root_group"], item["root_resource"])).fetchone()
            if grant is None:
                raise PipelineError("candidate-root-mismatch")
            group = graph["root_groups"].get(item["root_group"])
            if not group or group["root_resource_id"] != item["root_resource"] or item["root_group"] not in graph["endpoints"][parent]["root_groups"]:
                raise PipelineError("candidate-root-mismatch")
            url = parse_url(item["url"], derived=True).url
            if url != item["url"] or self.state.resource(url) != item["target_resource"]:
                raise PipelineError("candidate-target-mismatch")
            if targets and item["target_resource"] not in targets:
                continue
            if item["target_resource"] in dismissed:
                continue
            endpoint = graph["endpoints"][parent]
            active = {graph["endpoints"][ref]["resource_id"] for ref in endpoint["references"]}
            if item["target_resource"] in endpoint["pending_references"] or (targets and item["target_resource"] in active):
                valid[item["target_resource"]] = item
        if not valid or (targets and set(targets) != set(valid)):
            raise PipelineError("candidate-receipt-unavailable")
        return tuple(valid.values())
