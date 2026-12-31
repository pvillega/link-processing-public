"""Supervisor-owned archive transfer; captured bytes never become tool output."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from ..contracts import PipelineError

MIGRATION_FILES = ("state.sqlite3.gz", "state-files.tar.gz", "approval.key", "config.toml")
STABLE = {"documents/links-to-review.md", "quarantine/urls-to-review.md"}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_archive_path(name):
    if name in STABLE:
        return name
    if re.fullmatch(r"documents/[a-f0-9]{32}/[A-Za-z0-9_.-]+\.md", name):
        return name
    if re.fullmatch(r"documents/[a-f0-9]{32}/snapshot-manifest\.json", name):
        return name
    if re.fullmatch(r"media/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/attachment-[0-9]+\.[A-Za-z0-9]+", name):
        return name
    raise PipelineError("orbstack-invalid-archive-path")


def guest_process(orb, action):
    command = ('cd "$HOME/.local/share/link-processing-orbstack/project" && '
               'PATH=/opt/link-processing-tools/bin:/usr/bin:/bin '
               'flock -n ../runner.lock .venv/bin/python -u -m '
               'link_processing.operations.orbstack_archive_guest ' + action)
    environment = {key: os.environ[key] for key in ("PATH", "HOME", "USER", "TMPDIR", "LANG") if key in os.environ}
    return subprocess.Popen([orb.binary, "run", "-m", orb.machine, "sh", "-c", command],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=environment)


def restore_archive(orb, root):
    for name in MIGRATION_FILES:
        path = root / "migration-state" / name
        if path.is_symlink() or not path.is_file():
            raise PipelineError("orbstack-migration-files-required")
    process = guest_process(orb, "restore")
    count = 0
    try:
        with tarfile.open(fileobj=process.stdin, mode="w|") as archive:
            paths = [root / "migration-state" / name for name in MIGRATION_FILES]
            for directory in ("documents", "media"):
                paths += sorted((root / directory).rglob("*"))
            queue = root / "quarantine/urls-to-review.md"
            if queue.exists():
                paths.append(queue)
            for path in paths:
                if path.is_symlink():
                    raise PipelineError("orbstack-archive-symlink")
                if not path.is_file():
                    continue
                name = path.relative_to(root).as_posix()
                if not name.startswith("migration-state/"):
                    safe_archive_path(name)
                archive.add(path, arcname=name, recursive=False)
                count += 1
        process.stdin.close()
        output = process.stdout.read(65537)
        if process.wait(timeout=600) or len(output) > 65536:
            raise PipelineError("orbstack-restore-failed")
        result = json.loads(output)
        if result.get("status") != "archive-restored":
            raise PipelineError("orbstack-restore-failed")
        return {**result, "transferred_files": count, "machine": orb.machine}
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        if not process.stdin.closed:
            process.stdin.close()


def stable_state(root):
    return {name: digest(root / name) if (root / name).is_file() else None for name in STABLE}


def publish_archive(orb, root, *, expected_stable=None):
    before = stable_state(root) if expected_stable is None else expected_stable
    scratch = root / "tmp"
    scratch.mkdir(exist_ok=True)
    process = guest_process(orb, "export")
    try:
        process.stdin.close()
        with tempfile.TemporaryDirectory(prefix="orbstack-publication-", dir=scratch) as temporary:
            stage = Path(temporary)
            with tarfile.open(fileobj=process.stdout, mode="r|") as archive:
                members = iter(archive)
                first = next(members)
                if first.name != "manifest.json" or first.size > 8 * 1024 * 1024:
                    raise PipelineError("orbstack-invalid-publication")
                manifest = json.loads(archive.extractfile(first).read())
                records = manifest["files"]
                received = set()
                for item in members:
                    name = safe_archive_path(item.name)
                    if not item.isfile() or name in received or name not in records or item.size != records[name]["size"]:
                        raise PipelineError("orbstack-invalid-publication")
                    archive.extract(item, stage, filter="data")
                    if digest(stage / name) != records[name]["sha256"]:
                        raise PipelineError("orbstack-publication-digest-mismatch")
                    received.add(name)
            if process.wait(timeout=600) or received != set(records):
                raise PipelineError("orbstack-incomplete-publication")
            # Check every destination before adding any file. Immutable captures
            # cannot be overwritten, including by a partial or unrelated WIP edit.
            for name in received:
                target = root / name
                if any(parent.is_symlink() for parent in (target, *target.parents)):
                    raise PipelineError("orbstack-archive-symlink")
                if target.exists() and digest(target) != records[name]["sha256"]:
                    if name not in STABLE or digest(target) != before[name]:
                        raise PipelineError("orbstack-existing-archive-mismatch")
            added = 0
            for name in sorted(received, key=lambda value: value in STABLE):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and digest(target) == records[name]["sha256"]:
                    continue
                if name in STABLE:
                    os.replace(stage / name, target)
                else:
                    os.link(stage / name, target)
                added += 1
            return {"status": "published", "generation_id": manifest["generation_id"],
                    "verified_files": len(received), "files_added_or_updated": added}
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        try:
            scratch.rmdir()
        except OSError:
            pass
