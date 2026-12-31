"""Copy into sealed anonymous files, never trust chmod/rename as immutability."""
import fcntl
import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from .errors import SecurityCode, SecurityError
from .fs_policy import open_directory

# CPython builds may omit Linux seal constants even on kernels supporting them.
F_ADD_SEALS = getattr(fcntl, "F_ADD_SEALS", 1033)
F_GET_SEALS = getattr(fcntl, "F_GET_SEALS", 1034)
SEALS = 0x01 | 0x02 | 0x04 | 0x08


@dataclass(frozen=True)
class SealedObject:
    fd: int = field(repr=False)
    sha256: str
    byte_count: int

    def read(self) -> bytes:
        if fcntl.fcntl(self.fd, F_GET_SEALS) & SEALS != SEALS:
            raise SecurityError(SecurityCode.IMMUTABILITY_FAILED)
        data = os.pread(self.fd, self.byte_count + 1, 0)
        if len(data) != self.byte_count or hashlib.sha256(data).hexdigest() != self.sha256:
            raise SecurityError(SecurityCode.IMMUTABILITY_FAILED)
        return data

    def close(self) -> None:
        os.close(self.fd)


def seal_bytes(data: bytes, max_bytes: int) -> SealedObject:
    if len(data) > max_bytes:
        raise SecurityError(SecurityCode.OUTPUT_LIMIT)
    fd = os.memfd_create("link-processing-object", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        fcntl.fcntl(fd, F_ADD_SEALS, SEALS)
        os.lseek(fd, 0, os.SEEK_SET)
        obj = SealedObject(fd, hashlib.sha256(data).hexdigest(), len(data))
        obj.read()
        return obj
    except BaseException:
        os.close(fd)
        raise


def promote_file(path: Path, max_bytes: int, *, producer_reaped: bool) -> SealedObject:
    """Caller supplies launcher-owned proof; unknown producer liveness is rejected.

    A sealed copy is unaffected even by an old descriptor held by a hostile
    producer. Comparing stat before/after also rejects observed copy races.
    """
    if not producer_reaped:
        raise SecurityError(SecurityCode.PRODUCER_ACTIVE)
    try:
        parent_fd = open_directory(path.parent)
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > max_bytes:
                raise SecurityError(SecurityCode.INVALID_INPUT)
            data = os.read(fd, max_bytes + 1)
            after = os.fstat(fd)
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns
            ):
                raise SecurityError(SecurityCode.IMMUTABILITY_FAILED)
            if len(data) != before.st_size:
                raise SecurityError(SecurityCode.IMMUTABILITY_FAILED)
            return seal_bytes(data, max_bytes)
        finally:
            os.close(fd)
    except SecurityError:
        raise
    except OSError:
        raise SecurityError(SecurityCode.INVALID_INPUT) from None
