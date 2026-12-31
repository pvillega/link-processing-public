from copy import deepcopy
from dataclasses import replace
import pytest
import test_pipeline as fixtures
from test_pipeline import A, B, RootInput
from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.operations.classification import classify_archive, classify_capsule
from link_processing.review.provider import ProviderReply
from link_processing.review.capsules import make_capsule
from link_processing.contracts import Block
from link_processing.review.policy import ReviewCode, ReviewError


@pytest.fixture
def fixture():
    value=fixtures.PipelineTests();value.setUp();value.collector.pages[A]={};value.collector.pages[B]={}
    yield value
    value.tearDown()


def responder(original, resource_class='installable-artifact', route='interest', topics=('software',)):
    def respond(request):
        reply=original(request)
        if request.purpose in {'classify','fragment_classify'}:
            result=strict_json(reply.data)
            result.update(resource_class=resource_class,route=route)
            return ProviderReply(canonical_json(result))
        if request.purpose=='archive_classify':
            properties=request.schema['properties']
            result={name:spec['enum'][0] if 'enum' in spec else [] for name,spec in properties.items()}
            data=strict_json(request.data)
            result.update(resource_class=resource_class,topics=list(topics),confidence='high',reason_codes=['resource-artifact'],
                          evidence_block_ids=[data.get('core_block_ids',[data['blocks'][0]['block_id']])[0]])
            return ProviderReply(canonical_json(result))
        return reply
    return respond


@pytest.mark.parametrize('kind',['repository','documentation','social-post','social-story'])
def test_production_pipeline_routes_detailed_artifact_to_pointer(fixture,kind):
    value=fixture
    value.collector.pages[A]={'kind':kind,'body':'Detailed installable skill artifact.\n'*30}
    value.provider.callback=responder(value.reviewer.complete)
    report=value.pipeline.ingest((RootInput('a',A),))
    assert report.interest_count==1 and not value.graph()["content"]
    assert any(request.purpose=='classify' for request in value.provider.requests)


@pytest.mark.parametrize('intent,resource_class,route,expected',[
    ('auto','explanatory','content','content'),('auto','mixed','mixed','content'),
    ('content','installable-artifact','interest','content'),('interest','explanatory','content','interest')])
def test_knowledge_mixed_and_explicit_owner_intent(fixture,intent,resource_class,route,expected):
    value=fixture
    value.broker.settings=replace(value.broker.settings,mixed_page_route='content')
    value.collector.pages[A]={'kind':'repository','body':'Tutorial explaining how to build a skill.\n'}
    value.provider.callback=responder(value.reviewer.complete,resource_class,route)
    report=value.pipeline.ingest((RootInput('a',A,intent=intent),))
    assert len(value.graph()['content'])==(expected=='content')
    assert report.interest_count==(expected=='interest')


def test_mismatched_classifier_route_and_class_remains_pending(fixture):
    value=fixture;value.provider.callback=responder(value.reviewer.complete,'explanatory','interest')
    report=value.pipeline.ingest((RootInput('a',A),))
    assert report.document_count==report.interest_count==0
    assert report.outcomes[0]['outcome']=='needs-route'


def test_audit_is_cached_source_free_and_leaves_generation_exact(fixture):
    value=fixture;value.collector.pages[A]['body']='Private synthetic source marker, never public audit output.\n'
    value.pipeline.ingest((RootInput('a',A,intent='content'),))
    graph=value.graph();value.collector.calls.clear()
    value.provider.callback=responder(value.reviewer.complete)
    first=classify_archive(value.pipeline,expected_generation=graph['generation_id'])
    assert first['newly_audited']==1 and first['remaining']==0
    assert 'Private synthetic' not in canonical_json(first).decode()
    before=len(value.provider.requests)
    second=classify_archive(value.pipeline,expected_generation=graph['generation_id'])
    assert second['newly_audited']==0 and len(value.provider.requests)==before
    assert value.graph()==graph and not value.collector.calls
    value.state.connection.execute("UPDATE classification_receipts SET signature='forged'")
    with pytest.raises(PipelineError,match='inauthentic-classification-receipt'):
        classify_archive(value.pipeline,expected_generation=graph['generation_id'])


def test_audit_covers_every_large_fragment_including_tail(fixture):
    value=fixture;value.enable_fragment_review()
    seen=[]
    reply=responder(value.reviewer.complete)
    def collect(request):
        if request.purpose=='archive_classify':
            data=strict_json(request.data)
            seen.extend(block['text'] for block in data['blocks'] if block['block_id'] in data.get('core_block_ids',[]))
        return reply(request)
    value.provider.callback=collect
    blocks=tuple(Block('b'+str(i),'body',('x'*11000)+str(i)) for i in range(20))
    capsule=make_capsule('fixture',blocks)
    outcome,evidence=classify_capsule(value.broker,capsule)
    assert outcome['coverage']=='complete-fragments'
    assert ''.join(seen)==''.join(block.text for block in blocks)
    assert len(evidence)>1


def test_provider_failure_stops_batch_and_explicit_retry_preserves_attempt(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'), RootInput('b', B, intent='content')))
    graph = value.graph()
    ordinary = responder(value.reviewer.complete)
    def fail(request):
        if request.purpose == 'archive_classify':
            raise ReviewError(ReviewCode.PROVIDER_FAILED, {'reason': 'http-error', 'http_status': 429,
                'retryable': True, 'message': 'Private synthetic payload must never escape.'})
        return ordinary(request)
    value.provider.callback = fail
    first = classify_archive(value.pipeline, expected_generation=graph['generation_id'])
    assert first['newly_audited'] == 1 and first['remaining'] == 1
    assert first['halted']['diagnostic']['http_status'] == 429
    assert 'Private synthetic' not in canonical_json(first).decode()
    document = first['results'][0]['document_id']
    cached = classify_archive(value.pipeline, expected_generation=graph['generation_id'], document_ids=(document,))
    assert cached['newly_audited'] == 0
    old = value.state.connection.execute('SELECT payload,signature FROM classification_receipts').fetchone()
    value.provider.callback = ordinary
    retried = classify_archive(value.pipeline, expected_generation=graph['generation_id'], document_ids=(document,), retry_unresolved=True)
    assert retried['results'][0]['status'] == 'classified' and retried['newly_audited'] == 1
    history = value.state.connection.execute('SELECT payload,signature FROM classification_receipt_history').fetchone()
    assert bytes(history[0]) == bytes(old[0]) and history[1] == old[1]
    assert value.graph() == graph
