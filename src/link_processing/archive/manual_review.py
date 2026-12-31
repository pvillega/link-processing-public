"""Signed URL-only manual review queue; no captured content is stored here."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from link_processing.collect.url_policy import parse_url
from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.state import require_digest, require_id, new_id
from .fs import open_directory, child_dir, write_exclusive, replace_fixed

_DOMAIN = "manual-review-url-queue-v1"
_REASONS = {"review-rejected", "inseparable-injection", "content-rejection-latched", "metadata-review-rejected", "metadata-review-invalid"}


class ManualReviewQueue:
    def __init__(self, state, authority, project_root):
        if authority.state is not state:
            raise PipelineError("manual-review-authority-state-mismatch")
        self.state, self.authority = state, authority
        self.project_root = Path(project_root).absolute()
        existed = state.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='manual_review_urls'").fetchone() is not None
        state.connection.execute("CREATE TABLE IF NOT EXISTS manual_review_urls "
            "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload BLOB NOT NULL, signature TEXT NOT NULL)")
        if state.connection.execute("SELECT 1 FROM manual_review_urls WHERE singleton=1").fetchone() is None:
            if existed:
                raise PipelineError("manual-review-queue-missing")
            self._save([])

    def _entries(self):
        row = self.state.connection.execute("SELECT payload,signature FROM manual_review_urls WHERE singleton=1").fetchone()
        if row is None:
            raise PipelineError("manual-review-queue-missing")
        data = bytes(row[0])
        if not self.authority.authenticated(_DOMAIN, data, row[1]):
            raise PipelineError("inauthentic-manual-review-queue")
        payload = strict_json(data)
        if not isinstance(payload, dict) or set(payload) != {"schema_version", "entries"} or type(payload["schema_version"]) is not int or payload["schema_version"] != 1 or not isinstance(payload["entries"], list) or len(payload["entries"]) > 100000:
            raise PipelineError("invalid-manual-review-queue")
        seen = set()
        for entry in payload["entries"]:
            if not isinstance(entry, dict) or set(entry) != {"queue_id", "url", "resource_id", "document_id", "job_id", "reason_code", "status"}:
                raise PipelineError("invalid-manual-review-queue")
            require_digest(entry["queue_id"])
            identity = {key: entry[key] for key in ("url", "resource_id", "document_id")}
            if entry["queue_id"] in seen or hashlib.sha256(canonical_json(identity)).hexdigest() != entry["queue_id"]:
                raise PipelineError("invalid-manual-review-queue")
            seen.add(entry["queue_id"])
            if parse_url(entry["url"]).url != entry["url"] or entry["reason_code"] not in _REASONS or entry["status"] not in {"pending", "owner-approved"}:
                raise PipelineError("invalid-manual-review-queue")
            for key in ("resource_id", "document_id", "job_id"):
                if entry[key] is not None:
                    require_id(entry[key])
        return payload["entries"]

    def _save(self, entries):
        data = canonical_json({"schema_version": 1, "entries": entries})
        with self.state.transaction() as conn:
            conn.execute("INSERT INTO manual_review_urls VALUES(1,?,?) ON CONFLICT(singleton) DO UPDATE SET payload=excluded.payload,signature=excluded.signature", (data, self.authority.sign(_DOMAIN, data)))

    def record(self, url, *, resource_id=None, document_id=None, reason_code="review-rejected", job_id=None):
        url = parse_url(url).url
        if reason_code not in _REASONS:
            raise PipelineError("invalid-manual-review-reason")
        for identifier in (resource_id, document_id, job_id):
            if identifier is not None:
                require_id(identifier)
        identity = {"url": url, "resource_id": resource_id, "document_id": document_id}
        queue_id = hashlib.sha256(canonical_json(identity)).hexdigest()
        with self.state.writer_lock():
            entries = self._entries()
            existing = next((entry for entry in entries if entry["queue_id"] == queue_id), None)
            if existing is None:
                entries.append(dict(identity, queue_id=queue_id, job_id=job_id, reason_code=reason_code, status="pending"))
            else:
                # record is a NEW trusted verdict, never a replay of old evidence.
                existing.update(status="pending", job_id=job_id, reason_code=reason_code)
            self._save(entries)
        return queue_id

    def lookup(self, queue_id):
        require_digest(queue_id)
        entry = next((item for item in self._entries() if item["queue_id"] == queue_id), None)
        return dict(entry) if entry is not None else None

    def verify_record(self, queue_id):
        require_digest(queue_id)
        entry = self.lookup(queue_id)
        if entry is None:
            raise PipelineError("unknown-manual-review-record")
        return dict(entry)

    def pending_urls(self):
        """Complete authenticated URL set for bounded navigation grants."""
        return tuple(sorted({entry["url"] for entry in self._entries() if entry["status"] == "pending"}))

    def pending_for_url(self, url):
        url = parse_url(url).url
        return tuple(dict(entry) for entry in self._entries()
                     if entry["url"] == url and entry["status"] == "pending")

    def approve_url(self, url):
        """Explicit host decision; permits a fresh normally screened capture."""
        url = parse_url(url).url
        with self.state.writer_lock():
            entries = self._entries()
            matches = [entry for entry in entries if entry["url"] == url and entry["status"] == "pending"]
            if not matches:
                raise PipelineError("no-pending-manual-review-url")
            for entry in matches:
                entry["status"] = "owner-approved"
            self._save(entries)
        return {"status": "owner-approved-url-for-fresh-screening", "approved_entry_count": len(matches)}

    def assert_source_allowed(self, url):
        url = parse_url(url).url
        if any(entry["url"] == url and entry["status"] == "pending" for entry in self._entries()):
            raise PipelineError("content-rejection-latched", {"reason": "content-rejection-latched", "retryable": False})

    def mark_owner_approved(self, *, document_id):
        require_id(document_id)
        with self.state.writer_lock():
            entries = self._entries()
            count = 0
            for entry in entries:
                if entry["document_id"] == document_id and entry["status"] == "pending":
                    entry["status"] = "owner-approved"
                    count += 1
            self._save(entries)
        return count

    def list(self, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise PipelineError("invalid-manual-review-limit")
        entries = self._entries()
        return {"status": "authenticated-url-only-manual-review", "count": len(entries),
                "pending_count": sum(item["status"] == "pending" for item in entries),
                "entries": entries[:limit], "truncated": len(entries) > limit}

    def render(self):
        lines = ["# URLs to review manually\n\n"]
        for entry in self._entries():
            lines.append(f"- <{entry['url']}> — {entry['status']} ({entry['reason_code']})\n")
        return "".join(lines).encode()

    def publish(self):
        # This dedicated data path never contains article bodies or attachments.
        with self.state.writer_lock():
            data = self.render()
            parent = open_directory(self.project_root)
            try:
                directory = child_dir(parent, "quarantine", create=True)
            finally:
                os.close(parent)
            temporary = "review-" + new_id() + ".md"
            try:
                write_exclusive(directory, temporary, data)
                replace_fixed(directory, temporary, "urls-to-review.md")
            finally:
                os.close(directory)
        return str(self.project_root / "quarantine" / "urls-to-review.md")
