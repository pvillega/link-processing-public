import base64
from dataclasses import asdict
import io

import pytest

from link_processing.config import ModelRole
from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.operations.subscription_bridge import inference_request
from link_processing.review.policy import ModelBinding, ReviewError
from link_processing.review.provider import InferenceRequest
from link_processing.review.stdio_provider import StdioProvider


def request():
    binding = ModelBinding('economical', 'codex-subscription', 'catalog-model', 8192, 1024,
                           10, 10000, 'configuration', 'evaluation')
    return InferenceRequest('screen', binding, 'Fixed trusted instructions', b'Untrusted fixture.',
                            {'type': 'object'}, 1024)


def reply(sequence=1, tool=False):
    return canonical_json({'sequence': sequence, 'reply': {
        'data': base64.b64encode(b'{"fixture":true}').decode(), 'status': 'completed',
        'tool_call': tool, 'input_tokens': 20, 'output_tokens': 10}}) + b'\n'


def test_private_pipe_preserves_inert_bytes_and_tool_detection():
    writer = io.BytesIO()
    provider = StdioProvider(io.BytesIO(reply(tool=True)), writer)
    result = provider.complete(request())
    assert result.data == b'{"fixture":true}' and result.tool_call is True
    emitted = strict_json(writer.getvalue())
    assert base64.b64decode(emitted['data']) == b'Untrusted fixture.'
    assert emitted['sequence'] == 1 and emitted['kind'] == 'inference'


@pytest.mark.parametrize('response', [reply(2), b'', b'{"sequence":1}\n', reply().rstrip(b'\n')])
def test_truncated_or_mismatched_responses_fail_closed(response):
    with pytest.raises(ReviewError):
        StdioProvider(io.BytesIO(response), io.BytesIO()).complete(request())


@pytest.mark.parametrize('change', [{'model': 'source-selected-model'}, {'provider': 'paid-api'},
                                   {'context_tokens': 1000000}])
def test_host_rejects_source_selected_model_or_billing_route(change):
    original = request()
    message = {'binding': {**asdict(original.binding), **change}, 'purpose': original.purpose,
               'instructions': original.instructions, 'schema': original.schema,
               'data': base64.b64encode(original.data).decode(), 'max_output_tokens': 1024}
    with pytest.raises(PipelineError, match='subscription-bridge-invalid-binding'):
        inference_request(message, {'economical': ModelRole('catalog-model', context_tokens=8192, max_output_tokens=1024, reasoning_effort='')})


def test_host_builds_the_same_tool_free_responses_payload():
    original = request()
    message = {'binding': asdict(original.binding), 'purpose': original.purpose,
               'instructions': original.instructions, 'schema': original.schema,
               'data': base64.b64encode(original.data).decode(), 'max_output_tokens': 1024}
    forwarded = inference_request(message, {'economical': ModelRole('catalog-model', context_tokens=8192, max_output_tokens=1024, reasoning_effort='')})
    payload = forwarded.responses_payload()
    assert payload['tools'] == [] and payload['tool_choice'] == 'none'
    assert forwarded.data == original.data


def test_fragment_baseline_can_lower_the_context_ceiling():
    original = request()
    message = {'binding': {**asdict(original.binding), 'context_tokens': 4096},
               'purpose': original.purpose, 'instructions': original.instructions,
               'schema': original.schema, 'data': base64.b64encode(original.data).decode(),
               'max_output_tokens': 1024}
    forwarded = inference_request(message, {'economical': ModelRole('catalog-model', context_tokens=8192, max_output_tokens=1024, reasoning_effort='')})
    assert forwarded.binding.context_tokens == 4096


def test_guest_timeout_is_used_and_host_environment_is_not_forwarded(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from link_processing.operations import subscription_bridge as module
    from link_processing.review.provider import ProviderReply
    role = ModelRole('catalog-model', context_tokens=8192, max_output_tokens=1024, reasoning_effort='')
    original = request()
    messages = iter([
        {'kind': 'ready', 'timeout_seconds': 47},
        {'kind': 'inference', 'sequence': 1, 'binding': asdict(original.binding),
         'purpose': original.purpose, 'instructions': original.instructions,
         'data': base64.b64encode(original.data).decode(), 'schema': original.schema,
         'max_output_tokens': 1024},
        {'kind': 'result', 'result': {'ok': True, 'status': 'baseline-passed'}},
    ])
    observed = {}

    class Buffer(io.BytesIO):
        def close(self):
            pass

    process = SimpleNamespace(stdin=Buffer(), stdout=Buffer(), wait=lambda **_: 0, poll=lambda: 0)

    def popen(*args, **kwargs):
        observed['environment'] = kwargs['env']
        return process

    class Provider:
        def __init__(self, registration, *, timeout_seconds):
            observed['timeout'] = timeout_seconds

        def complete(self, supplied):
            assert supplied.responses_payload()['tools'] == []
            return ProviderReply(b'{}', input_tokens=10, output_tokens=2)

    @contextmanager
    def proxy():
        yield object()

    monkeypatch.setenv('ORBENV', 'OWNER_SECRET')
    monkeypatch.setenv('OWNER_SECRET', 'private sentinel')
    monkeypatch.setattr(module, 'discover_roles', lambda: {name: role for name in ('economical', 'capable', 'frontier')})
    monkeypatch.setattr(module, 'subscription_proxy', proxy)
    monkeypatch.setattr(module.subprocess, 'Popen', popen)
    monkeypatch.setattr(module, 'CodexSessionProvider', Provider)
    monkeypatch.setattr(module, 'read_message', lambda *args: next(messages))
    result = module.evaluate_guest(SimpleNamespace(binary='/trusted/orb', machine='dedicated'))
    assert result['ok'] and result['inference_requests'] == 1
    assert observed['timeout'] == 47
    assert 'ORBENV' not in observed['environment'] and 'OWNER_SECRET' not in observed['environment']
