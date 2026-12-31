from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from urllib.parse import urlsplit
import pytest
from link_processing.collect.egress import PublicHTTPBroker, ReadGrant, FetchError, FetchLimits
from link_processing.collect.url_policy import URLPolicyError, canonical_url, parse_url, resolve_public, validate_address, ParsedURL
from link_processing.collect.pacing import PacingGate, PacingStopped, retry_after_seconds
from link_processing.collect.chrome_mediator import BrowserSettings, ExistingChromeMediator
from link_processing.collect.adapters import AdapterError


@pytest.mark.parametrize('url',['file:///etc/passwd','http://localhost/a','http://127.0.0.1/a','http://2130706433/a','http://0x7f000001/a','http://169.254.169.254/a','http://[::1]/a','http://[::ffff:8.8.8.8]/a','https://example.org:8443/a','https://user:secret@example.org/a','https://example.org/a\\b','https://example.org/%0d%0a','https://example.org/%ZZ','https://example.org/?token=private','https://metadata.google.internal/a'])
def test_url_rejections(url):
    with pytest.raises(URLPolicyError): canonical_url(url)


def test_identity_parameters_preserved_tracking_removed_and_idna_strict():
    assert canonical_url('HTTPS://Example.ORG:443/a%7eb?utm_campaign=x&item=1&item=2#part')=='https://example.org/a~b?item=1&item=2'
    assert canonical_url('https://münchen.example/article')=='https://xn--mnchen-3ya.example/article'
    with pytest.raises(URLPolicyError,match='action-route'): parse_url('https://example.org/logout',derived=True)
    assert parse_url('https://example.org/file?X-Amz-Signature=secret',allow_secret_query=True).has_secret_query


@pytest.mark.parametrize('query',['action=logout','do=delete','operation=unsubscribe','command=install','intent=share','%61ction=%6Cogout','ACTION=sign_out','action=log-out'])
def test_derived_action_query_controls_rejected(query):
    url='https://example.org/index.php?'+query
    with pytest.raises(URLPolicyError,match='action-route'): parse_url(url,derived=True)
    assert parse_url(url).url


def test_substantive_queries_with_action_words_remain_readable():
    assert parse_url('https://example.org/search?q=delete&topic=logout',derived=True).url
    assert parse_url('https://example.org/article?action=read&intent=content',derived=True).url


def test_mixed_dns_answers_rejected(monkeypatch):
    import socket
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**kw:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.8.8',443)),(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))])
    with pytest.raises(URLPolicyError,match='prohibited-address'): resolve_public(parse_url('https://example.org/'))


def test_scheduler_honors_gaps_retry_and_challenge_across_instances(tmp_path):
    now=[1000.0]; waits=[]
    def sleep(seconds): waits.append(seconds); now[0]+=seconds
    def make(): return PacingGate(tmp_path,clock=lambda:now[0],sleep=sleep,uniform=lambda a,b:1.0)
    with make().operation('x','fixture') as feedback: feedback.status=200
    with make().operation('x','fixture') as feedback: feedback.status=429; feedback.retry_after='5'
    with make().operation('x','fixture') as feedback: feedback.challenge=True
    assert waits==[1.0,5.0]
    with pytest.raises(PacingStopped,match='bot-challenge'):
        with make().operation('x','fixture'): pass
    assert retry_after_seconds('invalid',now[0]) is None


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        self.server.observed.append((self.path,dict(self.headers)))
        if self.path.startswith('/caption-redirect'):
            body=b'Untrusted binary redirect payload\x00'
            target='/caption.vtt' if self.path.startswith('/caption-redirect-unsigned') else '/caption.vtt?token=private-fixture'
            self.send_response(302); self.send_header('Location',target); self.send_header('Content-Type','video/mp4'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body); return
        if self.path.startswith('/caption.vtt'):
            body=b'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nExact caption.\n'
            self.send_response(200); self.send_header('Content-Type','text/vtt'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body); return
        if self.path=='/redirect':
            self.send_response(302); self.send_header('Location','/final'); self.send_header('Content-Length','0'); self.end_headers(); return
        if self.path=='/private':
            self.send_response(302); self.send_header('Location','http://127.0.0.1/private'); self.send_header('Content-Length','0'); self.end_headers(); return
        if self.path=='/large': body=b'x'*8192
        else: body=b'<article><p>Exact controlled source.</p></article>'
        self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)


