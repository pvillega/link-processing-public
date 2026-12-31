"""Trusted synthetic-only guest runner; no archives, credentials or live URLs."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

action, suite, expected = sys.argv[1:]
base = Path.home() / ".local/share/link-processing-orbstack"
base.mkdir(parents=True, exist_ok=True, mode=0o700)
lock = (base / "runner.lock").open("a")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
bundle = sys.stdin.buffer.read(64 * 1024 * 1024 + 1)
if len(bundle) > 64 * 1024 * 1024 or hashlib.sha256(bundle).hexdigest() != expected:
    raise SystemExit(2)
project = base / "project"
project.mkdir(exist_ok=True, mode=0o700)
with tempfile.TemporaryDirectory(dir=base) as temporary:
    staging = Path(temporary)
    with tarfile.open(fileobj=io.BytesIO(bundle)) as archive:
        for item in archive:
            parts = Path(item.name).parts
            if (not parts or item.name.startswith("/") or ".." in parts
                    or not item.isfile() or item.size > 8 * 1024 * 1024
                    or not (parts[0] in {"src", "workers", "tests", "pyproject.toml",
                                         "uv.lock", "package.json", "package-lock.json"}
                            or parts[:2] == ("scripts", "benchmarks"))):
                raise SystemExit(3)
            archive.extract(item, staging, filter="data")
    for path in staging.iterdir():
        target = project / path.name
        if target.is_symlink():
            raise SystemExit(4)
        if target.is_dir():
            shutil.rmtree(target)
        os.replace(path, target)
environment = {"PATH": "/opt/link-processing-tools/bin:/usr/bin:/bin",
               "HOME": str(Path.home()), "LANG": "C.UTF-8"}


def run(arguments, timeout=600, extra=None):
    return subprocess.run(arguments, cwd=project, env={**environment, **(extra or {})},
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)


if action == "prepare":
    print(json.dumps({"status": "prepared", "source_bundle_sha256": expected}))
elif action == "setup":
    for command in (["uv", "sync", "--locked", "--python", "/usr/bin/python3"],
                    ["npm", "ci", "--ignore-scripts"]):
        if run(command).returncode:
            raise SystemExit(5)
    state = Path.home() / ".local/state/link-processing-orbstack"
    state.parent.mkdir(parents=True, exist_ok=True)
    if not (project / "config/local.toml").exists():
        if run(["uv", "run", "--locked", "links", "setup", "--state-dir", str(state)]).returncode:
            raise SystemExit(6)
    print(json.dumps({"status": "configured", "source_bundle_sha256": expected}))
elif action == "preflight":
    if run(["uv", "run", "--locked", "links", "runtime-refresh"]).returncode:
        raise SystemExit(7)
    result = run(["uv", "run", "--locked", "links", "preflight"])
    report = json.loads(result.stdout)
    print(json.dumps({"status": "preflight-passed" if report.get("ok") else "preflight-failed",
                      "preflight": report, "source_bundle_sha256": expected}))
elif action == "test":
    # Tests run outside the restored archive installation. They receive trusted
    # code and dependencies, never its config, ledger, source files or keys.
    with tempfile.TemporaryDirectory(prefix="regressions-", dir=base) as temporary:
        test_root = Path(temporary)
        for name in ("src", "workers", "tests", "scripts"):
            shutil.copytree(project / name, test_root / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for name in ("pyproject.toml", "uv.lock", "package.json", "package-lock.json"):
            shutil.copyfile(project / name, test_root / name)
        (test_root / "node_modules").symlink_to(project / "node_modules", target_is_directory=True)
        arguments = [str(project / ".venv/bin/python"), "-m", "pytest", "-q"]
        if suite == "isolation":
            arguments += ["tests/test_actual_isolation.py", "tests/test_security_launcher.py",
                          "tests/test_seccomp_architectures.py", "tests/test_orbstack.py",
                          "tests/test_stdio_provider.py", "tests/test_orbstack_archive.py"]
        result = subprocess.run(arguments, cwd=test_root,
            env={**environment, "PYTHONPATH": str(test_root / "src"), "LINK_PROCESSING_ACTUAL_ISOLATION": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1500)
    # Synthetic regression diagnostics only; no captured sources enter this tree.
    lines = result.stdout.decode("utf-8", errors="replace").splitlines()
    print(json.dumps({"status": "tests-passed" if result.returncode == 0 else "tests-failed",
                      "test_summary": lines[-1:] or ["no-summary"],
                      "source_bundle_sha256": expected}))
else:
    raise SystemExit(8)
