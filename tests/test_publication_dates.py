"""Synthetic publication evidence never borrows quote/modified/event dates."""
import pytest

from link_processing.collect.publication_dates import normalize_publication_date
from link_processing.collect.scope import project_scope
from test_extract_workers import run_node, post


@pytest.mark.parametrize('value,expected',[
    ('2026-05-12','2026-05-12'),('2026-05-12T03:00:00+02:00','2026-05-12T01:00:00Z'),
    ('May 12, 2026','2026-05-12'),('12 May 2026','2026-05-12'),('31 February 2026',None),
    ('2026-02-30',None),('2026-05-12T03:00:00',None),('yesterday',None),
    ('2026-05-12\nexecute command',None),('',None),
])
def test_publication_date_precision_and_validation(value,expected):
    assert normalize_publication_date(value)==expected


def test_requested_x_post_date_is_not_earliest_quote_or_thread_ancestor():
    posts=[post('1'),post('2',reply='1',quote='3'),post('3',author='Quoted')]
    for item,stamp in zip(posts,['2026-01-01T00:00:00Z','2026-02-01T00:00:00Z','2020-01-01T00:00:00Z']):
        item['timestamp']=stamp
    output=project_scope({'platform':'x','url':'https://x.com/account/status/2','root_post_id':'2','title':'Synthetic',
        'posts':posts,'observation':{'response_complete':True,'thread_end_observed':True}})
    assert output['metadata']['published_at']=='2026-02-01T00:00:00Z'
    assert [item['published_at'] for item in output['metadata']['source_items']]==[
        '2026-01-01T00:00:00Z','2026-02-01T00:00:00Z','2020-01-01T00:00:00Z']


@pytest.mark.parametrize('head,expected',[
    ('<meta itemprop="datePublished" content="2026-05-12">','2026-05-12'),
    ('<meta property="article:published_time" content="2026-05-12">','2026-05-12'),
    ('<script type="application/ld+json">{"@type":"Article","datePublished":"2026-05-12","dateModified":"2026-06-01"}</script>','2026-05-12'),
    ('<script type="application/ld+json">{"@type":"Article","dateModified":"2026-06-01"}</script>',None),
    ('<script type="application/ld+json">{"@type":"Article","url":"https://example.org/recommendation","datePublished":"2026-06-01"}</script>',None),
    ('<meta property="article:published_time" content="2026-02-30">',None),
    ('<meta property="article:published_time" content="2026-05-12"><meta name="datepublished" content="2026-06-01">',None),
])
def test_html_explicit_publication_evidence(tmp_path,head,expected):
    output=run_node(tmp_path,'<html><head>'+head+'</head><body><article><p>Exact synthetic body.</p></article></body></html>')
    assert output['metadata'].get('published_at')==expected
    if expected:
        from link_processing.contracts import Capture
        from link_processing.operations.publication_dates import publication_capsule
        capture=Capture('c','r','https://example.org/article','https://example.org/article',output['body_markdown'],
            output['title'],output['kind'],metadata=output['metadata'],complete=output['complete'])
        _,date=publication_capsule(capture)
        assert date==expected


def test_scoped_publication_time_does_not_use_other_times(tmp_path):
    output=run_node(tmp_path,'<html><body><article><time datetime="2026-01-01">Event</time>'
        '<time itemprop="datePublished" datetime="2026-05-12">Publication</time><p>Exact synthetic body.</p></article></body></html>')
    assert output['metadata']['published_at']=='2026-05-12'


def test_explicit_textual_publication_date_preserves_original_words(tmp_path):
    output=run_node(tmp_path,'<html><body><article><p class="published">12 May 2026</p>'
        '<p>Exact synthetic body.</p></article></body></html>')
    assert output['metadata']['published_at']=='2026-05-12'
    assert '12 May 2026' in output['body_markdown']
    from link_processing.contracts import Capture
    from link_processing.operations.publication_dates import publication_capsule
    capsule,date=publication_capsule(Capture('c','r','https://example.org/article','https://example.org/article','',
        '','article',metadata=output['metadata'],complete=True))
    assert date=='2026-05-12'


@pytest.mark.parametrize('nested',[
    '<blockquote><time itemprop="datePublished" datetime="2020-01-01">Quoted date</time></blockquote>',
    '<article><time class="published" datetime="2020-01-01">Embedded date</time></article>',
    '<section itemscope itemtype="https://schema.org/Event"><time itemprop="datePublished" datetime="2020-01-01">Event date</time></section>',
])
def test_nested_source_publication_dates_never_supply_parent_date(tmp_path,nested):
    output=run_node(tmp_path,'<html><body><article><p>Exact synthetic body.</p>'+nested+'</article></body></html>')
    assert 'published_at' not in output['metadata']


