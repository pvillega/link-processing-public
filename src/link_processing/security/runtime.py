"""Build an explicit pinned local runtime manifest; no downloaded source executes.

This setup operation reads trusted installed runtimes, worker code and packages.
It never scans documents, media, bookmark exports or captures.
"""
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys
import sysconfig

from ..contracts import PipelineError, canonical_json


def build_runtime_manifest(project_root: Path, destination: Path, *, node: Path | None = None, node_modules: Path | None = None) -> str:
    files: dict[str, dict[str, str]] = {}
    def add(source: Path, target: str) -> None:
        source = source.resolve(strict=True)
        if not source.is_file():
            raise PipelineError("runtime-invalid")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        entry = {"source": str(source), "destination": target, "sha256": digest}
        if target in files and files[target] != entry:
            raise PipelineError("runtime-conflict")
        files[target] = entry
    executables = [(Path(sys.executable), "/runtime/python")]
    if node is not None:
        executables.append((node, "/runtime/node"))
    stdlib = Path(sysconfig.get_path("stdlib"))
    python_name = f"python{sys.version_info.major}.{sys.version_info.minor}"
    for source in sorted(stdlib.rglob("*")):
        relative = source.relative_to(stdlib)
        if any(part in {"site-packages", "__pycache__", "test", "tests", "idlelib", "tkinter", "ensurepip"} for part in relative.parts):
            continue
        if source.is_file() and source.suffix in {".py", ".so"}:
            add(source, f"/runtime/python-home/lib/{python_name}/{relative.as_posix()}")
    # Source-less stdlib extension wheels are not imported. Only trusted installed
    # lib-dynload files participate, and each dependency is explicitly listed.
    dynamic_sources = [Path(e["source"]) for e in files.values() if e["source"].endswith(".so")]
    for executable, target in executables:
        add(executable, target)
        dynamic_sources.append(executable)
    multiarch = "aarch64-linux-gnu" if platform.machine() == "aarch64" else "x86_64-linux-gnu"
    ocr_library = Path("/usr/lib") / multiarch / "libtesseract.so.5"
    ocr_data = Path("/usr/share/tesseract-ocr/5/tessdata/eng.traineddata")
    if ocr_library.is_file() and ocr_data.is_file():
        add(ocr_library, "/runtime/lib/libtesseract.so.5")
        add(ocr_data, "/runtime/tessdata/eng.traineddata")
        dynamic_sources.append(ocr_library)
    for binary in dynamic_sources:
        try:
            result = subprocess.run(["/usr/bin/ldd", str(binary.resolve())], capture_output=True, check=True, text=True, timeout=5, env={"PATH": "/usr/bin:/bin"})
        except (OSError, subprocess.SubprocessError):
            raise PipelineError("runtime-dependencies-unavailable") from None
        for line in result.stdout.splitlines():
            tokens = line.strip().split()
            paths = [token for token in tokens if token.startswith("/")]
            if "not found" in line:
                raise PipelineError("runtime-dependencies-unavailable")
            for value in paths:
                library = Path(value)
                add(library, f"/runtime/lib/{library.name}")
    package = project_root / "src" / "link_processing"
    for relative in ("__init__.py", "contracts.py", "diagnostics.py", "input/__init__.py", "input/bookmarks.py", "input/normalize.py", "input/page_files.py", "collect/__init__.py", "collect/url_policy.py", "collect/scope.py", "collect/publication_dates.py", "collect/video_transcripts.py", "collect/hls_captions.py", "collect/podcast_transcripts.py", "collect/embedded_documents.py", "collect/image_text.py"):
        source = package / relative
        if source.is_file():
            add(source, "/runtime/package/link_processing/" + relative)
    try:
        import idna
    except ImportError:
        raise PipelineError("runtime-dependencies-unavailable") from None
    idna_root = Path(idna.__file__).parent
    for source in sorted(idna_root.glob("*.py")):
        add(source, "/runtime/package/idna/" + source.name)
    # Pure Python parsers only. YAML uses BaseLoader nodes without constructors;
    # no compiled YAML loader or plugin entrypoints enter the worker runtime.
    import importlib.util
    for name in ("yaml", "markdown_it", "mdurl", "pypdf"):
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            raise PipelineError("runtime-dependencies-unavailable")
        package_root = Path(spec.origin).parent
        for source in sorted(package_root.rglob("*.py")):
            add(source, "/runtime/package/" + name + "/" + source.relative_to(package_root).as_posix())
    workers = {}
    for name in ("bookmarks", "normalize_text", "render_markdown", "file_type_probe", "scope_project", "hls_captions", "page_file", "embedded_document", "image_text"):
        script = project_root / "workers" / f"{name}.py"
        if script.is_file():
            add(script, f"/runtime/workers/{name}.py")
            workers[name] = ["/runtime/python", "-B", f"/runtime/workers/{name}.py", "/input/data", "/output/result.json"]
    probe = Path(__file__).with_name("probe_worker.py")
    add(probe, "/runtime/workers/security_probe.py")
    add(Path(__file__).with_name("bootstrap.py"), "/runtime/workers/bootstrap.py")
    for name, mode in (("security_probe", "probe"), ("security_timeout", "timeout"), ("security_output_limit", "output-limit"), ("security_memory_limit", "memory-limit")):
        workers[name] = ["/runtime/python", "-B", "/runtime/workers/security_probe.py", mode]
    environment = {"PYTHONHOME": "/runtime/python-home", "PYTHONPATH": "/runtime/package", "LD_LIBRARY_PATH": "/runtime/lib"}
    if node is not None and node_modules is not None:
        script = project_root / "workers" / "html_extract.mjs"
        if not script.is_file():
            raise PipelineError("runtime-worker-unavailable")
        add(script, "/runtime/workers/html_extract.mjs")
        add(project_root / "workers" / "publication_dates.mjs", "/runtime/workers/publication_dates.mjs")
        for source in sorted(node_modules.rglob("*")):
            relative = source.relative_to(node_modules)
            if source.is_file() and source.suffix in {".js", ".mjs", ".cjs", ".json", ".node", ".wasm"} and not any(part in {".cache", ".bin", "test", "tests", "docs", "examples"} for part in relative.parts):
                add(source, "/runtime/node_modules/" + relative.as_posix())
        workers["html_extract"] = ["/runtime/node", "--jitless", "--max-old-space-size=256", "/runtime/workers/html_extract.mjs", "/input/data", "/output/result.json"]
        environment["NODE_PATH"] = "/runtime/node_modules"
    data = canonical_json({"schema_version": 1, "files": sorted(files.values(), key=lambda entry: entry["destination"]), "workers": workers, "environment": environment})
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return hashlib.sha256(data).hexdigest()