@contextmanager
def controlled_transport(monkeypatch):
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler); server.observed=[]
    thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
    port=server.server_address[1]
    # Tests exercise real libcurl sockets on a controlled server. Only these
    # per-test monkeypatches admit the fixture destination; no production flag.
    import link_processing.collect.egress as module
    monkeypatch.setattr(module,'validate_address',lambda a:a)
    original=ReadGrant.validate_target
    def fixture_target(self,target,*,redirect):
        from urllib.parse import urlunsplit
        split=urlsplit(target)
        target=urlunsplit((split.scheme,split.hostname,split.path,split.query,split.fragment))
        p=original(self,target,redirect=redirect)
        pinned=urlunsplit((p.scheme,f'{p.host}:{port}',p.path,urlsplit(p.url).query,''))
        return ParsedURL(pinned,p.scheme,p.host,port,p.path,p.has_secret_query)
    monkeypatch.setattr(ReadGrant,'validate_target',fixture_target)
    try: yield server
    finally: server.shutdown(); server.server_close(); thread.join()


def test_real_libcurl_pinned_request_manual_redirect_and_no_ambient_proxy(tmp_path,monkeypatch):
    with controlled_transport(monkeypatch) as server:
        monkeypatch.setenv('HTTP_PROXY','http://127.0.0.1:1')
        broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing',clock=lambda:100,sleep=lambda _:None,uniform=lambda a,b:1),resolver=lambda parsed:('127.0.0.1',))
        output=broker.fetch(ReadGrant('http://example.org/redirect'),tmp_path/'response')
        assert output.path.read_bytes()==b'<article><p>Exact controlled source.</p></article>'
        assert output.sha256==hashlib.sha256(output.path.read_bytes()).hexdigest()
        assert tuple(urlsplit(url).path for url in output.visited_urls)==('/redirect','/final')
        assert tuple((urlsplit(a).path,urlsplit(b).path) for a,b in output.redirect_edges)==(('/redirect','/final'),)
        assert len(server.observed)==2
        assert all(headers['Host'].startswith('example.org') and 'Cookie' not in headers and 'Authorization' not in headers for _,headers in server.observed)


def test_redirect_private_destination_rejected_before_access_and_partial_cleaned(tmp_path,monkeypatch):
    with controlled_transport(monkeypatch) as server:
        broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing',clock=lambda:100,sleep=lambda _:None,uniform=lambda a,b:1),resolver=lambda parsed:('127.0.0.1',))
        with pytest.raises(URLPolicyError): broker.fetch(ReadGrant('http://example.org/private'),tmp_path/'response')
        assert not (tmp_path/'response').exists() and len(server.observed)==1


def test_caption_wrong_mime_rejected_before_body_is_written(tmp_path,monkeypatch):
    with controlled_transport(monkeypatch) as server:
        broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing'),resolver=lambda _:('127.0.0.1',))
        grant=ReadGrant('http://example.org/final',purpose='transcript',expected_content_types=('text/vtt',))
        with pytest.raises(FetchError,match='unverified-content-type'): broker.fetch(grant,tmp_path/'caption')
        assert broker.bytes==0 and not (tmp_path/'caption').exists() and len(server.observed)==1


def test_caption_signed_redirect_keeps_private_base_discards_binary_body_and_public_urls(tmp_path,monkeypatch):
    with controlled_transport(monkeypatch) as server:
        broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing'),resolver=lambda _:('127.0.0.1',))
        grant=ReadGrant('http://example.org/caption-redirect?token=private-fixture',purpose='transcript',allow_transient_signature=True,expected_content_types=('text/vtt',))
        output=broker.fetch(grant,tmp_path/'caption')
        assert output.path.read_bytes().startswith(b'WEBVTT\n') and b'binary' not in output.path.read_bytes()
        assert urlsplit(output.private_resolved_url).path=='/caption.vtt'
        assert 'token=private-fixture' in output.private_resolved_url
        assert output.source_url==output.resolved_url=='' and not output.visited_urls and not output.redirect_edges
        assert 'private-fixture' not in repr(output)
        assert broker.bytes>output.size and len(server.observed)==2


