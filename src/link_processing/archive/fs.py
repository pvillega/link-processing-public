"""Linux dir-fd/no-follow operations for fixed, trusted archive destinations."""
from __future__ import annotations

import ctypes
import errno
import hashlib
import os
from pathlib import Path
import re
import stat

from link_processing.contracts import PipelineError

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,179}\Z")


def component(name: str) -> str:
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name in {".", ".."}:
        raise PipelineError("invalid-internal-path")
    return name


def open_directory(path: str | Path) -> int:
    path = Path(path).absolute()
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for name in path.parts[1:]:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except OSError:
        os.close(fd)
        raise PipelineError("unsafe-directory") from None


class Directory:
    def __init__(self, path: str | Path):
        self.path = Path(path).absolute()
        self.fd = open_directory(self.path)
        self.identity = (os.fstat(self.fd).st_dev, os.fstat(self.fd).st_ino)

    def validate(self) -> None:
        current = open_directory(self.path)
        try:
            info = os.fstat(current)
            if (info.st_dev, info.st_ino) != self.identity:
                raise PipelineError("directory-replaced")
        finally:
            os.close(current)

    def close(self) -> None:
        os.close(self.fd)


def child_dir(parent: int, name: str, *, create: bool = False, mode: int = 0o700) -> int:
    component(name)
    try:
        if create:
            try:
                os.mkdir(name, mode, dir_fd=parent)
                os.fsync(parent)
            except FileExistsError:
                pass
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    except OSError:
        raise PipelineError("unsafe-directory") from None
    info = os.fstat(fd)
    if info.st_uid != os.getuid():
        os.close(fd)
        raise PipelineError("directory-owner-mismatch")
    return fd


def read_file(parent: int, name: str, *, expected_digest: str | None = None, max_bytes: int = 64 * 1024 * 1024) -> bytes:
    try:
        fd = os.open(component(name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    except OSError:
        raise PipelineError("unsafe-file") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > max_bytes:
            raise PipelineError("invalid-file-object")
        chunks, total = [], 0
        while chunk := os.read(fd, min(1024 * 1024, max_bytes + 1 - total)):
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise PipelineError("file-size-limit")
        data = b"".join(chunks)
        after = os.fstat(fd)
        if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise PipelineError("object-changed-during-read")
        if expected_digest is not None and hashlib.sha256(data).hexdigest() != expected_digest:
            raise PipelineError("object-digest-mismatch")
        return data
    finally:
        os.close(fd)


def write_exclusive(parent: int, name: str, data: bytes, *, immutable: bool = True) -> None:
    try:
        fd = os.open(component(name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
    except OSError:
        raise PipelineError("exclusive-file-conflict") from None
    try:
        view = memoryview(data)
        while view:
            count = os.write(fd, view)
            if count <= 0:
                raise PipelineError("file-write-failed")
            view = view[count:]
        if immutable:
            os.fchmod(fd, 0o400)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.fsync(parent)


def rename_exclusive(parent: int, old: str, destination: int, new: str) -> None:
    """RENAME_NOREPLACE avoids the check-then-rename overwrite race."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise PipelineError("exclusive-rename-unavailable")
    result = rename(parent, component(old).encode(), destination, component(new).encode(), 1)
    if result != 0:
        raise PipelineError("exclusive-rename-conflict")
    os.fsync(parent)
    if destination != parent:
        os.fsync(destination)


def replace_fixed(parent: int, temporary: str, fixed: str) -> None:
    """Only callers with an installed fixed destination may use this exception."""
    component(temporary)
    component(fixed)
    try:
        info = os.stat(fixed, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PipelineError("unsafe-fixed-projection")
    os.replace(temporary, fixed, src_dir_fd=parent, dst_dir_fd=parent)
    os.fsync(parent)


def remove_tree(parent: int, name: str) -> None:
    """Remove only an internally allocated tree, never follow a planted symlink."""
    component(name)
    try:
        fd = child_dir(parent, name)
    except PipelineError:
        try:
            os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return
        raise
    try:
        for entry in os.listdir(fd):
            info = os.stat(entry, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                remove_tree(fd, entry)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                os.unlink(entry, dir_fd=fd)
            else:
                raise PipelineError("unsafe-cleanup-object")
        os.fsync(fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent)
    os.fsync(parent)
