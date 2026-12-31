"""Fixed classic BPF policies for supported Linux CPUs; no input-selected filters.

Forks and new processes are denied. clone is allowed only for threads sharing
memory, signal handlers and a thread group; clone3 returns ENOSYS for the libc
fallback. Network and host-control syscalls are always denied.
"""
import errno
import platform
import struct

from .errors import SecurityCode, SecurityError

# linux seccomp_data: nr at 0, arch at 4, args[0] at 16.
ARCH_X86_64 = 0xC000003E
ALLOW = 0x7FFF0000
KILL = 0x80000000
ERRNO = 0x00050000
DENY = (41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55,
        57, 58, 101, 155, 161, 165, 166, 246, 248, 249, 250, 272,
        288, 298, 303, 304, 308, 310, 311, 320, 321, 322, 323,
        425, 426, 427, 428, 429, 430, 431, 432, 433, 442)


def policy_bytes() -> bytes:
    if platform.system() == "Linux" and platform.machine() == "aarch64":
        from .seccomp_arm64 import policy_bytes as arm64_policy
        return arm64_policy()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise SecurityError(SecurityCode.ISOLATION_UNAVAILABLE)
    ops: list[tuple[int, int, int, int]] = []
    def op(code: int, jt: int = 0, jf: int = 0, k: int = 0) -> None:
        ops.append((code, jt, jf, k))
    op(0x20, k=4)                # LD arch
    op(0x15, jt=1, k=ARCH_X86_64)
    op(0x06, k=KILL)
    op(0x20, k=0)                # LD syscall number
    op(0x35, jf=1, k=0x40000000) # disallow x32 ABI bypass
    op(0x06, k=KILL)
    for nr in DENY:
        op(0x15, jf=1, k=nr)
        op(0x06, k=ERRNO | errno.EPERM)
    op(0x15, jf=1, k=435)        # clone3 libc fallback
    op(0x06, k=ERRNO | errno.ENOSYS)
    op(0x15, jf=7, k=56)
    op(0x20, k=16)               # clone flags low word
    op(0x54, k=0x10900)          # VM | SIGHAND | THREAD
    op(0x15, jt=1, k=0x10900)
    op(0x06, k=ERRNO | errno.EPERM)
    op(0x20, k=16)
    op(0x45, jf=1, k=0x7E024000) # all NEW* namespace flags + CLONE_VFORK
    op(0x06, k=ERRNO | errno.EPERM)
    op(0x06, k=ALLOW)
    return b"".join(struct.pack("HBBI", *item) for item in ops)
