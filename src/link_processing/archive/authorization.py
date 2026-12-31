"""Authentic validator authorizations, separate from all model decisions."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import hmac
import os
from typing import Any

from link_processing.contracts import AuthorizedBundle, AuthenticatedApproval, PipelineError, canonical_json, strict_json
from link_processing.state import StateStore, require_digest, require_id


def filename(file: Any) -> str:
    require_id(file.document_id)
    require_id(file.capture_id)
    require_id(file.kind)
    if file.role == "markdown":
        if type(file.part) is not int or not 1 <= file.part <= 10000 or file.extension != "md":
            raise PipelineError("invalid-markdown-role")
        return f"{file.document_id}-{file.kind}-part{file.part}.md"
    if file.role == "attachment":
        if type(file.attachment_index) is not int or not 1 <= file.attachment_index <= 1000 or file.extension not in {"pdf", "pptx", "png", "jpg", "jpeg", "webp", "gif", "mp4", "webm"}:
            raise PipelineError("invalid-attachment-role")
        return f"attachment-{file.attachment_index}.{file.extension}"
    raise PipelineError("invalid-file-role")


def bundle_descriptor(bundle: AuthorizedBundle) -> dict[str, Any]:
    require_id(bundle.bundle_id)
    for identifier in (bundle.expected_generation, bundle.expected_interest_revision):
        if identifier is not None:
            require_id(identifier)
    if not isinstance(bundle.policy_bindings, dict) or not bundle.policy_bindings or any(not isinstance(k, str) or not isinstance(v, str) or len(k) > 80 or len(v) > 200 for k, v in bundle.policy_bindings.items()):
        raise PipelineError("invalid-policy-bindings")
    if not isinstance(bundle.graph_manifest, bytes) or not isinstance(bundle.files, tuple):
        raise PipelineError("invalid-bundle")
    files = []
    names = set()
    for file in bundle.files:
        name = filename(file)
        key = (file.role, file.document_id, file.capture_id if file.role == "attachment" else "", name)
        if key in names or type(file.size) is not int or file.size < 0:
            raise PipelineError("invalid-bundle-file")
        names.add(key)
        files.append({"role": file.role, "sha256": require_digest(file.sha256), "size": file.size,
                      "document_id": file.document_id, "capture_id": file.capture_id, "kind": file.kind,
                      "part": file.part, "attachment_index": file.attachment_index,
                      "extension": file.extension, "name": name, "object_id": file.object_handle.name})
    if bundle.interest_snapshot is not None and not isinstance(bundle.interest_snapshot, bytes):
        raise PipelineError("invalid-interest-snapshot")
    if bundle.aggregate_review_digest is not None:
        require_digest(bundle.aggregate_review_digest)
    return {"schema_version": 1, "bundle_id": bundle.bundle_id, "expected_generation": bundle.expected_generation,
            "policy_bindings": bundle.policy_bindings, "files": files,
            "graph_sha256": hashlib.sha256(bundle.graph_manifest).hexdigest(),
            "interest_sha256": hashlib.sha256(bundle.interest_snapshot).hexdigest() if bundle.interest_snapshot is not None else None,
            "expected_interest_revision": bundle.expected_interest_revision,
            "aggregate_review_digest": bundle.aggregate_review_digest}


def descriptor_hash(bundle: AuthorizedBundle) -> str:
    return hashlib.sha256(canonical_json(bundle_descriptor(bundle))).hexdigest()


class ApprovalAuthority:
    """Private-key authority called only by the installed terminal validator.

    ``authorize`` is not a source-facing or model-facing interface. Callers must
    first complete full logical semantic review, exact fidelity/frontmatter/media
    checks and graph validation. No imported frontmatter or model verdict is an
    authorization. The writer independently requires this private ledger entry.
    """
    def __init__(self, state: StateStore, *, test_mode: bool = False):
        self.state = state
        self.test_mode = test_mode
        with state.writer_lock():
            try:
                fd = state._open_private("approval.key", create=False)
            except FileNotFoundError:
                fd = state._open_private("approval.key", create=True)
                if os.fstat(fd).st_size == 0:
                    os.write(fd, os.urandom(32))
                    os.fsync(fd)
                    os.fsync(state._dir_fd)
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                self._key = os.read(fd, 33)
            finally:
                os.close(fd)
        if len(self._key) != 32:
            raise PipelineError("invalid-approval-key")

    def sign(self, domain: str, payload: bytes) -> str:
        return hmac.new(self._key, domain.encode("ascii") + b"\x00" + payload, hashlib.sha256).hexdigest()

    def authenticated(self, domain: str, payload: bytes, signature: str) -> bool:
        return isinstance(signature, str) and hmac.compare_digest(self.sign(domain, payload), signature)

    def authorize(self, bundle: AuthorizedBundle, *, final_review_digest: str,
                  full_list_review_digest: str | None = None, test_only: bool = False) -> AuthenticatedApproval:
        require_digest(final_review_digest)
        if test_only and not self.test_mode:
            raise PipelineError("test-authorization-forbidden")
        if bundle.interest_snapshot is not None:
            # Full-list review binds the exact assembled bytes, never entry windows.
            snapshot_digest = hashlib.sha256(bundle.interest_snapshot).hexdigest()
            if full_list_review_digest != snapshot_digest or bundle.aggregate_review_digest != snapshot_digest:
                raise PipelineError("whole-list-review-required")
        elif full_list_review_digest is not None or bundle.aggregate_review_digest is not None:
            raise PipelineError("unexpected-list-review")
        digest = descriptor_hash(bundle)
        payload = canonical_json({"bundle_sha256": digest, "final_review_digest": final_review_digest, "test_only": test_only})
        signature = self.sign("terminal-approval-v1", payload)
        with self.state.transaction() as conn:
            row = conn.execute("SELECT payload,signature,revoked FROM approvals WHERE id=?", (digest,)).fetchone()
            if row is not None and (bytes(row[0]) != payload or row[1] != signature or row[2]):
                raise PipelineError("approval-ledger-conflict")
            conn.execute("INSERT OR IGNORE INTO approvals(id,bundle_sha256,payload,signature) VALUES(?,?,?,?)", (digest, digest, payload, signature))
        return AuthenticatedApproval(digest, final_review_digest, signature, test_only)

    def verify(self, bundle: AuthorizedBundle, approval: AuthenticatedApproval) -> None:
        if not isinstance(approval, AuthenticatedApproval) or descriptor_hash(bundle) != approval.bundle_sha256 or (approval.test_only and not self.test_mode):
            raise PipelineError("invalid-approval")
        payload = canonical_json({"bundle_sha256": approval.bundle_sha256, "final_review_digest": approval.final_review_digest, "test_only": approval.test_only})
        row = self.state.connection.execute("SELECT payload,signature,revoked FROM approvals WHERE id=?", (approval.bundle_sha256,)).fetchone()
        if row is None or row[2] or bytes(row[0]) != payload or row[1] != approval.signature or not self.authenticated("terminal-approval-v1", payload, approval.signature):
            raise PipelineError("inauthentic-approval")

    def revoke(self, bundle_sha256: str) -> None:
        with self.state.transaction() as conn:
            conn.execute("UPDATE approvals SET revoked=1 WHERE id=?", (require_digest(bundle_sha256),))
