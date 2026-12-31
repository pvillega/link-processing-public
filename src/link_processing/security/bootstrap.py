"""Trusted namespace-local bootstrap, run before any source-aware parser."""
import os
import resource
import sys

limit = int(sys.argv[1])
for descriptor in os.listdir("/proc/self/fd"):
    try:
        number = int(descriptor)
        # The sole granted writable result bridge is identified by its mounted
        # path, not an input-controlled fd. Runtime pins are already mounted.
        target = os.readlink(f"/proc/self/fd/{number}")
        if number > 2 and not target.startswith("/memfd:link-worker-output"):
            os.close(number)
    except OSError:
        pass
resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
# Apply after bwrap has entered user/PID namespaces: setting a low limit before
# bwrap forks conflicts with unrelated tasks counted against the host user.
resource.setrlimit(resource.RLIMIT_NPROC, (limit, limit))
os.execv(sys.argv[2], sys.argv[2:])