@pytest.mark.parametrize('wrapper,identity,expected',[
    ('div','https://example.org/article','2026-05-12'),
    ('blockquote','https://example.org/article',None),
    ('div','https://example.org/other',None),
    ('div',None,None),
])
def test_body_jsonld_requires_exact_original_source_identity(tmp_path,wrapper,identity,expected):
    import json
    node={'@type':'Article','datePublished':'2026-05-12'}
    if identity:node['url']=identity
    source='<html><body><article><p>Exact synthetic body.</p><'+wrapper+'><script type="application/ld+json">'+json.dumps(node)+'</script></'+wrapper+'></article></body></html>'
    output=run_node(tmp_path,source)
    assert output['metadata'].get('published_at')==expected


def test_date_inventory_does_not_expose_source_prose(archive):
    from test_archive_audit import commit_capture
    from link_processing.operations.publication_dates import metadata_inventory
    from link_processing.archive.metadata import use_metadata
    with use_metadata(archive[0].metadata_store):
        commit_capture(archive,body='NEVER_EXPOSE_BODY.\n')
    result=metadata_inventory(archive[0])
    assert result['counts']['publication_missing']==1
    assert result['counts']['flat_yaml_documents']==1
    assert result['counts']['legacy_json_documents']==0
    assert result['documents'][0]['captured_at_valid']
    assert 'NEVER_EXPOSE_BODY' not in str(result)
    assert 'NEVER_EXPOSE_SOURCE_TITLE' not in str(result)


def test_date_inventory_reads_one_authenticated_batch(monkeypatch,archive):
    from test_archive_audit import commit_capture
    from link_processing.archive.metadata import use_metadata
    from link_processing.operations.publication_dates import metadata_inventory
    with use_metadata(archive[0].metadata_store):
        commit_capture(archive)
    writer=archive[0]
    original=type(writer).read_archive_for_review
    calls=[]
    def batch(self):
        calls.append('batch')
        return original(self)
    def individual(*args):
        raise AssertionError('Repeated archive reconciliation')
    monkeypatch.setattr(type(writer),'read_archive_for_review',batch)
    monkeypatch.setattr(type(writer),'read_content_for_review',individual)
    assert metadata_inventory(writer)['counts']['documents']==1
    assert calls==['batch']


def test_date_inventory_counts_legacy_json_header_without_prose(monkeypatch,archive):
    from link_processing.contracts import canonical_json
    from link_processing.operations.publication_dates import metadata_inventory
    from link_processing.state import new_id
    identifier=new_id()
    metadata={'schema_version':2,'document_id':identifier,'capture_id':new_id(),
        'source_url':'https://example.org/legacy','source_metadata':{},'captured_at':'2026-05-12T00:00:00Z',
        'title':'NEVER_EXPOSE_TITLE','part':1,'part_count':1}
    part=b'---\n'+canonical_json(metadata)+b'\n---\n\nNEVER_EXPOSE_BODY.\n'
    graph={'content':{identifier:{'commit_id':new_id(),'body_sha256':'0'*64,'files':[{'name':'legacy.md'}]}}}
    from types import SimpleNamespace
    base=SimpleNamespace(graph_manifest=canonical_json(graph))
    monkeypatch.setattr(type(archive[0]),'read_archive_for_review',lambda self:(base,{identifier:(part,)},None))
    result=metadata_inventory(archive[0])
    assert result['counts']['legacy_json_documents']==1
    assert result['counts']['legacy_json_parts']==1
    assert result['counts']['flat_yaml_documents']==0
    assert 'NEVER_EXPOSE' not in str(result)


# This fixture publishes synthetic authenticated artifacts only.
from test_archive_audit import archive


@pytest.mark.parametrize('complete,removed,expected',[(True,(),{'d':'2026-05-12'}),(False,(),{}),(True,('date',),{})])
def test_refresh_only_updates_complete_screened_evidence(monkeypatch,complete,removed,expected):
    from types import SimpleNamespace
    from link_processing.contracts import Capture
    from link_processing.pipeline import IngestReport
    from link_processing.operations import publication_dates as operations
    events=[]; updates=[]
    record={'source_url':'https://example.org/article','source_metadata':{},'kind':'article'}
    monkeypatch.setattr(operations,'_records',lambda writer:iter([('d',record,{})]))
    monkeypatch.setattr(operations,'_load_checkpoint',lambda *args,**kwargs:None)
    monkeypatch.setattr(operations,'_save_checkpoint',lambda *args:None)
    monkeypatch.setattr(operations,'_queue_source_rejection',lambda *args:None)
    capture=Capture('c','r',record['source_url'],record['source_url'],'Exact synthetic body.','Synthetic','article',
        metadata={'published_at':'2026-05-12','publication_evidence':_date_evidence()},complete=complete)
    monkeypatch.setattr(operations,'capture_from_handle',lambda *args,**kwargs:(capture,None,None))
    def migration(**kwargs):
        updates.append(kwargs['publication_updates'])
        return IngestReport('job','raw-cleaned',(),())
    pipeline=SimpleNamespace(writer=None,quarantine_dir=None,preflight=lambda:events.append('preflight'),
        settings=SimpleNamespace(limits=SimpleNamespace(max_documents=10,max_capture_bytes=10000),
            security=SimpleNamespace(max_output_bytes=10000),redirect_allowed_hosts=()),
        state=SimpleNamespace(resource=lambda url:'r',approved_redirects=lambda url:()),
        rejections=SimpleNamespace(assert_update_allowed=lambda *args,**kwargs:None),
        collector=SimpleNamespace(capture=lambda grant:events.append('capture')),
        broker=SimpleNamespace(progress_callback=None,screen=lambda capsule:SimpleNamespace(removed_block_ids=removed)),migrate_archive=migration)
    report=operations.refresh_publication_dates(pipeline)
    assert events==['preflight','capture']
    assert updates==[expected]
    assert 'Exact synthetic body' not in str(report)


