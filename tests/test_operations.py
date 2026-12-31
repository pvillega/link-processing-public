import threading
from pathlib import Path
import pytest
from link_processing.operations.runtime import replace_runtime_field
from link_processing.operations.status import summarize_status
from link_processing.operations.bridge import TunnelKeepalive
from link_processing.contracts import PipelineError


def test_refresh_changes_only_security_pin():
    import tomllib
    text = '# retain comment\nprovider="codex-subscription"\n[security]\nruntime_manifest="/old"\n[ browser ]\nendpoint="ws://127.0.0.1:9222/private"\n'
    updated = replace_runtime_field(text, Path('/new'))
    assert '# retain comment' in updated
    expected = tomllib.loads(text)
    expected['security']['runtime_manifest'] = '/new'
    assert tomllib.loads(updated) == expected


def test_refresh_rejects_missing_security_pin():
    with pytest.raises(PipelineError):
        replace_runtime_field('[browser]\nendpoint="ws://127.0.0.1:9222"', Path('/new'))


def test_summary_distinguishes_resources_and_bounds_errors():
    rows = [{'code': 'fragment-progress', 'resource_id': r, 'diagnostic': {'stage': 'screen', 'completed': i}} for r, i in [('a', 1), ('b', 2), ('a', 3)]]
    rows += [{'code': 'upstream-error', 'diagnostic': {'index': i}} for i in range(20)]
    report = summarize_status({'job_id': 'job', 'diagnostics': rows})
    assert [r['diagnostic']['completed'] for r in report['latest_progress']] == [3, 2]
    assert len(report['errors']) == 8
    assert 'diagnostics' not in report


def test_keepalive_is_finite_and_stops_on_cancellation():
    seen = threading.Event()
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def connect(address, timeout):
        assert address == ('127.0.0.1', 9222)
        assert timeout == 1
        seen.set()
        return Connection()
    keeper = TunnelKeepalive('ws://127.0.0.1:9222/private', interval=.001, maximum=2, connect=connect)
    with pytest.raises(RuntimeError):
        with keeper:
            assert seen.wait(1)
            raise RuntimeError()
    assert not keeper.thread.is_alive()
    assert 1 <= keeper.attempts <= 2
    assert keeper.operational()['chrome_readiness_checked'] is False
    assert 'private' not in str(keeper.operational())


def test_keepalive_never_resolves_hostname_or_public_target():
    for endpoint in ['ws://localhost:9222', 'ws://example.org:9222', 'ws://192.168.1.1:9222']:
        with TunnelKeepalive(endpoint, connect=lambda *a, **kw: pytest.fail('must not connect')) as keeper:
            assert keeper.thread is None


def test_refresh_atomically_preserves_settings_and_uses_private_mode(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from link_processing.operations.runtime import refresh_runtime
    import link_processing.operations.runtime as module
    (tmp_path / 'node_modules').mkdir()
    config = tmp_path / 'local.toml'
    text = '[security]\nruntime_manifest="/old"\n[browser]\nendpoint="ws://127.0.0.1:9222/private"\n'
    config.write_text(text)
    state = tmp_path / 'state'; state.mkdir()
    monkeypatch.setattr(module, 'build_runtime_manifest', lambda *a, **kw: '0' * 64)
    monkeypatch.setattr(module.shutil, 'which', lambda name: '/usr/bin/node')
    result = refresh_runtime(config, SimpleNamespace(state_dir=state, project_root=tmp_path))
    assert result['requires_preflight_and_evaluate'] is True
    assert 'endpoint="ws://127.0.0.1:9222/private"' in config.read_text()
    assert config.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob('.runtime-refresh-*'))
    assert 'private' not in str(result)


def test_refresh_refuses_config_changed_during_pin(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from link_processing.operations.runtime import refresh_runtime
    import link_processing.operations.runtime as module
    (tmp_path / 'node_modules').mkdir()
    config = tmp_path / 'local.toml'; config.write_text('[security]\nruntime_manifest="/old"\n')
    def build(*a, **kw):
        config.write_text('[security]\nruntime_manifest="/other-owner-change"\n')
        return '0' * 64
    monkeypatch.setattr(module, 'build_runtime_manifest', build)
    monkeypatch.setattr(module.shutil, 'which', lambda name: '/usr/bin/node')
    with pytest.raises(PipelineError, match='config-changed-during-refresh'):
        refresh_runtime(config, SimpleNamespace(state_dir=tmp_path, project_root=tmp_path))
    assert 'other-owner-change' in config.read_text()
    assert not list(tmp_path.glob('.runtime-refresh-*'))


def test_summary_reports_capture_and_review_phases_without_calling_them_errors():
    rows = [
        {'code': 'phase-start', 'resource_id': 'a', 'at': 1, 'diagnostic': {'stage': 'capture', 'elapsed_ms': 0}},
        {'code': 'phase-complete', 'resource_id': 'a', 'at': 2, 'diagnostic': {'stage': 'capture', 'elapsed_ms': 1000}},
        {'code': 'phase-start', 'resource_id': 'a', 'at': 2, 'diagnostic': {'stage': 'screen', 'review_object': 'original-source', 'elapsed_ms': 0}},
    ]
    report = summarize_status({'diagnostics': rows})
    assert report['errors'] == []
    assert len(report['phase_progress']) == 2
    assert report['active_phases'][0]['diagnostic']['review_object'] == 'original-source'
    assert report['phase_progress'][0]['diagnostic']['elapsed_ms'] == 1000


def test_phase_events_do_not_evict_operational_failure():
    rows = [{'code': 'provider-incomplete', 'resource_id': 'a', 'diagnostic': {'stage': 'screen'}}]
    rows += [{'code': 'phase-complete', 'resource_id': 'a', 'diagnostic': {'stage': 'capture', 'elapsed_ms': i}} for i in range(20)]
    report = summarize_status({'diagnostics': rows})
    assert report['errors'][0]['code'] == 'provider-incomplete'
    assert len(report['phase_progress']) == 1
    assert report['phase_progress'][0]['diagnostic']['elapsed_ms'] == 19


def test_operational_cli_parses_reusable_commands():
    from link_processing.cli import parser
    assert parser().parse_args(['runtime-refresh']).command == 'runtime-refresh'
    summary = parser().parse_args(['status', '--job', 'a' * 32, '--summary'])
    assert summary.summary
    repair = parser().parse_args(['repair-references', 'a' * 32, '--target-resource', 'b' * 32, '--browser'])
    assert repair.target_resource == ['b' * 32] and repair.browser
    layout = parser().parse_args(['browser-layout', 'https://example.org/article'])
    assert layout.browser


def test_refresh_refuses_symlink_parent_before_manifest_creation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import link_processing.operations.runtime as module
    real = tmp_path / 'real'; real.mkdir()
    config = real / 'local.toml'; config.write_text('[security]\nruntime_manifest="/old"\n')
    alias = tmp_path / 'alias'; alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(module, 'build_runtime_manifest', lambda *a, **kw: pytest.fail('must reject before pinning'))
    with pytest.raises(PipelineError, match='invalid-config'):
        module.refresh_runtime(alias / 'local.toml', SimpleNamespace())
    assert '"/old"' in config.read_text()


def test_terminal_status_has_no_active_review_even_after_incomplete_phase():
    report = summarize_status({'state': 'operational-failed', 'diagnostics': [
        {'code': 'phase-start', 'resource_id': 'a', 'diagnostic': {'stage': 'screen'}}]})
    assert report['active_phases'] == []
    assert report['phase_progress'][0]['diagnostic']['stage'] == 'screen'
