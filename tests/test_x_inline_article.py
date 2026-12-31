import json

import pytest

from test_lesswrong_projection import project, extract


def reader_page():
    """Standalone reader: its tweet wrapper has no owning timestamp permalink."""
    return '''<html><head><link rel="canonical" href="https://x.com/author/status/111"></head><body>
    <main><article data-testid="tweet"><div data-testid="twitterArticleReadView">
    <a href="/author">Synthetic Author</a>
    <div data-testid="tweetPhoto"><img src="https://pbs.twimg.com/media/cover.png" alt="Original cover"></div>
    <div data-testid="twitter-article-title"><span>Exact reader title</span></div>
    <div role="group"><button>Excluded reactions</button></div>
    <div data-testid="twitterArticleRichTextView"><div contenteditable="false">
    <div data-block="true"><div>Exact reader beginning.</div></div>
    <h2>Exact section</h2><ul><li>Exact first item.</li><li>Exact second item.</li></ul>
    <div data-testid="longformRichTextComponent"><p>Exact nested content.</p></div>
    <p>Exact reader ending with <a href="https://example.org/reference">direct source</a>.</p>
    <div hidden>Exact hidden evidence.</div></div></div>
    <time datetime="2026-10-01T09:00:00Z">Oct 1</time>
    <button>Excluded footer action</button></div></article>
    <article data-testid="tweet"><a href="https://x.com/reader/status/222"><time></time></a>
    <div data-testid="tweetText">Excluded reader reply.</div></article></main>
    <aside><h1>Excluded sidebar</h1><p>Excluded recommendation.</p></aside></body></html>'''


def test_standalone_reader_uses_explicit_title_and_full_richtext_without_own_timestamp(tmp_path):
    projection=project(reader_page(),url='https://x.com/author/status/111')
    assert projection['status']=='captured'
    value=extract(tmp_path,projection)
    assert value['complete'] and value['completeness_evidence']['body_preserved']
    assert value['title']=='Exact reader title'
    body=value['body_markdown']
    assert body.startswith('# Exact reader title\n\n')
    assert body.index('Exact reader beginning.') < body.index('## Exact section') < body.index('Exact reader ending')
    assert '- Exact first item.' in body and '- Exact second item.' in body
    assert body.count('Exact nested content.')==1
    assert '[direct source](https://example.org/reference)' in body
    assert 'Excluded' not in body
    assert value['metadata']['authors']==['author']
    assert value['metadata']['published_at']=='2026-10-01T09:00:00.000Z'
    assert any(block['kind']=='hidden' and block['text']=='Exact hidden evidence.' for block in value['blocks'])
    assert any(item.get('kind')=='image' and item.get('url')=='https://pbs.twimg.com/media/cover.png'
               for item in value['metadata'].get('embedded_objects',[]))


def test_standalone_reader_accepts_author_header_before_read_view(tmp_path):
    html=reader_page().replace('<a href="/author">Synthetic Author</a>','')
    html=html.replace('<article data-testid="tweet"><div data-testid="twitterArticleReadView">',
        '<article data-testid="tweet"><div data-testid="User-Name"><a href="/author">Synthetic Author</a></div><div data-testid="twitterArticleReadView">')
    projection=project(html,url='https://x.com/author/status/111')
    assert projection['status']=='captured'
    value=extract(tmp_path,projection)
    assert value['metadata']['authors']==['author']
    assert 'Exact reader ending' in value['body_markdown']
    assert social_reader_projection(html)['mode']=='article'


@pytest.mark.parametrize('mutation',['wrong-canonical','missing-canonical','wrong-author',
    'author-in-body-only','two-readers','two-titles','two-bodies','no-title','no-body'])
