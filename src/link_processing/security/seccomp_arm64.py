"""AArch64 counterpart of the existing x86_64 worker policy.

Numbers come from Linux include/uapi/asm-generic/unistd.h. Keep architecture
validation in the filter: user-space translation is not an alternate ABI grant.
"""
import errno
import struct

ARCH_AARCH64 = 0xC00000B7
ALLOW = 0x7FFF0000
KILL = 0x80000000
ERRNO = 0x00050000
# socket..recvmsg, ptrace, pivot_root/chroot/mount/umount2, kexec/keyring,
# namespace/handle/process-memory interfaces, BPF, execveat and userfaultfd.
DENY = (*range(198, 213), 117, 41, 51, 40, 39, 104, 217, 218, 219, 97,
        242, 241, 264, 265, 268, 270, 271, 294, 280, 281, 282,
        425, 426, 427, 428, 429, 430, 431, 432, 433, 442)


def policy_bytes() -> bytes:
    ops: list[tuple[int, int, int, int]] = []

    def op(code: int, jt: int = 0, jf: int = 0, k: int = 0) -> None:
        ops.append((code, jt, jf, k))

    op(0x20, k=4)                # seccomp_data.arch
    op(0x15, jt=1, k=ARCH_AARCH64)
    op(0x06, k=KILL)            # Includes the 32-bit compatibility ABI.
    op(0x20, k=0)                # seccomp_data.nr
    for number in DENY:
        op(0x15, jf=1, k=number)
        op(0x06, k=ERRNO | errno.EPERM)
    op(0x15, jf=1, k=435)        # clone3: request libc's inspectable fallback.
    op(0x06, k=ERRNO | errno.ENOSYS)
    op(0x15, jf=7, k=220)        # clone(flags, ...), same thread-only contract.
    op(0x20, k=16)
    op(0x54, k=0x10900)          # CLONE_VM | CLONE_SIGHAND | CLONE_THREAD
    op(0x15, jt=1, k=0x10900)
    op(0x06, k=ERRNO | errno.EPERM)
    op(0x20, k=16)
    op(0x45, jf=1, k=0x7E024000) # Namespace flags and CLONE_VFORK.
    op(0x06, k=ERRNO | errno.EPERM)
    op(0x06, k=ALLOW)
    return b"".join(struct.pack("HBBI", *instruction) for instruction in ops)
