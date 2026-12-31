import mmap
import os
from pathlib import Path

import pytest

from link_processing.security.errors import SecurityCode, SecurityError
from link_processing.security.fs_policy import open_directory, validate_empty_output
from link_processing.security.promotion import promote_file, seal_bytes


def test_sealed_object_rejects_writable_descriptor_and_mapping():
    obj = seal_bytes(b"exact reviewed bytes", 100)
    try:
        with pytest.raises(OSError):
            os.pwrite(obj.fd, b"changed", 0)
        with pytest.raises((OSError, PermissionError)):
            mmap.mmap(obj.fd, obj.byte_count, access=mmap.ACCESS_WRITE)
        assert obj.read() == b"exact reviewed bytes"
    finally:
        obj.close()


def test_retained_producer_descriptor_cannot_mutate_promoted_copy(tmp_path):
    source = tmp_path / "producer"
    producer_fd = os.open(source, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(producer_fd, b"before")
        obj = promote_file(source, 100, producer_reaped=True)
        try:
            os.pwrite(producer_fd, b"after!", 0)
            assert obj.read() == b"before"
        finally:
            obj.close()
    finally:
        os.close(producer_fd)


def test_active_producer_and_symlink_rejected(tmp_path):
    source = tmp_path / "file"
    source.write_bytes(b"fixture")
    with pytest.raises(SecurityError) as error:
        promote_file(source, 100, producer_reaped=False)
    assert error.value.code is SecurityCode.PRODUCER_ACTIVE
    alias = tmp_path / "alias"
    alias.symlink_to(source)
    with pytest.raises(SecurityError):
        promote_file(alias, 100, producer_reaped=True)


def test_directory_policy_denies_symlink_ancestors_and_existing_output(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(private, target_is_directory=True)
    with pytest.raises(SecurityError):
        open_directory(alias)
    (private / "unexpected").write_bytes(b"fixture")
    with pytest.raises(SecurityError):
        validate_empty_output(private)