def test_standalone_reader_rejects_ambiguous_or_unverified_identity(mutation):
    html=reader_page()
    if mutation=='wrong-canonical':html=html.replace('rel="canonical" href="https://x.com/author/status/111"','rel="canonical" href="https://x.com/other/status/999"')
    elif mutation=='missing-canonical':html=html.replace('rel="canonical"','rel="alternate"')
    elif mutation=='wrong-author':html=html.replace('href="/author"','href="/other"')
    elif mutation=='author-in-body-only':
        html=html.replace('<a href="/author">Synthetic Author</a>','').replace('Exact reader beginning.','<a href="/author">Synthetic Author</a>')
    elif mutation=='two-readers':html=html.replace('</main>','<div data-testid="twitterArticleReadView"></div></main>')
    elif mutation=='two-titles':html=html.replace('Exact reader title</span></div>','Exact reader title</span></div><div data-testid="twitter-article-title">Other title</div>')
    elif mutation=='two-bodies':html=html.replace('<time datetime="2026-10-01','<div data-testid="twitterArticleRichTextView"><p>Other body.</p></div><time datetime="2026-10-01')
    elif mutation=='no-title':html=html.replace('data-testid="twitter-article-title"','data-unverified="title"')
    elif mutation=='no-body':html=html.replace('data-testid="twitterArticleRichTextView"','data-unverified="body"').replace('data-testid="longformRichTextComponent"','data-unverified="nested"')
    assert project(html,url='https://x.com/author/status/111')['status']=='unsupported-main-scope'


def social_reader_projection(html):
    import json,subprocess
    from pathlib import Path
    from link_processing.collect.chrome_mediator import BrowserSettings,ExistingChromeMediator
    from test_x_stories import FixturePacing
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),FixturePacing(),None)
    script=r'''
import {parseHTML} from 'linkedom';
const {document,window}=parseHTML(JSON.parse(process.argv[2]));
const source=new URL('https://x.com/author/status/111');
Object.defineProperty(window.HTMLAnchorElement.prototype,'pathname',{get(){return new URL(this.getAttribute('href'),source).pathname;}});
globalThis.document=document;globalThis.location=source;
globalThis.window={scrollY:0,innerHeight:800};
console.log(JSON.stringify(eval(JSON.parse(process.argv[3]))));
'''
    result=subprocess.run(['node','--input-type=module','-',json.dumps(html),json.dumps(mediator.social_projection)],
        input=script,text=True,capture_output=True,check=True,timeout=10,cwd=Path(__file__).resolve().parents[1])
    return json.loads(result.stdout)


def test_standalone_reader_routes_through_real_social_projection_without_reading_replies():
    value=social_reader_projection(reader_page())
    assert value=={'schema_version':1,'status':'captured','mode':'article',
                   'data':{'platform':'x-article','url':'https://x.com/author/status/111'}}


@pytest.mark.parametrize('extra',[
    '<div data-testid="tweetText">Original post commentary.</div>',
    '<a rel="in-reply-to" href="/author/status/110">Parent post</a>',
    '<a href="/author/status/112">Continue thread</a>',
])
def test_standalone_routing_does_not_discard_post_commentary_or_thread_context(extra):
    html=reader_page().replace('<div data-testid="twitterArticleReadView">',extra+'<div data-testid="twitterArticleReadView">',1)
    assert social_reader_projection(html).get('mode')!='article'


