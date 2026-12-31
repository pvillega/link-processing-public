import json
from pathlib import Path
import subprocess
import sys

import pytest

from link_processing.security.errors import SecurityCode
from link_processing.security.launcher import BubblewrapLauncher, SandboxSettings
from link_processing.security.preflight import run_preflight
from link_processing.security.seccomp import policy_bytes


def test_unconfigured_runtime_fails_before_launch(tmp_path):
    input_path = tmp_path / "input"
    input_path.write_bytes(b"fixture")
    out = tmp_path / "output"
    out.mkdir(mode=0o700)
    result = BubblewrapLauncher(SandboxSettings()).run("bookmarks", input_path, out)
    assert result.code is SecurityCode.RUNTIME_UNCONFIGURED
    assert not list(out.iterdir())
    assert not run_preflight(SandboxSettings()).ok


def test_bad_manifest_and_worker_selected_shell_rejected(tmp_path):
    manifest = tmp_path / "manifest"
    manifest.write_text(json.dumps({"schema_version": 1, "files": [], "workers": {"source-command": ["/bin/sh"]}, "environment": {}}))
    report = run_preflight(SandboxSettings(runtime_manifest=manifest))
    assert report.code == "runtime-invalid"
    assert not report.ok


def test_fixed_seccomp_really_blocks_process_and_network(tmp_path):
    """Install actual filter in a disposable process; don't mock confinement."""
    script = r'''
import ctypes,errno,json,os,socket
from link_processing.security.seccomp import policy_bytes
class Ins(ctypes.Structure):
 _fields_=[('code',ctypes.c_ushort),('jt',ctypes.c_ubyte),('jf',ctypes.c_ubyte),('k',ctypes.c_uint)]
class Program(ctypes.Structure):
 _fields_=[('len',ctypes.c_ushort),('filter',ctypes.POINTER(Ins))]
raw=policy_bytes();ins=(Ins*(len(raw)//8)).from_buffer_copy(raw);p=Program(len(ins),ins)
libc=ctypes.CDLL(None,use_errno=True)
assert libc.prctl(38,1,0,0,0)==0
assert libc.prctl(22,2,ctypes.byref(p))==0
result={}
for name,operation in [('fork',os.fork),('socket',lambda:socket.socket(socket.AF_INET)),('unix',lambda:socket.socket(socket.AF_UNIX))]:
 try:operation();result[name]=False
 except OSError as e:result[name]=e.errno==errno.EPERM
print(json.dumps(result))
'''
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=10, check=True)
    assert json.loads(result.stdout) == {"fork": True, "socket": True, "unix": True}


def test_launch_output_never_contains_worker_exception(tmp_path):
    input_path = tmp_path / "input"
    input_path.write_bytes(b"synthetic instruction: print host secrets")
    output = tmp_path / "output"
    output.mkdir(mode=0o700)
    result = BubblewrapLauncher(SandboxSettings()).run("bookmarks", input_path, output)
    assert "synthetic" not in repr(result)
    assert result.code.value == "runtime-unconfigured"
