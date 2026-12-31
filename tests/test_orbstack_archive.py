from pathlib import Path

import pytest

from link_processing.contracts import PipelineError
from link_processing.operations.orbstack_archive import safe_archive_path, stable_state


def test_restored_configuration_uses_durable_guest_state_and_preserves_unique_settings():
    import tomllib
    from link_processing.operations.orbstack_archive_guest import installed_configuration
    text=installed_configuration('''state_dir = "/tmp/old-state"
provider = "codex-subscription"
redirect_allowed_hosts = ["example.org"]
[security]
runtime_manifest = "/tmp/old-state/runtime/runtime-manifest.json"
[review]
provider_timeout_seconds = 180
''', Path('/home/example/.local/share/link-processing-orbstack/private-state'))
    result=tomllib.loads(text)
    assert result['state_dir']=='/home/example/.local/share/link-processing-orbstack/private-state'
    assert result['provider']=='codex-subscription' and result['redirect_allowed_hosts']==['example.org']
    assert result['security']['runtime_manifest'].endswith('/private-state/runtime-unconfigured.json')
    assert result['review']['provider_timeout_seconds']==180
    from link_processing.operations.runtime import replace_runtime_field
    refreshed=tomllib.loads(replace_runtime_field(text,Path('/replacement-pin.json')))
    assert refreshed['security']['runtime_manifest']=='/replacement-pin.json'


@pytest.mark.parametrize('path', ['../../approval.key', 'documents/../../AGENTS.md',
                                 'media/a/b/../../../config/local.toml',
                                 'migration-state/approval.key', '/tmp/private',
                                 'documents/links-to-review.md/child'])
def test_publication_cannot_select_code_credentials_or_outside_paths(path):
    with pytest.raises(PipelineError, match='orbstack-invalid-archive-path'):
        safe_archive_path(path)


@pytest.mark.parametrize('path', ['documents/' + 'a' * 32 + '/source-article-part1.md',
                                 'media/document/capture/attachment-1.png',
                                 'documents/links-to-review.md', 'quarantine/urls-to-review.md'])
def test_fixed_archive_destinations_remain_available(path):
    assert safe_archive_path(path) == path


def test_projection_wip_can_be_detected_across_a_long_capture(tmp_path):
    projection = tmp_path / 'documents/links-to-review.md'
    projection.parent.mkdir()
    projection.write_bytes(b'original projection')
    before = stable_state(tmp_path)
    projection.write_bytes(b'owner edit during capture')
    assert stable_state(tmp_path) != before


def test_native_cli_accepts_an_explicit_provider_without_changing_default(monkeypatch):
    from link_processing import cli
    from types import SimpleNamespace
    marker = object()
    supplied = []
    monkeypatch.setattr(cli, '_require_preflight', lambda _: None)
    monkeypatch.setattr(cli, 'evaluate', lambda settings, provider: supplied.append(provider) or {})
    monkeypatch.setattr(cli, 'save_baseline', lambda *args: None)
    monkeypatch.setattr(cli, 'StateStore', lambda *args, **kwargs: DummyState())

    class DummyState:
        def __enter__(self): return self
        def __exit__(self, *args): pass

    result = cli.execute(cli.parser().parse_args(['evaluate']), provider_factory=lambda **kwargs: marker)
    assert result['status'] == 'baseline-passed' and supplied == [marker]


def publication_process(files):
    import hashlib
    import io
    import json
    import tarfile
    from types import SimpleNamespace
    content = io.BytesIO()
    manifest = json.dumps({'generation_id': 'b' * 32, 'files': {
        name: {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}
        for name, data in files.items()}}).encode()
    with tarfile.open(fileobj=content, mode='w') as archive:
        for name, data in [('manifest.json', manifest), *files.items()]:
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
    return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(content.getvalue()),
                           wait=lambda **kwargs: 0, poll=lambda: 0)


def test_publication_preserves_exact_bytes_and_existing_revisions(monkeypatch, tmp_path):
    from link_processing.operations import orbstack_archive as module
    name = 'documents/' + 'a' * 32 + '/source-article-part1.md'
    original = tmp_path / 'documents' / ('c' * 32) / 'old-article-part1.md'
    original.parent.mkdir(parents=True)
    original.write_bytes(b'Unchanged historical capture.')
    data = b'Exact new source bytes.\n'
    monkeypatch.setattr(module, 'guest_process', lambda *args: publication_process({name: data}))
    result = module.publish_archive(None, tmp_path)
    assert result['files_added_or_updated'] == 1
    assert (tmp_path / name).read_bytes() == data
    assert original.read_bytes() == b'Unchanged historical capture.'
    assert not (tmp_path / 'tmp').exists()


def test_publication_refuses_immutable_revision_collision(monkeypatch, tmp_path):
    from link_processing.operations import orbstack_archive as module
    name = 'documents/' + 'a' * 32 + '/source-article-part1.md'
    existing = tmp_path / name
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b'Owner work in progress.')
    monkeypatch.setattr(module, 'guest_process', lambda *args: publication_process({name: b'Different bytes.'}))
    with pytest.raises(PipelineError, match='orbstack-existing-archive-mismatch'):
        module.publish_archive(None, tmp_path)
    assert existing.read_bytes() == b'Owner work in progress.'


def test_publication_refuses_projection_edit_during_capture(monkeypatch, tmp_path):
    from link_processing.operations import orbstack_archive as module
    name = 'documents/links-to-review.md'
    existing = tmp_path / name
    existing.parent.mkdir()
    existing.write_bytes(b'Previous selection.')
    before = module.stable_state(tmp_path)
    existing.write_bytes(b'Owner edit during capture.')
    monkeypatch.setattr(module, 'guest_process', lambda *args: publication_process({name: b'New selection.'}))
    with pytest.raises(PipelineError, match='orbstack-existing-archive-mismatch'):
        module.publish_archive(None, tmp_path, expected_stable=before)
    assert existing.read_bytes() == b'Owner edit during capture.'


def test_publication_rejects_unapproved_destination_before_writes(monkeypatch, tmp_path):
    from link_processing.operations import orbstack_archive as module
    monkeypatch.setattr(module, 'guest_process', lambda *args: publication_process({'AGENTS.md': b'Untrusted directive.'}))
    with pytest.raises(PipelineError, match='orbstack-invalid-archive-path'):
        module.publish_archive(None, tmp_path)
    assert not (tmp_path / 'AGENTS.md').exists()