def test_standalone_capture_uses_article_mode_and_stable_body():
    from copy import deepcopy
    from link_processing.collect.chrome_mediator import BrowserSettings,ExistingChromeMediator
    from link_processing.collect.adapters import AdapterError
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.embedded import read_worker
    from test_embedded_resources import result
    from test_x_stories import FixturePacing
    url='https://x.com/author/status/111'
    scope={'schema_version':1,'status':'captured','mode':'article','data':{'platform':'x-article','url':url}}
    class Dispatcher:
        def html(self,html,source,kind,**observation):
            assert html=='<article>Exact stable body.</article>'
            assert source==url and observation['end_observed']
            return result({'complete':True,'body_markdown':'Exact stable body.','metadata':{},'blocks':[]})
        def scope(self,value):raise AssertionError('A reader is not a post thread')
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),FixturePacing(),Dispatcher(),resolver=lambda _:('8.8.8.8',))
    reads=[]
    def operation(args,**kwargs):
        script=kwargs.get('stdin')
        if script==mediator.location_projection:return {'result':{'schema_version':1,'url':url}}
        if script==mediator.expansion:return {'result':{'expanded':False}}
        if script==mediator.social_projection:return {'result':deepcopy(scope)}
        if script==mediator.projection:
            reads.append(True)
            return {'result':{'schema_version':1,'status':'captured','url':url,
                'html':'<article>Exact stable body.</article>','complete':True,'end_observed':True}}
        return {}
    mediator._operation=operation
    handle=mediator.capture(ReadGrant(url))
    assert handle.adapter=='x-article' and len(reads)==2
    assert read_worker(handle.worker_result)['kind']=='social-post'
    # A changed second full projection must fail before the isolated extractor.
    def unstable(*args,**kwargs):
        reads.append(True)
        return {'result':{'schema_version':1,'status':'captured','url':url,
            'html':'<article>'+str(len(reads))+'</article>','complete':True,'end_observed':True}}
    mediator._operation=unstable
    with pytest.raises(AdapterError,match='inline-article-unavailable') as caught:
        mediator._read_inline_article(ReadGrant(url).validate_target(url,redirect=False))
    assert caught.value.diagnostic['reason']=='projection-shape'
    assert caught.value.diagnostic['browser_status']=='captured'
    assert caught.value.diagnostic['completeness_flags']=={
        'identity_verified':True,'end_observed':True}
    assert 'Exact' not in json.dumps(caught.value.diagnostic)


def test_article_only_status_uses_article_scope_without_claiming_thread_completion(tmp_path):
    from copy import deepcopy
    from link_processing.collect.chrome_mediator import ExistingChromeMediator, BrowserSettings
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.embedded import read_worker
    from test_embedded_resources import result
    from test_x_stories import FixturePacing
    url='https://x.com/author/status/111'
    root={'post_id':'111','author_id':'author','url':url,'text':'','timestamp':'2026-10-01',
          'reply_to_id':None,'quote_id':None,'expanded':True,'end_observed':True,
          'inline_article_url':url,'videos':[]}
    scope={'schema_version':1,'status':'captured','mode':'scope',
           'data':{'platform':'x','url':url,'root_post_id':'111','posts':[root],
                   'observation':{'response_complete':True}},
           'display_observation':{'post_ids':['111'],'ambiguous_relationship':True,
                                  'start_observed':True,'loading':False}}
    class Dispatcher:
        def html(self,html,source,kind,**observation):
            assert html=='<article>Exact article body.</article>' and source==url
            assert observation['end_observed'] is True
            return result({'complete':True,'body_markdown':'Exact article body.',
                           'kind':'article','metadata':{},'blocks':[]})
        def scope(self,value):
            raise AssertionError('A standalone article must not be treated as a post thread')
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),
        FixturePacing(),Dispatcher(),resolver=lambda _:('8.8.8.8',))
    def operation(args,**kwargs):
        script=kwargs.get('stdin')
        if script==mediator.location_projection:return {'result':{'schema_version':1,'url':url}}
        if script==mediator.expansion:return {'result':{'expanded':False}}
        if script==mediator.social_projection:return {'result':deepcopy(scope)}
        if script==mediator.projection:return {'result':{'schema_version':1,'status':'captured',
            'url':url,'html':'<article>Exact article body.</article>','complete':True,'end_observed':True}}
        return {}
    mediator._operation=operation
    handle=mediator.capture(ReadGrant(url))
    assert handle.adapter=='x-article'
    saved=read_worker(handle.worker_result)
    assert saved['kind']=='social-post' and saved['complete']
    assert 'thread_topology' not in saved['metadata']


