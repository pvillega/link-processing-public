"""Opt-in macOS host; native Linux commands never enter this module.

Only trusted implementation and synthetic tests cross into the guest. Source
archives, private configuration, credentials and instruction trees are excluded
from the code bundle. Explicit archive restoration/publication uses separate
verified data transfers.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile

from ..contracts import PipelineError

ROOT_FILES = ("pyproject.toml", "uv.lock", "package.json", "package-lock.json")
SOURCE_DIRS = ("src", "workers", "tests", "scripts/benchmarks")
MAX_BUNDLE_BYTES = 64 * 1024 * 1024


def source_bundle(root: Path) -> bytes:
    """An allowlist, not a repository copy: never walk archive/private folders."""
    paths = [root / name for name in ROOT_FILES]
    if any(path.is_symlink() for path in paths):
        raise PipelineError("orbstack-source-symlink")
    if any(not path.is_file() for path in paths):
        raise PipelineError("orbstack-project-required")
    for name in SOURCE_DIRS:
        directory = root / name
        if directory.is_symlink():
            raise PipelineError("orbstack-source-symlink")
        paths.extend(path for path in directory.rglob("*")
                     if "__pycache__" not in path.parts and path.suffix != ".pyc")
    buffer = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for path in sorted(paths):
            if path.is_symlink():
                raise PipelineError("orbstack-source-symlink")
            if not path.is_file():
                continue
            total += path.stat().st_size
            if total > MAX_BUNDLE_BYTES:
                raise PipelineError("orbstack-source-limit")
            value = path.read_bytes()
            info = tarfile.TarInfo(path.relative_to(root).as_posix())
            info.size = len(value)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(value))
    result = buffer.getvalue()
    if len(result) > MAX_BUNDLE_BYTES:
        raise PipelineError("orbstack-source-limit")
    return result


class OrbStack:
    def __init__(self, machine: str):
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", machine):
            raise PipelineError("orbstack-invalid-machine")
        self.machine = machine
        self.binary = shutil.which("orb")
        if self.binary is None:
            raise PipelineError("orbstack-unavailable")

    def command(self, *arguments: str, data: bytes | None = None, timeout: int = 30) -> bytes:
        # ORBENV cannot forward model registrations, auth headers or user secrets.
        environment = {name: os.environ[name] for name in ("PATH", "HOME", "USER", "TMPDIR", "LANG") if name in os.environ}
        try:
            result = subprocess.run([self.binary, *arguments], input=data,
                                    capture_output=True, timeout=timeout, env=environment)
        except (OSError, subprocess.TimeoutExpired):
            raise PipelineError("orbstack-command-unavailable") from None
        if result.returncode:
            # No remote exception, package log or arbitrary guest prose escapes.
            raise PipelineError("orbstack-command-failed")
        if len(result.stdout) > MAX_BUNDLE_BYTES:
            raise PipelineError("orbstack-output-limit")
        return result.stdout

    def verify(self) -> None:
        for key, required in (("isolated", b"true"), ("isolate_network", b"true"),
                              ("forward_ssh_agent", b"false"), ("mounts", b"")):
            actual = self.command("config", "get", f"machine.{self.machine}.{key}").strip()
            if actual != required:
                raise PipelineError("orbstack-machine-not-isolated")

    def guest(self, script: str, *arguments: str, data: bytes | None = None,
              root: bool = False, timeout: int = 30) -> bytes:
        flags = ("-u", "root") if root else ()
        return self.command("run", "-m", self.machine, *flags, "python3", "-c", script,
                            *arguments, data=data, timeout=timeout)


def execute(args, root: Path) -> dict:
    if platform.system() != "Darwin":
        raise PipelineError("orbstack-macos-only")
    orb = OrbStack(args.machine)
    if args.action == "setup":
        machines = json.loads(orb.command("list", "--format", "json"))
        if not any(item.get("name") == args.machine for item in machines):
            architecture = {"arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())
            if architecture is None:
                raise PipelineError("orbstack-unsupported-cpu")
            orb.command("create", "--isolated", "--isolate-network", "--arch", architecture,
                        "--memory", "4G", "--cpus", "2", "--disk", "16G",
                        "ubuntu:24.04", args.machine, timeout=300)
    orb.verify()
    if args.action == "status":
        from ..review.codex_provider import session_registration
        from ..review.policy import ReviewError
        try:
            session_registration()
            transport = "registered-on-host"
        except ReviewError:
            transport = "unavailable"
        return {"status": "isolated-machine", "machine": args.machine,
                "host_model_transport": transport,
                "stdio_broker": "installed" if shutil.which("codex-multi-auth") else "unavailable",
                "source_capture": "requires-authenticated-state-and-passing-gates"}
    if args.action == "setup":
        provision = Path(__file__).with_name("orbstack_provision.py").read_text()
        orb.guest(provision, root=True, timeout=1200)
    bundle = source_bundle(root)
    runner = Path(__file__).with_name("orbstack_guest.py").read_text()
    archive_actions = {"restore", "evaluate", "current", "check-urls", "audit", "migrate-metadata", "ingest"}
    action = "prepare" if args.action in archive_actions else args.action
    output = orb.guest(runner, action, args.suite, hashlib.sha256(bundle).hexdigest(),
                       data=bundle, timeout=1800)
    if args.action == "restore":
        from .orbstack_archive import restore_archive
        return restore_archive(orb, root)
    if args.action in archive_actions:
        from .subscription_bridge import evaluate_guest
        from .orbstack_archive import stable_state
        prior = stable_state(root) if args.action in {"ingest", "migrate-metadata"} else None
        result = evaluate_guest(orb, action=args.action, urls=getattr(args, "urls", ()))
        if args.action in {"ingest", "migrate-metadata"} and "job_id" in result:
            from .orbstack_archive import publish_archive
            result["publication"] = publish_archive(orb, root, expected_stable=prior)
        return {**result, "machine": args.machine}
    try:
        result = json.loads(output)
    except ValueError:
        raise PipelineError("orbstack-invalid-result") from None
    if not isinstance(result, dict) or result.get("status") not in (
            "configured", "preflight-passed", "preflight-failed", "tests-passed", "tests-failed"):
        raise PipelineError("orbstack-invalid-result")
    return {**result, "ok": not result["status"].endswith("-failed"),
            "machine": args.machine, "source_capture": "not-requested"}
