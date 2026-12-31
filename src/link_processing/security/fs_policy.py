"""No-follow path primitives for private worker output directories."""
import os
import stat
from pathlib import Path

from .errors import SecurityCode, SecurityError


def open_directory(path: Path) -> int:
    """Resolve each component with dirfd, denying every symlink component."""
    parts = path.absolute().parts
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in parts[1:]:
            if part in ("", ".", ".."):
                raise SecurityError(SecurityCode.INVALID_INPUT)
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except (OSError, SecurityError):
        os.close(fd)
        raise SecurityError(SecurityCode.INVALID_INPUT) from None


def validate_empty_output(path: Path) -> int:
    fd = open_directory(path)
    mode = os.fstat(fd)
    if mode.st_uid != os.getuid() or stat.S_IMODE(mode.st_mode) & 0o077 or os.listdir(fd):
        os.close(fd)
        raise SecurityError(SecurityCode.INVALID_OUTPUT)
    return fd
