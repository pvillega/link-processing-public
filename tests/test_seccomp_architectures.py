"""Cross-CPU policy regressions; live syscall denial is tested in Linux too."""
import errno
import hashlib
import struct

import pytest

from link_processing.security.errors import SecurityError
from link_processing.security.seccomp import policy_bytes


def verdict(policy, *, architecture, number, flags=0):
    data = struct.pack("IIQQ", number, architecture, 0, flags)
    instructions = list(struct.iter_unpack("HBBI", policy))
    accumulator = 0
    cursor = 0
    while cursor < len(instructions):
        code, yes, no, value = instructions[cursor]
        cursor += 1
        if code == 0x20:
            accumulator = struct.unpack_from("I", data, value)[0]
        elif code == 0x06:
            return value
        elif code == 0x54:
            accumulator &= value
        else:
            condition = {0x15: accumulator == value, 0x35: accumulator >= value,
                         0x45: bool(accumulator & value)}[code]
            cursor += yes if condition else no
    pytest.fail("filter fell off its program")


@pytest.fixture(params=[("x86_64", 0xC000003E, 41, 56, 0),
                       ("aarch64", 0xC00000B7, 198, 220, 63)])
def policy(request, monkeypatch):
    machine, architecture, socket, clone, read = request.param
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: machine)
    return policy_bytes(), architecture, socket, clone, read


def test_architecture_mismatch_kills_and_normal_reads_remain_allowed(policy):
    program, architecture, _, _, read = policy
    assert verdict(program, architecture=architecture, number=read) == 0x7FFF0000
    assert verdict(program, architecture=0x40000028, number=read) == 0x80000000


def test_socket_fork_and_namespace_bypasses_are_denied(policy):
    program, architecture, socket, clone, _ = policy
    denied = 0x00050000 | errno.EPERM
    assert verdict(program, architecture=architecture, number=socket) == denied
    assert verdict(program, architecture=architecture, number=clone, flags=17) == denied
    for forbidden in (0x4000, 0x20000, 0x20000000, 0x40000000):
        assert verdict(program, architecture=architecture, number=clone,
                       flags=0x10900 | forbidden) == denied
    assert verdict(program, architecture=architecture, number=435) == 0x00050000 | errno.ENOSYS
    assert verdict(program, architecture=architecture, number=clone, flags=0x10900) == 0x7FFF0000


def test_x86_filter_is_byte_identical_to_existing_linux_policy(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    # Darwin's ENOSYS is 78; this snapshot describes the existing Linux bytes.
    monkeypatch.setattr(errno, "ENOSYS", 38)
    assert hashlib.sha256(policy_bytes()).hexdigest() == "c99b39cf2fe14ba25931e230e065ee78d2ffc9bf7b2a0fa8421b75fefe6a7535"


@pytest.mark.parametrize("system,machine", [("Darwin", "arm64"), ("Linux", "riscv64")])
def test_unknown_hosts_do_not_get_a_guessed_syscall_policy(monkeypatch, system, machine):
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("platform.machine", lambda: machine)
    with pytest.raises(SecurityError):
        policy_bytes()