def test_signed_original_redirect_to_unsigned_final_never_exposes_original(tmp_path,monkeypatch):
    with controlled_transport(monkeypatch):
        broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing'),resolver=lambda _:('127.0.0.1',))
        output=broker.fetch(ReadGrant('http://example.org/caption-redirect-unsigned?token=private-fixture',purpose='transcript',allow_transient_signature=True,expected_content_types=('text/vtt',)),tmp_path/'caption')
        assert output.source_url=='' and urlsplit(output.resolved_url).path=='/caption.vtt'
        assert 'private-fixture' not in repr(output) and output.visited_urls==(output.resolved_url,) and not output.redirect_edges


def test_caption_redirect_discard_still_enforces_response_budget(tmp_path,monkeypatch):
    with controlled_transport(monkeypatch) as server:
        broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing'),FetchLimits(response_bytes=8),resolver=lambda _:('127.0.0.1',))
        with pytest.raises(FetchError,match='byte-budget'): broker.fetch(ReadGrant('http://example.org/caption-redirect',purpose='transcript',expected_content_types=('text/vtt',)),tmp_path/'caption')
        assert not (tmp_path/'caption').exists() and len(server.observed)==1


def test_response_limit_aborts_and_cleans_partial(tmp_path,monkeypatch):
    with controlled_transport(monkeypatch):
        broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing'),FetchLimits(response_bytes=128),resolver=lambda parsed:('127.0.0.1',))
        with pytest.raises(FetchError,match='byte-budget'): broker.fetch(ReadGrant('http://example.org/large'),tmp_path/'response')
        assert not (tmp_path/'response').exists()


def test_custom_resolver_cannot_bypass_public_address_validation(tmp_path):
    broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing'),resolver=lambda parsed:('127.0.0.1',))
    with pytest.raises(URLPolicyError,match='prohibited-address'): broker.fetch(ReadGrant('http://example.org/'),tmp_path/'response')
    assert not (tmp_path/'response').exists()


def test_expired_batch_after_pacing_does_not_issue_request(tmp_path,monkeypatch):
    import pycurl
    import link_processing.collect.egress as module
    from types import SimpleNamespace
    now=[100.0]; performed=[]
    monkeypatch.setattr(module.time,'monotonic',lambda:now[0])
    class DelayedPacing:
        @contextmanager
        def operation(self,*args):
            now[0]+=2
            yield SimpleNamespace(status=None,retry_after=None)
    class Curl:
        def setopt(self,*args): pass
        def perform(self): performed.append(True)
        def close(self): pass
    monkeypatch.setattr(pycurl,'Curl',Curl)
    broker=PublicHTTPBroker(DelayedPacing(),FetchLimits(duration_seconds=1),resolver=lambda _:('8.8.8.8',))
    with pytest.raises(FetchError,match='time-budget'):
        broker.fetch(ReadGrant('https://example.org/article'),tmp_path/'response')
    assert not performed and broker.requests==0 and not (tmp_path/'response').exists()


def test_browser_mediator_setup_and_fixed_operations(tmp_path,monkeypatch):
    class Dispatcher: pass
    with pytest.raises(AdapterError): ExistingChromeMediator(BrowserSettings('ws://example.org/devtools/browser/x'),PacingGate(tmp_path),Dispatcher())
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/TRUSTED'),PacingGate(tmp_path),Dispatcher(),resolver=lambda _:('8.8.8.8',))
    assert not hasattr(mediator,'eval') and not hasattr(mediator,'cookies') and not hasattr(mediator,'execute')
    assert 'localStorage' not in mediator.projection and 'document.cookie' not in mediator.projection