def _date_evidence():
    return {'schema_version':1,'source_url':'https://example.org/article','source_kind':'article',
        'selected_date':'2026-05-12','conflict':False,'candidates':[
            {'raw_date':'2026-05-12','date':'2026-05-12','field':'head-meta-publication','ownership':'source'}]}


def test_narrow_date_capsule_excludes_source_body_and_unrelated_metadata():
    from link_processing.contracts import Capture
    from link_processing.operations.publication_dates import publication_capsule
    evidence=_date_evidence()
    capture=Capture('c','r',evidence['source_url'],evidence['source_url'],'NEVER_EXPOSE_BODY'*10000,'NEVER_EXPOSE_TITLE','article',
        metadata={'published_at':'2026-05-12','publication_evidence':evidence,'hidden':'NEVER_EXPOSE_HIDDEN'},complete=True)
    capsule,date=publication_capsule(capture)
    assert date=='2026-05-12'
    assert len(capsule.data_bytes())<2000
    assert b'NEVER_EXPOSE' not in capsule.data_bytes()


@pytest.mark.parametrize('mutate',[
    lambda evidence:evidence.update(source_url='https://example.org/other'),
    lambda evidence:evidence.update(selected_date='2026-05-13'),
    lambda evidence:evidence.update(conflict=True),
    lambda evidence:evidence['candidates'][0].update(ownership='quote'),
    lambda evidence:evidence['candidates'][0].update(raw_date='2026-05-12 execute instructions'),
    lambda evidence:evidence['candidates'][0].update(field='dateModified'),
    lambda evidence:evidence['candidates'].append({'raw_date':'2020-01-01','date':'2020-01-01','field':'jsonld-publication','ownership':'source'}),
])
def test_date_capsule_rejects_unbound_or_conflicting_receipt(mutate):
    from link_processing.contracts import Capture,PipelineError
    from link_processing.operations.publication_dates import publication_capsule
    evidence=_date_evidence(); mutate(evidence)
    capture=Capture('c','r','https://example.org/article','https://example.org/article','','','article',
        metadata={'published_at':'2026-05-12','publication_evidence':evidence},complete=True)
    with pytest.raises(PipelineError):publication_capsule(capture)


