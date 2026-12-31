"""Fixed host-job Bubblewrap launcher. This is not an escape from Codex's sandbox.

Deploy as an ordinary host process. All mounted files are explicitly registered
and integrity checked; source data selects neither commands nor configuration.
"""
import hashlib
import fcntl
import json
import os
import re
import resource
import selectors
import signal
import subprocess
import time
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .errors import SecurityCode, SecurityError
from .fs_policy import validate_empty_output
from .promotion import F_ADD_SEALS, SEALS, SealedObject, promote_file, seal_bytes
from .seccomp import policy_bytes

WORKER_NAMES = frozenset({"bookmarks", "html_extract", "normalize_text", "render_markdown", "file_type_probe", "scope_project", "hls_captions", "page_file", "embedded_document", "image_text", "security_probe", "security_timeout", "security_output_limit", "security_memory_limit"})


@dataclass(frozen=True)
class SandboxSettings:
    runtime_manifest: Path | None = None
    bubblewrap: Path = Path("/usr/bin/bwrap")
    max_input_bytes: int = 16 * 1024 * 1024
    max_output_bytes: int = 32 * 1024 * 1024
    timeout_seconds: float = 30
    memory_bytes: int = 1024 * 1024 * 1024
    cpu_seconds: int = 20
    process_limit: int = 32
    scratch_bytes: int = 64 * 1024 * 1024
    stderr_limit: int = 65536


@dataclass(frozen=True)
class WorkerResult:
    code: SecurityCode
    output: SealedObject | None = field(default=None, repr=False)
    runtime_sha256: str = ""
    diagnostic: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        from ..diagnostics import safe_diagnostic
        object.__setattr__(self, "diagnostic", safe_diagnostic(self.diagnostic))

    @property
    def ok(self) -> bool:
        return self.code is SecurityCode.OK


_HTML_EXIT_REASONS = {
    20: ("input", "input-size-limit"),
    21: ("input", "invalid-input-json"),
    22: ("input", "invalid-input-schema"),
    23: ("input", "invalid-source-url"),
    24: (None, "source-block-limit"),
    25: ("fidelity", "sentinel-mismatch"),
    26: ("fidelity", "source-secret-url"),
    27: ("fidelity", "invalid-observation"),
    28: ("fidelity", "markdown-sentinel-mismatch"),
    29: ("conversion", "markdown-conversion-failed"),
    30: ("scope", "source-embedded-object-limit"),
    **{code: (phase, "stage-failed") for code, phase in enumerate(
        ("input", "dom-parse", "scope", "projection", "conversion", "fidelity", "output"), 40)},
}


def worker_exit_diagnostic(worker_kind: str | None, returncode: int) -> dict:
    """Map only fixed HTML exit codes; never inspect worker output/error text."""
    if worker_kind != "html_extract" or type(returncode) is not int or returncode == 0:
        return {}
    diagnostic = {"stage": "capture", "worker_kind": "html_extract", "worker_reason": "worker-process-failed"}
    if returncode < 0:
        diagnostic["process_signal"] = -returncode
    else:
        diagnostic["process_exit_code"] = returncode
        if returncode in _HTML_EXIT_REASONS:
            phase, diagnostic["worker_reason"] = _HTML_EXIT_REASONS[returncode]
            if phase is not None:
                diagnostic["worker_phase"] = phase
    from ..diagnostics import safe_diagnostic
    return safe_diagnostic(diagnostic)


@dataclass(frozen=True)
class RuntimeManifest:
    sha256: str
    files: tuple[tuple[Path, str, str], ...]
    workers: dict[str, tuple[str, ...]]
    environment: dict[str, str]