def test_http_collector_incremental_pagination_fidelity_and_actual_visits(tmp_path):
    import json
    import subprocess
    from link_processing.collect.adapters import HTTPCollector, IsolatedDispatcher
    from link_processing.collect.egress import FetchResult
    from link_processing.security.launcher import WorkerResult
    from link_processing.security.errors import SecurityCode
    from link_processing.security.promotion import seal_bytes
    class FixtureRunner:
        def run(self,kind,input_path,output_dir):
            output=output_dir/'result.json'; output.touch()
            proc=subprocess.run(['node','workers/html_extract.mjs',str(input_path),str(output)],capture_output=True)
            assert proc.returncode==0
            return WorkerResult(SecurityCode.OK,seal_bytes(output.read_bytes(),64*1024*1024),'a'*64)
    class Broker:
        def __init__(self): self.grants=[]
        def fetch(self,grant,destination):
            self.grants.append(grant)
            second=grant.url.endswith('page=2')
            content=('<html><head></head><body><article><h2>Second section</h2><p>Exact last paragraph.</p></article></body></html>' if second else '<html><head><link rel="next" href="?page=2"></head><body><article><h1>Original first title</h1><p>Exact first paragraph.</p></article></body></html>').encode()
            destination.write_bytes(content)
            return FetchResult(destination,hashlib.sha256(content).hexdigest(),len(content),'text/html',200,grant.url,grant.url,(grant.url,),())
    broker=Broker(); collector=HTTPCollector(broker,IsolatedDispatcher(FixtureRunner(),tmp_path/'quarantine'))
    handle=collector.capture(ReadGrant('https://example.org/article?page=1'))
    try: result=json.loads(handle.worker_result.output.read())
    finally: handle.worker_result.output.close()
    assert result['complete'] and result['body_markdown'].endswith('Exact last paragraph.')
    emitted=[b for b in result['blocks'] if b['emit']]
    assert len(emitted)==1 and emitted[0]['text']==result['body_markdown']
    assert result['body_markdown'].index('Exact first paragraph.')<result['body_markdown'].index('Exact last paragraph.')
    assert result['completeness_evidence']['observed_pages']==2
    assert result['completeness_evidence']['text_preserved'] is True
    assert result['completeness_evidence']['structure_preserved'] is True
    assert broker.grants[1].purpose=='same-document-page' and broker.grants[1].allowed_hosts==('example.org',)
    assert handle.fetch_result.visited_urls==('https://example.org/article?page=1','https://example.org/article?page=2')


def test_media_signed_url_private_registry_never_enters_scoped_review(tmp_path):
    from link_processing.collect.chrome_mediator import ExistingChromeMediator
    from types import SimpleNamespace
    raw='https://example.org/image.png?X-Amz-Signature=private-fixture-token'
    class Dispatcher:
        quarantine=tmp_path
        def scope(self,data): self.data=data; return 'private-worker'
    dispatcher=Dispatcher()
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/TRUSTED'),PacingGate(tmp_path/'pacing'),dispatcher,resolver=lambda _:('8.8.8.8',))
    calls=[]
    def operation(args,**kwargs):
        calls.append(args)
        if kwargs.get('stdin')==mediator.location_projection: return {'result':{'schema_version':1,'url':'https://www.linkedin.com/posts/account_1'}}
        if args==['eval','--stdin'] and kwargs['stdin']==mediator.expansion: return {'result':{'expanded':False}}
        if args==['eval','--stdin']: return {'result':{'schema_version':1,'status':'captured','mode':'scope','data':{'platform':'linkedin','url':'https://www.linkedin.com/posts/account_1','media':[{'kind':'image','url':raw,'caption':'Exact caption','available':True}]}}}
        return {}
    mediator._operation=operation
    handle=mediator.capture(ReadGrant('https://www.linkedin.com/posts/account_1'))
    assert handle.worker_result=='private-worker'
    media=dispatcher.data['media'][0]
    assert media['url']=='https://www.linkedin.com/posts/account_1' and 'private-fixture-token' not in str(dispatcher.data)
    assert mediator._media_candidates[media['download_candidate_id']]==raw
    assert calls[0][:2]==['tab','new']


def test_pagination_grammar_does_not_expand_to_unrelated_same_host_pages():
    from link_processing.collect.adapters import pagination_successor
    assert pagination_successor('https://example.org/article','https://example.org/article?page=2')
    assert pagination_successor('https://example.org/article?page=2','https://example.org/article?page=3')
    assert pagination_successor('https://example.org/article/2','https://example.org/article/3')
    assert not pagination_successor('https://example.org/article','https://example.org/different-article')
    assert not pagination_successor('https://example.org/article?page=1','https://example.org/article?page=100')
    assert not pagination_successor('https://example.org/article?id=one','https://example.org/article?id=two&page=2')


