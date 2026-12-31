"""Operational browser failures remain precise without exposing source or control data."""
import json
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest

from link_processing.collect.chrome_mediator import BrowserError, BrowserSettings, ExistingChromeMediator, _bounded_browser_process
from link_processing.collect.egress import ReadGrant
from link_processing.contracts import PipelineError
from link_processing.diagnostics import safe_diagnostic


class Pacing:
    @contextmanager
    def operation(self, *args):
        yield object()


def mediator():
    instance = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/SECRET'),
        Pacing(), object(), resolver=lambda _: ('8.8.8.8',))
    # Low-level operation fixtures bypass capture(), which normally binds this.
    instance._pacing_host = 'example.com'
    return instance


def skip_bridge(instance, monkeypatch):
    monkeypatch.setattr(instance, '_bridge_preflight', lambda: setattr(instance, '_bridge_checked', True))


def test_missing_executable_diagnostic_has_no_path_or_exception_message(tmp_path):
    with pytest.raises(BrowserError) as caught:
        _bounded_browser_process([str(tmp_path/'SECRET-absent')], None, 1, 1024, {})
    detail = caught.value.diagnostic
    assert caught.value.code == 'browser-operation-failed'
    assert detail['reason'] == 'executable-unavailable'
    assert detail['browser_phase'] == 'process'
    assert not detail['retryable']
    assert 'SECRET' not in json.dumps(detail) and 'SECRET' not in str(caught.value)


@pytest.mark.parametrize('endpoint', ['ws://127.0.0.1:SECRET/devtools/browser/SECRET',
    'ws://127.0.0.1:99999/devtools/browser/SECRET', 'ws://127.0.0.1:0/devtools/browser/SECRET',
    'ws://[SECRET/devtools/browser/SECRET'])
def test_invalid_control_port_is_bounded_setup_error(endpoint):
    from link_processing.collect.adapters import AdapterError
    with pytest.raises(AdapterError) as caught:
        ExistingChromeMediator(BrowserSettings(endpoint), Pacing(), object())
    assert caught.value.code == 'invalid-browser-setup'
    assert str(caught.value) == 'invalid-browser-setup'


@pytest.mark.parametrize('program, expected', [
    ('import sys; print("SECRET source"); print("SECRET cookie",file=sys.stderr); sys.exit(7)', 'command-exit'),
    ('import time; time.sleep(5)', 'deadline'),
    ('print("x"*4096)', 'response-byte-limit'),
])
def test_subprocess_failures_report_fixed_reason_counts_only(program, expected):
    with pytest.raises(BrowserError) as caught:
        _bounded_browser_process([sys.executable, '-c', program], None, .05 if expected=='deadline' else 2, 512, {})
    detail = caught.value.diagnostic
    assert detail['reason'] == expected
    assert detail['elapsed_ms'] >= 0 and detail['response_bytes'] >= 0
    if expected == 'command-exit': assert detail['process_exit_code'] == 7
    assert 'SECRET' not in json.dumps(detail)