def load_runtime(path: Path | None) -> RuntimeManifest:
    if path is None:
        raise SecurityError(SecurityCode.RUNTIME_UNCONFIGURED)
    try:
        obj = promote_file(path, 2 * 1024 * 1024, producer_reaped=True)
        try:
            data = obj.read()
        finally:
            obj.close()
        value = json.loads(data)
        if set(value) != {"schema_version", "files", "workers", "environment"} or value["schema_version"] != 1:
            raise ValueError
        if not 1 <= len(value["files"]) <= 20000:
            raise ValueError
        files = []
        seen = set()
        for entry in value["files"]:
            if set(entry) != {"source", "destination", "sha256"}:
                raise ValueError
            dest = entry["destination"]
            parts = PurePosixPath(dest).parts
            if not dest.startswith("/runtime/") or ".." in parts or dest in seen or not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"]):
                raise ValueError
            source = Path(entry["source"])
            if not source.is_absolute():
                raise ValueError
            seen.add(dest)
            files.append((source, dest, entry["sha256"]))
        workers = {}
        for name, argv in value["workers"].items():
            if name not in WORKER_NAMES or not isinstance(argv, list) or not 1 <= len(argv) <= 16:
                raise ValueError
            if argv[0] not in seen or any(not isinstance(arg, str) or len(arg) > 256 or "\x00" in arg for arg in argv):
                raise ValueError
            workers[name] = tuple(argv)
        environment = value["environment"]
        if not isinstance(environment, dict) or set(environment) - {"PYTHONHOME", "PYTHONPATH", "NODE_PATH", "LD_LIBRARY_PATH"}:
            raise ValueError
        if any(not isinstance(v, str) or any(not p.startswith("/runtime/") or ".." in PurePosixPath(p).parts for p in v.split(":")) for v in environment.values()):
            raise ValueError
        return RuntimeManifest(hashlib.sha256(data).hexdigest(), tuple(files), workers, environment)
    except SecurityError:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        raise SecurityError(SecurityCode.RUNTIME_INVALID) from None


def _limits(settings: SandboxSettings) -> None:
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (settings.max_output_bytes, settings.max_output_bytes))
    resource.setrlimit(resource.RLIMIT_CPU, (settings.cpu_seconds, settings.cpu_seconds))
    resource.setrlimit(resource.RLIMIT_AS, (settings.memory_bytes, settings.memory_bytes))
    # Runtime file pins may exceed 1024 during bwrap setup. The namespace-local
    # bootstrap closes inherited pins and applies the final 1024 worker ceiling.


