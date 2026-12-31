"""Private durable state; source-bearing observations are stored as opaque bytes.

The installed supervisor is the only caller allowed to allocate or advance state.
SQLite rows do not prove review: reuse also needs an authenticated archive receipt.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid
from collections.abc import Iterator, Mapping


class StateError(RuntimeError):
    """Bounded operational failure, never carrying source text."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")


def new_id() -> str:
    return uuid.uuid4().hex


def require_id(value: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise StateError("invalid-id")
    return value


def require_digest(value: str) -> str:
    if not isinstance(value, str) or not DIGEST_RE.fullmatch(value):
        raise StateError("invalid-digest")
    return value


def canonical_json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


_PROGRESSION = (
    "allocated", "preflight-ok", "input-normalized", "collecting", "captured", "parsed",
    "route-pending", "route-resolved", "review-pending", "reviewed", "rendered-logical",
    "final-semantic-review", "output-constructed", "bundle-authorized", "ready",
    "committing", "committed", "raw-cleaned",
)
_SIDE = frozenset({"needs-input", "needs-route", "needs-label-evidence", "needs-aggregate-capacity",
                   "incomplete", "rate-limited", "review-rejected", "isolation-failed",
                   "operational-failed", "cancelled"})
_NEXT = {a: {b} for a, b in zip(_PROGRESSION, _PROGRESSION[1:])}
_NEXT["route-resolved"].add("label-pending")
_NEXT["ready"].add("previewed")
_NEXT.update({"label-pending": {"label-reviewed"}, "label-reviewed": {"aggregate-pending"},
              "aggregate-pending": {"aggregate-reviewed"}, "aggregate-reviewed": {"rendered-logical"}})


class StateStore:
    """Owner-private SQLite ledger with a cross-process archive writer lock.

    ``private_dir`` is trusted installed configuration, outside the project and its
    output/instruction trees. Test callers can use a separate temporary directory.
    Never supply a source/model-selected path here.
    """

    def __init__(self, private_dir: str | Path, *, project_root: str | Path | None = None):
        self._path = Path(private_dir).absolute()
        if project_root is not None:
            project = Path(project_root).absolute()
            if self._path == project or project in self._path.parents:
                raise StateError("private-state-in-project")
        # Walk every ancestor without following a symlink, including existing roots.
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        try:
            for index, component in enumerate(self._path.parts[1:]):
                last = index == len(self._path.parts[1:]) - 1
                try:
                    child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    if not last:
                        raise StateError("private-state-parent-missing") from None
                    os.mkdir(component, 0o700, dir_fd=fd)
                    os.fsync(fd)
                    child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise StateError("private-state-permissions")
            self._dir_fd = fd
        except BaseException:
            os.close(fd)
            raise
        self._closed = False
        self._held_job_locks: set[str] = set()
        self._lock_fd = self._open_private("writer.lock", create=True)
        dbfd = self._open_private("state.sqlite3", create=True)
        os.close(dbfd)
        self.connection = sqlite3.connect(f"/proc/self/fd/{self._dir_fd}/state.sqlite3", isolation_level=None, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA journal_mode=DELETE")
        self.connection.execute("PRAGMA synchronous=FULL")
        self._schema()

    def _open_private(self, name: str, *, create: bool) -> int:
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
        if create:
            try:
                fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=self._dir_fd)
                os.fsync(self._dir_fd)
            except FileExistsError:
                fd = os.open(name, flags, dir_fd=self._dir_fd)
        else:
            fd = os.open(name, flags, dir_fd=self._dir_fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
            os.close(fd)
            raise StateError("private-file-invalid")
        return fd

    def _schema(self) -> None:
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, state TEXT NOT NULL, previous_state TEXT,
            sequence INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS transitions(job_id TEXT NOT NULL REFERENCES jobs(id), sequence INTEGER NOT NULL,
            from_state TEXT NOT NULL, to_state TEXT NOT NULL, reason TEXT, at INTEGER NOT NULL,
            PRIMARY KEY(job_id,sequence));
        CREATE TABLE IF NOT EXISTS resources(id TEXT PRIMARY KEY, url_key TEXT NOT NULL UNIQUE, platform_key TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS aliases(url_key TEXT PRIMARY KEY, resource_id TEXT NOT NULL REFERENCES resources(id));
        CREATE TABLE IF NOT EXISTS representations(id TEXT PRIMARY KEY, resource_id TEXT NOT NULL REFERENCES resources(id),
            kind TEXT NOT NULL CHECK(kind IN ('content','interest')), UNIQUE(resource_id,kind));
        CREATE TABLE IF NOT EXISTS observations(id TEXT NOT NULL UNIQUE, sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL REFERENCES jobs(id), resource_id TEXT NOT NULL REFERENCES resources(id),
            representation_id TEXT REFERENCES representations(id), intent TEXT NOT NULL,
            note BLOB NOT NULL, note_sha256 TEXT NOT NULL, root_group_id TEXT, at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS roots(job_id TEXT NOT NULL REFERENCES jobs(id), resource_id TEXT NOT NULL REFERENCES resources(id),
            root_group_id TEXT NOT NULL, depth INTEGER NOT NULL CHECK(depth=0), references_evaluated INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(job_id,resource_id));
        CREATE TABLE IF NOT EXISTS objects(id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
            policy_bindings BLOB NOT NULL, role TEXT NOT NULL, created INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS object_jobs(object_id TEXT PRIMARY KEY REFERENCES objects(id) ON DELETE CASCADE,
            job_id TEXT NOT NULL REFERENCES jobs(id));
        CREATE TABLE IF NOT EXISTS job_private(job_id TEXT PRIMARY KEY REFERENCES jobs(id), quarantine_name TEXT);
        CREATE TABLE IF NOT EXISTS job_diagnostics(id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(id), resource_id TEXT REFERENCES resources(id),
            code TEXT NOT NULL, detail BLOB NOT NULL, at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS redirect_proposals(id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(id), resource_id TEXT NOT NULL REFERENCES resources(id),
            root_url TEXT NOT NULL, source_url TEXT NOT NULL, target_url TEXT NOT NULL,
            validation TEXT NOT NULL CHECK(validation='public-dns-validated'),
            decision TEXT NOT NULL CHECK(decision IN ('pending','approved','rejected')), at INTEGER NOT NULL,
            target_observed INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS body_reviews(representation_id TEXT NOT NULL REFERENCES representations(id),
            body_sha256 TEXT NOT NULL, policy_bindings BLOB NOT NULL, approval_id TEXT NOT NULL,
            PRIMARY KEY(representation_id,body_sha256,policy_bindings));
        CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, bundle_sha256 TEXT NOT NULL,
            payload BLOB NOT NULL, signature TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS intents(commit_id TEXT PRIMARY KEY, generation_id TEXT NOT NULL,
            expected_generation TEXT, payload BLOB NOT NULL, state TEXT NOT NULL CHECK(state IN ('prepared','activated','committed','aborted')));
        CREATE TABLE IF NOT EXISTS generations(id TEXT PRIMARY KEY, commit_id TEXT NOT NULL,
            manifest_sha256 TEXT NOT NULL, envelope BLOB NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS archive_current(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            generation_id TEXT, interest_revision TEXT);
        INSERT OR IGNORE INTO archive_current(singleton) VALUES(1);
        CREATE TABLE IF NOT EXISTS receipts(commit_id TEXT PRIMARY KEY, payload BLOB NOT NULL, signature TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS rejection_latches(id TEXT PRIMARY KEY,
            resource_id TEXT NOT NULL REFERENCES resources(id),
            document_id TEXT NOT NULL REFERENCES representations(id),
            payload BLOB NOT NULL, signature TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS rejection_latch_registry(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            payload BLOB NOT NULL, signature TEXT NOT NULL);
        """)
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(redirect_proposals)")}
        if "target_observed" not in columns:
            self.connection.execute("ALTER TABLE redirect_proposals ADD COLUMN target_observed INTEGER NOT NULL DEFAULT 0")

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        else:
            self.connection.execute("COMMIT")

    @contextlib.contextmanager
    def writer_lock(self) -> Iterator[None]:
        # All repairs/base reads/activation share this lock. No model call belongs here.
        fcntl.flock(self._lock_fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(self._lock_fd, fcntl.LOCK_UN)

    def allocate_job(self, job_id: str | None = None) -> str:
        job_id = require_id(job_id or new_id())
        with self.transaction() as conn:
            conn.execute("INSERT INTO jobs(id,state,created) VALUES(?,?,?)", (job_id, "allocated", int(time.time())))
        return job_id

    @contextlib.contextmanager
    def job_lock(self, job_id: str, *, blocking: bool = True) -> Iterator[bool]:
        """OS-held live-job guard; a killed supervisor releases it automatically."""
        require_id(job_id)
        if job_id in self._held_job_locks:
            # A trusted nested handoff may reuse this same connection's lock.
            # Nonblocking cleanup must still regard our own job as live.
            yield blocking
            return
        fd = self._open_private("job-" + require_id(job_id) + ".lock", create=True)
        acquired = False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
                acquired = True
                self._held_job_locks.add(job_id)
            except BlockingIOError:
                pass
            yield acquired
        finally:
            if acquired:
                self._held_job_locks.remove(job_id)
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def register_quarantine(self, job_id: str, path: Path | None) -> None:
        if path is not None and (path.parent != self._path / "quarantine" or path.is_symlink()):
            raise StateError("invalid-job-quarantine")
        name = require_id(path.name) if path is not None else None
        with self.transaction() as conn:
            existing = conn.execute("SELECT quarantine_name FROM job_private WHERE job_id=?", (require_id(job_id),)).fetchone()
            if existing is not None:
                if existing[0] != name:
                    raise StateError("quarantine-owner-conflict")
                return
            conn.execute("INSERT INTO job_private VALUES(?,?)", (require_id(job_id), name))

    def job_state(self, job_id: str) -> str:
        row = self.connection.execute("SELECT state FROM jobs WHERE id=?", (require_id(job_id),)).fetchone()
        if row is None:
            raise StateError("unknown-job")
        return row[0]

    def job_progress(self, job_id: str) -> dict[str, int]:
        """Read ledger counts only, without loading notes, URLs or object bytes."""
        self.job_state(job_id)
        roots = self.connection.execute(
            "SELECT COUNT(*),COALESCE(SUM(references_evaluated),0) FROM roots WHERE job_id=?",
            (job_id,)).fetchone()
        represented = self.connection.execute(
            "SELECT COUNT(DISTINCT r.resource_id) FROM roots r JOIN observations o "
            "ON o.job_id=r.job_id AND o.resource_id=r.resource_id "
            "WHERE r.job_id=? AND o.representation_id IS NOT NULL", (job_id,)).fetchone()[0]
        objects = self.connection.execute(
            "SELECT COUNT(*) FROM object_jobs WHERE job_id=?", (job_id,)).fetchone()[0]
        return {"roots": roots[0], "roots_represented": represented,
                "roots_references_evaluated": roots[1], "staged_objects": objects}

    def advance(self, job_id: str, target: str, *, reason: str | None = None) -> None:
        require_id(job_id)
        if reason is not None:
            require_id(reason)
        with self.transaction() as conn:
            row = conn.execute("SELECT state,sequence FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise StateError("unknown-job")
            current, sequence = row
            if target not in _NEXT.get(current, set()) and not (target in _SIDE and current not in {"raw-cleaned", "cancelled", "previewed"}):
                raise StateError("invalid-transition")
            conn.execute("UPDATE jobs SET state=?,previous_state=?,sequence=? WHERE id=?", (target, current, sequence + 1, job_id))
            conn.execute("INSERT INTO transitions VALUES(?,?,?,?,?,?)", (job_id, sequence + 1, current, target, reason, int(time.time())))

    def resume_job(self, job_id: str) -> str:
        """Restore a pending checkpoint; caller must rerun preflight before access."""
        with self.transaction() as conn:
            row = conn.execute("SELECT state,previous_state,sequence FROM jobs WHERE id=?", (require_id(job_id),)).fetchone()
            if row is None or row[0] not in _SIDE - {"cancelled", "review-rejected", "isolation-failed"} or row[1] not in _NEXT:
                raise StateError("job-not-resumable")
            conn.execute("UPDATE jobs SET state=?,previous_state=NULL,sequence=sequence+1 WHERE id=?", (row[1], job_id))
            conn.execute("INSERT INTO transitions VALUES(?,?,?,?,?,?)", (job_id, row[2]+1, row[0], row[1], "resume-preflight-required", int(time.time())))
            return row[1]

    def record_redirect(self, job_id: str, resource_id: str, root_url: str, candidate: dict) -> str:
        from .collect.url_policy import parse_url
        if set(candidate) != {"source_url", "target_url", "validation", "target_observed"} or candidate["validation"] != "public-dns-validated" or type(candidate["target_observed"]) is not bool:
            raise StateError("invalid-redirect-proposal")
        urls = [parse_url(value, derived=True).url for value in (root_url, candidate["source_url"], candidate["target_url"])]
        identifier = new_id()
        with self.transaction() as conn:
            conn.execute("INSERT INTO redirect_proposals(id,job_id,resource_id,root_url,source_url,target_url,validation,decision,at,target_observed) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (identifier, require_id(job_id), require_id(resource_id), *urls,
                          "public-dns-validated", "pending", int(time.time()), int(candidate["target_observed"])))
        return identifier

    def redirect_records(self, job_id: str | None = None) -> list[dict]:
        rows = self.connection.execute("SELECT * FROM redirect_proposals" + (" WHERE job_id=?" if job_id else "") + " ORDER BY at,rowid",
                                       (require_id(job_id),) if job_id else ())
        return [dict(row, target_observed=bool(row["target_observed"])) for row in rows]

    def decide_redirect(self, identifier: str, decision: str) -> None:
        if decision not in {"approved", "rejected"}:
            raise StateError("invalid-redirect-decision")
        with self.transaction() as conn:
            if conn.execute("UPDATE redirect_proposals SET decision=? WHERE id=?", (decision, require_id(identifier))).rowcount != 1:
                raise StateError("unknown-redirect-proposal")

    def approved_redirects(self, root_url: str) -> tuple[tuple[str, str], ...]:
        return tuple((row[0], row[1]) for row in self.connection.execute(
            "SELECT DISTINCT source_url,target_url FROM redirect_proposals WHERE root_url=? AND decision='approved'", (root_url,)))

    def record_diagnostic(self, job_id: str, resource_id: str | None, code: str, detail: dict) -> str | None:
        from .diagnostics import safe_diagnostic
        from .contracts import PipelineError, canonical_json
        detail = safe_diagnostic(detail)
        if not detail:
            return None
        identifier = new_id()
        with self.transaction() as conn:
            conn.execute("INSERT INTO job_diagnostics VALUES(?,?,?,?,?,?)",
                         (identifier, require_id(job_id), require_id(resource_id) if resource_id else None,
                          PipelineError(code).code, canonical_json(detail), int(time.time())))
        return identifier

    def diagnostic_records(self, job_id: str) -> list[dict]:
        from .contracts import strict_json
        from .diagnostics import safe_diagnostic
        return [{"diagnostic_id":row["id"], "resource_id":row["resource_id"], "code":row["code"],
                 "diagnostic":safe_diagnostic(strict_json(bytes(row["detail"]))), "at":row["at"]}
                for row in self.connection.execute("SELECT * FROM job_diagnostics WHERE job_id=? ORDER BY at,rowid",
                                                   (require_id(job_id),))]

    def resource(self, safe_url: str, *, verified_platform_key: str | None = None) -> str:
        """Register an already validated public identity; never infer aliases from a page."""
        if not isinstance(safe_url, str):
            raise StateError("invalid-url-identity")
        key = hashlib.sha256(safe_url.encode("utf-8")).hexdigest()
        if verified_platform_key is not None:
            require_id(verified_platform_key)
        with self.transaction() as conn:
            row = conn.execute("SELECT resource_id FROM aliases WHERE url_key=?", (key,)).fetchone()
            if row:
                resource_id = row[0]
                if verified_platform_key is not None:
                    other = conn.execute("SELECT id FROM resources WHERE platform_key=?", (verified_platform_key,)).fetchone()
                    if other and other[0] != resource_id:
                        raise StateError("identity-conflict")
                    conn.execute("UPDATE resources SET platform_key=COALESCE(platform_key,?) WHERE id=?", (verified_platform_key, resource_id))
                return resource_id
            row = conn.execute("SELECT id FROM resources WHERE platform_key=?", (verified_platform_key,)).fetchone() if verified_platform_key else None
            resource_id = row[0] if row else new_id()
            if not row:
                conn.execute("INSERT INTO resources VALUES(?,?,?)", (resource_id, key, verified_platform_key))
            conn.execute("INSERT INTO aliases VALUES(?,?)", (key, resource_id))
            return resource_id

    def add_verified_alias(self, resource_id: str, safe_url: str) -> None:
        key = hashlib.sha256(safe_url.encode("utf-8")).hexdigest()
        with self.transaction() as conn:
            row = conn.execute("SELECT resource_id FROM aliases WHERE url_key=?", (key,)).fetchone()
            if row and row[0] != require_id(resource_id):
                raise StateError("identity-conflict")
            conn.execute("INSERT OR IGNORE INTO aliases VALUES(?,?)", (key, resource_id))

    def representation(self, resource_id: str, kind: str) -> str:
        require_id(resource_id)
        if kind not in {"content", "interest"}:
            raise StateError("invalid-representation-kind")
        with self.transaction() as conn:
            row = conn.execute("SELECT id FROM representations WHERE resource_id=? AND kind=?", (resource_id, kind)).fetchone()
            if row:
                return row[0]
            identifier = new_id()
            conn.execute("INSERT INTO representations VALUES(?,?,?)", (identifier, resource_id, kind))
            return identifier

    def observe(self, job_id: str, resource_id: str, *, intent: str, note: bytes = b"",
                representation_id: str | None = None, root_group_id: str | None = None,
                observation_id: str | None = None) -> str:
        if intent not in {"auto", "content", "interest"} or not isinstance(note, bytes):
            raise StateError("invalid-observation")
        for identifier in (job_id, resource_id, representation_id, root_group_id):
            if identifier is not None:
                require_id(identifier)
        observation_id = require_id(observation_id or new_id())
        with self.transaction() as conn:
            if representation_id is not None:
                row = conn.execute("SELECT resource_id FROM representations WHERE id=?", (representation_id,)).fetchone()
                if row is None or row[0] != resource_id:
                    raise StateError("observation-representation-mismatch")
            existing = conn.execute("SELECT job_id,resource_id,representation_id,intent,note,root_group_id FROM observations WHERE id=?", (observation_id,)).fetchone()
            values = (job_id, resource_id, representation_id, intent, note, root_group_id)
            if existing:
                if tuple(existing) != values:
                    raise StateError("observation-id-conflict")
                return observation_id
            conn.execute("INSERT INTO observations(id,job_id,resource_id,representation_id,intent,note,note_sha256,root_group_id,at) VALUES(?,?,?,?,?,?,?,?,?)",
                         (observation_id, *values[:4], note, hashlib.sha256(note).hexdigest(), root_group_id, int(time.time())))
        return observation_id

    def observations(self, resource_id: str) -> tuple[Mapping[str, object], ...]:
        # Source-bearing API for bounded isolated rendering only, never coordinator logs.
        return tuple(dict(row) for row in self.connection.execute("SELECT * FROM observations WHERE resource_id=? ORDER BY sequence", (require_id(resource_id),)))

    def grant_root(self, job_id: str, resource_id: str, *, root_group_id: str | None = None) -> str:
        with self.transaction() as conn:
            row = conn.execute("SELECT root_group_id FROM roots WHERE job_id=? AND resource_id=?", (require_id(job_id), require_id(resource_id))).fetchone()
            if row:
                return row[0]
            group = require_id(root_group_id or new_id())
            conn.execute("INSERT INTO roots(job_id,resource_id,root_group_id,depth) VALUES(?,?,?,0)", (job_id, resource_id, group))
            return group

    def root_grants(self, job_id: str) -> tuple[Mapping[str, object], ...]:
        return tuple(dict(row) for row in self.connection.execute("SELECT * FROM roots WHERE job_id=? ORDER BY rowid", (require_id(job_id),)))

    def mark_root_references_evaluated(self, job_id: str, resource_id: str) -> None:
        with self.transaction() as conn:
            if conn.execute("UPDATE roots SET references_evaluated=1 WHERE job_id=? AND resource_id=?", (require_id(job_id), require_id(resource_id))).rowcount != 1:
                raise StateError("unknown-root-grant")

    def close(self) -> None:
        if not self._closed:
            self.connection.close()
            os.close(self._lock_fd)
            os.close(self._dir_fd)
            self._closed = True

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