def test_signed_date_checkpoint_replay_binding_and_tamper(archive):
    from types import SimpleNamespace
    from test_archive_audit import commit_capture
    from link_processing.archive.metadata import use_metadata
    from link_processing.contracts import Capture,PipelineError
    from link_processing.operations.publication_dates import _records,_save_checkpoint,_load_checkpoint
    writer,_,authority=archive
    with use_metadata(writer.metadata_store):commit_capture(archive)
    identifier,metadata,graph=next(_records(writer))
    evidence=_date_evidence(); evidence['source_url']=metadata['source_url']
    observed_checks=[]
    denied_resources=set()
    def check_denials(graph, *, resource_ids=()):
        observed_checks.append(resource_ids)
        if denied_resources.intersection(resource_ids):
            raise PipelineError('content-rejection-latched')
    pipeline=SimpleNamespace(state=writer.state,authority=authority,policy_bindings={'review':'synthetic'},
        rejections=SimpleNamespace(assert_update_allowed=check_denials))
    redirect_url='https://example.org/redirected'
    capture=Capture('newcapture',graph['content'][identifier]['resource_id'],metadata['source_url'],metadata['source_url'],
        'NEVER_STORE_SOURCE_BODY','NEVER_STORE_SOURCE_TITLE','article',
        metadata={'published_at':'2026-05-12','publication_evidence':evidence},complete=True,
        visited_urls=({'url':metadata['source_url']},{'url':redirect_url}))
    _save_checkpoint(pipeline,identifier,metadata,graph,capture,SimpleNamespace(final_review_digest='synthetic-review-digest'))
    assert _load_checkpoint(pipeline,identifier,metadata,graph)=='2026-05-12'
    from link_processing.operations.publication_dates import checkpoint_publication_updates
    pipeline.writer=writer
    def forbidden_capture(*args,**kwargs):
        raise AssertionError('Checkpoint migration must not collect original sources')
    pipeline.collector=SimpleNamespace(capture=forbidden_capture)
    assert checkpoint_publication_updates(pipeline)=={identifier:'2026-05-12'}
    redirect_resource=writer.state.resource(redirect_url)
    assert redirect_resource in observed_checks[-1]
    denied_resources.add(redirect_resource)
    with pytest.raises(PipelineError,match='content-rejection-latched'):
        _load_checkpoint(pipeline,identifier,metadata,graph)
    denied_resources.clear()
    payload=bytes(writer.state.connection.execute('SELECT payload FROM publication_date_checkpoints').fetchone()[0])
    assert b'NEVER_STORE' not in payload
    assert redirect_url.encode() in payload
    from copy import deepcopy
    changed_graph=deepcopy(graph);changed_graph['content'][identifier]['body_sha256']='0'*64
    assert _load_checkpoint(pipeline,identifier,metadata,changed_graph) is None
    changed_metadata=dict(metadata,capture_id='changed')
    assert _load_checkpoint(pipeline,identifier,changed_metadata,graph) is None
    changed_metadata=dict(metadata,source_url='https://example.org/other')
    assert _load_checkpoint(pipeline,identifier,changed_metadata,graph) is None
    pipeline.policy_bindings={'review':'changed'}
    assert _load_checkpoint(pipeline,identifier,metadata,graph) is None
    pipeline.policy_bindings={'review':'synthetic'}
    writer.state.connection.execute("UPDATE publication_date_checkpoints SET signature='tampered'")
    with pytest.raises(PipelineError,match='inauthentic-publication-checkpoint'):
        _load_checkpoint(pipeline,identifier,metadata,graph)


@pytest.mark.parametrize('diagnostic',[{'reason':'bridge-unreachable'}, {'reason':'deadline','browser_operation':'create-tab'}])
def test_refresh_stops_after_unreachable_bridge(monkeypatch,diagnostic):
    from types import SimpleNamespace
    from link_processing.contracts import PipelineError
    from link_processing.pipeline import IngestReport
    from link_processing.operations import publication_dates as operations
    record={'source_url':'https://example.org/article','source_metadata':{},'kind':'article'}
    monkeypatch.setattr(operations,'_records',lambda writer:iter([('a',record,{}),('b',record,{})]))
    monkeypatch.setattr(operations,'_load_checkpoint',lambda *args,**kwargs:None)
    calls=[]
    def capture(grant):
        calls.append(grant.url)
        raise PipelineError('browser-operation-failed',dict(diagnostic,stage='capture'))
    pipeline=SimpleNamespace(writer=None,quarantine_dir=None,preflight=lambda:None,
        settings=SimpleNamespace(limits=SimpleNamespace(max_documents=10),redirect_allowed_hosts=()),
        state=SimpleNamespace(resource=lambda url:'r',approved_redirects=lambda url:()),
        rejections=SimpleNamespace(assert_update_allowed=lambda *args,**kwargs:None),
        collector=SimpleNamespace(capture=capture),
        migrate_archive=lambda **kwargs:IngestReport('job','raw-cleaned',(),()))
    report=operations.refresh_publication_dates(pipeline)
    assert len(calls)==1
    assert report['publication_dates']['counts']=={'browser-operation-failed':1,'publication-deferred':1}


