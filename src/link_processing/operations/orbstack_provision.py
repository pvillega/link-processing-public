"""Trusted fixed provisioning, executed only in a verified dedicated guest."""
import hashlib
import io
import os
from pathlib import Path
import platform
import subprocess
import tarfile
from urllib.request import urlopen

NODE_VERSION = "24.21.0"  # package.json's exact engine
UV_VERSION = "0.13.6"


def run(argv):
    subprocess.run(argv, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=900, env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})


if platform.system() != "Linux" or os.geteuid() != 0 or Path("/mnt/mac").exists():
    raise SystemExit(2)
run(["apt-get", "update", "-qq"])
run(["apt-get", "install", "-y", "-qq", "bubblewrap", "python3-venv", "python3-pip",
     "ca-certificates", "curl", "libtesseract5", "tesseract-ocr-eng",
     "libcurl4-openssl-dev", "build-essential", "xz-utils"])
tools = Path("/opt/link-processing-tools")
if not tools.exists():
    run(["python3", "-m", "venv", str(tools)])
run([str(tools / "bin/pip"), "install", "--disable-pip-version-check", "uv==" + UV_VERSION])
architecture = {"aarch64": "arm64", "x86_64": "x64"}[platform.machine()]
name = f"node-v{NODE_VERSION}-linux-{architecture}"
destination = tools / name
if not destination.exists():
    base = f"https://nodejs.org/dist/v{NODE_VERSION}/"
    with urlopen(base + "SHASUMS256.txt", timeout=60) as response:
        checksums = response.read(65536).decode("ascii")
    expected = next(line.split()[0] for line in checksums.splitlines()
                    if line.split()[-1] == name + ".tar.xz")
    with urlopen(base + name + ".tar.xz", timeout=120) as response:
        binary = response.read(128 * 1024 * 1024)
    if hashlib.sha256(binary).hexdigest() != expected:
        raise SystemExit(3)
    with tarfile.open(fileobj=io.BytesIO(binary), mode="r:xz") as archive:
        archive.extractall(tools, filter="data")
for executable in ("node", "npm", "npx"):
    link = tools / "bin" / executable
    if not link.exists():
        link.symlink_to(destination / "bin" / executable)