def test_stalled_stdin_reader_respects_total_deadline_and_is_reaped(monkeypatch):
    processes = []
    original_popen = subprocess.Popen
    def tracked(*args, **kwargs):
        process = original_popen(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(subprocess, 'Popen', tracked)
    started = time.monotonic()
    with pytest.raises(BrowserError) as caught:
        _bounded_browser_process([sys.executable, '-c', 'import time; time.sleep(5)'],
            b'installed projection fixture '*100000, .05, 1024, {})
    assert caught.value.code == 'browser-time-budget'
    assert caught.value.diagnostic['reason'] == 'deadline'
    assert time.monotonic()-started < 1
    assert len(processes) == 1 and processes[0].poll() is not None
    assert processes[0].stdin.closed and processes[0].stdout.closed


def test_large_stdin_and_stdout_are_serviced_together_without_deadlock():
    program = 'import os,sys; os.write(1,b"x"*200000); value=sys.stdin.buffer.read(); os.write(1,str(len(value)).encode())'
    result = _bounded_browser_process([sys.executable, '-c', program], b'input'*100000, 2, 300000, {})
    assert result == b'x'*200000 + b'500000'


@pytest.mark.parametrize('exception, expected', [(ConnectionRefusedError('SECRET endpoint'), 'bridge-unreachable'),
    (TimeoutError('SECRET endpoint'), 'bridge-timeout'), (OSError('SECRET endpoint'), 'bridge-connect-failed')])
def test_bridge_failure_prevents_cli_launch_and_source_tab_access(monkeypatch, exception, expected):
    instance = mediator()
    calls = []
    def fail(address, timeout):
        assert address == ('127.0.0.1', 9222) and timeout <= 2
        raise exception
    monkeypatch.setattr(socket, 'create_connection', fail)
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process', lambda *args: calls.append(args))
    with pytest.raises(BrowserError) as caught:
        instance.capture(ReadGrant('https://example.com/article'))
    detail = caught.value.diagnostic
    assert detail['reason'] == expected and detail['browser_phase'] == 'bridge'
    assert detail['browser_operation'] == 'create-tab' and detail['retryable']
    assert calls == []
    assert not instance.tab_created
    assert 'SECRET' not in json.dumps(detail) and 'example.com' not in json.dumps(detail)


def test_healthy_tcp_bridge_does_not_claim_websocket_health_and_is_checked_once(monkeypatch):
    instance = mediator()
    connections = []
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
    monkeypatch.setattr(socket, 'create_connection', lambda *args, **kwargs: connections.append(args) or Connection())
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process', lambda *args: b'{"data":{}}')
    instance._operation(['tab','new'], platform='article')
    instance._operation(['wait','--load','domcontentloaded'], platform='article')
    assert len(connections) == 1 and instance._bridge_checked


@pytest.mark.parametrize('output, expected', [(b'SECRET invalid JSON', 'invalid-envelope-json'),
    (b'[]', 'invalid-envelope-shape'), (b'{"success":"SECRET"}', 'invalid-envelope-shape'),
    (b'{"success":false,"error":"SECRET source with cookies"}', 'command-reported-failure'),
    (b'{"success":true,"data":["SECRET"]}', 'invalid-command-data')])
def test_protocol_failures_report_no_raw_envelope(monkeypatch, output, expected):
    instance = mediator(); skip_bridge(instance, monkeypatch)
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process', lambda *args: output)
    with pytest.raises(BrowserError) as caught:
        instance._operation(['open','https://example.com/SECRET'], platform='article')
    detail = caught.value.diagnostic
    assert detail['reason'] == expected and detail['browser_phase'] == 'protocol'
    assert detail['browser_operation'] == 'navigate'
    assert 'SECRET' not in json.dumps(detail)


def test_pinned_target_change_reports_lifecycle_without_target_identity(monkeypatch):
    instance = mediator(); skip_bridge(instance, monkeypatch)
    instance.target_id = 'SECRET original tab'
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process', lambda *args: b'{"data":{"targetId":"SECRET other tab"}}')
    with pytest.raises(BrowserError) as caught:
        instance._operation(['wait','--load','domcontentloaded'], platform='article')
    detail = caught.value.diagnostic
    assert caught.value.code == 'browser-target-changed'
    assert detail['browser_phase'] == 'tab' and detail['reason'] == 'target-changed'
    assert detail['browser_operation'] == 'wait-ready'
    assert 'SECRET' not in json.dumps(detail)


def test_command_exit_rechecks_cached_bridge_without_inspecting_cli_text(monkeypatch):
    instance = mediator(); instance._bridge_checked = True
    def exit(*args):
        raise BrowserError('browser-operation-failed', {'browser_phase':'process', 'reason':'command-exit', 'process_exit_code':1})
    def fail(address, timeout): raise ConnectionRefusedError('SECRET')
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process', exit)
    monkeypatch.setattr(socket, 'create_connection', fail)
    with pytest.raises(BrowserError) as caught:
        instance._operation(['open','https://example.com/SECRET'], platform='article')
    detail = caught.value.diagnostic
    assert detail['reason'] == 'bridge-unreachable' and detail['process_exit_code'] == 1
    assert detail['browser_operation'] == 'navigate' and detail['retryable']
    assert 'SECRET' not in json.dumps(detail)


@pytest.mark.parametrize('projection, reason', [(None,'projection-shape'),
    ({'schema_version':True,'status':'captured'},'projection-schema'),
    ({'schema_version':1,'status':'SECRET unknown source'},'projection-status'),
    ({'schema_version':1,'status':'captured','html':['SECRET'],'url':'https://example.com'},'projection-shape')])
def test_projection_failure_reports_stage_without_source_status(monkeypatch, projection, reason):
    instance = mediator()
    def operation(args, **kwargs):
        if kwargs.get('stdin')==instance.location_projection:
            return {'result':{'schema_version':1,'url':'https://example.com/article'}}
        return {'result':projection} if args == ['eval','--stdin'] else {}
    monkeypatch.setattr(instance, '_operation', operation)
    with pytest.raises(BrowserError) as caught:
        instance.capture(ReadGrant('https://example.com/article'))
    detail = caught.value.diagnostic
    assert detail['browser_phase'] == 'projection' and detail['reason'] == reason
    assert detail['browser_operation'] == 'project-main'
    assert 'SECRET' not in json.dumps(detail) and 'browser_status' not in detail


def test_browser_diagnostic_allowlist_rejects_payload_keys_and_boolean_counts():
    assert safe_diagnostic({'browser_phase':'SECRET', 'browser_operation':'SECRET', 'browser_status':'SECRET',
        'process_exit_code':True,'response_bytes':-1,'stderr':'SECRET', 'url':'https://SECRET',
        'targetId':'SECRET', 'browser_actions':2}) == {'browser_actions':2}


def test_browser_diagnostic_survives_supervisor_and_cli_error_wrappers(monkeypatch, capsys):
    import link_processing.cli as cli
    error = BrowserError('browser-operation-failed', {'stage':'capture','browser_phase':'bridge',
        'browser_operation':'create-tab','reason':'bridge-unreachable','retryable':True})
    wrapped = PipelineError(error.code, error.diagnostic)
    monkeypatch.setattr(cli, 'execute', lambda args: (_ for _ in ()).throw(wrapped))
    assert cli.main(['status']) == 2
    response = json.loads(capsys.readouterr().err)
    assert response == {'status':'failed','code':'browser-operation-failed','diagnostic':error.diagnostic}