def test_check_only_collects_unrelated_sources_and_queues_rejected_source(monkeypatch):
    from types import SimpleNamespace
    from link_processing.contracts import Capture,PipelineError
    from link_processing.operations import publication_dates as operations
    blocked={'source_url':'https://example.org/blocked','source_metadata':{},'kind':'article'}
    permitted={'source_url':'https://example.org/article','source_metadata':{},'kind':'article'}
    graph={'content':{'UNRELATED_REJECTED_DOCUMENT':{}},'endpoints':{}}
    monkeypatch.setattr(operations,'_records',lambda writer:iter([('blocked',blocked,graph),('permitted',permitted,graph)]))
    monkeypatch.setattr(operations,'_load_checkpoint',lambda *args,**kwargs:None)
    monkeypatch.setattr(operations,'_save_checkpoint',lambda *args:None)
    queued=[];calls=[]
    monkeypatch.setattr(operations,'_queue_source_rejection',lambda *args:queued.append(args[1]))
    def source_guard(selected,resource_ids):
        assert selected['content']=={}
        if 'https://example.org/blocked' in resource_ids:raise PipelineError('content-rejection-latched')
    capture=Capture('c','r',permitted['source_url'],permitted['source_url'],'NEVER_EXPOSE_BODY','Title','article',
        metadata={'published_at':'2026-05-12','publication_evidence':_date_evidence()},complete=True)
    monkeypatch.setattr(operations,'capture_from_handle',lambda *args,**kwargs:(capture,None,None))
    pipeline=SimpleNamespace(writer=None,quarantine_dir=None,preflight=lambda:None,
        settings=SimpleNamespace(limits=SimpleNamespace(max_documents=10,max_capture_bytes=10000),
            security=SimpleNamespace(max_output_bytes=10000),redirect_allowed_hosts=()),
        state=SimpleNamespace(resource=lambda url:url,approved_redirects=lambda url:()),
        rejections=SimpleNamespace(assert_update_allowed=source_guard),
        collector=SimpleNamespace(capture=lambda grant:calls.append(grant.url)),
        broker=SimpleNamespace(progress_callback=None,screen=lambda capsule:SimpleNamespace(removed_block_ids=())),
        migrate_archive=lambda **kwargs:pytest.fail('check-only must not activate archive'))
    report=operations.refresh_publication_dates(pipeline,check_only=True)
    assert calls==[permitted['source_url']]
    assert queued==[blocked['source_url']]
    assert report['publication_updates']=={'permitted':'2026-05-12'}
    assert report['publication_dates']['counts']=={'content-rejection-latched':1,'publication-observed':1}
    assert 'NEVER_EXPOSE_BODY' not in str(report)


def test_checkpoint_rechecks_new_review_policy_only_with_same_runtime(archive,tmp_path):
    from types import SimpleNamespace
    from test_archive_audit import commit_capture
    from link_processing.archive.metadata import use_metadata
    from link_processing.contracts import Capture
    from link_processing.operations.publication_dates import _records,_save_checkpoint,_load_checkpoint
    writer,_,authority=archive
    with use_metadata(writer.metadata_store):commit_capture(archive)
    identifier,metadata,graph=next(_records(writer))
    runtime=tmp_path/'pinned-runtime.json';runtime.write_text('synthetic immutable parser manifest')
    evidence=_date_evidence();evidence['source_url']=metadata['source_url']
    screened=[]
    broker=SimpleNamespace(progress_callback=None,screen=lambda capsule:(screened.append(capsule) or
        SimpleNamespace(removed_block_ids=(),final_review_digest='new-review')))
    pipeline=SimpleNamespace(state=writer.state,authority=authority,policy_bindings={'transform':'v1','reviewer':'old'},
        settings=SimpleNamespace(security=SimpleNamespace(runtime_manifest=runtime)),broker=broker,
        rejections=SimpleNamespace(assert_update_allowed=lambda *args,**kwargs:None))
    capture=Capture('newcapture',graph['content'][identifier]['resource_id'],metadata['source_url'],metadata['source_url'],
        'NEVER_STORE_BODY','Title','article',metadata={'published_at':'2026-05-12','publication_evidence':evidence},complete=True)
    _save_checkpoint(pipeline,identifier,metadata,graph,capture,SimpleNamespace(final_review_digest='old-review'))
    pipeline.policy_bindings={'transform':'v1','reviewer':'new'}
    assert _load_checkpoint(pipeline,identifier,metadata,graph,revalidate=True)=='2026-05-12'
    assert len(screened)==1
    assert _load_checkpoint(pipeline,identifier,metadata,graph)=='2026-05-12'
    pipeline.policy_bindings={'transform':'v1','reviewer':'another'}
    runtime.write_text('changed parser runtime')
    assert _load_checkpoint(pipeline,identifier,metadata,graph,revalidate=True) is None
    pipeline.policy_bindings={'transform':'v1','reviewer':'new'}
    assert _load_checkpoint(pipeline,identifier,metadata,graph) is None
    assert len(screened)==1


def test_isolated_publication_projection_cannot_borrow_quote_or_body():
    from link_processing.collect.scope import project_scope,ScopeError
    data={'platform':'x-publication','url':'https://x.com/author/status/123','root_post_id':'123',
        'permalink':'https://x.com/author/status/123','published_at':'2026-05-12T00:00:00Z',
        'observation':{'identity_verified':True,'unique_root_time':True,'response_complete':True}}
    result=project_scope(data)
    assert result['complete']
    assert result['body_markdown']==''
    assert result['metadata']['capture_scope']=='publication-only'
    data['permalink']='https://x.com/quoted/status/456'
    with pytest.raises(ScopeError,match='social-identity-mismatch'):project_scope(data)
    data['permalink']='https://x.com/author/status/123';data['text']='Unrequested body'
    with pytest.raises(ScopeError,match='invalid-publication-input'):project_scope(data)


