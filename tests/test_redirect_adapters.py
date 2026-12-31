"""Synthetic-only destination routing regressions; no external source access."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

import pytest

from link_processing.collect.adapters import AdapterError, HTTPCollector, IsolatedDispatcher, adapter_for_url
from link_processing.collect.chrome_mediator import BrowserSettings, ExistingChromeMediator
from link_processing.collect.egress import FetchError, FetchResult, ReadGrant
from link_processing.collect.pacing import PacingGate
from link_processing.collect.scope import project_scope
from link_processing.security.errors import SecurityCode
from link_processing.security.launcher import WorkerResult
from link_processing.security.promotion import seal_bytes


SOURCE='https://t.co/controlled-fixture'
YOUTUBE='https://www.youtube.com/watch?v=abcdefghijk'
REPOSITORY='https://github.com/fixture/project/tree/main/packages/env'
PODCAST='https://www.knuckleup.co/episodes/controlled-fixture'
README='<html><head><title>Fixture project</title></head><body><article class="markdown-body"><h1>Fixture project</h1><p>Exact README paragraph.</p></article></body></html>'


class SyntheticRunner:
    def run(self,kind,input_path,output_dir):
        assert kind=='html_extract'
        output=output_dir/'result.json'; output.touch()
        process=subprocess.run(['node','workers/html_extract.mjs',str(input_path),str(output)],capture_output=True,timeout=10)
        assert process.returncode==0
        return WorkerResult(SecurityCode.OK,seal_bytes(output.read_bytes(),64*1024*1024),'a'*64)


def read_output(handle):
    try: return json.loads(handle.worker_result.output.read())
    finally: handle.worker_result.output.close()


class BrowserDispatcher(IsolatedDispatcher):
    def __init__(self,path):
        super().__init__(SyntheticRunner(),path)
        self.scopes=[]; self.html_kinds=[]
    def html(self,html,url,kind,**kwargs):
        self.html_kinds.append(kind)
        return super().html(html,url,kind,**kwargs)
    def scope(self,data):
        self.scopes.append(deepcopy(data))
        return project_scope(data)


def browser_fixture(tmp_path,target,*,html=README,projected_target=None):
    dispatcher=BrowserDispatcher(tmp_path/'quarantine'); events=[]; resolutions=[]
    def resolver(parsed):
        resolutions.append(parsed.url); return ('8.8.8.8',)
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),PacingGate(tmp_path/'pacing'),dispatcher,resolver=resolver)
    def operation(args,**kwargs):
        script=kwargs.get('stdin')
        events.append((mediator._operation_name(args,script),kwargs['platform']))
        if script==mediator.location_projection:
            return {'result':{'schema_version':1,'url':target}}
        if script==mediator.expansion:
            assert target in resolutions
            return {'result':{'expanded':False}}
        if script==mediator.social_projection:
            assert target in resolutions
            return {'result':{'schema_version':1,'status':'captured','mode':'scope','data':{
                'platform':'youtube','url':projected_target or target,'title':'Exact video title','source_identity':'abcdefghijk',
                'transcript_source_url':target,'channel':'Fixture channel','segments':[{'timestamp':'00:01','text':'Exact spoken words.'}],
                'references':[],'observation':{'response_complete':True,'identity_verified':True,'end_observed':True,'observed_segments':1}}}}
        if script==mediator.projection:
            assert target in resolutions
            return {'result':{'schema_version':1,'status':'captured','url':projected_target or target,'html':html,'end_observed':True,'complete':True}}
        return {}
    mediator._operation=operation
    return mediator,dispatcher,events


def test_linkedin_pulse_uses_shared_article_capture_without_feed_post_controls(tmp_path):
    from link_processing.collect.adapters import adapter_for_url
    target='https://www.linkedin.com/pulse/synthetic-article'
    html='<html><head><title>Exact article</title></head><body><article><h1>Exact article</h1><p>Exact body.</p></article></body></html>'
    mediator,dispatcher,events=browser_fixture(tmp_path,target,html=html)
    handle=mediator.capture(ReadGrant(target))
    assert handle.adapter=='article' and handle.worker_kind=='html_extract'
    assert all(operation not in {'expand','project-social'} for operation,platform in events)
    assert adapter_for_url('https://www.linkedin.com/posts/synthetic_111')=='linkedin'


def test_approved_short_link_selects_youtube_before_expansion_and_preserves_transcript(tmp_path):
    mediator,dispatcher,events=browser_fixture(tmp_path,YOUTUBE)
    handle=mediator.capture(ReadGrant(SOURCE,redirect_allowed_hosts=('www.youtube.com',)))
    assert handle.adapter=='youtube' and handle.worker_kind=='scope_project'
    assert handle.worker_result['kind']=='video-transcript'
    assert handle.worker_result['body_markdown']=='Exact spoken words.'
    assert handle.worker_result['complete']
    assert handle.visited_urls==(SOURCE,YOUTUBE) and handle.visit_roles==('original','redirect')
    assert events.index(('observe-location','article'))<events.index(('expand','youtube'))
    assert dispatcher.html_kinds==[]


def test_approved_short_link_dispatches_readme_instead_of_generic_article(tmp_path):
    mediator,dispatcher,events=browser_fixture(tmp_path,REPOSITORY)
    handle=mediator.capture(ReadGrant(SOURCE,redirect_allowed_hosts=('github.com',)))
    output=read_output(handle)
    assert handle.adapter=='repository' and dispatcher.html_kinds==['repository']
    assert output['kind']=='repository' and 'Exact README paragraph.' in output['body_markdown']
    assert ('project-main','repository') in events and not any(event[0]=='expand' for event in events)


def test_repository_video_path_preserves_bounded_extraction_failure(tmp_path):
    from link_processing.contracts import PipelineError
    from link_processing.security.launcher import worker_exit_diagnostic

    mediator,dispatcher,_=browser_fixture(tmp_path,REPOSITORY)
    original=mediator._operation
    def operation(args,**kwargs):
        value=original(args,**kwargs)
        if kwargs.get('stdin')==mediator.projection:
            value['result']['videos']=[{'video_index':0,'tracks':[]}]
        return value
    mediator._operation=operation
    detail=worker_exit_diagnostic('html_extract',25)
    dispatcher.html=lambda *args,**kwargs: WorkerResult(SecurityCode.WORKER_FAILED,None,'a'*64,detail)
    with pytest.raises(PipelineError) as caught:
        mediator.capture(ReadGrant(REPOSITORY))
    assert caught.value.code=='worker-failed'
    assert caught.value.diagnostic==detail


@pytest.mark.parametrize('has_transcript',[False,True])
def test_approved_podcast_short_link_never_saves_episode_notes(tmp_path,has_transcript):
    transcript='<section id="transcript"><p>[00:01] Speaker: Exact spoken words.</p></section>' if has_transcript else ''
    html='<html><head><title>Exact episode title</title></head><body><main><p>Episode notes must not become spoken words.</p>'+transcript+'</main></body></html>'
    mediator,dispatcher,_=browser_fixture(tmp_path,PODCAST,html=html)
    handle=mediator.capture(ReadGrant(SOURCE,redirect_allowed_hosts=('www.knuckleup.co',)))
    output=read_output(handle)
    assert handle.adapter=='podcast' and dispatcher.html_kinds==['podcast']
    assert output['kind']=='podcast-transcript' and output['complete']==has_transcript
    assert 'Episode notes' not in output['body_markdown'] and '[00:01]' not in output['body_markdown']
    if has_transcript: assert 'Speaker: Exact spoken words.' in output['body_markdown']
    else: assert output['body_markdown']=='' and output['capture_limitations']==['transcript-unavailable']


@pytest.mark.parametrize('target',[YOUTUBE,REPOSITORY,PODCAST])
def test_unapproved_browser_redirect_stops_before_content_and_expansion(tmp_path,target):
    mediator,dispatcher,events=browser_fixture(tmp_path,target)
    with pytest.raises(FetchError,match='redirect-grant-required') as caught:
        mediator.capture(ReadGrant(SOURCE))
    assert caught.value.pending_redirect['target_url']==target
    assert not dispatcher.scopes and not dispatcher.html_kinds
    assert not any(event[0] in {'expand','project-main','project-social'} for event in events)


def test_browser_destination_adapter_change_after_observation_blocks_dispatch(tmp_path):
    mediator,dispatcher,_=browser_fixture(tmp_path,REPOSITORY,projected_target=YOUTUBE)
    with pytest.raises(AdapterError,match='capture-adapter-mismatch'):
        mediator.capture(ReadGrant(SOURCE,redirect_allowed_hosts=('github.com','www.youtube.com')))
    assert not dispatcher.html_kinds and not dispatcher.scopes


@pytest.mark.parametrize('target,expected',[
    (PODCAST,'podcast'),('https://knuckleup.co/episodes/fixture/','podcast'),
    ('https://www.knuckleup.co/episodes','article'),
    ('https://www.knuckleup.co/episodes/a/b','article'),
    ('https://www.knuckleup.co.evil.example/episodes/a','podcast'),
    ('https://example.org/episodes/a','podcast'),
])
def test_known_podcast_route_is_bounded(target,expected):
    assert adapter_for_url(target)==expected


class SyntheticBroker:
    def __init__(self,responses): self.responses=list(responses); self.grants=[]
    def fetch(self,grant,destination):
        self.grants.append(grant)
        target,html=self.responses.pop(0)
        grant.validate_target(target,redirect=target!=grant.url)
        payload=html.encode(); destination.write_bytes(payload)
        visits=(grant.url,target) if target!=grant.url else (target,)
        edges=((grant.url,target),) if target!=grant.url else ()
        return FetchResult(destination,hashlib.sha256(payload).hexdigest(),len(payload),'text/html',200,grant.url,target,visits,edges)


@pytest.mark.parametrize('target',[YOUTUBE,'https://x.com/fixture/status/111','https://www.linkedin.com/posts/fixture_111'])
def test_http_short_links_to_structured_platforms_require_correct_capture(tmp_path,target):
    broker=SyntheticBroker([(target,README)])
    dispatcher=BrowserDispatcher(tmp_path/'quarantine')
    with pytest.raises(AdapterError,match='structured-or-browser-adapter-required'):
        HTTPCollector(broker,dispatcher).capture(ReadGrant(SOURCE,redirect_allowed_hosts=(urlsplit(target).hostname,)))
    assert not dispatcher.html_kinds


def test_http_short_link_to_repository_selects_readme(tmp_path):
    dispatcher=BrowserDispatcher(tmp_path/'quarantine')
    handle=HTTPCollector(SyntheticBroker([(REPOSITORY,README)]),dispatcher).capture(ReadGrant(SOURCE,redirect_allowed_hosts=('github.com',)))
    output=read_output(handle)
    assert handle.adapter=='repository' and output['kind']=='repository'
    assert dispatcher.html_kinds==['repository']


def test_http_short_link_to_podcast_requires_transcript_even_without_schema(tmp_path):
    dispatcher=BrowserDispatcher(tmp_path/'quarantine')
    html='<html><head><title>Fixture episode</title></head><body><main><p>These are episode notes.</p></main></body></html>'
    handle=HTTPCollector(SyntheticBroker([(PODCAST,html)]),dispatcher).capture(ReadGrant(SOURCE,redirect_allowed_hosts=('www.knuckleup.co',)))
    output=read_output(handle)
    assert handle.adapter=='podcast' and output['kind']=='podcast-transcript'
    assert not output['complete'] and output['body_markdown']==''


@pytest.mark.parametrize('second,expected',[
    ('https://example.org/docs/chapter','pagination-adapter-mismatch'),
    ('https://example.org/unrelated?page=2','pagination-identity-unverified'),
])
def test_pagination_redirect_cannot_mix_adapter_or_article_identity(tmp_path,second,expected):
    first='https://example.org/article?page=1'
    html='<html><head><link rel="next" href="?page=2"></head><body><article><h1>Fixture article</h1><p>Exact first paragraph.</p></article></body></html>'
    dispatcher=BrowserDispatcher(tmp_path/'quarantine')
    broker=SyntheticBroker([(first,html),(second,README)])
    with pytest.raises(AdapterError,match=expected):
        HTTPCollector(broker,dispatcher).capture(ReadGrant(first))
    assert dispatcher.html_kinds==['article'] and len(broker.grants)==2


def test_redirected_article_pagination_remains_on_validated_destination_host(tmp_path):
    first='https://example.org/article?page=1'; second='https://example.org/article?page=2'
    html='<html><head><link rel="next" href="?page=2"></head><body><article><h1>Fixture article</h1><p>Exact first paragraph.</p></article></body></html>'
    tail='<html><head></head><body><article><p>Exact final paragraph.</p></article></body></html>'
    dispatcher=BrowserDispatcher(tmp_path/'quarantine'); broker=SyntheticBroker([(first,html),(second,tail)])
    handle=HTTPCollector(broker,dispatcher).capture(ReadGrant(SOURCE,redirect_allowed_hosts=('example.org',)))
    output=read_output(handle)
    assert output['complete'] and 'Exact final paragraph.' in output['body_markdown']
    assert broker.grants[1].allowed_hosts==('example.org',) and broker.grants[1].purpose=='same-document-page'
    assert handle.fetch_result.visited_urls==(SOURCE,first,second)


@pytest.mark.parametrize('script_name',['expansion','scrolling','cookie_inspect','cookie_reject'])
def test_action_guard_rejects_delayed_redirect_before_any_dom_access(tmp_path,monkeypatch,script_name):
    mediator,dispatcher,_=browser_fixture(tmp_path,YOUTUBE)
    # Exercise the real operation path, including its host-generated JS guard.
    del mediator._operation
    mediator._bridge_checked=True
    mediator._action_location=YOUTUBE+'#source-observed-fragment'
    captured=[]
    def process(argv,input_data,*args):
        script=input_data.decode(); captured.append(script)
        setup="globalThis.location={href:'https://www.linkedin.com/posts/unapproved_111'};globalThis.document=new Proxy({}, {get(){throw Error('DOM read before URL guard');}});globalThis.window={scrollBy(){throw Error('Scroll before URL guard');}};"
        output=subprocess.run(['node','-e',setup+'\nconsole.log(JSON.stringify({data:{result:'+script+'}}));'],capture_output=True,check=True,timeout=5)
        return output.stdout
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process',process)
    with pytest.raises(AdapterError,match='browser-target-changed'):
        mediator._operation(['eval','--stdin'],platform='youtube',stdin=getattr(mediator,script_name))
    assert len(captured)==1 and json.dumps(mediator._action_location) in captured[0]
    assert not dispatcher.scopes and not dispatcher.html_kinds


def test_action_guard_preserves_observed_raw_url_and_quote_binding(tmp_path,monkeypatch):
    mediator,_,_=browser_fixture(tmp_path,YOUTUBE)
    del mediator._operation
    mediator._bridge_checked=True
    observed=['https://x.com/author/status/111?utm_source=fixture#anchor',
              'https://x.com/original/status/222?utm_source=quote#anchor']
    scripts=[]
    def process(argv,input_data,*args):
        script=input_data.decode()
        if script==mediator.location_projection:
            return json.dumps({'data':{'result':{'schema_version':1,'url':observed.pop(0)}}}).encode()
        scripts.append(script)
        # No matching action control exists in this synthetic DOM. The bound
        # guard succeeds and the installed script returns without any click.
        setup='globalThis.location='+json.dumps({'href':mediator._action_location,'hostname':'x.com','pathname':urlsplit(mediator._action_location).path})+';globalThis.document={querySelectorAll(){return [];}};'
        return subprocess.run(['node','-e',setup+'\nconsole.log(JSON.stringify({data:{result:'+script+'}}));'],capture_output=True,check=True,timeout=5).stdout
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process',process)
    root=ReadGrant('https://x.com/author/status/111')
    main=mediator._observed_destination(root,root.validate_target(root.url,redirect=False),'x')
    assert main.url==root.url and mediator._action_location.endswith('#anchor')
    mediator._operation(['eval','--stdin'],platform='x',stdin=mediator.expansion)
    quote=ReadGrant('https://x.com/original/status/222',purpose='quote',allowed_hosts=('x.com',))
    mediator._observed_destination(quote,quote.validate_target(quote.url,redirect=False),'x')
    mediator._operation(['eval','--stdin'],platform='x',stdin=mediator.expansion)
    assert 'utm_source=fixture#anchor' in scripts[0] and 'utm_source=quote#anchor' not in scripts[0]
    assert 'utm_source=quote#anchor' in scripts[1] and 'utm_source=fixture#anchor' not in scripts[1]
