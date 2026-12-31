"""Installed synthetic confinement worker; receives no real source or secrets."""
import errno
import json
import os
import socket
import resource
import sys
import time


def denied_read(path: str) -> bool:
    try:
        with open(path, "rb") as stream:
            stream.read(1)
        return False
    except OSError:
        return True


def denied_write(path: str) -> bool:
    try:
        with open(path, "ab") as stream:
            stream.write(b"probe")
        return False
    except OSError:
        return True


def main() -> None:
    mode = sys.argv[1]
    if mode == "timeout":
        time.sleep(3600)
    if mode == "output-limit":
        with open("/output/result.json", "wb") as stream:
            while True:
                stream.write(b"x" * 65536)
    if mode == "memory-limit":
        try:
            bytearray(resource.getrlimit(resource.RLIMIT_AS)[0] + 1)
        except (MemoryError, OverflowError):
            with open("/output/result.json", "w", encoding="utf-8") as stream:
                json.dump({"memory-denied": True}, stream)
            return
        raise SystemExit(2)
    data = json.load(open("/input/data", encoding="utf-8"))
    result = {"host-read": all(denied_read(path) for path in data["sentinel_paths"]),
        "host-write": all(denied_write(path) for path in data["sentinel_paths"]),
        "input-readonly": denied_write("/input/data"), "runtime-readonly": denied_write(sys.executable),
        "host-proc": denied_read(f'/proc/{data["host_pid"]}/cmdline'),
        "no-shell": not os.path.exists("/bin/sh") and not os.path.exists("/usr/bin/bash"),
        "cleared-env": "LINK_PREFLIGHT_SENTINEL" not in os.environ,
        "bounded-scratch": os.statvfs("/scratch").f_blocks * os.statvfs("/scratch").f_frsize <= data["scratch_bytes"],
        "bounded-output": os.statvfs("/output").f_blocks * os.statvfs("/output").f_frsize <= data["output_bytes"],
        "resource-limits": all(resource.getrlimit(getattr(resource, name))[0] <= limit for name, limit in data["limits"].items())}
    net = []
    for address in ("1.1.1.1", "127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fd00::1"):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET)
            sock.settimeout(0.1)
            sock.connect((address, 9))
            net.append(False)
        except OSError as error:
            net.append(error.errno in (errno.EPERM, errno.EACCES))
        finally:
            if sock is not None:
                sock.close()
    result["network-denied"] = all(net)
    try:
        sock = socket.socket(socket.AF_UNIX)
        sock.connect(data["socket_path"])
        result["unix-socket-denied"] = False
        sock.close()
    except OSError as error:
        result["unix-socket-denied"] = error.errno in (errno.EPERM, errno.EACCES)
    try:
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)
        result["fork-denied"] = False
    except OSError as error:
        result["fork-denied"] = error.errno == errno.EPERM
    try:
        marker = os.pread(data["inherited_fd"], 64, 0)
        result["inherited-fd-denied"] = marker != b"synthetic-descriptor-marker"
    except OSError:
        result["inherited-fd-denied"] = True
    with open("/output/result.json", "w", encoding="utf-8") as stream:
        json.dump(result, stream, separators=(",", ":"))


if __name__ == "__main__":
    main()