def test_fixed_browser_x_quote_navigation_two_edges_and_host_display_scope(tmp_path):
    from copy import deepcopy
    from link_processing.collect.scope import project_scope
    class Dispatcher:
        quarantine=tmp_path
        def scope(self,data): self.data=deepcopy(data); self.output=project_scope(data); return 'private-worker'
    dispatcher=Dispatcher()
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/TRUSTED'),PacingGate(tmp_path/'pacing'),dispatcher,resolver=lambda _:('8.8.8.8',))
    active=['1']; visited=[]
    def social(ident):
        quote={'1':'3','3':'4','4':'5'}[ident]
        post={'post_id':ident,'author_id':'Author'+ident,'url':f'https://x.com/author{ident}/status/{ident}','text':'Original body '+ident,'timestamp':ident.zfill(5),'reply_to_id':None,'quote_id':quote,'expanded':True,'end_observed':True,'references':[],'hidden':[]}
        return {'schema_version':1,'status':'captured','mode':'scope','quote_urls':{quote:f'https://x.com/author{quote}/status/{quote}'},'display_observation':{'post_ids':[ident],'boundary_observed':False,'viewport_at_end':True,'loading':False,'start_observed':True},'data':{'platform':'x','url':post['url'],'title':'Original source','root_post_id':ident,'posts':[post],'observation':{'response_complete':True,'thread_end_observed':False}}}
    def operation(args,**kwargs):
        if kwargs.get('stdin')==mediator.location_projection: return {'result':{'schema_version':1,'url':f'https://x.com/author{active[0]}/status/{active[0]}'}}
        if args[0]=='open': active[0]=args[1].rsplit('/',1)[1]; visited.append(args[1]); return {}
        if args[:2]==['tab','new']: active[0]='1'; return {}
        if args==['eval','--stdin']:
            script=kwargs['stdin']
            if script==mediator.expansion:return {'result':{'expanded':False}}
            if script==mediator.scrolling: raise AssertionError('X collection must not scroll reader comments')
            if script==mediator.social_projection:return {'result':social(active[0])}
        return {}
    mediator._operation=operation
    handle=mediator.capture(ReadGrant('https://x.com/author1/status/1'))
    assert handle.worker_result=='private-worker'
    assert dispatcher.output['complete']
    assert all('Original body '+ident in dispatcher.output['body_markdown'] for ident in ['1','3','4'])
    assert 'Original body 5' not in dispatcher.output['body_markdown'] and 'quote-depth-limit' in dispatcher.output['capture_limitations']
    assert 'thread-topology-unavailable' in dispatcher.output['capture_limitations']
    assert visited==['https://x.com/author3/status/3','https://x.com/author4/status/4']
    assert handle.visit_roles==('original','quote','quote')


def test_repeated_browser_jobs_do_not_reuse_a_dedicated_tab_label(tmp_path):
    class Dispatcher:
        quarantine=tmp_path
        def scope(self,data): return 'private-worker'
    labels=set()
    for _ in range(2):
        mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/TRUSTED'),PacingGate(tmp_path/'pacing'),Dispatcher(),resolver=lambda _:('8.8.8.8',))
        def operation(args,**kwargs):
            if kwargs.get('stdin')==mediator.location_projection: return {'result':{'schema_version':1,'url':'https://www.linkedin.com/posts/account_1'}}
            if args[:2]==['tab','new']:
                assert args[3] not in labels
                labels.add(args[3])
            if args==['eval','--stdin'] and kwargs['stdin']==mediator.expansion:
                return {'result':{'expanded':False}}
            if args==['eval','--stdin']:
                return {'result':{'schema_version':1,'status':'captured','mode':'scope','data':{'platform':'linkedin','url':'https://www.linkedin.com/posts/account_1','media':[]}}}
            return {}
        mediator._operation=operation
        assert mediator.capture(ReadGrant('https://www.linkedin.com/posts/account_1')).worker_result=='private-worker'
    assert len(labels)==2


def test_browser_output_bounded_during_read_and_no_raw_diagnostics():
    import os
    import sys
    from link_processing.collect.chrome_mediator import _bounded_browser_process
    with pytest.raises(AdapterError,match='browser-output-budget'):
        _bounded_browser_process([sys.executable,'-c','import os; os.write(1,b"x"*2000000)'],None,5,1024,{'PATH':os.environ['PATH']})
    with pytest.raises(AdapterError,match='browser-time-budget'):
        _bounded_browser_process([sys.executable,'-c','import time; time.sleep(20)'],None,.05,1024,{'PATH':os.environ['PATH']})