@pytest.mark.parametrize('field,value',[('text','Exact post commentary.'),('reply_to_id','110')])
def test_inline_article_with_commentary_or_parent_keeps_post_scope(tmp_path,field,value):
    from copy import deepcopy
    from link_processing.collect.chrome_mediator import ExistingChromeMediator,BrowserSettings
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.adapters import AdapterError
    from test_x_stories import FixturePacing
    url='https://x.com/author/status/111'
    root={'post_id':'111','author_id':'author','url':url,'text':'','reply_to_id':None,
          'inline_article_url':url,field:value}
    scope={'schema_version':1,'status':'captured','mode':'scope','data':{
        'platform':'x','url':url,'root_post_id':'111','posts':[root]},
        'display_observation':{'post_ids':['111']}}
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),
        FixturePacing(),None,resolver=lambda _:('8.8.8.8',))
    def operation(args,**kwargs):
        script=kwargs.get('stdin')
        if script==mediator.location_projection:return {'result':{'schema_version':1,'url':url}}
        if script==mediator.expansion:return {'result':{'expanded':False}}
        if script==mediator.social_projection:return {'result':deepcopy(scope)}
        if script==mediator.projection:pytest.fail('Post content or its parent would be omitted')
        return {}
    def ordinary_thread(*args,**kwargs):raise AdapterError('ordinary-post-scope')
    mediator._operation=operation
    mediator._complete_thread=ordinary_thread
    with pytest.raises(AdapterError,match='ordinary-post-scope'):mediator.capture(ReadGrant(url))


def test_inline_x_article_preserves_full_body_and_excludes_replies(tmp_path):
    html='''<html><body><main><article data-testid="tweet">
    <a href="https://x.com/author/status/111"><time datetime="2026-10-01"></time></a>
    <div data-testid="twitterArticleReadView"><h1>Exact article title</h1>
    <div contenteditable="false" data-testid="twitterArticleRichTextView">
    <p>Exact article beginning.</p><h2>Exact section</h2><p>Exact article ending.</p>
    <div data-testid="tweetPhoto"><img src="https://pbs.twimg.com/media/fixture.png" alt="Exact image label"></div>
    </div></div></article><article data-testid="tweet"><p>Excluded reader reply.</p></article></main></body></html>'''
    value=extract(tmp_path,project(html,url='https://x.com/author/status/111'))
    assert value['complete']
    assert 'Exact article beginning.' in value['body_markdown']
    assert 'Exact article ending.' in value['body_markdown']
    assert 'Excluded reader' not in value['body_markdown']
    assert value['metadata']['authors']==['author']
    assert value['metadata']['published_at']=='2026-10-01'


def test_native_article_route_uses_unique_read_view_without_status_owner(tmp_path):
    html='<html><body><div data-testid="twitterArticleReadView"><h1>Exact title</h1><p>Exact native body.</p></div></body></html>'
    value=extract(tmp_path,project(html,url='https://x.com/i/article/111'))
    assert value['complete'] and 'Exact native body.' in value['body_markdown']


def test_native_article_preserves_its_source_backed_head_metadata(tmp_path):
    html='''<html><head><meta name="author" content="Synthetic Author">
    <meta property="article:published_time" content="2026-10-01T09:00:00Z"></head><body>
    <div data-testid="twitterArticleReadView"><h1>Exact native title</h1><p>Exact native body.</p></div>
    </body></html>'''
    value=extract(tmp_path,project(html,url='https://x.com/i/article/111'))
    assert value['metadata']['authors']==['Synthetic Author']
    assert value['metadata']['published_at']=='2026-10-01T09:00:00.000Z'


def test_inline_article_scope_requires_requested_post_identity():
    html='''<html><body><article data-testid="tweet"><a href="https://x.com/other/status/222"><time></time></a>
    <div data-testid="twitterArticleReadView"><p>Unrelated article.</p></div></article></body></html>'''
    assert project(html,url='https://x.com/author/status/111')['status']=='unsupported-main-scope'


