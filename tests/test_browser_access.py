"""Owner-requested access checks cannot blindly clear persistent browser stops."""
import json

import pytest

from link_processing.collect.adapters import AdapterError
from link_processing.collect.chrome_mediator import BrowserSettings, ExistingChromeMediator
from link_processing.collect.egress import FetchError, ReadGrant
from link_processing.collect.pacing import PacingGate, PacingStopped


URL = 'https://example.org/article'
KEY = 'host:example.org'
ACCOUNT = 'configured-laptop'


def observation(status='readable'):
    return {'schema_version': 1, 'status': status, 'counts': {
        'captcha_nodes': 2, 'hidden_captcha_nodes': 1, 'passive_captcha_nodes': 1,
        'blocking_captcha_nodes': 0, 'scope_paragraphs': 20, 'scope_text_chars': 1000,
        'scope_phrase': 0, 'overlay_phrase': 0, 'heading_phrase': 0, 'content_ready': 1}}


def setup(tmp_path, monkeypatch, payload=None, *, stopped=True, destination=URL):
    gate = PacingGate(tmp_path, clock=lambda: 100., sleep=lambda _: None)
    if stopped:
        with gate.operation(KEY, ACCOUNT) as feedback: feedback.challenge = True
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),
        gate, None, resolver=lambda _: ('8.8.8.8',))
    monkeypatch.setattr(mediator, '_bridge_preflight', lambda: setattr(mediator, '_bridge_checked', True))
    calls = []
    def process(argv, stdin, *args):
        calls.append(argv)
        if stdin is None: return b'{"data":{}}'
        script = stdin.decode()
        if script == mediator.location_projection:
            result = {'schema_version': 1, 'url': destination}
        else:
            assert mediator.access_projection in script and 'location.href !==' in script
            result = observation() if payload is None else payload
        return json.dumps({'data': {'result': result}}).encode()
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process', process)
    return mediator, gate, calls


def test_read_only_check_never_clears_stop(tmp_path, monkeypatch):
    mediator, gate, calls = setup(tmp_path, monkeypatch)
    result = mediator.describe_access(ReadGrant(URL))
    assert result['status'] == 'readable' and result['previous_stop'] == 'bot-challenge'
    assert not result['resumed'] and not mediator._checking_challenge
    assert gate.stopped_reason(KEY, ACCOUNT) == 'bot-challenge'
    assert len(calls) == 4


def test_resume_requires_fresh_readable_observation_and_preserves_counters(tmp_path, monkeypatch):
    mediator, gate, _ = setup(tmp_path, monkeypatch)
    result = mediator.describe_access(ReadGrant(URL), resume=True)
    assert result['resumed'] and result['resolved_url'] == URL
    assert gate.stopped_reason(KEY, ACCOUNT) is None
    with gate.operation(KEY, ACCOUNT) as feedback: pass
    assert feedback.operation_count == 6


@pytest.mark.parametrize('payload', [
    observation('bot-challenge'), observation('unverified'),
    {**observation(), 'counts': {**observation()['counts'], 'blocking_captcha_nodes': 1}},
    {**observation(), 'counts': {**observation()['counts'], 'overlay_phrase': 1}},
    {**observation(), 'counts': {**observation()['counts'], 'heading_phrase': 1}},
    {**observation(), 'counts': {**observation()['counts'], 'content_ready': 0}},
])
def test_blocked_or_unverified_page_never_resumes(tmp_path, monkeypatch, payload):
    mediator, gate, _ = setup(tmp_path, monkeypatch, payload)
    assert not mediator.describe_access(ReadGrant(URL), resume=True)['resumed']
    assert gate.stopped_reason(KEY, ACCOUNT) == 'bot-challenge'


@pytest.mark.parametrize('payload', [{'source': 'NEVER_ECHO'},
    {**observation(), 'status': ['NEVER_ECHO']},
    {**observation(), 'counts': {**observation()['counts'], 'content_ready': True}}])
def test_invalid_probe_fails_without_clearing_or_leaking(tmp_path, monkeypatch, payload):
    mediator, gate, _ = setup(tmp_path, monkeypatch, payload)
    with pytest.raises(AdapterError, match='browser-projection-failed') as caught:
        mediator.describe_access(ReadGrant(URL), resume=True)
    assert gate.stopped_reason(KEY, ACCOUNT) == 'bot-challenge'
    assert not mediator._checking_challenge and 'NEVER_ECHO' not in str(caught.value)


def test_new_challenge_is_recorded_and_changed_url_cannot_clear_stop(tmp_path, monkeypatch):
    mediator, gate, _ = setup(tmp_path, monkeypatch, observation('bot-challenge'), stopped=False)
    assert not mediator.describe_access(ReadGrant(URL), resume=True)['resumed']
    assert gate.stopped_reason(KEY, ACCOUNT) == 'bot-challenge'


def test_redirect_validation_remains_required_during_challenge_inspection(tmp_path, monkeypatch):
    mediator, gate, _ = setup(tmp_path, monkeypatch, destination='https://other.example.org/article')
    with pytest.raises(FetchError, match='redirect-grant-required'):
        mediator.describe_access(ReadGrant(URL), resume=True)
    assert gate.stopped_reason(KEY, ACCOUNT) == 'bot-challenge'
    assert not mediator._checking_challenge


def test_concurrent_challenge_invalidates_resume_receipt(tmp_path, monkeypatch):
    mediator, gate, _ = setup(tmp_path, monkeypatch)
    original = gate.resume_challenge
    def resume(*args, **kwargs):
        with gate.operation(KEY, ACCOUNT, inspect_challenge=True) as feedback: feedback.challenge = True
        original(*args, **kwargs)
    monkeypatch.setattr(gate, 'resume_challenge', resume)
    with pytest.raises(PacingStopped, match='challenge-check-stale'):
        mediator.describe_access(ReadGrant(URL), resume=True)
    assert gate.stopped_reason(KEY, ACCOUNT) == 'bot-challenge'
