"""Operational retry cannot erase successful findings, source flags or bindings."""
from unittest.mock import patch
import pytest
import test_pipeline as fixtures
from test_pipeline import A,B,RootInput
from link_processing.archive.metadata import use_metadata
from link_processing.contracts import PipelineError,canonical_json,sha256_bytes,strict_json
from link_processing.operations.related import DOMAIN,_Receipts,_load_inputs
from link_processing.operations.related_retry import RETRY_DOMAIN,retry_invalid_related
from link_processing.state import new_id


@pytest.fixture
def fixture():
    value=fixtures.PipelineTests();value.setUp()
    value.collector.pages[A]={'body':'Synthetic first source body.\n'}
    value.collector.pages[B]={'body':'Synthetic second source body.\n'}
    value.pipeline.ingest((RootInput('a',A,intent='content'),RootInput('b',B,intent='content')))
    yield value
    value.tearDown()


def setup(value, stage='triage', outcome=None, change_identity=None):
    with use_metadata(value.pipeline.writer.metadata_store):
        base,parts,snapshot=value.pipeline.writer.read_archive_for_review()
        documents=_load_inputs(value.pipeline,base,parts,snapshot)
    receipts=_Receipts(value.pipeline,base.generation_id)
    identity=receipts.identity(stage,{key:item['capsule'].capture_sha256 for key,item in documents.items()})
    if change_identity:change_identity(identity)
    receipts.put(identity,outcome or {'status':'unresolved','code':'invalid-review'})
    key=sha256_bytes(canonical_json(identity))
    raw,signature=value.state.connection.execute('SELECT payload,signature FROM related_receipts WHERE id=?',(key,)).fetchone()
    return receipts,identity,key,bytes(raw),signature


def test_invalid_only_preserves_exact_history_signed_event_and_archive(fixture):
    value=fixture;graph=value.graph();requests=len(value.provider.requests)
    _,_,key,raw,signature=setup(value)
    result=retry_invalid_related(value.pipeline,expected_generation=graph['generation_id'])
    assert result['reset_receipts']==result['triage']==1 and result['compare']==0
    assert value.state.connection.execute('SELECT 1 FROM related_receipts WHERE id=?',(key,)).fetchone() is None
    history=value.state.connection.execute('SELECT payload,signature FROM related_receipt_history WHERE id=?',(sha256_bytes(raw),)).fetchone()
    assert bytes(history[0])==raw and history[1]==signature
    event,auth=value.state.connection.execute('SELECT payload,signature FROM related_retry_events').fetchone()
    assert value.pipeline.authority.authenticated(RETRY_DOMAIN,bytes(event),auth)
    assert strict_json(bytes(event))['previous_receipt_sha256']==sha256_bytes(raw)
    assert value.graph()==graph and len(value.provider.requests)==requests
    assert retry_invalid_related(value.pipeline,expected_generation=graph['generation_id'])['reset_receipts']==0


@pytest.mark.parametrize('stage,outcome',[
    ('topics',{'status':'unresolved','code':'invalid-review'}),
    ('compare',{'status':'compared','relation':'uncertain'}),
    ('triage',{'status':'triaged','relation':'needs-evidence'}),
    ('compare',{'status':'unresolved','code':'provider-failed'}),
    ('compare',{'status':'unresolved','code':'review-rejected'}),
])
def test_only_invalid_operational_pair_receipts_can_be_reset(fixture,stage,outcome):
    value=fixture;_,_,key,raw,signature=setup(value,stage,outcome)
    assert retry_invalid_related(value.pipeline,expected_generation=value.graph()['generation_id'])['reset_receipts']==0
    kept=value.state.connection.execute('SELECT payload,signature FROM related_receipts WHERE id=?',(key,)).fetchone()
    assert bytes(kept[0])==raw and kept[1]==signature


@pytest.mark.parametrize('field',['generation_id','model_binding','policy'])
def test_other_generation_model_or_policy_remain_untouched(fixture,field):
    value=fixture
    _,_,key,_,_=setup(value,change_identity=lambda identity:identity.update({field:'0'*64}))
    assert retry_invalid_related(value.pipeline,expected_generation=value.graph()['generation_id'])['reset_receipts']==0
    assert value.state.connection.execute('SELECT 1 FROM related_receipts WHERE id=?',(key,)).fetchone()


def test_forged_receipt_and_body_mismatch_fail_closed(fixture):
    value=fixture
    _,_,key,_,_=setup(value)
    value.state.connection.execute("UPDATE related_receipts SET signature='forged' WHERE id=?",(key,))
    with pytest.raises(PipelineError,match='inauthentic-related-receipt'):
        retry_invalid_related(value.pipeline,expected_generation=value.graph()['generation_id'])
    value.state.connection.execute('DELETE FROM related_receipts')
    setup(value,change_identity=lambda identity:identity['inputs'].update({next(iter(identity['inputs'])):'0'*64}))
    with pytest.raises(PipelineError,match='related-retry-input-mismatch'):
        retry_invalid_related(value.pipeline,expected_generation=value.graph()['generation_id'])
    assert value.state.connection.execute('SELECT count(*) FROM related_receipts').fetchone()[0]==1


def test_stale_generation_prevents_retry(fixture):
    setup(fixture)
    with pytest.raises(PipelineError,match='stale-related-retry-generation'):
        retry_invalid_related(fixture.pipeline,expected_generation=new_id())
    assert fixture.state.connection.execute('SELECT count(*) FROM related_receipts').fetchone()[0]==1


def test_concurrent_success_is_not_removed_by_cas(fixture):
    from link_processing.operations import related_retry
    value=fixture;receipts,identity,key,_,_=setup(value)
    original=related_retry._clear_candidates
    success={'status':'triaged','relation':'complementary'}
    def concurrent(*args,**kwargs):
        receipts.put(identity,success)
        return original(*args,**kwargs)
    with patch.object(related_retry,'_clear_candidates',side_effect=concurrent):
        result=retry_invalid_related(value.pipeline,expected_generation=value.graph()['generation_id'])
    assert result['reset_receipts']==0 and result['concurrent_updates_preserved']==1
    kept=value.state.connection.execute('SELECT payload FROM related_receipts WHERE id=?',(key,)).fetchone()
    assert strict_json(bytes(kept[0]))['outcome']==success
    assert value.state.connection.execute('SELECT count(*) FROM related_retry_events').fetchone()[0]==0


def test_compare_invalid_can_be_reset_without_clearing_other_stage(fixture):
    value=fixture;setup(value,'triage',{'status':'triaged','relation':'needs-evidence'})
    _,_,key,_,_=setup(value,'compare')
    result=retry_invalid_related(value.pipeline,expected_generation=value.graph()['generation_id'])
    assert result['reset_receipts']==result['compare']==1 and result['triage']==0
    assert value.state.connection.execute('SELECT count(*) FROM related_receipts').fetchone()[0]==1