class BubblewrapLauncher:
    def __init__(self, settings: SandboxSettings):
        self.settings = settings if isinstance(settings, SandboxSettings) else SandboxSettings(**{name: getattr(settings, name) for name in SandboxSettings.__dataclass_fields__ if hasattr(settings, name)})

    def run(self, worker_kind: str, input_path: Path, output_dir: Path) -> WorkerResult:
        try:
            source = promote_file(input_path, self.settings.max_input_bytes, producer_reaped=True)
        except SecurityError as error:
            return WorkerResult(error.code)
        try:
            return self.run_sealed(worker_kind, source, output_dir)
        finally:
            source.close()

    def run_sealed(self, worker_kind: str, source: SealedObject, output_dir: Path) -> WorkerResult:
        runtime = None
        opened: list[int] = []
        process = None
        snapshot = None
        try:
            runtime = load_runtime(self.settings.runtime_manifest)
            if worker_kind not in runtime.workers:
                raise SecurityError(SecurityCode.RUNTIME_INVALID)
            source.read()  # seal/hash verified before its exact read-only mount
            out_fd = validate_empty_output(output_dir)
            opened.append(out_fd)
            result_fd = os.memfd_create("link-worker-output", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
            opened.append(result_fd)
            seccomp = seal_bytes(policy_bytes(), 65536)
            opened.append(seccomp.fd)
            argv = [str(self.settings.bubblewrap), "--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup", "--disable-userns", "--assert-userns-disabled", "--cap-drop", "ALL", "--clearenv", "--new-session", "--die-with-parent", "--hostname", "link-worker", "--proc", "/proc", "--dev", "/dev", "--dir", "/runtime", "--dir", "/input", "--size", str(self.settings.scratch_bytes), "--tmpfs", "/scratch", "--chdir", "/scratch"]
            # Materialize an exact verified runtime tree owned by this trusted
            # host process. A single read-only bind avoids bwrap's 9000-argument
            # and inherited-FD ceilings without mounting the host installation.
            snapshot = tempfile.TemporaryDirectory(prefix="link-runtime-snapshot-")
            runtime_root = Path(snapshot.name) / "runtime"
            runtime_root.mkdir(mode=0o700)
            for path, destination, digest in runtime.files:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    info = os.fstat(fd)
                    if not __import__("stat").S_ISREG(info.st_mode) or info.st_size > 256 * 1024 * 1024:
                        raise SecurityError(SecurityCode.RUNTIME_INVALID)
                    target = runtime_root / destination.removeprefix("/runtime/")
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    h = hashlib.sha256()
                    with target.open("xb") as output:
                        while chunk := os.read(fd, 1024 * 1024):
                            h.update(chunk)
                            output.write(chunk)
                    if h.hexdigest() != digest:
                        raise SecurityError(SecurityCode.RUNTIME_INVALID)
                    target.chmod(0o500 if info.st_mode & 0o111 else 0o400)
                finally:
                    os.close(fd)
            runtime_fd = os.open(runtime_root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            opened.append(runtime_fd)
            argv.extend(["--ro-bind-fd", str(runtime_fd), "/runtime"])
            env = {"PATH": "/runtime", "HOME": "/nonexistent", "TMPDIR": "/scratch", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", **runtime.environment}
            for name, value in sorted(env.items()):
                argv.extend(["--setenv", name, value])
            if any(destination == "/runtime/lib/ld-linux-x86-64.so.2" for _, destination, _ in runtime.files):
                argv.extend(["--dir", "/lib64", "--symlink", "/runtime/lib/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2"])
            if any(destination == "/runtime/lib/ld-linux-aarch64.so.1" for _, destination, _ in runtime.files):
                argv.extend(["--dir", "/lib", "--symlink", "/runtime/lib/ld-linux-aarch64.so.1", "/lib/ld-linux-aarch64.so.1"])
            argv.extend(["--ro-bind-data", str(source.fd), "/input/data", "--size", str(self.settings.max_output_bytes), "--tmpfs", "/output", "--symlink", f"/proc/self/fd/{result_fd}", "/output/result.json", "--seccomp", str(seccomp.fd), "--", "/runtime/python", "-B", "/runtime/workers/bootstrap.py", str(self.settings.process_limit), *runtime.workers[worker_kind]])
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}, close_fds=True, pass_fds=tuple(opened) + (source.fd,), start_new_session=True, preexec_fn=lambda: _limits(self.settings))
            diagnostic = {}
            code = self._wait(process, diagnostic, worker_kind=worker_kind)
            if code is not SecurityCode.OK:
                return WorkerResult(code, runtime_sha256=runtime.sha256, diagnostic=diagnostic)
            # bwrap's PID namespace reaper has exited, killing namespace members.
            # No external child can be created: clone is thread-only, fork denied.
            if os.fstat(result_fd).st_size > self.settings.max_output_bytes:
                raise SecurityError(SecurityCode.OUTPUT_LIMIT)
            fcntl.fcntl(result_fd, F_ADD_SEALS, SEALS)
            data = os.pread(result_fd, self.settings.max_output_bytes + 1, 0)
            result = seal_bytes(data, self.settings.max_output_bytes)
            return WorkerResult(SecurityCode.OK, result, runtime.sha256)
        except SecurityError as error:
            return WorkerResult(error.code, runtime_sha256=runtime.sha256 if runtime else "")
        except (OSError, ValueError, subprocess.SubprocessError):
            return WorkerResult(SecurityCode.ISOLATION_UNAVAILABLE, runtime_sha256=runtime.sha256 if runtime else "")
        finally:
            if process is not None:
                self._terminate(process)
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()
            for fd in opened:
                os.close(fd)
            if snapshot is not None:
                snapshot.cleanup()

    def _wait(self, process: subprocess.Popen, diagnostic: dict | None = None,
              *, worker_kind: str | None = None) -> SecurityCode:
        selector = selectors.DefaultSelector()
        for stream in (process.stdout, process.stderr):
            selector.register(stream, selectors.EVENT_READ)
        deadline = time.monotonic() + self.settings.timeout_seconds
        counts = {process.stdout: 0, process.stderr: 0}
        try:
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return SecurityCode.TIMEOUT
                for key, _ in selector.select(min(remaining, 0.1)):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    counts[key.fileobj] += len(chunk)
                    if counts[key.fileobj] > self.settings.stderr_limit:
                        return SecurityCode.OUTPUT_LIMIT
                    # Payload stderr/stdout discarded; errors never include bytes.
            returncode = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            if returncode != 0:
                if diagnostic is not None:
                    diagnostic.update(worker_exit_diagnostic(worker_kind, returncode))
                return SecurityCode.WORKER_FAILED
            return SecurityCode.OK
        except subprocess.TimeoutExpired:
            return SecurityCode.TIMEOUT
        finally:
            selector.close()
            if process.poll() is None:
                self._terminate(process)

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            process.wait()
            return
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