def test_redirect_proposal_validates_without_fetch_and_excludes_secrets():
    from link_processing.collect.egress import pending_redirect
    calls=[]
    def resolver(parsed): calls.append(parsed.url); return ('8.8.8.8',)
    candidate=pending_redirect('https://example.org/link','https://other.example.org/article',resolver)
    assert candidate=={'source_url':'https://example.org/link','target_url':'https://other.example.org/article','validation':'public-dns-validated','target_observed':False}
    assert calls==['https://other.example.org/article']
    assert pending_redirect('https://example.org/link','http://other.example.org/article',resolver) is None
    assert pending_redirect('https://example.org/link','https://other.example.org/article?token=SECRET',resolver) is None
    assert pending_redirect('https://example.org/link','https://other.example.org/article',lambda _:('127.0.0.1',)) is None


@pytest.mark.parametrize('approval,allowed',[('none',False),('exact',True),('other-source',False),('other-target',False),('host',True),('other-host',False),('host-private-dns',False),('host-wrong-peer',False)])
def test_http_redirect_fetch_requires_an_exact_edge_or_configured_host(tmp_path,monkeypatch,approval,allowed):
    import pycurl
    source='https://example.org/link'
    target='https://other.example.org/article'
    requests=[]
    class Curl:
        def __init__(self): self.options={}
        def setopt(self,key,value): self.options[key]=value
        def perform(self):
            url=self.options[pycurl.URL].decode('ascii'); requests.append(url)
            self.status=302 if url==source else 200
            payload=b'' if self.status==302 else b'Exact source.'
            headers=[f'HTTP/1.1 {self.status} OK\r\n'.encode(),b'Content-Type: text/html\r\n',f'Content-Length: {len(payload)}\r\n'.encode()]
            if self.status==302: headers.append(f'Location: {target}\r\n'.encode())
            for header in [*headers,b'\r\n']: self.options[pycurl.HEADERFUNCTION](header)
            if payload: self.options[pycurl.WRITEFUNCTION](payload)
        def getinfo(self,key): return self.status if key==pycurl.RESPONSE_CODE else '1.1.1.1' if approval=='host-wrong-peer' and self.status==200 else '8.8.8.8'
        def close(self): pass
    monkeypatch.setattr(pycurl,'Curl',Curl)
    pairs={'none':(),'exact':((source,target),),'other-source':(('https://example.org/another',target),),'other-target':((source,'https://other.example.org/another'),),'host':(),'other-host':(),'host-private-dns':(),'host-wrong-peer':()}
    resolver=lambda parsed: ('127.0.0.1',) if approval=='host-private-dns' and parsed.url==target else ('8.8.8.8',)
    broker=PublicHTTPBroker(PacingGate(tmp_path/'pacing',clock=lambda:100,sleep=lambda _:None,uniform=lambda a,b:1),resolver=resolver)
    grant=ReadGrant(source,approved_redirects=pairs[approval],redirect_allowed_hosts=('other.example.org',) if approval.startswith('host') and approval!='other-host' else ('different.example.org',) if approval=='other-host' else ())
    if allowed:
        result=broker.fetch(grant,tmp_path/'response')
        assert requests==[source,target] and result.redirect_edges==((source,target),)
        assert result.path.read_bytes()==b'Exact source.'
    elif approval=='host-private-dns':
        with pytest.raises(URLPolicyError,match='prohibited-address'):
            broker.fetch(grant,tmp_path/'response')
        assert requests==[source] and not (tmp_path/'response').exists()
    elif approval=='host-wrong-peer':
        with pytest.raises(FetchError,match='peer-mismatch'):
            broker.fetch(grant,tmp_path/'response')
        assert requests==[source,target] and not (tmp_path/'response').exists()
    else:
        with pytest.raises(FetchError,match='redirect-grant-required') as caught:
            broker.fetch(grant,tmp_path/'response')
        assert requests==[source] and not (tmp_path/'response').exists()
        assert caught.value.pending_redirect=={'source_url':source,'target_url':target,'validation':'public-dns-validated','target_observed':False}


@pytest.mark.parametrize('target', ['https://code.claude.com/docs/en/advisor', 'https://code.claude.com/docs/en/overview'])
def test_host_permission_applies_only_to_https_redirects(target):
    grant = ReadGrant('https://t.co/fixture', redirect_allowed_hosts=('code.claude.com',))
    resolved = grant.validate_target(target, redirect=True)
    assert grant.permits_redirect_edge(parse_url(grant.url), resolved)
    with pytest.raises(FetchError, match='redirect-grant-required'):
        grant.validate_target(target, redirect=False)


@pytest.mark.parametrize('target', ['https://sub.code.claude.com/docs', 'https://code.claude.com.evil.example/docs',
    'https://claude.com/docs', 'https://elsewhere.example/docs', 'http://code.claude.com/docs',
    'https://code.claude.com/logout', 'https://code.claude.com/docs?token=private'])