@pytest.mark.parametrize('image_count', [1, 40])
def test_inline_article_uses_separate_scope_and_queues_its_owned_images(tmp_path, image_count):
    from types import SimpleNamespace
    from link_processing.collect.adapters import ExtractionHandle
    from link_processing.collect.embedded import EmbeddedResources,read_worker
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.scope import project_scope
    from test_embedded_resources import result
    url='https://x.com/author/status/111'
    base={'schema_version':1,'body_markdown':'author — '+url,'kind':'social-post','title':'Original',
          'blocks':[],'candidates':[],'complete':True,'capture_limitations':[],
          'metadata':{'embedded_objects':[{'kind':'x-inline-article','url':url}]}}
    extra={'schema_version':1,'body_markdown':'Exact article opening.\n\nExact article ending.',
           'blocks':[],'candidates':[],'complete':True,'capture_limitations':[],
           'metadata':{'embedded_objects':[{'kind':'image','url':f'https://pbs.twimg.com/media/original{index}.png','caption':'Original image'} for index in range(image_count)]}}
    class Browser:
        def capture_inline_article(self,grant):
            assert grant.url==url
            return ExtractionHandle(result(extra),None,'x-inline-article','html_extract',url,(url,),('same-document-page',))
        def capture(self,grant):
            raise AssertionError('Inline articles must not repeat social scope capture')
    dispatcher=SimpleNamespace(scope=lambda value: result(project_scope(value)))
    embedded=EmbeddedResources(SimpleNamespace(dispatcher=dispatcher),Browser())
    handle=ExtractionHandle(result(base),None,'x','scope_project',url,(url,),('original',))
    value=read_worker(embedded.complete(handle,ReadGrant(url)).worker_result)
    assert value['body_markdown'].endswith('Exact article opening.\n\nExact article ending.')
    assert len(value['media'])==image_count and value['media'][0]['kind']=='image'
    candidate=value['media'][0]['download_candidate_id']
    assert embedded.attachments[candidate][0]=='https://pbs.twimg.com/media/original0.png'


def test_inline_article_waits_for_two_identical_complete_projections(tmp_path):
    from link_processing.collect.chrome_mediator import ExistingChromeMediator, BrowserSettings
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.embedded import read_worker
    from test_embedded_resources import result
    from test_x_stories import FixturePacing
    url='https://x.com/author/status/111'
    settled='<article>Exact complete settled body.</article>'
    samples=iter([
        {'schema_version':1,'status':'captured','url':url,'html':'<article>Loading.</article>','complete':False,'end_observed':False},
        {'schema_version':1,'status':'captured','url':url,'html':settled,'complete':True,'end_observed':True},
        {'schema_version':1,'status':'captured','url':url,'html':settled,'complete':True,'end_observed':True},
    ])
    class Dispatcher:
        def html(self,html,source,kind,**observation):
            assert html==settled and source==url and observation['end_observed']
            return result({'complete':True,'body_markdown':'Exact complete settled body.','metadata':{},'blocks':[]})
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),FixturePacing(),Dispatcher())
    reads=[]
    def operation(args,**kwargs):
        assert args==['eval','--stdin'] and kwargs['stdin']==mediator.projection
        reads.append(True)
        return {'result':next(samples)}
    mediator._operation=operation
    handle=mediator._read_inline_article(ReadGrant(url).validate_target(url,redirect=False))
    assert read_worker(handle.worker_result)['complete'] and len(reads)==3


def test_inline_article_never_accepts_a_stable_incomplete_prefix():
    from link_processing.collect.chrome_mediator import ExistingChromeMediator,BrowserSettings
    from link_processing.collect.egress import ReadGrant
    from link_processing.collect.adapters import AdapterError
    from test_x_stories import FixturePacing
    url='https://x.com/author/status/111'
    class Dispatcher:
        def html(self,*args,**kwargs):pytest.fail('An incomplete prefix reached extraction')
    mediator=ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'),FixturePacing(),Dispatcher())
    reads=[]
    def operation(args,**kwargs):
        reads.append(True)
        return {'result':{'schema_version':1,'status':'captured','url':url,
            'html':'<article>Exact incomplete prefix.</article>','complete':False,'end_observed':False}}
    mediator._operation=operation
    with pytest.raises(AdapterError,match='inline-article-unavailable') as caught:
        mediator._read_inline_article(ReadGrant(url).validate_target(url,redirect=False))
    assert len(reads)==4
    assert caught.value.diagnostic['completeness_flags']=={'identity_verified':True,'end_observed':False}