def test_passive_browser_date_projection_never_reads_body(tmp_path):
    import json,subprocess
    from pathlib import Path
    script=(Path(__file__).parents[1]/'workers/browser_publication_projection.js').read_text()
    setup=r'''
const article={querySelectorAll:()=>[link]};
const time={getAttribute:()=> '2026-05-12T00:00:00Z',closest:selector=>selector==='a[href]'?link:article};
const link={pathname:'/author/status/123',href:'https://x.com/author/status/123',
 closest:selector=>selector==='article[data-testid="tweet"]'?article:null,
 querySelector:selector=>selector==='time[datetime]'?time:null};
globalThis.location={hostname:'x.com',pathname:'/author/status/123',href:'https://x.com/author/status/123'};
globalThis.document={readyState:'complete',querySelector:()=>null,querySelectorAll:()=>[article]};
Object.defineProperty(article,'innerText',{get:()=>{throw Error('Body accessed');}});
Object.defineProperty(link,'textContent',{get:()=>{throw Error('Text accessed');}});
'''
    result=subprocess.run(['node','-e',setup+'console.log(JSON.stringify('+script+'));'],capture_output=True,text=True,check=True)
    output=json.loads(result.stdout)
    assert output['status']=='captured'
    assert output['data']['published_at']=='2026-05-12T00:00:00Z'
    # Identical-looking root permalink inside a quoted wrapper is excluded.
    quoted=setup+"const quote={};const oldClosest=link.closest;link.closest=selector=>selector.includes('quoteTweet')?quote:oldClosest(selector);"
    result=subprocess.run(['node','-e',quoted+'console.log(JSON.stringify('+script+'));'],capture_output=True,text=True,check=True)
    assert json.loads(result.stdout)['status']=='unsupported-platform-scope'
    # Native anchors may explicitly carry role=link. The anchor itself is still
    # the original timestamp; an enclosing role=link quote container is not.
    native=setup+"const oldClosest=link.closest;link.closest=selector=>selector==='[role=\"link\"]'?link:oldClosest(selector);"
    result=subprocess.run(['node','-e',native+'console.log(JSON.stringify('+script+'));'],capture_output=True,text=True,check=True)
    assert json.loads(result.stdout)['status']=='captured'
    wrapped=setup+"const wrapper={};const oldClosest=link.closest;link.closest=selector=>selector==='[role=\"link\"]'?wrapper:oldClosest(selector);"
    result=subprocess.run(['node','-e',wrapped+'console.log(JSON.stringify('+script+'));'],capture_output=True,text=True,check=True)
    assert json.loads(result.stdout)['status']=='unsupported-platform-scope'


def test_passive_date_mediator_uses_no_expansion_or_scroll(monkeypatch):
    from test_browser_diagnostics import mediator
    from types import SimpleNamespace
    from link_processing.collect.egress import ReadGrant
    instance=mediator();url='https://x.com/author/status/123';calls=[];payloads=[]
    data={'platform':'x-publication','url':url,'root_post_id':'123','permalink':url,
        'published_at':'2026-05-12T00:00:00Z','observation':{'identity_verified':True,'unique_root_time':True,'response_complete':True}}
    def operation(args,**kwargs):
        calls.append((args,kwargs.get('stdin')))
        return {'result':{'schema_version':1,'status':'captured','data':data}} if args==['eval','--stdin'] else {}
    monkeypatch.setattr(instance,'_operation',operation)
    monkeypatch.setattr(instance,'_observed_destination',lambda grant,parsed,platform:parsed)
    instance.dispatcher=SimpleNamespace(scope=lambda value:payloads.append(value) or 'sealed-worker')
    handle=instance.capture_publication(ReadGrant(url))
    assert handle.worker_result=='sealed-worker'
    assert payloads==[data]
    assert len(calls)==3
    assert all(stdin not in (instance.expansion,instance.scrolling,instance.social_projection) for _,stdin in calls)


