"""Durable content denials, separate from approvals and operational failures.

Only installed supervisor code may record a terminal document-review rejection.
The exact rejected object is retained as evidence; eligibility is blocked by stable
resource/document identity, so changing its job, model, digest or revision cannot
reroll the verdict. Explicit owner resolutions bind exact existing content and retain every denial.
"""
from __future__ import annotations

import hashlib
import time
from typing import TYPE_CHECKING

from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.diagnostics import safe_diagnostic, safe_rejection_evidence
from link_processing.state import StateStore, require_digest, require_id
from .authorization import ApprovalAuthority
from .relations import validate_graph
from .metadata import use_metadata
from .fidelity import reconstruct_parts
from .text_encoding import restore_representation

if TYPE_CHECKING:
    from .writer import ArchiveWriter


_OWNER_DOMAIN = "content-owner-resolution-v1"
_DOMAIN = "content-rejection-latch-v1"
_REGISTRY_DOMAIN = "content-rejection-registry-v1"
_REPRESENTATIONS = {"rendered-document", "retained-document"}
_STAGES = {"final_review", "fragment_final", "fragment_join"}
_ORIGINS = {"live-final-verdict", "legacy-diagnostic-import"}
_PAYLOAD_FIELDS = {"schema_version", "job_id", "diagnostic_id", "resource_id", "document_id",
                   "review_object", "stage", "object_sha256", "reason_codes", "origin", "at"}


def _identity(payload: dict) -> str:
    fields = {key: payload[key] for key in
              ("resource_id", "document_id", "review_object", "object_sha256")}
    return hashlib.sha256(canonical_json(fields)).hexdigest()


def _validate_payload(data: bytes) -> dict:
    payload = strict_json(data, max_bytes=32768)
    if not isinstance(payload, dict):
        raise PipelineError("invalid-rejection-latch")
    version = payload.get("schema_version")
    if (type(version) is not int or version not in (1, 2)
            or set(payload) != (_PAYLOAD_FIELDS | ({"rejection_evidence"} if version == 2 else set()))):
        raise PipelineError("invalid-rejection-latch")
    for key in ("job_id", "resource_id", "document_id"):
        require_id(payload[key])
    if payload["diagnostic_id"] is not None:
        require_id(payload["diagnostic_id"])
    require_digest(payload["object_sha256"])
    if (payload["review_object"] not in _REPRESENTATIONS or payload["stage"] not in _STAGES
            or payload["origin"] not in _ORIGINS or type(payload["at"]) is not int
            or not 0 <= payload["at"] <= 10**12):
        raise PipelineError("invalid-rejection-latch")
    reasons = payload["reason_codes"]
    if not isinstance(reasons, list) or safe_diagnostic({"reason_codes": reasons}).get("reason_codes") != reasons:
        raise PipelineError("invalid-rejection-latch")
    if version == 2:
        evidence = safe_rejection_evidence(payload["rejection_evidence"])
        if not evidence or {e["code"] for e in evidence} != set(reasons):
            raise PipelineError("invalid-rejection-latch")
    return payload


