"""Private archive restoration and authenticated byte-for-byte publication."""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import tomllib

from ..contracts import canonical_json


def installed_configuration(source: str, private: Path) -> str:
    """Keep installation settings, replacing only state location/runtime pin."""
    if not isinstance(tomllib.loads(source).get("state_dir"), str):
        raise ValueError("missing-state-location")
    configured, count = re.subn(r"(?m)^state_dir\s*=.*$",
                                lambda _: "state_dir = " + json.dumps(str(private)), source)
    if count != 1:
        raise ValueError("unsupported-state-location")
    # Keep the field required by runtime-refresh, but never reuse the old pin.
    from .runtime import replace_runtime_field
    configured = replace_runtime_field(configured, private / "runtime-unconfigured.json")
    if tomllib.loads(configured).get("state_dir") != str(private):
        raise ValueError("invalid-installed-state-location")
    return configured


def restore():
    project = Path.cwd()
    base = project.parent
    marker = base / "archive-restored.json"
    if marker.exists():
        raise ValueError("already-restored")
    with tempfile.TemporaryDirectory(prefix="archive-restore-", dir=base) as temporary:
        stage = Path(temporary)
        count = total = 0
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
            for item in archive:
                parts = Path(item.name).parts
                if (not item.isfile() or item.name.startswith("/") or ".." in parts
                        or parts[0] not in {"migration-state", "documents", "media", "quarantine"}
                        or item.size > 512 * 1024 * 1024):
                    raise ValueError("invalid-archive-member")
                total += item.size
                count += 1
                if total > 4 * 1024**3 or count > 100000:
                    raise ValueError("archive-limit")
                archive.extract(item, stage, filter="data")
        private = base / "private-state"
        configuration = installed_configuration((stage / "migration-state/config.toml").read_text(), private)
        if not private.is_absolute() or private.exists() or project in private.parents or any(p.is_symlink() for p in private.parents):
            raise ValueError("private-state-destination-exists-or-unsafe")
        restored = stage / "restored-state"
        restored.mkdir(mode=0o700)
        with gzip.open(stage / "migration-state/state.sqlite3.gz", "rb") as source, (restored / "state.sqlite3").open("xb") as output:
            copied = 0
            while data := source.read(1024 * 1024):
                copied += len(data)
                if copied > 4 * 1024**3:
                    raise ValueError("database-limit")
                output.write(data)
        shutil.copyfile(stage / "migration-state/approval.key", restored / "approval.key")
        if (restored / "approval.key").stat().st_size != 32:
            raise ValueError("invalid-approval-key")
        with tarfile.open(stage / "migration-state/state-files.tar.gz", mode="r:gz") as archive:
            size = 0
            for item in archive:
                parts = Path(item.name).parts
                if item.name.startswith("/") or ".." in parts or item.issym() or item.islnk() or not (item.isfile() or item.isdir()):
                    raise ValueError("invalid-state-member")
                if parts and parts[0] in {"approval.key", "state.sqlite3"}:
                    raise ValueError("duplicate-private-authority")
                size += item.size
                if size > 4 * 1024**3:
                    raise ValueError("state-limit")
                archive.extract(item, restored, filter="data")
        for path in restored.rglob("*"):
            path.chmod(0o700 if path.is_dir() else 0o600)
        for name in ("documents", "media", "quarantine"):
            current = project / name
            if current.exists() and (current.is_symlink() or any(current.iterdir())):
                raise ValueError("archive-destination-not-empty")
        private.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(restored), private)
        private.chmod(0o700)
        for name in ("documents", "media", "quarantine"):
            source = stage / name
            if source.exists():
                target = project / name
                if target.exists():
                    target.rmdir()
                os.replace(source, target)
        config = project / "config/local.toml"
        config.write_text(configuration)
        config.chmod(0o600)
        marker.write_bytes(canonical_json({"status": "archive-restored", "files": count}))
        marker.chmod(0o600)
        print(canonical_json({"status": "archive-restored", "archive_files": count,
                              "database_bytes": copied}).decode())


def export():
    from ..archive import ArchiveWriter
    from ..archive.fidelity import reconstruct_parts
    from ..archive.metadata import use_metadata
    from ..archive.manual_review import ManualReviewQueue
    from ..config import load_settings
    from ..contracts import strict_json
    from ..state import StateStore
    project = Path.cwd()
    settings = load_settings(project / "config/local.toml")
    with StateStore(settings.state_dir, project_root=project) as state:
        writer = ArchiveWriter(state, project / "documents", project / "media")
        try:
            current = writer.read_current()
            graph = strict_json(current.graph_manifest)
            files = {}

            def add(path, expected=None):
                raw = project / path
                with raw.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
                if expected is not None and actual != expected:
                    raise ValueError("export-digest-mismatch")
                files[path] = {"size": raw.stat().st_size, "sha256": actual}

            with use_metadata(writer.metadata_store):
                for document, selection in graph["content"].items():
                    for part in selection["files"]:
                        add("documents/" + selection["commit_id"] + "/" + part["name"], part["sha256"])
                    metadata, _ = reconstruct_parts(writer._read_content(selection))
                    for attachment in writer._attachment_refs(document, metadata):
                        add(attachment["path"].removeprefix("../../"), attachment["sha256"])
            if graph["interest"]:
                selection = graph["interest"]
                add("documents/" + selection["commit_id"] + "/interest-snapshot.md", selection["snapshot_sha256"])
                add("documents/links-to-review.md", selection["snapshot_sha256"])
            queue = ManualReviewQueue(state, writer.authority, project)
            queue.publish()
            add("quarantine/urls-to-review.md")
            manifest = canonical_json({"generation_id": current.generation_id, "files": files})
            with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
                item = tarfile.TarInfo("manifest.json")
                item.size = len(manifest)
                archive.addfile(item, io.BytesIO(manifest))
                for name in sorted(files):
                    archive.add(project / name, arcname=name, recursive=False)
        finally:
            writer.close()


if __name__ == "__main__":
    if sys.argv[1] == "restore":
        restore()
    elif sys.argv[1] == "export":
        export()
    else:
        raise SystemExit(2)