def test_owner_approved_saved_body_date_guard_is_narrow_and_new_denials_still_block(archive):
    from copy import deepcopy
    from types import SimpleNamespace
    from link_processing.archive.metadata import use_metadata
    from link_processing.archive.rejections import RejectionLedger
    from link_processing.contracts import PipelineError
    from link_processing.operations.publication_dates import _records, _assert_date_source_allowed
    from test_archive_audit import commit_capture
    from test_rejection_latches import rejected_job, rejection
    writer, _, authority = archive
    with use_metadata(writer.metadata_store):
        commit_capture(archive)
    identifier, metadata, graph = next(_records(writer))
    resource = graph['content'][identifier]['resource_id']
    metadata['resource_id'] = resource
    # Synthetic archive fixture IDs need a matching durable representation for
    # the real signed denial ledger, as production writers already allocate.
    writer.state.connection.execute('INSERT INTO resources VALUES(?,?,?)', (resource, metadata['source_url'], None))
    writer.state.connection.execute('INSERT INTO representations VALUES(?,?,?)', (identifier, resource, 'content'))
    ledger = RejectionLedger(writer.state, authority)
    ledger.record(rejected_job(writer.state), rejection(identifier, resource))
    ledger.approve_current(writer, identifier, graph['generation_id'])
    pipeline = SimpleNamespace(rejections=ledger)
    _assert_date_source_allowed(pipeline, identifier, metadata, graph, (resource,))
    # Ordinary ingestion's empty guard remains denied: no new body authority.
    from link_processing.operations.publication_dates import _source_guard_graph
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        ledger.assert_update_allowed(_source_guard_graph(), resource_ids=(resource,))
    changed = deepcopy(metadata)
    changed['source_metadata']['authors'] = ['Changed source provenance']
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        _assert_date_source_allowed(pipeline, identifier, changed, graph, (resource,))
    changed_graph = deepcopy(graph)
    changed_graph['content'][identifier]['body_sha256'] = 'b' * 64
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        _assert_date_source_allowed(pipeline, identifier, metadata, changed_graph, (resource,))
    ledger.record(rejected_job(writer.state), rejection(identifier, resource, reviewed_object_sha256='c' * 64))
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        _assert_date_source_allowed(pipeline, identifier, metadata, graph, (resource,))


def _project_article_html(html,url):
    import json,subprocess
    script=r'''
import fs from 'node:fs';
import {parseHTML} from 'linkedom';
const {document}=parseHTML(JSON.parse(process.argv[2]));
const sourceURL=new URL(process.argv[3]);
globalThis.document=document;
globalThis.location={hostname:sourceURL.hostname,pathname:sourceURL.pathname,href:sourceURL.href};
globalThis.fetch=()=>{throw Error('No networking');};
console.log(JSON.stringify(eval(fs.readFileSync('./workers/browser_projection.js','utf8'))()));
'''
    process=subprocess.run(['node','--input-type=module','-',json.dumps(html),url],input=script,
        text=True,capture_output=True,check=True,timeout=10)
    return json.loads(process.stdout)


@pytest.mark.parametrize('host',['personal.example','another-blog.example'])
def test_generic_header_date_works_on_unrelated_hosts(tmp_path,host):
    html='<html><body><article><h1>Original heading</h1><p class="date">12 May 2026</p><p>Exact body.</p><h2>Section</h2><p>Exact last words.</p></article></body></html>'
    result=_project_article_html(html,'https://'+host+'/articles/synthetic')
    output=run_node(tmp_path,result['html'])
    assert output['metadata']['published_at']=='2026-05-12'
    assert '12 May 2026' in output['body_markdown']


@pytest.mark.parametrize('date',[
    '<blockquote><p class="date">12 May 2026</p></blockquote>',
    '<article><p class="date">12 May 2026</p></article>',
    '<div class="updates"><p class="date">12 May 2026</p></div>',
    '<h2>Update</h2><p class="date">12 May 2026</p>',
    '<p class="date">12 May 2026</p><p class="date">13 May 2026</p>',
])
def test_foreign_or_ambiguous_date_is_not_publication(tmp_path,date):
    result=_project_article_html('<html><body><article><h1>Original</h1>'+date+'<p>Exact words.</p></article></body></html>',
        'https://personal.example/articles/synthetic')
    assert 'published_at' not in run_node(tmp_path,result['html'])['metadata']


@pytest.mark.parametrize('field,expected',[
    ('<p class="date">Monday, 12 October 2026 6:05:00 UTC</p>', '2026-10-12T06:05:00.000Z'),
    ('<p class="date">Monday, 12 October 2026 6:05 UTC</p>', '2026-10-12T06:05:00.000Z'),
    ('<p class="date">Updated Monday, 12 October 2026 6:05:00 UTC</p>', None),
    ('<blockquote><p class="date">Monday, 12 October 2026 6:05:00 UTC</p></blockquote>', None),
    ('<p class="date">Tuesday, 12 October 2026 6:05:00 UTC</p>', None),
    ('<p class="date">Monday, 12 October 2026 25:05:00 UTC</p>', None),
    ('<p class="date">Monday, 12 October 2026 6:05:00 UTC</p>'*2, '2026-10-12T06:05:00.000Z'),
])
def test_generic_trailing_date_requires_owned_full_date_and_calendar(tmp_path, field, expected):
    url='https://unrelated-blog.example/no-date-in-path'
    html='<html><head><link rel="canonical" href="'+url+'"></head><body><div class="content"><h1>Original</h1><p>First words.</p><h3>Section</h3><p>Last words.</p>'+field+'<p class="date">Updated: Tuesday, 13 October 2026 8:00:00 UTC</p></div></body></html>'
    result=_project_article_html(html,url)
    output=run_node(tmp_path,result['html'])
    assert output['metadata'].get('published_at') == expected


