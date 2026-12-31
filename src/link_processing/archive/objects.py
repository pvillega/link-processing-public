"""Supervisor-owned immutable objects, copied only after producer revocation."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import time
from typing import Mapping

from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.state import StateStore, new_id, require_digest
from .fs import child_dir, open_directory, read_file, write_exclusive, remove_tree


@dataclass(frozen=True)
class ObjectHandle:
    object_id: str
    path: Path
    sha256: str
    size: int


@dataclass(frozen=True)
class ProducerCompletion:
    """Trusted launcher attestation, never accepted from worker/source JSON.

    The launcher must establish all four conditions for the entire producer tree.
    This dataclass is not itself a kernel proof; production preflight owns evidence.
    """
    tree_reaped: bool
    writable_grants_revoked: bool
    ipc_closed: bool
    mappings_revoked: bool


class ObjectStore:
    def __init__(self, state: StateStore):
        self.state = state
        self._fd = child_dir(state._dir_fd, "objects", create=True)
        self._path = state._path / "objects"

    def put(self, data: bytes, *, role: str, policy_bindings: Mapping[str, str], job_id: str | None = None) -> ObjectHandle:
        """Register bytes already exclusively held by installed supervisor code."""
        if not isinstance(data, bytes) or role not in {"capture", "capsule", "markdown", "attachment", "graph", "interest"}:
            raise PipelineError("invalid-object-registration")
        identifier = new_id()
        digest = hashlib.sha256(data).hexdigest()
        with self.state.transaction() as conn:
            conn.execute("INSERT INTO objects VALUES(?,?,?,?,?,?)", (identifier, digest, len(data), canonical_json(dict(policy_bindings)), role, int(time.time())))
            if job_id is not None:
                conn.execute("INSERT INTO object_jobs VALUES(?,?)", (identifier, job_id))
        # Register ownership durably before exposing private bytes. A crash at
        # either side of this write leaves an enumerable per-job cleanup record.
        write_exclusive(self._fd, identifier, data)
        return ObjectHandle(identifier, self._path / identifier, digest, len(data))

    def promote(self, source: str | Path, completion: ProducerCompletion, *, role: str,
                policy_bindings: Mapping[str, str], max_bytes: int = 64 * 1024 * 1024) -> ObjectHandle:
        if not isinstance(completion, ProducerCompletion) or not all((completion.tree_reaped, completion.writable_grants_revoked, completion.ipc_closed, completion.mappings_revoked)):
            raise PipelineError("producer-still-writable")
        source = Path(source).absolute()
        parent = open_directory(source.parent)
        try:
            data = read_file(parent, source.name, max_bytes=max_bytes)
        finally:
            os.close(parent)
        return self.put(data, role=role, policy_bindings=policy_bindings)

    def read(self, path: str | Path, digest: str, size: int, *, role: str | None = None,
             policy_bindings: Mapping[str, str] | None = None) -> bytes:
        path = Path(path)
        if path.parent != self._path:
            raise PipelineError("unregistered-object")
        row = self.state.connection.execute("SELECT sha256,size,role,policy_bindings FROM objects WHERE id=?", (path.name,)).fetchone()
        if row is None or row[0] != require_digest(digest) or row[1] != size or (role is not None and row[2] != role):
            raise PipelineError("unregistered-object")
        if policy_bindings is not None and bytes(row[3]) != canonical_json(dict(policy_bindings)):
            raise PipelineError("incompatible-object-policy")
        return read_file(self._fd, path.name, expected_digest=digest, max_bytes=size)

    def discard(self, handles: tuple[ObjectHandle, ...]) -> int:
        """Remove this invocation's staging copies after publication or rejection.

        Never sweep another invocation's registry. Recovery may still own a
        prepared object after a failed reconciliation, so leave those handles
        registered until its durable intent has been reconciled.
        """
        removed = 0
        with self.state.writer_lock():
            retained = set()
            for row in self.state.connection.execute("SELECT payload FROM intents WHERE state IN ('prepared','activated')"):
                intent = strict_json(bytes(row[0]))
                retained.update(file["object_id"] for file in intent["envelope"]["descriptor"]["files"])
            for handle in handles:
                if not isinstance(handle, ObjectHandle) or handle.path.parent != self._path or handle.path.name != handle.object_id:
                    raise PipelineError("unregistered-object")
                if handle.object_id in retained:
                    continue
                row = self.state.connection.execute("SELECT sha256,size FROM objects WHERE id=?", (handle.object_id,)).fetchone()
                if row is None or row[0] != handle.sha256 or row[1] != handle.size:
                    raise PipelineError("unregistered-object")
                try:
                    info = os.stat(handle.object_id, dir_fd=self._fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass  # A crash may precede its registered private write.
                else:
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                        raise PipelineError("unsafe-object-cleanup")
                    # The registry owns this staging pathname. A killed write
                    # may be partial, so a content-hash mismatch must not prevent
                    # deleting these unapproved private bytes after expiration.
                    os.unlink(handle.object_id, dir_fd=self._fd)
                    os.fsync(self._fd)
                with self.state.transaction() as conn:
                    conn.execute("DELETE FROM objects WHERE id=?", (handle.object_id,))
                removed += 1
        return removed

    def cleanup_expired(self, ttl_seconds: int, *, include_unexpired: bool = False, now: int | None = None) -> dict[str, int]:
        """Sweep registered jobs only; skip live jobs and durable recovery owners."""
        if type(ttl_seconds) is not int or ttl_seconds <= 0:
            raise PipelineError("invalid-cleanup-ttl")
        deadline = (int(time.time()) if now is None else now) - ttl_seconds
        counts = {"removed_objects": 0, "removed_quarantines": 0, "live_jobs_skipped": 0}
        jobs = self.state.connection.execute("SELECT j.id,p.quarantine_name FROM jobs j LEFT JOIN job_private p ON p.job_id=j.id WHERE ? OR j.created<=?", (include_unexpired, deadline)).fetchall()
        for job in jobs:
            with self.state.job_lock(job["id"], blocking=False) as acquired:
                if not acquired:
                    counts["live_jobs_skipped"] += 1
                    continue
                rows = self.state.connection.execute("SELECT o.id,o.sha256,o.size FROM objects o JOIN object_jobs owner ON owner.object_id=o.id WHERE owner.job_id=?", (job["id"],)).fetchall()
                handles = tuple(ObjectHandle(row["id"], self._path / row["id"], row["sha256"], row["size"]) for row in rows)
                counts["removed_objects"] += self.discard(handles)
                if job["quarantine_name"] is not None:
                    try:
                        quarantine = child_dir(self.state._dir_fd, "quarantine")
                    except PipelineError:
                        if (self.state._path / "quarantine").exists():
                            raise
                    else:
                        try:
                            remove_tree(quarantine, job["quarantine_name"])
                        finally:
                            os.close(quarantine)
                    with self.state.transaction() as conn:
                        conn.execute("UPDATE job_private SET quarantine_name=NULL WHERE job_id=?", (job["id"],))
                    counts["removed_quarantines"] += 1
        return counts

    def close(self) -> None:
        os.close(self._fd)