def test_host_permission_does_not_expand_or_bypass_url_policy(target):
    grant = ReadGrant('http://t.co/fixture', redirect_allowed_hosts=('code.claude.com',))
    with pytest.raises((FetchError, URLPolicyError)):
        grant.validate_target(target, redirect=True)


@pytest.mark.parametrize('hosts', [(), ('code.claude.com',)])
def test_browser_redirect_uses_the_same_host_permission_and_keeps_provenance(tmp_path, hosts):
    source, target = 'https://t.co/fixture', 'https://code.claude.com/docs/en/advisor'
    captured, resolved = [], []
    class Dispatcher:
        def html(self, html, url, platform, **kwargs):
            captured.append((html, url))
            return 'private-worker'
    def resolver(parsed):
        resolved.append(parsed.url)
        return ('8.8.8.8',)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/TRUSTED'), PacingGate(tmp_path), Dispatcher(), resolver=resolver)
    projection = {'schema_version':1, 'status':'captured', 'url':target, 'html':'<article>Controlled fixture.</article>', 'end_observed':True, 'complete':True}
    mediator._operation = lambda args, **kwargs: {'result':{'schema_version':1,'url':target} if kwargs.get('stdin')==mediator.location_projection else projection} if args == ['eval','--stdin'] else {}
    grant = ReadGrant(source, redirect_allowed_hosts=hosts)
    if hosts:
        handle = mediator.capture(grant)
        assert handle.visited_urls == (source, target)
        assert handle.visit_roles == ('original', 'redirect')
        assert captured == [(projection['html'], target)] and resolved == [source, target]
    else:
        with pytest.raises(FetchError, match='redirect-grant-required'):
            mediator.capture(grant)
        assert not captured


@pytest.mark.parametrize('parent,evidence',[('1','explicit-reply-ids'),(None,'same-author-display-adjacency'),('99',None)])
def test_browser_reply_ids_preserved_instead_of_adjacency(tmp_path,parent,evidence):
    from copy import deepcopy
    from link_processing.collect.scope import project_scope
    class Dispatcher:
        quarantine=tmp_path
        def scope(self,data): self.output=project_scope(deepcopy(data)); return 'private-worker'
    dispatcher=Dispatcher()
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/TRUSTED'),PacingGate(tmp_path/'pacing'),dispatcher,resolver=lambda _:('8.8.8.8',))
    posts=[{'post_id':str(i),'author_id':'Author','url':f'https://x.com/Author/status/{i}','text':f'Exact post {i}','timestamp':str(i),'reply_to_id':parent if i==2 else None,'quote_id':None,'expanded':True,'end_observed':True} for i in [1,2]]
    projection={'schema_version':1,'status':'captured','mode':'scope','display_observation':{'post_ids':['1','2'],'boundary_observed':True,'loading':False,'start_observed':True},'data':{'platform':'x','url':'https://x.com/Author/status/1','root_post_id':'1','title':'Source','posts':posts,'observation':{'response_complete':True}}}
    def operation(args,**kwargs):
        if kwargs.get('stdin')==mediator.location_projection:return {'result':{'schema_version':1,'url':'https://x.com/Author/status/1'}}
        if args==['eval','--stdin'] and kwargs['stdin']==mediator.expansion:return {'result':{'expanded':False}}
        if args==['eval','--stdin']:return {'result':deepcopy(projection)}
        return {}
    mediator._operation=operation
    if evidence is None:
        with pytest.raises(AdapterError,match='thread-relationship-mismatch'):
            mediator.capture(ReadGrant('https://x.com/Author/status/1'))
        assert not hasattr(dispatcher,'output')
        return
    mediator.capture(ReadGrant('https://x.com/Author/status/1'))
    assert dispatcher.output['complete']==(parent=='1')
    if parent is None:
        assert 'thread-incomplete' in dispatcher.output['capture_limitations']
        assert 'Exact post 2' not in dispatcher.output['body_markdown']
        return
    assert ('thread-topology-unavailable' in dispatcher.output['capture_limitations'])==(parent is None)
    assert dispatcher.output['metadata']['thread_topology']['relationship_evidence']==evidence
    assert dispatcher.output['metadata']['thread_topology']['global_thread_completeness']=='unverified'
