"""The optional host must not copy source archives or relax machine guards."""
import io
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest

from link_processing.contracts import PipelineError
from link_processing.operations.orbstack import OrbStack, ROOT_FILES, execute, source_bundle


def test_transfer_excludes_archives_private_state_and_credentials(tmp_path):
    for name in ROOT_FILES:
        (tmp_path / name).write_text("trusted manifest")
    for name in ("src/module.py", "tests/test_fixture.py", "workers/parser.py", "scripts/benchmarks/fixture.py",
                 "documents/private.md", "media/original.pdf", "config/local.toml",
                 ".aws/credentials", ".codex/config.toml", "inputs/notes.md", "scripts/utilities/excluded.py"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("trusted fixture" if name.startswith(("src/", "tests/", "workers/", "scripts/benchmarks/")) else "excluded sentinel")
    raw = source_bundle(tmp_path)
    assert b"excluded sentinel" not in raw
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        assert set(archive.getnames()) == {*ROOT_FILES, "src/module.py", "tests/test_fixture.py", "workers/parser.py", "scripts/benchmarks/fixture.py"}


def test_source_symlink_cannot_smuggle_a_private_file(tmp_path):
    for name in ROOT_FILES:
        (tmp_path / name).write_text("manifest")
    (tmp_path / "src").mkdir()
    (tmp_path / "private").write_text("private sentinel")
    (tmp_path / "src/hidden.py").symlink_to(tmp_path / "private")
    with pytest.raises(PipelineError, match="orbstack-source-symlink"):
        source_bundle(tmp_path)


@pytest.mark.parametrize("key,value", [("isolated", b"false"), ("isolate_network", b"false"),
                                      ("forward_ssh_agent", b"true"), ("mounts", b"/Users:/mac")])
def test_existing_machine_with_host_access_is_refused(monkeypatch, key, value):
    monkeypatch.setattr("shutil.which", lambda _: "/trusted/orb")
    orb = OrbStack("dedicated-test")
    values = {"isolated": b"true", "isolate_network": b"true", "forward_ssh_agent": b"false", "mounts": b""}
    values[key] = value
    monkeypatch.setattr(orb, "command", lambda *args, **kwargs: values[args[-1].split(".")[-1]])
    with pytest.raises(PipelineError, match="orbstack-machine-not-isolated"):
        orb.verify()


def test_orbstack_is_explicit_and_does_not_replace_native_linux(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Linux")
    with pytest.raises(PipelineError, match="orbstack-macos-only"):
        execute(SimpleNamespace(action="status", machine="test"), Path.cwd())
    from link_processing import cli
    monkeypatch.setattr(cli, "run_preflight", lambda _: SimpleNamespace(operational=lambda: {"ok": True}))
    assert cli.execute(cli.parser().parse_args(["preflight"])) == {"ok": True}
