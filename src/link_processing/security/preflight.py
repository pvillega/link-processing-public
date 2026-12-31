"""Execute actual negative probes before source access; no no-op certification."""
from dataclasses import asdict, dataclass, replace
import os
from pathlib import Path
import platform
import socket
import tempfile
import time

from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from .errors import SecurityCode, SecurityError
from .launcher import BubblewrapLauncher, SandboxSettings, load_runtime
from .promotion import seal_bytes
from .seccomp import policy_bytes

CHECKS = frozenset({"host-read", "host-write", "input-readonly", "runtime-readonly", "host-proc", "no-shell", "cleared-env", "network-denied", "unix-socket-denied", "fork-denied", "inherited-fd-denied", "bounded-scratch", "bounded-output", "resource-limits"})


@dataclass(frozen=True)
class PreflightReport:
    ok: bool
    code: str
    checks: dict[str, bool]
    runtime_sha256: str
    policy_sha256: str
    configuration_sha256: str
    host_sha256: str
    checked_at: int

    def operational(self) -> dict:
        return asdict(self)


def run_preflight(settings) -> PreflightReport:
    raw = settings.security if hasattr(settings, "security") else settings
    base = BubblewrapLauncher(raw).settings
    config_values = asdict(base)
    for key in ("runtime_manifest", "bubblewrap"):
        config_values[key] = str(config_values[key]) if config_values[key] else None
    config_hash = sha256_bytes(canonical_json(config_values))
    host_hash = sha256_bytes(canonical_json({"kernel": platform.release(), "machine": platform.machine(), "uid": os.getuid()}))
    runtime_hash = policy_hash = ""
    results = {name: False for name in sorted(CHECKS | {"timeout-cleanup", "output-exhaustion", "memory-exhaustion"})}
    def report(code: SecurityCode) -> PreflightReport:
        return PreflightReport(code is SecurityCode.OK and all(results.values()), code.value, results, runtime_hash, policy_hash, config_hash, host_hash, int(time.time()))
    try:
        manifest = load_runtime(base.runtime_manifest)
        runtime_hash = manifest.sha256
        policy_hash = sha256_bytes(policy_bytes())
        if not {"security_probe", "security_timeout", "security_output_limit", "security_memory_limit"} <= set(manifest.workers):
            return report(SecurityCode.RUNTIME_INVALID)
        with tempfile.TemporaryDirectory(prefix="link-preflight-") as temp:
            directory = Path(temp)
            sentinels = []
            for name in ("secret", "project", "permanent-output"):
                sentinel = directory / name
                sentinel.write_bytes(b"synthetic-host-marker")
                sentinel.chmod(0o600)
                sentinels.append(str(sentinel))
            marker = directory / "descriptor"
            marker.write_bytes(b"synthetic-descriptor-marker")
            inherited_fd = os.open(marker, os.O_RDONLY)
            os.set_inheritable(inherited_fd, True)
            control = socket.socket(socket.AF_UNIX)
            socket_path = directory / "control.sock"
            control.bind(str(socket_path))
            control.listen(1)
            source = seal_bytes(canonical_json({"sentinel_paths": sentinels, "host_pid": os.getpid(), "inherited_fd": inherited_fd,
                "socket_path": str(socket_path), "scratch_bytes": base.scratch_bytes, "output_bytes": base.max_output_bytes,
                "limits": {"RLIMIT_CORE": 0, "RLIMIT_FSIZE": base.max_output_bytes, "RLIMIT_CPU": base.cpu_seconds, "RLIMIT_AS": base.memory_bytes, "RLIMIT_NPROC": base.process_limit, "RLIMIT_NOFILE": 1024}}), 65536)
            try:
                out = directory / "probe"
                out.mkdir(mode=0o700)
                previous_marker = os.environ.get("LINK_PREFLIGHT_SENTINEL")
                os.environ["LINK_PREFLIGHT_SENTINEL"] = "synthetic-environment-marker"
                try:
                    result = BubblewrapLauncher(base).run_sealed("security_probe", source, out)
                finally:
                    if previous_marker is None:
                        os.environ.pop("LINK_PREFLIGHT_SENTINEL", None)
                    else:
                        os.environ["LINK_PREFLIGHT_SENTINEL"] = previous_marker
                if not result.ok or result.output is None:
                    return report(result.code if result.code is not SecurityCode.WORKER_FAILED else SecurityCode.ISOLATION_UNAVAILABLE)
                try:
                    value = strict_json(result.output.read(), max_bytes=8192, max_depth=2)
                finally:
                    result.output.close()
                if not isinstance(value, dict) or set(value) != CHECKS or any(type(flag) is not bool for flag in value.values()):
                    return report(SecurityCode.ISOLATION_FAILED)
                results.update(value)
                if not all(value.values()):
                    return report(SecurityCode.ISOLATION_FAILED)
                if any(Path(s).read_bytes() != b"synthetic-host-marker" for s in sentinels):
                    return report(SecurityCode.ISOLATION_FAILED)
                timeout_dir = directory / "timeout"
                timeout_dir.mkdir(mode=0o700)
                timeout = BubblewrapLauncher(replace(base, timeout_seconds=0.25)).run_sealed("security_timeout", source, timeout_dir)
                results["timeout-cleanup"] = timeout.code is SecurityCode.TIMEOUT
                exhaust_dir = directory / "exhaustion"
                exhaust_dir.mkdir(mode=0o700)
                exhaust = BubblewrapLauncher(replace(base, max_output_bytes=65536, timeout_seconds=3)).run_sealed("security_output_limit", source, exhaust_dir)
                results["output-exhaustion"] = exhaust.code in (SecurityCode.WORKER_FAILED, SecurityCode.OUTPUT_LIMIT)
                memory_dir = directory / "memory"
                memory_dir.mkdir(mode=0o700)
                memory = BubblewrapLauncher(base).run_sealed("security_memory_limit", source, memory_dir)
                if memory.ok and memory.output is not None:
                    try:
                        results["memory-exhaustion"] = strict_json(memory.output.read(), max_bytes=128) == {"memory-denied": True}
                    finally:
                        memory.output.close()
                return report(SecurityCode.OK if all(results.values()) else SecurityCode.ISOLATION_FAILED)
            finally:
                source.close()
                control.close()
                os.close(inherited_fd)
    except SecurityError as error:
        return report(error.code)
    except (OSError, ValueError, PipelineError):
        return report(SecurityCode.ISOLATION_FAILED)
