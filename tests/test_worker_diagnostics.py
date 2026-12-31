"""Synthetic worker failures expose only exit-selected enums, never payloads."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from link_processing.contracts import PipelineError
from link_processing.pipeline import decode_worker
from link_processing.security.errors import SecurityCode
from link_processing.security.launcher import BubblewrapLauncher, SandboxSettings, WorkerResult, worker_exit_diagnostic


@pytest.mark.parametrize('code,phase,reason', [
    (20, 'input', 'input-size-limit'),
    (21, 'input', 'invalid-input-json'),
    (22, 'input', 'invalid-input-schema'),
    (23, 'input', 'invalid-source-url'),
    (24, None, 'source-block-limit'),
    (25, 'fidelity', 'sentinel-mismatch'),
    (26, 'fidelity', 'source-secret-url'),
    (27, 'fidelity', 'invalid-observation'),
    (28, 'fidelity', 'markdown-sentinel-mismatch'),
    (29, 'conversion', 'markdown-conversion-failed'),
    (30, 'scope', 'source-embedded-object-limit'),
    (40, 'input', 'stage-failed'),
    (41, 'dom-parse', 'stage-failed'),
    (42, 'scope', 'stage-failed'),
    (43, 'projection', 'stage-failed'),
    (44, 'conversion', 'stage-failed'),
    (45, 'fidelity', 'stage-failed'),
    (46, 'output', 'stage-failed'),
])
def test_known_exit_codes_are_exactly_scoped_to_html_worker(code, phase, reason):
    expected = {'stage': 'capture', 'worker_kind': 'html_extract',
                'worker_reason': reason, 'process_exit_code': code}
    if phase is not None:
        expected['worker_phase'] = phase
    assert worker_exit_diagnostic('html_extract', code) == expected
    assert worker_exit_diagnostic('bookmarks', code) == {}
    assert worker_exit_diagnostic(None, code) == {}


@pytest.mark.parametrize('code', [1, 2, 31, 39, 47, 127, -9, -24])
def test_unknown_exit_and_signal_remain_bounded_without_inferred_cause(code):
    diagnostic = worker_exit_diagnostic('html_extract', code)
    assert diagnostic['worker_reason'] == 'worker-process-failed'
    assert 'worker_phase' not in diagnostic
    assert diagnostic['process_signal' if code < 0 else 'process_exit_code'] == abs(code)
    assert worker_exit_diagnostic('html_extract', 0) == {}
    assert worker_exit_diagnostic('html_extract', True) == {}


@pytest.mark.parametrize('exit_code', [2, 25])
def test_launcher_discarded_streams_cannot_supply_diagnostic_text(exit_code):
    process = subprocess.Popen([sys.executable, '-c',
        'import sys; print("PRIVATE_SENTINEL"); print("sentinel-mismatch PRIVATE_SENTINEL", file=sys.stderr); sys.exit(' + str(exit_code) + ')'],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    diagnostic = {}
    try:
        code = BubblewrapLauncher(SandboxSettings())._wait(process, diagnostic, worker_kind='html_extract')
    finally:
        process.stdout.close()
        process.stderr.close()
    assert code is SecurityCode.WORKER_FAILED
    assert diagnostic['worker_reason'] == ('sentinel-mismatch' if exit_code == 25 else 'worker-process-failed')
    assert 'PRIVATE_SENTINEL' not in repr(diagnostic)


def test_optional_worker_diagnostic_preserves_positional_api_and_is_sanitized():
    original = WorkerResult(SecurityCode.WORKER_FAILED, None, 'a' * 64)
    assert original.runtime_sha256 == 'a' * 64 and original.diagnostic == {}
    detail = dict(worker_exit_diagnostic('html_extract', 25), error='PRIVATE_SENTINEL', worker_phase='PRIVATE_SENTINEL')
    failed = WorkerResult(SecurityCode.WORKER_FAILED, None, 'a' * 64, detail)
    assert 'PRIVATE_SENTINEL' not in repr(failed)
    with pytest.raises(PipelineError) as caught:
        decode_worker(failed, maximum=4096)
    assert caught.value.code == 'worker-failed'
    assert caught.value.diagnostic == failed.diagnostic
    legacy = SimpleNamespace(ok=False, output=None, code='worker-failed')
    with pytest.raises(PipelineError) as caught:
        decode_worker(legacy, maximum=4096)
    assert caught.value.diagnostic == {}


def _run_worker(tmp_path, data, output=None):
    node = shutil.which('node')
    root = Path(__file__).resolve().parents[1]
    if node is None or not (root / 'node_modules').is_dir():
        pytest.skip('Locked offline Node dependencies unavailable')
    source = tmp_path / 'input.json'
    source.write_bytes(data)
    return subprocess.run([node, str(root / 'workers/html_extract.mjs'), str(source), str(output or tmp_path / 'output.json')],
        capture_output=True, check=False, timeout=30)


@pytest.mark.parametrize('value,expected', [
    (b'{PRIVATE_SENTINEL', 21),
    (b'[]', 22),
    (json.dumps({'schema_version': 1, 'html': '<article>PRIVATE_SENTINEL</article>', 'url': 'not a URL', 'kind': 'article'}).encode(), 23),
    (json.dumps({'schema_version': 1, 'html': '<article>PRIVATE_SENTINEL</article>', 'url': 'file:///PRIVATE_SENTINEL', 'kind': 'article'}).encode(), 23),
])
def test_actual_html_worker_known_failure_exit_never_exposes_input(tmp_path, value, expected):
    result = _run_worker(tmp_path, value)
    assert result.returncode == expected
    assert result.stdout == b'' and result.stderr == b'extract-failed\n'


def test_actual_html_worker_output_stage_failure_is_bounded(tmp_path):
    data = json.dumps({'schema_version': 1,
        'html': '<html><head><title>Fixture</title></head><body><article><h1>Original title</h1><p>Exact synthetic content.</p></article></body></html>',
        'url': 'https://example.com/article', 'kind': 'article',
        'observation': {'response_complete': True, 'expected_pages': 1, 'observed_pages': 1, 'end_observed': True}}).encode()
    result = _run_worker(tmp_path, data, tmp_path / 'PRIVATE_SENTINEL' / 'output.json')
    assert result.returncode == 46
    assert result.stdout == b'' and result.stderr == b'extract-failed\n'
    success = _run_worker(tmp_path, data)
    assert success.returncode == 0
    output = json.loads((tmp_path / 'output.json').read_text())
    assert output['schema_version'] == 1 and output['complete']
    assert output['body_markdown'] == '# Original title\n\nExact synthetic content.'
    assert not any(key.startswith('worker_') for key in output)
