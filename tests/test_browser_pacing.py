"""A browser challenge applies to its site, not unrelated article hosts."""
import pytest

from link_processing.collect.chrome_mediator import BrowserSettings, ExistingChromeMediator
from link_processing.collect.pacing import PacingGate, PacingStopped
from link_processing.operations.browser_pacing import preserve_legacy_browser_stops
from link_processing.contracts import PipelineError, canonical_json
from link_processing.archive.reference_receipts import CandidateReceipts
from link_processing.state import new_id
from test_archive_audit import archive


def test_browser_stop_is_local_to_host_and_shared_across_its_adapters(tmp_path):
    gate = PacingGate(tmp_path, clock=lambda: 100., sleep=lambda _: None)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), gate, None)
    mediator._pacing_host = 'example.org'
    blocked = mediator._pacing_platform('article')
    with gate.operation(blocked, 'configured-laptop') as feedback:
        feedback.challenge = True
    mediator._pacing_host = 'other.example.org'
    with gate.operation(mediator._pacing_platform('article'), 'configured-laptop'):
        pass
    mediator._pacing_host = 'example.org'
    with pytest.raises(PacingStopped, match='bot-challenge'):
        with gate.operation(mediator._pacing_platform('documentation'), 'configured-laptop'):
            pytest.fail('challenged host must stay stopped')
    assert mediator._pacing_platform('x') == 'x'


def test_copying_legacy_stop_preserves_both_original_and_host_stop(tmp_path):
    gate = PacingGate(tmp_path, clock=lambda: 100., sleep=lambda _: None)
    with gate.operation('article', 'configured-laptop') as feedback:
        feedback.challenge = True
    gate.preserve_stop('article', 'host:example.org', 'configured-laptop')
    for key in ('article', 'host:example.org'):
        with pytest.raises(PacingStopped, match='bot-challenge'):
            with gate.operation(key, 'configured-laptop'):
                pytest.fail('migration must not clear a stop')


def test_legacy_migration_needs_actual_challenge_and_authenticated_url(archive, tmp_path):
    writer, _, authority = archive
    gate = PacingGate(tmp_path / 'pacing', clock=lambda: 100., sleep=lambda _: None)
    with gate.operation('article', 'configured-laptop') as feedback:
        feedback.challenge = True
    with pytest.raises(PipelineError, match='legacy-pacing-origin-unavailable'):
        preserve_legacy_browser_stops(writer.state, gate)
    CandidateReceipts(writer.state, authority)
    resource = writer.state.resource('https://example.org/article')
    data = canonical_json({'url': 'https://example.org/article', 'target_resource': resource})
    writer.state.connection.execute('INSERT INTO eligible_candidate_receipts VALUES(?,?,?,?)',
        (new_id(), new_id(), data, authority.sign(CandidateReceipts.DOMAIN, data)))
    # An inherited stop has no observed projection status and cannot identify its origin.
    job = writer.state.allocate_job()
    writer.state.record_diagnostic(job, resource, 'bot-challenge', {'stage': 'capture', 'retryable': False})
    with pytest.raises(PipelineError, match='legacy-pacing-origin-unavailable'):
        preserve_legacy_browser_stops(writer.state, gate)
    writer.state.record_diagnostic(job, resource, 'bot-challenge', {'stage': 'capture',
        'browser_status': 'bot-challenge', 'browser_operation': 'project-main'})
    preserve_legacy_browser_stops(writer.state, gate)
    assert gate.stopped_reason('host:example.org', 'configured-laptop') == 'bot-challenge'
    assert gate.stopped_reason('host:unrelated.org', 'configured-laptop') is None
    writer.state.connection.execute("UPDATE eligible_candidate_receipts SET signature='forged'")
    with pytest.raises(PipelineError, match='inauthentic-candidate-receipt'):
        preserve_legacy_browser_stops(writer.state, gate)


def test_challenge_inspection_preserves_stop_until_exact_checked_sequence_is_resumed(tmp_path):
    gate = PacingGate(tmp_path, clock=lambda: 100., sleep=lambda _: None)
    key, account = 'host:example.org', 'configured-laptop'
    with gate.operation(key, account) as feedback:
        feedback.challenge = True
    with gate.operation(key, account, inspect_challenge=True) as observed:
        pass
    assert gate.stopped_reason(key, account) == 'bot-challenge'
    assert observed.operation_count == 2
    with pytest.raises(PacingStopped, match='challenge-check-stale'):
        gate.resume_challenge(key, account, expected_count=1)
    with pytest.raises(PacingStopped, match='bot-challenge'):
        with gate.operation(key, account): pass
    gate.resume_challenge(key, account, expected_count=observed.operation_count)
    assert gate.stopped_reason(key, account) is None
    with gate.operation(key, account) as resumed:
        pass
    assert resumed.operation_count == 3


@pytest.mark.parametrize('status', [401, 403, 429])
def test_challenge_check_cannot_override_other_stop_reasons(tmp_path, status):
    gate = PacingGate(tmp_path, clock=lambda: 100., sleep=lambda _: None, repeated_limit=1)
    with gate.operation('host:example.org') as feedback: feedback.status = status
    with pytest.raises(PacingStopped):
        with gate.operation('host:example.org', inspect_challenge=True): pass
    with pytest.raises(PacingStopped, match='challenge-check-stale'):
        gate.resume_challenge('host:example.org', 'public', expected_count=1)
