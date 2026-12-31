"""Bounded transport for explicit local inputs; all source parsing is isolated."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import stat

from .adapters import ExtractionHandle
from .url_policy import canonical_url
from ..archive.fs import open_directory
from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..security.errors import SecurityCode
from ..security.launcher import WorkerResult
from ..security.promotion import seal_bytes

FORMATS = {".md": "markdown", ".markdown": "markdown", ".html": "html", ".htm": "html",
           ".txt": "text", ".srt": "srt", ".vtt": "vtt"}
MAX_FILE = 8 * 1024 * 1024
MAX_SIDECAR = 64 * 1024


def read_page_input(path: Path, root: Path, maximum: int) -> bytes:
    """Read a regular file under inputs/pages with no symlink traversal or FIFOs."""
    path = Path(os.path.abspath(path))
    root = Path(os.path.abspath(root))
    try:
        relative = path.relative_to(root)
        if not relative.parts or any(parent.is_symlink() for parent in (root, *root.parents)):
            raise PipelineError("invalid-page-input-path")
        directory = open_directory(root)
        try:
            for component in relative.parts[:-1]:
                following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
                os.close(directory)
                directory = following
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        finally:
            os.close(directory)
        with os.fdopen(fd, "rb") as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise PipelineError("invalid-page-input-path")
            data = source.read(maximum + 1)
            after = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise PipelineError("page-input-changed-during-read")
        if len(data) > maximum:
            raise PipelineError("page-file-size-limit")
        return data
    except (OSError, ValueError):
        raise PipelineError("invalid-page-input-path") from None


def _decoded(result, maximum):
    if not result.ok or result.output is None:
        raise PipelineError(str(result.code), result.diagnostic)
    try:
        return strict_json(result.output.read(), max_bytes=maximum)
    finally:
        result.output.close()


class PageFileCollector:
    """Prepared exact URL captures plus the ordinary collector for direct sources."""

    def __init__(self, dispatcher, project_root: Path, online, *, maximum: int, input_budget: int = 32 * 1024 * 1024):
        self.dispatcher, self.input_root, self.online = dispatcher, project_root / "inputs" / "pages", online
        self.maximum = maximum
        self.input_budget, self.input_bytes = input_budget, 0
        self.pages = {}

    def prepare(self, path: Path) -> str:
        existing = set(self.dispatcher.quarantine.iterdir())
        try:
            return self._prepare(path)
        finally:
            # Keep the prepared capture only in bounded process memory. Raw
            # parser files must not linger through a slow review or rejection.
            for staged in set(self.dispatcher.quarantine.iterdir()) - existing:
                if staged.is_dir() and not staged.is_symlink():
                    shutil.rmtree(staged)
                else:
                    staged.unlink()

    def _prepare(self, path: Path) -> str:
        format = FORMATS.get(path.suffix.lower())
        if format is None:
            raise PipelineError("unsupported-page-file-format")
        raw = read_page_input(path, self.input_root, MAX_FILE)
        # Same stem sidecar: article.html -> article.json. No source-selected paths.
        sidecar = b"" if format == "markdown" else read_page_input(path.with_suffix(".json"), self.input_root, MAX_SIDECAR)
        self.input_bytes += len(raw) + len(sidecar)
        if self.input_bytes > self.input_budget:
            raise PipelineError("page-input-byte-limit")
        payload = {"schema_version": 1, "format": format,
                   "data_base64": base64.b64encode(raw).decode("ascii"),
                   "sidecar_base64": base64.b64encode(sidecar).decode("ascii")}
        envelope = _decoded(self.dispatcher.dispatch("page_file", payload), self.maximum)
        if not isinstance(envelope, dict) or envelope.get("status") != "ok":
            raise PipelineError(envelope.get("code", "invalid-page-file") if isinstance(envelope, dict) else "invalid-page-file")
        page = envelope["page"]
        source = canonical_url(page["source_url"])
        if source in self.pages:
            raise PipelineError("duplicate-page-source")
        expected = {"input_sha256": sha256_bytes(raw), "sidecar_sha256": sha256_bytes(sidecar), "format": format}
        if page.get("file_provenance") != expected:
            raise PipelineError("page-file-integrity-mismatch")
        if format == "html":
            supplied, header = page["supplied_metadata"], page["header_text"]
            kind = supplied.get("type", "article")
            if kind not in {"article", "documentation", "repository"}:
                raise PipelineError("unsupported-page-html-kind")
            page = _decoded(self.dispatcher.html(page["html"], source, kind, response_complete=True,
                           expected_pages=1, observed_pages=1, end_observed=True), self.maximum)
            page["blocks"].append({"block_id": "supplied-file-header", "kind": "metadata", "text": header, "emit": False})
            page["metadata"]["supplied_metadata"] = supplied
            if supplied.get("title"):
                page["title"] = supplied["title"]
            if supplied.get("authors") and not page["metadata"].get("authors"):
                page["metadata"]["authors"] = supplied["authors"]
            evidence = page["completeness_evidence"]
            for key in ("response_complete", "expected_pages", "observed_pages", "end_observed"):
                evidence.pop(key, None)
            evidence.update(owner_supplied_complete=True, local_file_complete=True, online_response_observed=False)
        page.pop("source_url", None)
        page.pop("file_provenance", None)
        page["metadata"]["manual_import"] = dict(expected, method="manual-file", completeness_basis="owner-supplied",
            imported_at=datetime.now(timezone.utc).isoformat())
        self.pages[source] = canonical_json(page)
        return source

    def capture(self, grant):
        source = canonical_url(grant.url)
        if source not in self.pages:
            if self.online is None:
                raise PipelineError("page-file-not-supplied")
            return self.online.capture(grant)
        grant.validate_target(source, redirect=False)
        output = seal_bytes(self.pages[source], self.maximum)
        return ExtractionHandle(WorkerResult(SecurityCode.OK, output), None, "manual-file", "page_file", resolved_url=source)

    def capture_attachment(self, candidate_id):
        if self.online is None:
            raise PipelineError("media-unavailable")
        return self.online.capture_attachment(candidate_id)
