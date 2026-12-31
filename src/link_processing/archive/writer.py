"""Durable, authenticated generation activation over immutable archive artifacts.

Managed readers must use ``read_current``. Directory enumeration and the stable
human projection can briefly show prepared objects or a complete older list.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import stat
import re
from typing import Any, Callable

from link_processing.contracts import AuthorizedBundle, AuthenticatedApproval, PipelineError, canonical_json, strict_json
from link_processing.state import StateStore, require_id
from .authorization import ApprovalAuthority, bundle_descriptor, descriptor_hash, filename
from .fidelity import reconstruct_parts
from .verification_cache import verification_cache, current_cache
from .fs import Directory, child_dir, open_directory, read_file, remove_tree, rename_exclusive, replace_fixed, write_exclusive
from .interests import PROJECTION_NAME
from .objects import ObjectStore
from .metadata import MetadataStore, metadata_context
from .provenance import metadata_relations
from .quarantine import QuarantinePermit, validate_quarantine_change, verify_quarantine_permit
from .composition import BatchQuarantinePermit, validate_batch_detachment, verify_batch_quarantine
from .composition import MetadataMigrationPermit, verify_metadata_migration
from .organization import OwnerOrganizationPermit, verify_organization, check_survivors, validate_url_only_entry
from .duplicates import DuplicateMergePermit, verify_merge, check_merge
from .review_followups import ReviewFollowupsPermit, verify_followups, check_followups
from .manual_review import ManualReviewQueue
from .rejections import RejectionLedger
from .relations import validate_graph, validate_graph_change
from .render import parse_document, validate_inert_markdown
from .text_encoding import restore_representation


@dataclass(frozen=True)
class GenerationBase:
    generation_id: str | None
    interest_revision: str | None
    graph_manifest: bytes | None


@dataclass(frozen=True)
class CommitReceipt:
    commit_id: str
    generation_id: str
    document_ids: tuple[str, ...]
    paths: tuple[str, ...]
    file_count: int
    attachment_count: int
    interest_entry_count: int
    limitations: tuple[str, ...] = ("untrusted-output", "raw-filesystem-not-transactional")


class ArchiveWriter:
    def __init__(self, state: StateStore, documents_root: str | Path, media_root: str | Path,
                 *, authority: ApprovalAuthority | None = None, object_store: ObjectStore | None = None,
                 test_mode: bool = False, fault: Callable[[str], None] | None = None):
        self.state = state
        self.authority = authority or ApprovalAuthority(state, test_mode=test_mode)
        self.metadata_store = MetadataStore(state, self.authority)
        self.objects = object_store or ObjectStore(state)
        self._owns_objects = object_store is None
        self._fault = fault or (lambda _: None)
        docs, media = Path(documents_root).absolute(), Path(media_root).absolute()
        if docs.name != "documents" or media.name != "media" or docs.parent != media.parent:
            raise PipelineError("invalid-installed-output-roots")
        if state._path == docs.parent or docs.parent in state._path.parents:
            raise PipelineError("private-state-in-project")
        parent = open_directory(docs.parent)
        try:
            for name in ("documents", "media"):
                fd = child_dir(parent, name, create=True)
                os.close(fd)
        finally:
            os.close(parent)
        self.documents, self.media = Directory(docs), Directory(media)
        self._generation_fd = child_dir(state._dir_fd, "generations", create=True)

    def _event(self, name: str) -> None:
        self._fault(name)

    def _validate_roots(self) -> None:
        self.documents.validate()
        self.media.validate()

    def _envelope(self, bundle: AuthorizedBundle, approval: AuthenticatedApproval, graph: dict[str, Any],
                  quarantine_permit: QuarantinePermit | None = None,
                  batch_quarantine_permit: BatchQuarantinePermit | None = None,
                  metadata_migration_permit: MetadataMigrationPermit | None = None,
                  organization_permit: OwnerOrganizationPermit | None = None,
                  duplicate_merge_permit: DuplicateMergePermit | None = None,
                  review_followups_permit: ReviewFollowupsPermit | None = None) -> dict[str, Any]:
        payload = {"schema_version": 1, "manifest": graph, "descriptor": bundle_descriptor(bundle), "approval": asdict(approval)}
        if quarantine_permit is not None:
            payload["quarantine_permit"] = asdict(quarantine_permit)
        if batch_quarantine_permit is not None:
            payload["batch_quarantine_permit"] = asdict(batch_quarantine_permit)
        if metadata_migration_permit is not None:
            payload["metadata_migration_permit"] = asdict(metadata_migration_permit)
        if organization_permit is not None:
            payload["organization_permit"] = asdict(organization_permit)
        if duplicate_merge_permit is not None:
            payload["duplicate_merge_permit"] = asdict(duplicate_merge_permit)
        if review_followups_permit is not None:
            payload["review_followups_permit"] = asdict(review_followups_permit)
        return dict(payload, signature=self.authority.sign("graph-generation-v1", canonical_json(payload)))

    def _verify_envelope(self, envelope: Any) -> dict[str, Any]:
        fields = {"schema_version", "manifest", "descriptor", "approval", "signature"}
        if not isinstance(envelope, dict) or set(envelope) not in (fields, fields | {"quarantine_permit"}, fields | {"batch_quarantine_permit"}, fields | {"metadata_migration_permit"}, fields | {"organization_permit"}, fields | {"duplicate_merge_permit"}, fields | {"review_followups_permit"}) or envelope["schema_version"] != 1:
            raise PipelineError("invalid-active-generation")
        payload = {key: value for key, value in envelope.items() if key != "signature"}
        if not self.authority.authenticated("graph-generation-v1", canonical_json(payload), envelope["signature"]):
            raise PipelineError("inauthentic-active-generation")
        graph = validate_graph(canonical_json(envelope["manifest"]))
        descriptor, approval = envelope["descriptor"], envelope["approval"]
        if not isinstance(approval, dict) or set(approval) != {"bundle_sha256", "final_review_digest", "signature", "test_only"}:
            raise PipelineError("invalid-active-approval")
        digest = hashlib.sha256(canonical_json(descriptor)).hexdigest()
        if digest != approval["bundle_sha256"] or descriptor.get("graph_sha256") != hashlib.sha256(canonical_json(graph)).hexdigest() or (approval["test_only"] and not self.authority.test_mode):
            raise PipelineError("generation-authorization-mismatch")
        if "quarantine_permit" in envelope:
            try:
                permit = QuarantinePermit(**envelope["quarantine_permit"])
            except (TypeError, ValueError):
                raise PipelineError("invalid-quarantine-permit") from None
            verify_quarantine_permit(self.authority, permit, bundle_sha256=digest, graph=graph)
        if "batch_quarantine_permit" in envelope:
            try:
                permit = BatchQuarantinePermit(**envelope["batch_quarantine_permit"])
            except (TypeError, ValueError):
                raise PipelineError("invalid-batch-quarantine-permit") from None
            verify_batch_quarantine(self.authority, permit, bundle_sha256=digest, graph=graph)
        if "metadata_migration_permit" in envelope:
            try:
                permit = MetadataMigrationPermit(**envelope["metadata_migration_permit"])
            except (TypeError, ValueError):
                raise PipelineError("invalid-metadata-migration-permit") from None
            verify_metadata_migration(self.authority, permit, bundle_sha256=digest, graph=graph)
        if "organization_permit" in envelope:
            try:
                permit = OwnerOrganizationPermit(**envelope["organization_permit"])
            except (TypeError, ValueError):
                raise PipelineError("invalid-organization-permit") from None
            verify_organization(self.authority, permit, bundle_sha256=digest, graph=graph)
        if "duplicate_merge_permit" in envelope:
            try:
                permit = DuplicateMergePermit(**envelope["duplicate_merge_permit"])
            except (TypeError, ValueError):
                raise PipelineError("invalid-duplicate-merge-permit") from None
            verify_merge(self.authority, permit, bundle_sha256=digest, graph=graph)
        if "review_followups_permit" in envelope:
            try:
                permit = ReviewFollowupsPermit(**envelope["review_followups_permit"])
            except (TypeError, ValueError):
                raise PipelineError("invalid-review-followups-permit") from None
            verify_followups(self.authority, permit, bundle_sha256=digest, graph=graph)
        approval_payload = canonical_json({key: approval[key] for key in ("bundle_sha256", "final_review_digest", "test_only")})
        row = self.state.connection.execute("SELECT payload,signature,revoked FROM approvals WHERE id=?", (digest,)).fetchone()
        if row is None or row[2] or bytes(row[0]) != approval_payload or row[1] != approval["signature"] or not self.authority.authenticated("terminal-approval-v1", approval_payload, approval["signature"]):
            raise PipelineError("inauthentic-generation-approval")
        row = self.state.connection.execute("SELECT envelope FROM generations WHERE id=?", (graph["generation_id"],)).fetchone()
        if row is None or bytes(row[0]) != canonical_json(envelope):
            raise PipelineError("unknown-active-generation")
        return graph

    def _active(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        try:
            os.stat("active-generation.json", dir_fd=self.state._dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None, None
        envelope = strict_json(read_file(self.state._dir_fd, "active-generation.json"))
        return envelope, self._verify_envelope(envelope)

    def _load_commit_envelope(self, commit_id: str) -> dict[str, Any]:
        commit_id = require_id(commit_id)
        cache = current_cache(self)
        if cache is not None and commit_id in cache.get("envelopes", {}):
            return cache["envelopes"][commit_id]
        row = self.state.connection.execute("SELECT envelope FROM generations WHERE commit_id=?", (require_id(commit_id),)).fetchone()
        if row is None:
            raise PipelineError("unapproved-retained-selection")
        envelope = strict_json(bytes(row[0]))
        self._verify_envelope(envelope)
        if cache is not None:
            cache.setdefault("envelopes", {})[commit_id] = envelope
        return envelope

    def _read_content(self, selection: dict[str, Any]) -> tuple[bytes, ...]:
        commit_fd = child_dir(self.documents.fd, selection["commit_id"])
        try:
            return tuple(read_file(commit_fd, file["name"], expected_digest=file["sha256"]) for file in selection["files"])
        finally:
            os.close(commit_fd)

    def _snapshot(self, selection: dict[str, Any]) -> bytes:
        commit_fd = child_dir(self.documents.fd, selection["commit_id"])
        try:
            return read_file(commit_fd, "interest-snapshot.md", expected_digest=selection["snapshot_sha256"])
        finally:
            os.close(commit_fd)

    def _check_metadata(self, graph: dict[str, Any], document_id: str, parts: tuple[bytes, ...]) -> None:
        metadata, body = reconstruct_parts(parts)
        if metadata.get("schema_version") != 2 or metadata.get("document_id") != document_id or hashlib.sha256(body).hexdigest() != graph["content"][document_id]["body_sha256"]:
            raise PipelineError("current-content-fidelity-mismatch")
        safety = metadata.get("safety", {})
        if not isinstance(safety, dict) or safety.get("content_trust") != "untrusted" or safety.get("status") not in {"reviewed", "redacted"}:
            raise PipelineError("missing-untrusted-output-status")
        endpoints = [(identifier, endpoint) for identifier, endpoint in graph["endpoints"].items() if endpoint["kind"] == "content" and endpoint["document_id"] == document_id]
        if len(endpoints) != 1:
            raise PipelineError("ambiguous-content-representation")
        identifier, endpoint = endpoints[0]
        for field, value in metadata_relations(graph, identifier).items():
            if metadata.get(field) != value:
                raise PipelineError("current-graph-metadata-mismatch")
        if metadata.get("revision_id") != graph["content"][document_id]["revision_id"]:
            raise PipelineError("current-revision-mismatch")

    def _attachment_refs(self, document_id: str, metadata: dict[str, Any]) -> list[dict[str, Any]]:
        refs = metadata.get("attachments", [])
        if not isinstance(refs, list):
            raise PipelineError("invalid-attachment-metadata")
        paths = set()
        for ref in refs:
            if not isinstance(ref, dict) or ref.get("trust") != "untrusted" or ref.get("inspection") != "deferred" or not isinstance(ref.get("path"), str):
                raise PipelineError("invalid-attachment-metadata")
            match = re.fullmatch(r"\.\./\.\./media/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)/(attachment-[0-9]+\.(?:pdf|pptx|png|jpg|jpeg|webp|gif|mp4|webm))", ref["path"])
            if match is None or match[1] != document_id or ref["path"] in paths:
                raise PipelineError("invalid-attachment-link")
            paths.add(ref["path"])
            if type(ref.get("size")) is not int or ref["size"] < 0:
                raise PipelineError("invalid-attachment-metadata")
        return refs

    def _verify_attachment_ref(self, document_id: str, ref: dict[str, Any]) -> None:
        _, _, _, document, capture, name = ref["path"].split("/")
        cache = current_cache(self)
        index = cache.get("attachment_origins") if cache is not None else None
        if index is None:
            index = {}
            # Index fixed identities once, authenticating the matching origin
            # before using it. Do not retain historical bodies or parsed graphs.
            for row in self.state.connection.execute("SELECT commit_id,envelope FROM generations"):
                envelope = strict_json(bytes(row["envelope"]))
                for file in envelope.get("descriptor", {}).get("files", []):
                    if file.get("role") == "attachment":
                        key = tuple(file.get(field) for field in ("document_id", "capture_id", "name", "sha256", "size"))
                        index.setdefault(key, row["commit_id"])
            if cache is not None:
                cache["attachment_origins"] = index
        key = (document, capture, name, ref.get("sha256"), ref["size"])
        origin = index.get(key)
        if origin is None:
            raise PipelineError("unapproved-attachment-reference")
        envelope = self._load_commit_envelope(origin)
        if not any(file.get("role") == "attachment" and tuple(file.get(field) for field in
                ("document_id", "capture_id", "name", "sha256", "size")) == key
                for file in envelope["descriptor"]["files"]):
            raise PipelineError("unapproved-attachment-reference")
        document_fd = child_dir(self.media.fd, document)
        try:
            capture_fd = child_dir(document_fd, capture)
            try:
                read_file(capture_fd, name, expected_digest=ref["sha256"], max_bytes=ref["size"])
            finally:
                os.close(capture_fd)
        finally:
            os.close(document_fd)

    def _check_interest(self, graph: dict[str, Any], snapshot: bytes) -> None:
        metadata, _ = validate_inert_markdown(snapshot)
        selection = graph["interest"]
        if selection is None or metadata.get("schema_version") != 2 or metadata.get("kind") != "interest-index" or metadata.get("document_id") != "links-to-review" or metadata.get("revision_id") != selection["revision_id"]:
            raise PipelineError("interest-snapshot-metadata-mismatch")
        entries = metadata.get("entries")
        if not isinstance(entries, list) or [entry.get("entry_id") for entry in entries] != selection["entry_ids"]:
            raise PipelineError("interest-entry-set-mismatch")
        for entry in entries:
            endpoints = [(identifier, endpoint) for identifier, endpoint in graph["endpoints"].items() if endpoint["kind"] == "interest" and endpoint["entry_id"] == entry["entry_id"]]
            if len(endpoints) != 1:
                raise PipelineError("ambiguous-interest-representation")
            identifier, endpoint = endpoints[0]
            validate_url_only_entry(self.state, self.authority, identifier, endpoint, entry, graph)
            if entry.get("resource_id") != endpoint["resource_id"]:
                raise PipelineError("interest-resource-mismatch")
            for field, value in metadata_relations(graph, identifier).items():
                if entry.get(field) != value:
                    raise PipelineError("interest-graph-metadata-mismatch")
            if "observation_ids" in endpoint:
                observations = entry.get("observations", [])
                if [observation.get("observation_id") for observation in observations] != endpoint["observation_ids"]:
                    raise PipelineError("interest-observation-set-mismatch")

    @verification_cache
    def _verify_selected(self, graph: dict[str, Any]) -> None:
        """Verify current and reused immutable objects against authentic ledgers."""
        # Cache only within this one authenticated verification pass. Each
        # subsequent read/commit rechecks ledgers, revocations and file hashes.
        envelopes = {}
        def load_envelope(commit):
            if commit not in envelopes:
                envelopes[commit] = self._load_commit_envelope(commit)
            return envelopes[commit]
        for document_id, selection in graph["content"].items():
            envelope = load_envelope(selection["commit_id"])
            approved = {(file["name"], file["sha256"], file["document_id"]) for file in envelope["descriptor"]["files"] if file["role"] == "markdown"}
            if any((file["name"], file["sha256"], document_id) not in approved for file in selection["files"]):
                raise PipelineError("unapproved-content-selection")
            parts = self._read_content(selection)
            self._check_metadata(graph, document_id, parts)
            metadata, _ = reconstruct_parts(parts)
            for ref in self._attachment_refs(document_id, metadata):
                self._verify_attachment_ref(document_id, ref)
        if graph["interest"] is not None:
            selection = graph["interest"]
            envelope = load_envelope(selection["commit_id"])
            if envelope["descriptor"]["interest_sha256"] != selection["snapshot_sha256"] or envelope["descriptor"]["aggregate_review_digest"] != selection["snapshot_sha256"]:
                raise PipelineError("unreviewed-interest-selection")
            self._check_interest(graph, self._snapshot(selection))
        # Validate every selected commit's approved attachment groups, including old ones.
        selected_commits = {record["commit_id"] for record in graph["content"].values()}
        for commit in selected_commits:
            envelope = load_envelope(commit)
            for file in envelope["descriptor"]["files"]:
                if file["role"] != "attachment":
                    continue
                document_fd = child_dir(self.media.fd, file["document_id"])
                try:
                    capture_fd = child_dir(document_fd, file["capture_id"])
                    try:
                        read_file(capture_fd, file["name"], expected_digest=file["sha256"], max_bytes=file["size"])
                    finally:
                        os.close(capture_fd)
                finally:
                    os.close(document_fd)

    def _repair_projection(self, graph: dict[str, Any]) -> None:
        selection = graph["interest"]
        if selection is None:
            return
        snapshot = self._snapshot(selection)
        try:
            os.stat(PROJECTION_NAME, dir_fd=self.documents.fd, follow_symlinks=False)
        except FileNotFoundError:
            matches = False
        else:
            matches = read_file(self.documents.fd, PROJECTION_NAME) == snapshot
        if matches:
            return
        temporary = "projection-" + graph["generation_id"] + ".tmp"
        try:
            os.stat(temporary, dir_fd=self.documents.fd, follow_symlinks=False)
        except FileNotFoundError:
            write_exclusive(self.documents.fd, temporary, snapshot)
        else:
            if read_file(self.documents.fd, temporary) != snapshot:
                raise PipelineError("projection-staging-mismatch")
        self._event("projection-staged")
        self._validate_roots()
        replace_fixed(self.documents.fd, temporary, PROJECTION_NAME)
        self._event("projection-replaced")

    def _receipt(self, envelope: dict[str, Any]) -> CommitReceipt:
        graph, descriptor = envelope["manifest"], envelope["descriptor"]
        document_ids = tuple(dict.fromkeys(file["document_id"] for file in descriptor["files"] if file["role"] == "markdown"))
        paths = tuple("documents/" + descriptor["bundle_id"] + "/" + file["name"] for file in descriptor["files"] if file["role"] == "markdown")
        if descriptor["interest_sha256"] is not None:
            paths += ("documents/links-to-review.md",)
        return CommitReceipt(descriptor["bundle_id"], graph["generation_id"], document_ids, paths,
                             sum(file["role"] == "markdown" for file in descriptor["files"]),
                             sum(file["role"] == "attachment" for file in descriptor["files"]),
                             len(graph["interest"]["entry_ids"]) if graph["interest"] else 0)

    def _acknowledge(self, envelope: dict[str, Any]) -> CommitReceipt:
        graph, descriptor = envelope["manifest"], envelope["descriptor"]
        receipt = self._receipt(envelope)
        payload = canonical_json(asdict(receipt))
        with self.state.transaction() as conn:
            conn.execute("UPDATE archive_current SET generation_id=?,interest_revision=? WHERE singleton=1", (graph["generation_id"], graph["interest"]["revision_id"] if graph["interest"] else None))
            conn.execute("UPDATE generations SET acknowledged=1 WHERE id=?", (graph["generation_id"],))
            conn.execute("UPDATE intents SET state='committed' WHERE commit_id=?", (descriptor["bundle_id"],))
            conn.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?)", (receipt.commit_id, payload, self.authority.sign("commit-receipt-v1", payload)))
        self._event("bookkeeping-committed")
        return receipt

    def _cleanup_unactivated(self, intent: dict[str, Any]) -> None:
        # Only this intent's new allocated trees are removed. Reused media are absent.
        remove_tree(self.documents.fd, intent["stage_name"])
        remove_tree(self.documents.fd, intent["commit_id"])
        temporary = "active-" + intent["generation_id"] + ".tmp"
        try:
            info = os.stat(temporary, dir_fd=self.state._dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PipelineError("unsafe-activation-staging")
            os.unlink(temporary, dir_fd=self.state._dir_fd)
            os.fsync(self.state._dir_fd)
        for document_id, capture_id, stage_name in intent["media_groups"]:
            try:
                docfd = child_dir(self.media.fd, document_id)
            except PipelineError:
                try:
                    os.stat(document_id, dir_fd=self.media.fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise
            try:
                remove_tree(docfd, stage_name)
                remove_tree(docfd, capture_id)
            finally:
                os.close(docfd)
        try:
            os.unlink(intent["generation_id"] + ".json", dir_fd=self._generation_fd)
            os.fsync(self._generation_fd)
        except FileNotFoundError:
            pass
        with self.state.transaction() as conn:
            conn.execute("UPDATE intents SET state='aborted' WHERE commit_id=?", (intent["commit_id"],))
        self._event("unactivated-cleaned")

    def _reconcile_locked(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        self._validate_roots()
        envelope, graph = self._active()
        for row in self.state.connection.execute("SELECT payload FROM intents WHERE state IN ('prepared','activated') ORDER BY rowid").fetchall():
            intent = strict_json(bytes(row[0]))
            if graph is not None and intent["generation_id"] == graph["generation_id"]:
                self._verify_selected(graph)
                self._repair_projection(graph)
                self._acknowledge(envelope)
            else:
                # An older activated intent must never be rolled back by a later graph.
                selected = self.state.connection.execute("SELECT acknowledged FROM generations WHERE id=?", (intent["generation_id"],)).fetchone()
                if selected is not None and selected[0]:
                    with self.state.transaction() as conn:
                        conn.execute("UPDATE intents SET state='committed' WHERE generation_id=?", (intent["generation_id"],))
                else:
                    self._cleanup_unactivated(intent)
        if graph is not None:
            self._verify_selected(graph)
            self._repair_projection(graph)
            current = self.state.connection.execute("SELECT generation_id FROM archive_current WHERE singleton=1").fetchone()[0]
            if current != graph["generation_id"]:
                self._acknowledge(envelope)
        elif self.state.connection.execute("SELECT generation_id FROM archive_current WHERE singleton=1").fetchone()[0] is not None:
            raise PipelineError("active-generation-missing")
        return envelope, graph

    @metadata_context
    def recover(self) -> None:
        with self.state.writer_lock():
            self._reconcile_locked()

    @metadata_context
    def read_base(self) -> GenerationBase:
        with self.state.writer_lock():
            _, graph = self._reconcile_locked()
            return GenerationBase(graph["generation_id"] if graph else None,
                                  graph["interest"]["revision_id"] if graph and graph["interest"] else None,
                                  canonical_json(graph) if graph else None)

    @metadata_context
    def read_current(self) -> GenerationBase:
        return self.read_base()

    @metadata_context
    def read_interest_for_review(self) -> bytes | None:
        """Private full-list input, intended only for the isolated review boundary."""
        with self.state.writer_lock():
            _, graph = self._reconcile_locked()
            return self._snapshot(graph["interest"]) if graph and graph["interest"] else None

    @metadata_context
    def read_content_for_review(self, document_id: str) -> tuple[bytes, ...]:
        """Authenticated current body/metadata for a fresh isolated revision review."""
        with self.state.writer_lock():
            _, graph = self._reconcile_locked()
            if graph is None or require_id(document_id) not in graph["content"]:
                raise PipelineError("unknown-current-document")
            return self._read_content(graph["content"][document_id])

    @metadata_context
    def read_archive_for_review(self) -> tuple[GenerationBase, dict[str, tuple[bytes, ...]], bytes | None]:
        """Authenticate a complete selection once, then read its hash-bound files.

        Returned payloads remain private review input and must never be printed
        into a tool-enabled coordinator's context.
        """
        with self.state.writer_lock():
            _, graph = self._reconcile_locked()
            if graph is None:
                return GenerationBase(None, None, None), {}, None
            base = GenerationBase(graph["generation_id"],
                graph["interest"]["revision_id"] if graph["interest"] else None, canonical_json(graph))
            parts = {document: self._read_content(selection) for document, selection in graph["content"].items()}
            snapshot = self._snapshot(graph["interest"]) if graph["interest"] else None
            return base, parts, snapshot

    def selection_policy_matches(self, selection: dict[str, Any], bindings: dict[str, str]) -> bool:
        """Authenticate an exact historical selection and compare full policy.

        This reports compatibility only. It neither grants approval nor checks
        current eligibility; the writer's rejection and graph checks still apply.
        No body/metadata bytes are returned.
        """
        if not isinstance(selection, dict) or not isinstance(bindings, dict):
            raise PipelineError("invalid-retained-selection-policy")
        content_fields = {"commit_id", "revision_id", "resource_id", "files", "body_sha256"}
        interest_fields = {"revision_id", "commit_id", "snapshot_sha256", "entry_ids"}
        if set(selection) not in (content_fields, interest_fields):
            raise PipelineError("invalid-retained-selection-policy")
        with self.state.writer_lock():
            envelope = self._load_commit_envelope(selection["commit_id"])
            graph = envelope["manifest"]
            authentic_selection = (selection in graph["content"].values() if set(selection) == content_fields
                                    else selection == graph["interest"])
            if not authentic_selection:
                raise PipelineError("unapproved-retained-selection")
            return envelope["descriptor"]["policy_bindings"] == bindings

    @verification_cache
    def _validate_proposal(self, bundle: AuthorizedBundle, graph: dict[str, Any], base: dict[str, Any] | None,
                           file_bytes: dict[tuple[str, str, str, str], bytes],
                           quarantine_permit: QuarantinePermit | None = None,
                           batch_quarantine_permit: BatchQuarantinePermit | None = None,
                           metadata_migration_permit: MetadataMigrationPermit | None = None,
                  organization_permit: OwnerOrganizationPermit | None = None,
                  duplicate_merge_permit: DuplicateMergePermit | None = None,
                  review_followups_permit: ReviewFollowupsPermit | None = None) -> None:
        if bundle.graph_manifest != canonical_json(graph) or graph["base_generation"] != bundle.expected_generation:
            raise PipelineError("noncanonical-or-mismatched-graph")
        if sum(permit is not None for permit in (quarantine_permit, batch_quarantine_permit, metadata_migration_permit, organization_permit, duplicate_merge_permit, review_followups_permit)) > 1:
            raise PipelineError("conflicting-removal-permits")
        if review_followups_permit is not None:
            if base is None:
                raise PipelineError("review-followups-require-current-generation")
            verify_followups(self.authority, review_followups_permit, bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
            quarantine_urls = None
        elif duplicate_merge_permit is not None:
            if base is None:
                raise PipelineError("duplicate-merge-requires-current-generation")
            verify_merge(self.authority, duplicate_merge_permit, bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
            quarantine_urls = None
        elif organization_permit is not None:
            if base is None:
                raise PipelineError("organization-requires-current-generation")
            verify_organization(self.authority, organization_permit, bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
            quarantine_urls = None
        elif batch_quarantine_permit is not None:
            if base is None:
                raise PipelineError("detachment-requires-current-generation")
            plan = verify_batch_quarantine(self.authority, batch_quarantine_permit,
                                    bundle_sha256=descriptor_hash(bundle), graph=graph,
                                    base=base, commit_id=bundle.bundle_id)
            validate_batch_detachment(base, graph, bundle.bundle_id, batch_quarantine_permit.endpoint_ids)
            queue = ManualReviewQueue(self.state, self.authority, self.documents.path.parent)
            for queue_id, document_id, endpoint_id in zip(batch_quarantine_permit.queue_record_ids,
                                                          plan.document_ids, plan.endpoint_ids):
                entry = queue.verify_record(queue_id)
                endpoint = base["endpoints"][endpoint_id]
                if (entry["status"] != "pending" or entry["document_id"] != document_id
                        or entry["resource_id"] != endpoint["resource_id"]):
                    raise PipelineError("detachment-queue-proof-mismatch")
            quarantine_urls = None
        elif metadata_migration_permit is not None:
            if base is None:
                raise PipelineError("migration-requires-current-generation")
            verify_metadata_migration(self.authority, metadata_migration_permit,
                                      bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
            # The exact-restoration branch is checked against authenticated
            # historical selections again in _check_metadata_migration.
            if metadata_migration_permit.removed_endpoint_ids:
                from .restoration import restoration_base
                validate_batch_detachment(restoration_base(self, base, metadata_migration_permit.restored_from), graph, bundle.bundle_id,
                                          tuple(metadata_migration_permit.removed_endpoint_ids))
            else:
                validate_graph_change(base, graph, bundle.bundle_id)
            quarantine_urls = None
        elif quarantine_permit is None:
            validate_graph_change(base, graph, bundle.bundle_id)
            quarantine_urls = None
        else:
            if base is None:
                raise PipelineError("quarantine-requires-current-generation")
            verify_quarantine_permit(self.authority, quarantine_permit,
                                     bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
            validate_quarantine_change(base, graph, bundle.bundle_id, quarantine_permit.document_id)
            if any(file.role == "attachment" for file in bundle.files):
                raise PipelineError("quarantine-attachment-change")
            quarantine_urls = self._quarantine_source_urls(base, endpoint_ids=set(graph["endpoints"]))
        groups: dict[str, list[Any]] = {}
        for file in bundle.files:
            if file.role == "markdown":
                groups.setdefault(file.document_id, []).append(file)
            elif file.document_id not in graph["content"] or graph["content"][file.document_id]["commit_id"] != bundle.bundle_id:
                raise PipelineError("attachment-without-approved-wrapper")
        for document, selection in graph["content"].items():
            if selection["commit_id"] == bundle.bundle_id:
                parts = sorted(groups.pop(document, []), key=lambda file: file.part)
                expected = [{"name": filename(file), "sha256": file.sha256} for file in parts]
                if not parts or selection["files"] != expected:
                    raise PipelineError("selected-parts-mismatch")
                self._check_metadata(graph, document, tuple(file_bytes[(file.role, file.document_id, file.capture_id, filename(file))] for file in parts))
                metadata, _ = reconstruct_parts(tuple(file_bytes[(file.role, file.document_id, file.capture_id, filename(file))] for file in parts))
                if quarantine_permit is not None:
                    old_metadata, old_body = reconstruct_parts(self._read_content(base["content"][document]))
                    new_metadata, new_body = reconstruct_parts(tuple(file_bytes[(file.role, file.document_id, file.capture_id, filename(file))] for file in parts))
                    old_metadata, _ = restore_representation(old_metadata, old_body.decode("utf-8"))
                    new_metadata, _ = restore_representation(new_metadata, new_body.decode("utf-8"))
                    if self._quarantine_stable_metadata(old_metadata) != self._quarantine_stable_metadata(new_metadata):
                        raise PipelineError("quarantine-source-metadata-change")
                    endpoint_id = next(identifier for identifier, endpoint in graph["endpoints"].items()
                                       if endpoint["kind"] == "content" and endpoint["document_id"] == document)
                    self._check_quarantine_relation_urls(graph, endpoint_id, old_metadata, new_metadata, quarantine_urls)
                refs = self._attachment_refs(document, metadata)
                new_media = [file for file in bundle.files if file.role == "attachment" and file.document_id == document]
                expected_new = {(file.capture_id, filename(file), file.sha256, file.size) for file in new_media}
                observed_new = set()
                for ref in refs:
                    _, _, _, owner, capture, name = ref["path"].split("/")
                    key = (capture, name, ref.get("sha256"), ref["size"])
                    if key in expected_new:
                        observed_new.add(key)
                    else:
                        self._verify_attachment_ref(document, ref)
                if observed_new != expected_new:
                    raise PipelineError("attachment-wrapper-map-mismatch")
            elif base is None or base["content"].get(document) != selection:
                raise PipelineError("unapproved-retained-content")
            elif review_followups_permit is None and self._load_commit_envelope(selection["commit_id"])["descriptor"]["policy_bindings"] != bundle.policy_bindings:
                raise PipelineError("incompatible-retained-policy")
        if groups:
            raise PipelineError("unselected-markdown")
        selection = graph["interest"]
        if bundle.interest_snapshot is not None:
            if selection is None or selection["commit_id"] != bundle.bundle_id or selection["snapshot_sha256"] != hashlib.sha256(bundle.interest_snapshot).hexdigest() or bundle.aggregate_review_digest != selection["snapshot_sha256"]:
                raise PipelineError("interest-authorization-mismatch")
            self._check_interest(graph, bundle.interest_snapshot)
            if base and base["interest"]:
                old_meta, _ = parse_document(self._snapshot(base["interest"]))
                new_meta, _ = parse_document(bundle.interest_snapshot)
                if quarantine_permit is not None:
                    old_meta, old_body = parse_document(self._snapshot(base["interest"]))
                    new_meta, new_body = parse_document(bundle.interest_snapshot)
                    old_meta, _ = restore_representation(old_meta, old_body)
                    new_meta, _ = restore_representation(new_meta, new_body)
                entries = {entry["entry_id"]: entry for entry in new_meta["entries"]}
                for old in old_meta["entries"]:
                    new = entries.get(old["entry_id"])
                    if new is None:
                        raise PipelineError("interest-entry-loss")
                    old_observations = old.get("observations", [])
                    if new.get("observations", [])[:len(old_observations)] != old_observations:
                        raise PipelineError("interest-note-loss")
                    if quarantine_permit is not None and self._quarantine_stable_metadata(old) != self._quarantine_stable_metadata(new):
                        raise PipelineError("quarantine-interest-content-change")
                    if quarantine_permit is not None:
                        identifiers = [identifier for identifier, endpoint in graph["endpoints"].items()
                                       if endpoint["kind"] == "interest" and endpoint["entry_id"] == old["entry_id"]]
                        self._check_quarantine_relation_urls(graph, identifiers[0], old, new, quarantine_urls)
        elif (base["interest"] if base else None) != selection:
            raise PipelineError("unreviewed-interest-update")
        elif selection is not None and self._load_commit_envelope(selection["commit_id"])["descriptor"]["policy_bindings"] != bundle.policy_bindings:
            raise PipelineError("incompatible-retained-policy")
        if organization_permit is not None:
            check_survivors(self, bundle, graph, base, file_bytes, organization_permit)
        if duplicate_merge_permit is not None:
            check_merge(self, bundle, graph, base, file_bytes, duplicate_merge_permit)
        if review_followups_permit is not None:
            check_followups(self, bundle, graph, base, review_followups_permit)
        if metadata_migration_permit is not None:
            self._check_metadata_migration(bundle, graph, base, file_bytes, metadata_migration_permit)

    @staticmethod
    def _body_suffix(data: bytes) -> bytes:
        if not data.startswith(b"---\n"):
            raise PipelineError("invalid-frontmatter")
        marker = data.find(b"\n---\n\n", 4)
        if marker < 0:
            raise PipelineError("invalid-frontmatter")
        return data[marker + 6:]

    def _check_metadata_migration(self, bundle: AuthorizedBundle, graph: dict[str, Any],
                                  base: dict[str, Any] | None,
                                  file_bytes: dict[tuple[str, str, str, str], bytes],
                                  permit: MetadataMigrationPermit) -> None:
        if base is None:
            raise PipelineError("migration-requires-current-generation")
        verify_metadata_migration(self.authority, permit, bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
        from .restoration import restoration_base
        base = restoration_base(self, base, permit.restored_from)
        if any(file.role == "attachment" for file in bundle.files):
            raise PipelineError("invalid-metadata-migration-graph")
        if permit.removed_endpoint_ids:
            plan = validate_batch_detachment(base, graph, bundle.bundle_id, tuple(permit.removed_endpoint_ids))
            if graph["endpoints"] != plan.graph["endpoints"] or graph["root_groups"] != plan.graph["root_groups"]:
                raise PipelineError("invalid-metadata-migration-graph")
            queue = ManualReviewQueue(self.state, self.authority, self.documents.path.parent)
            for endpoint_id, queue_id in zip(permit.removed_endpoint_ids, permit.queue_record_ids):
                endpoint = base["endpoints"][endpoint_id]
                entry = queue.verify_record(queue_id)
                metadata, _ = reconstruct_parts(self._read_content(base["content"][endpoint["document_id"]]))
                candidate_urls = {metadata.get("source_url"), metadata.get("resolved_url"),
                    *(visit.get("url") for visit in metadata.get("visited_urls", []) if isinstance(visit, dict))}
                if (entry["status"] != "pending" or entry["document_id"] not in (None, endpoint["document_id"])
                        or entry["resource_id"] not in (None, endpoint["resource_id"])
                        or entry["url"] not in candidate_urls):
                    raise PipelineError("detachment-queue-proof-mismatch")
        elif (graph["endpoints"] != base["endpoints"] or graph["root_groups"] != base["root_groups"]):
            raise PipelineError("invalid-metadata-migration-graph")
        if set(graph["content"]) != set(base["content"]) - {
                base["endpoints"][endpoint]["document_id"] for endpoint in permit.removed_endpoint_ids}:
            raise PipelineError("invalid-metadata-migration-graph")
        from copy import deepcopy
        from types import SimpleNamespace
        from link_processing.operations.publication_dates import _load_checkpoint
        checkpoint_context = SimpleNamespace(state=self.state, authority=self.authority,
            policy_bindings=bundle.policy_bindings, rejections=RejectionLedger(self.state, self.authority),
            settings=SimpleNamespace(project_root=self.documents.path.parent))
        for document, current in graph["content"].items():
            previous = base["content"][document]
            old_bindings = self._load_commit_envelope(previous["commit_id"])["descriptor"]["policy_bindings"]
            # Mechanical maintenance reuses authenticated approval, including
            # exact owner-approved historical restoration. The checks below
            # preserve bodies, provenance and original safety records; a newer
            # reviewer does not imply these bytes were reviewed again.
            if old_bindings.get("transform") != bundle.policy_bindings.get("transform"):
                raise PipelineError("incompatible-migration-policy")
            if (current["commit_id"] != bundle.bundle_id or current["resource_id"] != previous["resource_id"]
                    or current["body_sha256"] != previous["body_sha256"]):
                raise PipelineError("migration-selection-change")
            old_parts = self._read_content(previous)
            new_files = sorted((file for file in bundle.files if file.role == "markdown" and file.document_id == document), key=lambda file: file.part)
            new_parts = tuple(file_bytes[(file.role, file.document_id, file.capture_id, filename(file))] for file in new_files)
            if len(new_parts) != len(old_parts) or any(self._body_suffix(old) != self._body_suffix(new) for old, new in zip(old_parts, new_parts)):
                raise PipelineError("migration-body-change")
            if any(part[4:].lstrip().startswith(b"{") for part in new_parts):
                raise PipelineError("migration-non-yaml-frontmatter")
            old_metadata, _ = reconstruct_parts(old_parts)
            new_metadata, _ = reconstruct_parts(new_parts)
            expected = deepcopy(old_metadata)
            expected["revision_id"] = current["revision_id"]
            expected["generation_id"] = graph["generation_id"]
            if permit.removed_endpoint_ids or permit.restored_from:
                from .provenance import metadata_relations
                endpoint_id = next(identifier for identifier, endpoint in graph["endpoints"].items()
                    if endpoint["kind"] == "content" and endpoint["document_id"] == document)
                expected.update(metadata_relations(graph, endpoint_id))
                source_urls = self._quarantine_source_urls(base, endpoint_ids=set(graph["endpoints"]))
                for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                    if field in expected:
                        expected[field] = [source_urls[other] for other in graph["endpoints"][endpoint_id][relation]]
            date = permit.publication_updates.get(document)
            if date is not None:
                observed = _load_checkpoint(checkpoint_context, document, old_metadata, base)
                if observed != date:
                    raise PipelineError("migration-publication-proof-mismatch")
                source = expected.get("source_metadata")
                if not isinstance(source, dict):
                    raise PipelineError("migration-source-metadata-change")
                source["published_at"] = date
            if new_metadata != expected:
                raise PipelineError("migration-source-metadata-change")
            if self._attachment_refs(document, old_metadata) != self._attachment_refs(document, new_metadata):
                raise PipelineError("migration-attachment-change")
        if base["interest"] is None:
            if graph["interest"] is not None or bundle.interest_snapshot is not None:
                raise PipelineError("migration-interest-change")
        else:
            current_interest = graph["interest"]
            old_bindings = self._load_commit_envelope(base["interest"]["commit_id"])["descriptor"]["policy_bindings"]
            if old_bindings.get("transform") != bundle.policy_bindings.get("transform"):
                raise PipelineError("incompatible-migration-policy")
            if current_interest is None or current_interest["commit_id"] != bundle.bundle_id:
                raise PipelineError("migration-interest-change")
            old_snapshot = self._snapshot(base["interest"])
            new_snapshot = bundle.interest_snapshot
            if new_snapshot is None or self._body_suffix(old_snapshot) != self._body_suffix(new_snapshot):
                raise PipelineError("migration-interest-body-change")
            if new_snapshot[4:].lstrip().startswith(b"{"):
                raise PipelineError("migration-non-yaml-frontmatter")
            old_metadata, _ = parse_document(old_snapshot)
            new_metadata, _ = parse_document(new_snapshot)
            expected = deepcopy(old_metadata)
            expected.update(revision_id=current_interest["revision_id"], generation_id=graph["generation_id"])
            if permit.removed_endpoint_ids or permit.restored_from:
                from .provenance import metadata_relations
                entries = {entry["entry_id"]: entry for entry in expected["entries"]}
                source_urls = self._quarantine_source_urls(base, endpoint_ids=set(graph["endpoints"]))
                for endpoint_id, endpoint in graph["endpoints"].items():
                    if endpoint["kind"] != "interest":
                        continue
                    entry = entries[endpoint["entry_id"]]
                    entry.update(metadata_relations(graph, endpoint_id))
                    for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                        if field in entry:
                            entry[field] = [source_urls[other] for other in endpoint[relation]]
            if new_metadata != expected or current_interest["entry_ids"] != base["interest"]["entry_ids"]:
                raise PipelineError("migration-interest-change")

    @staticmethod
    def _quarantine_stable_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
        mechanical = {"revision_id", "generation_id", "part", "part_count", "previous_part", "next_part",
                      "reference_depth", "root_groups", "pending_reference_ids", "parent_document_ids",
                      "parent_interest_entry_ids", "reference_document_ids", "reference_interest_entry_ids",
                      "parent_urls", "reference_urls"}
        return {key: value for key, value in metadata.items() if key not in mechanical}

    def _quarantine_source_urls(self, graph: dict[str, Any], *, endpoint_ids: set[str]) -> dict[str, Any]:
        urls = {}
        for identifier, endpoint in graph["endpoints"].items():
            if identifier in endpoint_ids and endpoint["kind"] == "content":
                metadata, body = reconstruct_parts(self._read_content(graph["content"][endpoint["document_id"]]))
                metadata, _ = restore_representation(metadata, body.decode("utf-8"))
                urls[identifier] = metadata.get("source_url")
        if graph["interest"] is not None:
            metadata, body = parse_document(self._snapshot(graph["interest"]))
            metadata, _ = restore_representation(metadata, body)
            entries = {entry["entry_id"]: entry for entry in metadata["entries"]}
            for identifier, endpoint in graph["endpoints"].items():
                if identifier in endpoint_ids and endpoint["kind"] == "interest":
                    urls[identifier] = entries[endpoint["entry_id"]].get("source_url")
        return urls

    @staticmethod
    def _check_quarantine_relation_urls(graph: dict[str, Any], endpoint_id: str,
                                         old_metadata: dict[str, Any], new_metadata: dict[str, Any],
                                         source_urls: dict[str, Any]) -> None:
        for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
            if field in old_metadata or field in new_metadata:
                expected = [source_urls[other] for other in graph["endpoints"][endpoint_id][relation]]
                if new_metadata.get(field) != expected:
                    raise PipelineError("quarantine-relation-url-change")

    @metadata_context
    def commit(self, bundle: AuthorizedBundle, approval: AuthenticatedApproval,
               *, quarantine_permit: QuarantinePermit | None = None,
               batch_quarantine_permit: BatchQuarantinePermit | None = None,
               metadata_migration_permit: MetadataMigrationPermit | None = None,
                  organization_permit: OwnerOrganizationPermit | None = None,
                  duplicate_merge_permit: DuplicateMergePermit | None = None,
                  review_followups_permit: ReviewFollowupsPermit | None = None) -> CommitReceipt:
        self.authority.verify(bundle, approval)
        graph = validate_graph(bundle.graph_manifest)
        descriptor = bundle_descriptor(bundle)
        # Fetch exact registered immutable bytes before entering serialized mutation.
        file_bytes = {(file.role, file.document_id, file.capture_id, filename(file)): self.objects.read(file.object_handle, file.sha256, file.size,
                       role=file.role, policy_bindings=bundle.policy_bindings) for file in bundle.files}
        with self.state.writer_lock():
            try:
                _, base = self._reconcile_locked()
                # Repeat-authenticate after reconciliation; revocations cannot be bypassed.
                self.authority.verify(bundle, approval)
                current = base["generation_id"] if base else None
                revision = base["interest"]["revision_id"] if base and base["interest"] else None
                if current != bundle.expected_generation or revision != bundle.expected_interest_revision:
                    raise PipelineError("stale-generation")
                if self.state.connection.execute("SELECT 1 FROM intents WHERE commit_id=?", (bundle.bundle_id,)).fetchone():
                    raise PipelineError("commit-id-already-used")
                # Live denial insertion shares this lock. Authentic historic or
                # freshly issued approvals cannot clear a known content rejection.
                # Owner-directed quarantine passes only when its target is absent.
                RejectionLedger(self.state, self.authority).assert_update_allowed(graph)
                self._validate_proposal(bundle, graph, base, file_bytes, quarantine_permit, batch_quarantine_permit, metadata_migration_permit, organization_permit, duplicate_merge_permit, review_followups_permit)
                envelope = self._envelope(bundle, approval, graph, quarantine_permit, batch_quarantine_permit, metadata_migration_permit, organization_permit, duplicate_merge_permit, review_followups_permit)
                stage_name = "stage-" + bundle.bundle_id
                media_groups = list(dict.fromkeys((file.document_id, file.capture_id, "stage-" + bundle.bundle_id + "-" + file.capture_id) for file in bundle.files if file.role == "attachment"))
                # Validate no final target exists *before* journaling cleanup ownership.
                for name in (stage_name, bundle.bundle_id):
                    try:
                        os.stat(name, dir_fd=self.documents.fd, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        raise PipelineError("immutable-bundle-conflict")
                for document, capture, temporary in media_groups:
                    docfd = child_dir(self.media.fd, document, create=True)
                    try:
                        for name in (capture, temporary):
                            try:
                                os.stat(name, dir_fd=docfd, follow_symlinks=False)
                            except FileNotFoundError:
                                pass
                            else:
                                raise PipelineError("immutable-media-conflict")
                    finally:
                        os.close(docfd)
                intent = {"schema_version": 1, "commit_id": bundle.bundle_id, "generation_id": graph["generation_id"],
                          "stage_name": stage_name, "media_groups": media_groups,
                          "envelope": envelope, "projection_sha256": descriptor["interest_sha256"]}
                with self.state.transaction() as conn:
                    conn.execute("INSERT INTO intents VALUES(?,?,?,?,?)", (bundle.bundle_id, graph["generation_id"], bundle.expected_generation, canonical_json(intent), "prepared"))
                    conn.execute("INSERT INTO generations VALUES(?,?,?,?,0)", (graph["generation_id"], bundle.bundle_id, descriptor["graph_sha256"], canonical_json(envelope)))
                self._event("intent-durable")
                staging_fd = child_dir(self.documents.fd, stage_name, create=True)
                try:
                    for file in bundle.files:
                        if file.role == "markdown":
                            write_exclusive(staging_fd, filename(file), file_bytes[(file.role, file.document_id, file.capture_id, filename(file))])
                            self._event("markdown-staged")
                    if bundle.interest_snapshot is not None:
                        write_exclusive(staging_fd, "interest-snapshot.md", bundle.interest_snapshot)
                        self._event("interest-staged")
                    write_exclusive(staging_fd, "snapshot-manifest.json", canonical_json(envelope))
                    self._event("bundle-manifest-staged")
                finally:
                    os.close(staging_fd)
                for document, capture, temporary in media_groups:
                    docfd = child_dir(self.media.fd, document)
                    try:
                        media_stage = child_dir(docfd, temporary, create=True)
                        try:
                            for file in bundle.files:
                                if file.role == "attachment" and file.document_id == document and file.capture_id == capture:
                                    write_exclusive(media_stage, filename(file), file_bytes[(file.role, file.document_id, file.capture_id, filename(file))])
                                    self._event("attachment-staged")
                        finally:
                            os.close(media_stage)
                        self._validate_roots()
                        rename_exclusive(docfd, temporary, docfd, capture)
                        self._event("media-promoted")
                    finally:
                        os.close(docfd)
                self._validate_roots()
                rename_exclusive(self.documents.fd, stage_name, self.documents.fd, bundle.bundle_id)
                self._event("bundle-promoted")
                # Every selected part/group exists and hashes correctly before activation.
                self._verify_selected(graph)
                write_exclusive(self._generation_fd, graph["generation_id"] + ".json", canonical_json(envelope))
                self._event("generation-staged")
                active_stage = "active-" + graph["generation_id"] + ".tmp"
                write_exclusive(self.state._dir_fd, active_stage, canonical_json(envelope))
                self._event("activation-staged")
                replace_fixed(self.state._dir_fd, active_stage, "active-generation.json")
                self._event("generation-activated")
                with self.state.transaction() as conn:
                    conn.execute("UPDATE intents SET state='activated' WHERE commit_id=?", (bundle.bundle_id,))
                self._event("activation-recorded")
                self._repair_projection(graph)
                return self._acknowledge(envelope)
            except Exception:
                # A surviving process reconciles before it can prepare or commit again.
                # Recovery failure intentionally supersedes the initial bounded error.
                self._reconcile_locked()
                raise

    @metadata_context
    def authenticated_parent_provenance(self, commit_id: str, document_id: str) -> dict:
        """Private identity-only proof for candidate receipts; never source prose."""
        from .fidelity import reconstruct_parts
        from .text_encoding import restore_representation
        with self.state.writer_lock():
            self._reconcile_locked()
            envelope = self._load_commit_envelope(require_id(commit_id))
            selection = envelope["manifest"]["content"].get(require_id(document_id))
            if selection is None or selection["commit_id"] != commit_id:
                raise PipelineError("candidate-publication-mismatch")
            metadata, body = reconstruct_parts(self._read_content(selection))
            metadata, _ = restore_representation(metadata, body.decode("utf-8"))
            return {"selection": selection, "capture_id": metadata["capture_id"],
                    "source_review_digest": metadata.get("safety", {}).get("source_review_digest"),
                    "policy_bindings": envelope["descriptor"]["policy_bindings"],
                    "generation_id": envelope["manifest"]["generation_id"],
                    "endpoint": envelope["manifest"]["endpoints"][document_id],
                    "root_groups": envelope["manifest"]["root_groups"]}

    @metadata_context
    def authenticated_receipt(self, commit_id: str) -> CommitReceipt:
        with self.state.writer_lock():
            self._reconcile_locked()
            row = self.state.connection.execute("SELECT payload,signature FROM receipts WHERE commit_id=?", (require_id(commit_id),)).fetchone()
            if row is None or not self.authority.authenticated("commit-receipt-v1", bytes(row[0]), row[1]):
                raise PipelineError("inauthentic-commit-receipt")
            data = strict_json(bytes(row[0]))
            for field in ("document_ids", "paths", "limitations"):
                data[field] = tuple(data[field])
            return CommitReceipt(**data)

    def close(self) -> None:
        self.documents.close()
        self.media.close()
        os.close(self._generation_fd)
        if self._owns_objects:
            self.objects.close()