class RejectionLedger:
    """Signed private latches plus a signed catalog detecting missing rows.

    Legacy diagnostics were not signed at verdict time. Their conservative import
    is explicitly labeled and only adds a denial after matching the authenticated
    current graph; it is never evidence of review approval or a publication path.
    """

    def __init__(self, state: StateStore, authority: ApprovalAuthority):
        if authority.state is not state:
            raise PipelineError("rejection-authority-state-mismatch")
        self.state, self.authority = state, authority
        state.connection.execute("CREATE TABLE IF NOT EXISTS owner_rejection_resolutions "
            "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload BLOB NOT NULL, signature TEXT NOT NULL)")
        with state.transaction() as conn:
            row = conn.execute("SELECT payload FROM rejection_latch_registry WHERE singleton=1").fetchone()
            if row is None:
                if conn.execute("SELECT 1 FROM rejection_latches LIMIT 1").fetchone() is not None:
                    raise PipelineError("rejection-registry-missing")
                self._write_registry(conn, [])

    def _resolutions(self) -> list[dict]:
        row = self.state.connection.execute("SELECT payload,signature FROM owner_rejection_resolutions WHERE singleton=1").fetchone()
        if row is None:
            return []
        data = bytes(row[0])
        if not self.authority.authenticated(_OWNER_DOMAIN, data, row[1]):
            raise PipelineError("inauthentic-owner-resolution")
        payload = strict_json(data)
        if not isinstance(payload, dict) or set(payload) != {"schema_version", "resolutions"} or type(payload["schema_version"]) is not int or payload["schema_version"] != 1 or not isinstance(payload["resolutions"], list) or len(payload["resolutions"]) > 100000:
            raise PipelineError("invalid-owner-resolution")
        for item in payload["resolutions"]:
            if not isinstance(item, dict) or set(item) != {"document_id", "resource_id", "body_sha256", "provenance_sha256", "selection", "generation_id", "latch_ids", "at"}:
                raise PipelineError("invalid-owner-resolution")
            for key in ("document_id", "resource_id", "generation_id"):
                require_id(item[key])
            for key in ("body_sha256", "provenance_sha256"):
                require_digest(item[key])
            if not isinstance(item["latch_ids"], list) or type(item["at"]) is not int:
                raise PipelineError("invalid-owner-resolution")
            for identifier in item["latch_ids"]:
                require_digest(identifier)
        return payload["resolutions"]

    @staticmethod
    def _provenance(metadata: dict) -> str:
        # Restore metadata controls independently of the body encoding manifest.
        if metadata.get("text_encoding"):
            from copy import deepcopy
            metadata = deepcopy(metadata)
            manifest = metadata["text_encoding"]
            manifest["entries"] = [entry for entry in manifest["entries"] if entry["path"] is not None]
            if not manifest["entries"]:
                metadata.pop("text_encoding")
            else:
                # Metadata encoding cannot carry body syntax replacements.
                manifest["version"] = "visible-unicode-v1"
                metadata, _ = restore_representation(metadata, "")
        # This is source-capture identity, not mutable human metadata decoration.
        fields = {key: metadata.get(key) for key in ("capture_id", "source_url", "resolved_url", "kind", "title")}
        fields["source_review_digest"] = metadata.get("safety", {}).get("source_review_digest")
        # Publication dates may be added only through the separate screened
        # date checkpoint flow. All other captured metadata stays bound here.
        source_metadata = metadata.get("source_metadata", {})
        if isinstance(source_metadata, dict):
            source_metadata = {key: value for key, value in source_metadata.items()
                if key not in {"published_at", "publication_date", "published_date", "published_time", "upload_date", "date_published"}}
        fields["source_metadata"] = source_metadata
        return hashlib.sha256(canonical_json(fields)).hexdigest()

    def approve_current(self, writer: ArchiveWriter, document_id: str, expected_generation: str,
                        *, historical_commit: str | None = None) -> dict:
        """Trusted explicit owner action; never reachable from source/model decisions."""
        if writer.state is not self.state or writer.authority is not self.authority:
            raise PipelineError("rejection-writer-authority-mismatch")
        require_id(document_id)
        require_id(expected_generation)
        with self.state.writer_lock(), use_metadata(writer.metadata_store):
            _, graph = writer._reconcile_locked()
            if not graph or graph["generation_id"] != expected_generation:
                raise PipelineError("stale-owner-review-generation")
            if historical_commit is not None:
                require_id(historical_commit)
                graph = writer._load_commit_envelope(historical_commit)["manifest"]
            selection = graph["content"].get(document_id)
            if selection is None or (historical_commit is not None and selection["commit_id"] != historical_commit):
                raise PipelineError("unknown-current-document")
            parts = writer._read_content(selection)
            writer._check_metadata(graph, document_id, parts)
            metadata, body = reconstruct_parts(parts)
            metadata, _ = restore_representation(metadata, body.decode())
            entries = self._verified(self.state.connection)
            latches = [key for key, item in entries if item["document_id"] == document_id and item["resource_id"] == selection["resource_id"]]
            from .manual_review import ManualReviewQueue
            queue = ManualReviewQueue(self.state, self.authority, writer.documents.path.parent)
            pending = [entry for entry in queue.pending_for_url(metadata["source_url"])
                if entry["document_id"] == document_id and entry["resource_id"] == selection["resource_id"]]
            if not latches and not pending and not self.owner_approved(metadata, selection["body_sha256"]):
                raise PipelineError("owner-review-requires-existing-denial")
            resolution = {"document_id": document_id, "resource_id": selection["resource_id"],
                "body_sha256": selection["body_sha256"], "provenance_sha256": self._provenance(metadata),
                "selection": selection, "generation_id": expected_generation, "latch_ids": latches, "at": int(time.time())}
            resolutions = self._resolutions()
            resolutions.append(resolution)
            data = canonical_json({"schema_version": 1, "resolutions": resolutions})
            with self.state.transaction() as conn:
                conn.execute("INSERT INTO owner_rejection_resolutions VALUES(1,?,?) ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload,signature=excluded.signature", (data, self.authority.sign(_OWNER_DOMAIN, data)))
        return {"status": "owner-approved-existing-content", "document_id": document_id,
                "resource_id": selection["resource_id"], "resolved_latch_count": len(latches)}

    def owner_approved(self, metadata: dict, body_sha256: str) -> bool:
        require_digest(body_sha256)
        return any(item["document_id"] == metadata.get("document_id")
            and item["resource_id"] == metadata.get("resource_id")
            and item["body_sha256"] == body_sha256 and item["provenance_sha256"] == self._provenance(metadata)
            for item in self._resolutions())

    def _resolved(self, latch_id: str, payload: dict, graph: dict | None, resolutions: list[dict]) -> bool:
        for item in resolutions:
            if latch_id not in item["latch_ids"] or item["document_id"] != payload["document_id"] or item["resource_id"] != payload["resource_id"]:
                continue
            if graph is None:
                return True
            selection = graph["content"].get(payload["document_id"])
            if not selection or selection["resource_id"] != item["resource_id"] or selection["body_sha256"] != item["body_sha256"]:
                continue
            if selection == item["selection"]:
                return True
            # Newly rendered native YAML has an HMAC envelope for every exact
            # file digest. Its source capture must match the owner's selection.
            matched = True
            for file in selection["files"]:
                row = self.state.connection.execute("SELECT payload,signature FROM metadata_envelopes WHERE rendered_sha256=?", (file["sha256"],)).fetchone()
                if row is None or not self.authority.authenticated("private-metadata-v1", bytes(row[0]), row[1]):
                    matched = False
                    break
                envelope = strict_json(bytes(row[0]))
                metadata = envelope.get("metadata", {})
                if (envelope.get("schema_version") != 1 or envelope.get("rendered_sha256") != file["sha256"]
                        or metadata.get("document_id") != payload["document_id"]
                        or self._provenance(metadata) != item["provenance_sha256"]):
                    matched = False
                    break
            if matched:
                return True
        return False

    def _write_registry(self, conn, identifiers: list[str]) -> None:
        payload = canonical_json({"schema_version": 1, "latch_ids": sorted(identifiers)})
        conn.execute("INSERT INTO rejection_latch_registry VALUES(1,?,?) "
                     "ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload,signature=excluded.signature",
                     (payload, self.authority.sign(_REGISTRY_DOMAIN, payload)))

    def _verified(self, conn) -> list[tuple[str, dict]]:
        catalog = conn.execute("SELECT payload,signature FROM rejection_latch_registry WHERE singleton=1").fetchone()
        if catalog is None or not self.authority.authenticated(_REGISTRY_DOMAIN, bytes(catalog[0]), catalog[1]):
            raise PipelineError("inauthentic-rejection-registry")
        registry = strict_json(bytes(catalog[0]))
        if (not isinstance(registry, dict) or set(registry) != {"schema_version", "latch_ids"}
                or type(registry["schema_version"]) is not int or registry["schema_version"] != 1
                or not isinstance(registry["latch_ids"], list) or len(registry["latch_ids"]) > 100000
                or any(not isinstance(identifier, str) for identifier in registry["latch_ids"])):
            raise PipelineError("invalid-rejection-registry")
        for identifier in registry["latch_ids"]:
            require_digest(identifier)
        if registry["latch_ids"] != sorted(set(registry["latch_ids"])):
            raise PipelineError("invalid-rejection-registry")
        entries = []
        for row in conn.execute("SELECT id,resource_id,document_id,payload,signature FROM rejection_latches ORDER BY id"):
            if not self.authority.authenticated(_DOMAIN, bytes(row["payload"]), row["signature"]):
                raise PipelineError("inauthentic-rejection-latch")
            payload = _validate_payload(bytes(row["payload"]))
            if (_identity(payload) != row["id"] or payload["resource_id"] != row["resource_id"]
                    or payload["document_id"] != row["document_id"]):
                raise PipelineError("rejection-latch-identity-mismatch")
            entries.append((row["id"], payload))
        if [identifier for identifier, _ in entries] != registry["latch_ids"]:
            raise PipelineError("rejection-registry-mismatch")
        return entries

    def _store(self, job_id: str, detail: dict, *, origin: str, diagnostic_id: str | None = None) -> str:
        resource, document = detail["reviewed_resource_id"], detail["reviewed_document_id"]
        payload = {"schema_version": 1, "job_id": require_id(job_id), "diagnostic_id": diagnostic_id,
                   "resource_id": resource, "document_id": document,
                   "review_object": detail["review_object"], "stage": detail["stage"],
                   "object_sha256": detail["reviewed_object_sha256"],
                   "reason_codes": detail["reason_codes"], "origin": origin, "at": int(time.time())}
        if detail.get("rejection_evidence"):
            payload.update(schema_version=2, rejection_evidence=detail["rejection_evidence"])
        data = canonical_json(payload)
        _validate_payload(data)
        identifier = _identity(payload)
        # Serialize the point of denial with activation. The writer checks latches
        # under this same lock; a competing job cannot insert between its check
        # and atomic generation activation.
        with self.state.writer_lock(), self.state.transaction() as conn:
            entries = self._verified(conn)
            row = conn.execute("SELECT resource_id,kind FROM representations WHERE id=?", (document,)).fetchone()
            if row is None or tuple(row) != (resource, "content"):
                raise PipelineError("rejection-document-identity-mismatch")
            if conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
                raise PipelineError("unknown-rejection-job")
            if identifier in {key for key, _ in entries}:
                return identifier
            if len(entries) >= 100000:
                raise PipelineError("rejection-latch-limit")
            conn.execute("INSERT INTO rejection_latches VALUES(?,?,?,?,?)",
                         (identifier, resource, document, data, self.authority.sign(_DOMAIN, data)))
            self._write_registry(conn, [key for key, _ in entries] + [identifier])
        return identifier

    @staticmethod
    def _eligible(code: str, detail: dict) -> bool:
        return (code == "review-rejected" and detail.get("retryable") is False
                and detail.get("reason") == "reviewer-rejected" and detail.get("stage") in _STAGES
                and detail.get("review_object") in _REPRESENTATIONS
                and all(key in detail for key in ("reviewed_resource_id", "reviewed_document_id",
                                                  "reviewed_object_sha256", "reason_codes")))

    def record(self, job_id: str, error: Exception) -> str | None:
        """Record a trusted broker rejection immediately, before cleanup/rethrow."""
        detail = safe_diagnostic(getattr(error, "diagnostic", None))
        if not self._eligible(getattr(error, "code", ""), detail):
            return None
        if (not detail.get("rejection_evidence")
                or {e["code"] for e in detail["rejection_evidence"]} != set(detail["reason_codes"])):
            return None
        return self._store(job_id, detail, origin="live-final-verdict")

    def import_legacy_current(self, writer: ArchiveWriter) -> int:
        """One-way deny-only migration of old private diagnostics; no body output.

        ``writer.read_base`` authenticates the current generation and selections.
        The historical diagnostic itself is not retroactively called a receipt.
        Imported latches remain blocking even if the old diagnostic/job changes.
        """
        if writer.state is not self.state or writer.authority is not self.authority:
            raise PipelineError("rejection-writer-authority-mismatch")
        base = writer.read_base()
        if base.graph_manifest is None:
            return 0
        graph = validate_graph(base.graph_manifest)
        rows = list(self.state.connection.execute(
            "SELECT d.id,d.job_id,d.detail FROM job_diagnostics d JOIN jobs j ON j.id=d.job_id "
            "WHERE d.code='review-rejected' AND j.state='review-rejected' ORDER BY d.at,d.rowid"))
        imported = 0
        for row in rows:
            detail = safe_diagnostic(strict_json(bytes(row["detail"]), max_bytes=16384))
            if not self._eligible("review-rejected", detail) or detail["review_object"] != "retained-document":
                continue
            document = detail["reviewed_document_id"]
            selection = graph["content"].get(document)
            if selection is None or selection["resource_id"] != detail["reviewed_resource_id"]:
                continue
            self._store(row["job_id"], detail, origin="legacy-diagnostic-import", diagnostic_id=row["id"])
            imported += 1
        return imported

    def report(self, graph: dict | None = None, *, resource_ids: tuple[str, ...] = (), limit: int = 100) -> dict:
        """Bounded operational evidence, without URLs, bodies or provider prose."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise PipelineError("invalid-rejection-report-limit")
        resources = {require_id(resource) for resource in resource_ids}
        documents = set()
        if graph is not None:
            graph = validate_graph(canonical_json(graph))
            documents = set(graph["content"])
            # A route change must not turn a denied content resource into an
            # eligible interest pointer. Pending/rejected inventory members are
            # deliberately excluded, so quarantining a leaf keeps its denial
            # evidence without blocking the surviving active graph.
            from .organization import denial_exempt_endpoints
            exempt = denial_exempt_endpoints(self.state, self.authority, graph)
            resources.update(endpoint["resource_id"] for identifier, endpoint in graph["endpoints"].items() if identifier not in exempt)
        with self.state.transaction() as conn:
            entries = self._verified(conn)
        affected = [(key, payload) for key, payload in entries
                    if graph is None or payload["document_id"] in documents or payload["resource_id"] in resources]
        resolutions = self._resolutions()
        resolved = {key for key, payload in affected if self._resolved(key, payload, graph, resolutions)}
        rows = [{"latch_id": key, "status": "owner-approved" if key in resolved else "unresolved", "job_id": payload["job_id"], "diagnostic_id": payload["diagnostic_id"],
                 "resource_id": payload["resource_id"], "document_id": payload["document_id"],
                 "review_object": payload["review_object"], "stage": payload["stage"],
                 "reviewed_object_sha256": payload["object_sha256"], "reason_codes": payload["reason_codes"],
                 "origin": payload["origin"], "retryable": False,
                 "evidence_status": "grounded" if payload.get("rejection_evidence") else "legacy-unavailable",
                 "rejection_evidence": payload.get("rejection_evidence", [])}
                for key, payload in affected[:limit]]
        return {"status": "authenticated-rejection-latches", "rejection_latch_count": len(entries),
                "resolved_latch_count": len(resolved), "unresolved_latch_count": len(affected) - len(resolved),
                "blocked_document_count": len({payload["document_id"] for key, payload in affected if key not in resolved}),
                "latches": rows, "truncated": len(affected) > limit}

    def unresolved_resources(self, graph: dict) -> tuple[str, ...]:
        """Complete fixed-ID set for enforcement; never use a truncated report."""
        graph = validate_graph(canonical_json(graph))
        from .organization import denial_exempt_endpoints
        exempt = denial_exempt_endpoints(self.state, self.authority, graph)
        active = {endpoint["resource_id"] for identifier, endpoint in graph["endpoints"].items() if identifier not in exempt}
        resolutions = self._resolutions()
        with self.state.transaction() as conn:
            entries = self._verified(conn)
        return tuple(sorted({payload["resource_id"] for key, payload in entries
            if (payload["document_id"] in graph["content"] or payload["resource_id"] in active)
            and not self._resolved(key, payload, graph, resolutions)}))

    def assert_update_allowed(self, graph: dict, *, resource_ids: tuple[str, ...] = ()) -> None:
        """Call before archived-body loading, browser access or source inference."""
        report = self.report(graph, resource_ids=resource_ids)
        if report["blocked_document_count"]:
            first = next((item for item in report["latches"] if item["status"] == "unresolved"), None)
            if first is None:
                raise PipelineError("content-rejection-latched")
            raise PipelineError("content-rejection-latched", {
                "reason": "content-rejection-latched", "retryable": False,
                "stage": first["stage"], "review_object": first["review_object"],
                "reviewed_resource_id": first["resource_id"], "reviewed_document_id": first["document_id"],
                "reviewed_object_sha256": first["reviewed_object_sha256"], "reason_codes": first["reason_codes"],
                "rejection_latch_count": report["rejection_latch_count"],
                "blocked_document_count": report["blocked_document_count"]})