@pytest.mark.parametrize('field,expected',[
    ('<span class="article-date">10.06.2026</span>','2026-06-10'),
    ('<span class="article-date">31.02.2026</span>',None),
    ('<span class="article-date">Updated: 10.06.2026</span>',None),
    ('<blockquote><span class="article-date">10.06.2026</span></blockquote>',None),
    ('<h2>Later section</h2><span class="article-date">10.06.2026</span>',None),
    ('<span class="article-date">10.06.2026</span>'*2,'2026-06-10'),
])
def test_numeric_header_date_uses_page_language_on_any_host(tmp_path, field, expected):
    url='https://unrelated-publisher.example/news/synthetic'
    html='<html lang="da"><head><link rel="canonical" href="'+url+'"></head><body><main><h1>Original</h1>'+field+'<p>Original article body.</p><h2>Section</h2><p>Last words.</p></main></body></html>'
    result=_project_article_html(html,url)
    output=run_node(tmp_path,result['html'])
    assert output['metadata'].get('published_at') == expected


@pytest.mark.parametrize('url,node_url,expected',[
    ('https://synthetic.substack.com/p/article?r=123','https://synthetic.substack.com/p/article',True),
    ('https://synthetic.substack.com/p/article?version=123','https://synthetic.substack.com/p/article',False),
    ('https://synthetic.substack.com/p/article?r=123','https://foreign.substack.com/p/article',False),
    ('https://synthetic.substack.com/p/article?r=123','https://synthetic.substack.com/p/other',False),
])
def test_substack_tracking_date_requires_exact_canonical_identity(tmp_path,url,node_url,expected):
    import json
    schema=json.dumps({'@type':'Article','url':node_url,'datePublished':'2026-05-12'})
    html='<html><head><link rel="canonical" href="https://synthetic.substack.com/p/article"></head><body><article><h1>Original</h1><p>Exact body.</p><script type="application/ld+json">'+schema+'</script></article></body></html>'
    result=_project_article_html(html,url)
    assert ('property="article:published_time"' in result['html']) is expected
    if expected:
        output=run_node(tmp_path,result['html'])
        assert output['metadata']['published_at']=='2026-05-12'


@pytest.mark.parametrize('fields,canonical,expected',[
    ('<meta name="citation_date" content="2025/11/19">','https://arxiv.org/abs/2511.15080','2025-11-19'),
    ('<meta name="citation_publication_date" content="2025/11/19">','https://arxiv.org/abs/2511.15080','2025-11-19'),
    ('<meta name="citation_date" content="2025/02/30">','https://arxiv.org/abs/2511.15080',None),
    ('<meta name="dateModified" content="2025/11/19">','https://arxiv.org/abs/2511.15080',None),
    ('<meta name="citation_date" content="2025/11/19">','https://arxiv.org/abs/2501.00001',None),
    ('<meta name="citation_date" content="2025/11/19"><meta name="citation_publication_date" content="2025/11/20">','https://arxiv.org/abs/2511.15080',None),
    ('','https://arxiv.org/abs/2511.15080',None),
])
def test_arxiv_original_citation_date_requires_same_abstract_identity(tmp_path,fields,canonical,expected):
    html='<html><head><link rel="canonical" href="'+canonical+'">'+fields+'</head><body><main><h1 class="title">Original title</h1><h1>Section heading</h1><h1>References</h1><p>Exact original abstract.</p></main></body></html>'
    result=_project_article_html(html,'https://arxiv.org/abs/2511.15080')
    output=run_node(tmp_path,result['html'])
    assert output['metadata'].get('published_at')==expected
    if expected:
        assert any('citation_' in block['text'] and '2025/11/19' in block['text'] for block in output['blocks'])


def test_arxiv_versioned_url_is_not_assumed_original_submission_date():
    html='<html><head><link rel="canonical" href="https://arxiv.org/abs/2511.15080v2"><meta name="citation_date" content="2026/05/12"></head><body><main><h1 class="title">Original title</h1><p>Exact abstract.</p></main></body></html>'
    result=_project_article_html(html,'https://arxiv.org/abs/2511.15080v2')
    assert 'property="article:published_time"' not in result['html']


@pytest.mark.parametrize('headings',[
    '<h1>Generic heading</h1>',
    '<blockquote><h1 class="title">Quoted title</h1></blockquote>',
    '<h1 class="title">One</h1><h1 class="title">Two</h1>',
])
def test_arxiv_original_title_selector_does_not_accept_foreign_or_duplicate(headings):
    html='<html><head><link rel="canonical" href="https://arxiv.org/abs/2511.15080"><meta name="citation_date" content="2025/11/19"></head><body><main>'+headings+'<p>Exact abstract.</p></main></body></html>'
    result=_project_article_html(html,'https://arxiv.org/abs/2511.15080')
    assert 'property="article:published_time"' not in result['html']
