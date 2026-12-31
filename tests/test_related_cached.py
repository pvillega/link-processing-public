import pytest
from test_related import fixture, responder
from test_pipeline import A, B, RootInput
from link_processing.contracts import PipelineError
from link_processing.operations.related import related_archive, _Receipts
from link_processing.operations.related_cached import cached_related_archive
from link_processing.operations.related_report import render_related_report


def populate(value):
    value.pipeline.ingest((RootInput('a', A, intent='content'), RootInput('b', B, intent='content')))
    value.provider.callback = responder(value.reviewer.complete)
    generation = value.graph()['generation_id']
    return generation, related_archive(value.pipeline, expected_generation=generation)


def test_historical_cache_keeps_original_binding_and_never_requests_inference(fixture, monkeypatch):
    value = fixture
    generation, original = populate(value)
    count = len(value.provider.requests)
    def forbidden(*args, **kwargs):
        raise AssertionError('cached projection must not resolve or invoke current models')
    monkeypatch.setattr(value.broker, 'binding_hash', forbidden)
    result = cached_related_archive(value.pipeline, expected_generation=generation)
    assert result['relations'] == original['relations'] and result['groups'] == original['groups']
    assert result['cached_only'] and len(value.provider.requests) == count
    assert result['historical_model_bindings']
    summary = render_related_report(value.pipeline.writer, result, destination=value.project / 'docs' / 'related-documents.md')
    assert summary['complete'] and summary['repeated_information_pairs'] == 1


def test_historical_cache_rejects_forged_receipts_and_stale_generation(fixture):
    generation, _ = populate(fixture)
    with pytest.raises(PipelineError, match='stale-related-generation'):
        cached_related_archive(fixture.pipeline, expected_generation='0'*32)
    fixture.state.connection.execute("UPDATE related_receipts SET signature='forged'")
    with pytest.raises(PipelineError, match='inauthentic-related-receipt'):
        cached_related_archive(fixture.pipeline, expected_generation=generation)


def test_historical_cache_refuses_ambiguous_model_bindings(fixture):
    from link_processing.contracts import strict_json
    generation, _ = populate(fixture)
    raw = fixture.state.connection.execute('SELECT payload FROM related_receipts LIMIT 1').fetchone()[0]
    receipt = strict_json(bytes(raw))
    receipt['identity']['model_binding'] = '0'*64
    _Receipts(fixture.pipeline, generation).put(receipt['identity'], receipt['outcome'])
    with pytest.raises(PipelineError, match='ambiguous-related-cached-binding'):
        cached_related_archive(fixture.pipeline, expected_generation=generation)
