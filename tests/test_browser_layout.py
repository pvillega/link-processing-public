"""Fixed structural diagnostics never expose source text or arbitrary keys."""
import pytest
from link_processing.collect.chrome_mediator import BrowserSettings,ExistingChromeMediator
from link_processing.collect.adapters import AdapterError
from link_processing.collect.egress import ReadGrant,FetchError
from link_processing.collect.pacing import PacingGate

KEYS={"article","main","post","hentry","post_content","entry_content","content_id","main_id","content_class","post_title","h1","h2","post_h1","post_h2","post_p","content_h1","content_h2","content_p","class_content_h1","class_content_p","class_content_comments","class_content_nav","class_content_h3","class_content_article"}
KEYS.update({'article_date','main_date','class_content_date','article_time','head_publication_meta','canonical_link'})
KEYS.update({'post_content_h1','post_content_h2','post_content_p','entry_content_h1','entry_content_p'})
KEYS.update({name+suffix for name in ('entry_scope','blog_post_scope','article_content_scope','blog_content_scope','markdown_scope','prose_scope','main_content_scope','primary_scope') for suffix in ('','_h1','_p')})
KEYS.update({'entry_scope_h2','entry_scope_heading_links','entry_scope_owned_headings','entry_scope_title_matches'})
KEYS.update({'structure_titles'}|{'structure_a'+str(depth)+'_'+field for depth in range(12)
            for field in ('tag','p','prose','h1','h2','time','children','article','section')})
KEYS.update({name+suffix for name in ('container_scope','wrapper_scope') for suffix in ('','_h1','_p')})
KEYS.update({'citation_publication_meta','citation_date_meta'})
KEYS.update({'li_reader_content','li_reader_content_p','li_reader_header','li_reader_main',
             'li_article_body','li_article_blocks','li_view_content','li_itemprop_body',
             'li_main_h1','li_article_h1','li_main_p','li_article_p','li_feed_post',
             'li_content_heading','li_content_paragraph','li_content_section'})
KEYS.update({'lw_post_content','lw_title','lw_content_p','lw_content_comments',
             'lw_body_busy','lw_body_truncated','lw_title_body','lw_title_time',
             'lw_title_root_h1','lw_title_users'})
KEYS.update({'content_date_before_sections','content_date_owned_before_sections','content_date_iso','content_date_english','content_date_publication_prefix','content_date_byline_prefix','content_date_datetime','content_date_time','content_date_self_permalink'})
KEYS.update({'content_date_iso_prefix','content_date_iso_utc','content_date_before_comments','content_comment_heading'})
KEYS.update({'content_date_english_substring','content_date_weekday_prefix','content_date_clock','content_date_utc_suffix'})
KEYS.update({'main_time','main_date_class','main_publication_property','main_numeric_date','main_danish_date','main_numeric_date_class','main_numeric_date_before_sections'})
KEYS.update({'x_tweet','x_tweet_text','x_status_time','x_native_article','x_empty_state','x_error','x_loading'})
KEYS.update({'x_root_time','x_root_first_time','x_root_text','x_root_photo','x_root_video','x_root_article','x_root_quote','x_root_card'})
KEYS.update({'x_root_article_read','x_root_richtext','x_root_draft_blocks','x_root_characters'})
KEYS.update({'x_after_same_author','x_after_different_author','x_after_reply_parent',
             'x_between_more_articles','x_between_more_from','x_between_discover_more','x_between_replies'})
KEYS.update({'x_scope_captured','x_scope_posts','x_scope_start','x_scope_boundary',
             'x_scope_viewport_end','x_scope_loading','x_scope_ambiguous','x_scope_navigation'})
KEYS.update({'x_article_failure','x_article_standalone'})
KEYS.update({'x_reader','x_reader_title','x_reader_richtext','x_reader_draft','x_reader_blocks',
             'x_reader_primary','x_reader_dialog','x_reader_editable','x_reader_iframe',
             'x_reader_body','x_reader_body_children'})
KEYS.update({'x_reader_title_hyphen','x_reader_title_camel','x_reader_in_tweet','x_reader_in_article',
             'x_reader_title_inside','x_reader_richtext_inside','x_reader_outer_richtext',
             'x_reader_blocks_inside','x_reader_h1_inside','x_reader_h2_inside','x_reader_p_inside',
             'x_reader_time_inside','x_reader_author_inside','x_reader_own_status_inside',
             'x_reader_title_in_richtext','x_reader_photos_inside','x_reader_canonical_matches'})

def make(tmp_path,value):
    m=ExistingChromeMediator(BrowserSettings("ws://127.0.0.1:9222/devtools/browser/FIXTURE"),PacingGate(tmp_path),None,resolver=lambda _: ("8.8.8.8",))
    def op(args,**kwargs):
        if kwargs.get("stdin")==m.location_projection:return {"result":{"schema_version":1,"url":"https://example.org/article"}}
        if args==["eval","--stdin"]:
            assert "location.href !==" in kwargs["stdin"]
            assert "innerHTML" not in kwargs["stdin"]
            return {"result":value}
        return {}
    m._operation=op
    return m

def test_fixed_counts_only(tmp_path):
    expected={k:0 for k in KEYS};expected["post"]=1
    assert make(tmp_path,expected).describe_layout(ReadGrant("https://example.org/article"))=={
        "counts":expected,"resolved_url":"https://example.org/article","adapter":"article"}


def test_redirect_diagnostic_uses_only_validated_destination(tmp_path):
    mediator=make(tmp_path,{k:0 for k in KEYS})
    original=mediator._operation
    def operation(args,**kwargs):
        if kwargs.get("stdin")==mediator.location_projection:
            return {"result":{"schema_version":1,"url":"https://github.com/fixture/project"}}
        return original(args,**kwargs)
    mediator._operation=operation
    with pytest.raises(FetchError,match="redirect-grant-required"):
        mediator.describe_layout(ReadGrant("https://example.org/article"))
    result=mediator.describe_layout(ReadGrant("https://example.org/article",redirect_allowed_hosts=("github.com",)))
    assert result["resolved_url"]=="https://github.com/fixture/project"
    assert result["adapter"]=="repository"


def test_unchanged_supplied_document_is_not_a_redirect(tmp_path):
    url='https://example.org/share/0123456789abcdef'
    mediator=make(tmp_path,{})
    resolved=[]
    mediator.resolver=lambda target: resolved.append(target.url) or ('8.8.8.8',)
    grant=ReadGrant(url)
    origin=grant.validate_target(url,redirect=False)
    assert mediator._validated_destination(grant,origin,url+'#view').url==url
    assert resolved==[url]


@pytest.mark.parametrize('target',[
    'https://example.org/share/other',
    'https://example.org/article?action=delete',
    'https://other.example.org/share/0123456789abcdef',
])
def test_changed_action_destination_still_rejected(tmp_path,target):
    from link_processing.collect.url_policy import URLPolicyError
    grant=ReadGrant('https://example.org/share/0123456789abcdef')
    origin=grant.validate_target(grant.url,redirect=False)
    with pytest.raises(URLPolicyError,match='action-route'):
        make(tmp_path,{})._validated_destination(grant,origin,target)


def test_unchanged_document_still_obeys_denial_and_path_grants(tmp_path):
    from link_processing.collect.url_policy import parse_url
    url='https://example.org/share/0123456789abcdef'
    mediator=make(tmp_path,{})
    for grant,reason in [
        (ReadGrant(url,denied_urls=(url,)),'content-rejection-latched'),
        (ReadGrant(url,path_prefixes=('/article',)),'path-grant-required'),
    ]:
        with pytest.raises(FetchError,match=reason):
            mediator._validated_destination(grant,parse_url(url),url)


def test_unchanged_secondary_action_still_rejected(tmp_path):
    from link_processing.collect.url_policy import parse_url,URLPolicyError
    url='https://example.org/share/0123456789abcdef'
    with pytest.raises(URLPolicyError,match='action-route'):
        make(tmp_path,{})._validated_destination(ReadGrant(url,purpose='thread'),parse_url(url),url)

@pytest.mark.parametrize("value",[{"text":"HOSTILE"},{k:True for k in KEYS},{k:1001 for k in KEYS},None])
def test_invalid_projection_fails_without_source_echo(tmp_path,value):
    with pytest.raises(AdapterError,match="browser-projection-failed") as caught:
        make(tmp_path,value).describe_layout(ReadGrant("https://example.org/article"))
    assert "HOSTILE" not in str(caught.value)

def test_navigation_change_rejected(tmp_path):
    with pytest.raises(AdapterError,match="browser-target-changed"):
        make(tmp_path,{"target_changed":True}).describe_layout(ReadGrant("https://example.org/article"))


def test_fixed_date_lexical_diagnostics_return_only_counts():
    import json,subprocess
    script=r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
const {document}=parseHTML('<html><body><div class="content"><h1>Original</h1><p class="date">by Synthetic Author on October 12, 2026</p><h3>Comments</h3><p class="date"><time datetime="2026-10-13">2026-10-13</time></p><p>NEVER_RETURN_BODY</p></div></body></html>');
globalThis.document=document;globalThis.location={href:'https://blog.ploeh.dk/2026/10/12/synthetic/'};
console.log(JSON.stringify(eval(fs.readFileSync('workers/browser_date_structure.js','utf8'))));
'''
    process=subprocess.run(['node','--input-type=module','-'],input=script,text=True,capture_output=True,check=True)
    counts=json.loads(process.stdout)
    assert counts['content_date_before_sections']==1
    assert counts['content_date_owned_before_sections']==1
    assert counts['content_date_byline_prefix']==1
    assert counts['content_date_datetime']==1
    assert all(type(value) is int for value in counts.values())
    assert 'Synthetic Author' not in process.stdout
    assert 'NEVER_RETURN_BODY' not in process.stdout


def test_x_root_diagnostics_distinguish_quote_identity_and_media_only_roots():
    import json,subprocess
    script=r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
const {document,window}=parseHTML('<html><body><article data-testid="tweet"><a href="/author/status/111"><time></time></a><div data-testid="tweetPhoto"><img alt="NEVER_RETURN_ALT"></div></article><article data-testid="tweet"><a href="/other/status/222"><time></time></a><div data-testid="quoteTweet"><a href="/author/status/111"><time></time></a><div data-testid="tweetText">NEVER_RETURN_BODY</div></div></article></body></html>');
Object.defineProperty(window.HTMLAnchorElement.prototype,'pathname',{get(){return new URL(this.getAttribute('href'),'https://x.com').pathname;}});
globalThis.document=document;globalThis.location={hostname:'x.com',pathname:'/author/status/111'};
console.log(JSON.stringify(eval(fs.readFileSync('workers/browser_x_structure.js','utf8'))));
'''
    process=subprocess.run(['node','--input-type=module','-'],input=script,text=True,capture_output=True,check=True)
    counts=json.loads(process.stdout)
    assert counts['x_root_time']==2
    assert counts['x_root_first_time']==1
    assert counts['x_root_photo']==1 and counts['x_root_text']==0
    assert all(type(value) is int for value in counts.values())
    assert 'NEVER_RETURN' not in process.stdout


def test_x_reader_diagnostics_find_article_outside_tweet_without_exposing_text():
    import json,subprocess
    script=r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
const {document}=parseHTML('<html><body><div data-testid="twitterArticleReadView"><div data-testid="twitter-article-title">NEVER_RETURN_TITLE</div><div data-testid="twitterArticleRichTextView" contenteditable="false"><p data-block="true">NEVER_RETURN_BODY</p></div></div></body></html>');
globalThis.document=document;globalThis.location={hostname:'x.com',pathname:'/author/status/111'};
console.log(JSON.stringify(eval(fs.readFileSync('workers/browser_x_structure.js','utf8'))));
'''
    process=subprocess.run(['node','--input-type=module','-'],input=script,text=True,capture_output=True,check=True)
    counts=json.loads(process.stdout)
    assert counts['x_reader']==counts['x_reader_title']==counts['x_reader_richtext']==1
    assert counts['x_reader_blocks']==1 and counts['x_root_article_read']==0
    assert all(type(value) is int for value in counts.values())
    assert 'NEVER_RETURN' not in process.stdout


def test_article_structure_diagnostic_executes_installed_script_without_source_echo(tmp_path):
    import json,subprocess
    mediator=make(tmp_path,{})
    html=('<html><head><title>NEVER_RETURN_TITLE</title></head><body>'
          '<div class="container"><h1>NEVER_RETURN_SITE_TITLE</h1></div>'
          '<div class="entry"><h2>NEVER_RETURN_TITLE</h2><p>NEVER_RETURN_BODY</p></div></body></html>')
    def operation(args,**kwargs):
        if kwargs.get('stdin')==mediator.location_projection:
            return {'result':{'schema_version':1,'url':'https://example.org/article'}}
        if args==['eval','--stdin']:
            program=r'''
import {parseHTML} from 'linkedom';
globalThis.document=parseHTML(JSON.parse(process.argv[2])).document;
globalThis.location=new URL('https://example.org/article');
console.log(JSON.stringify(eval(JSON.parse(process.argv[3]))));
'''
            completed=subprocess.run(['node','--input-type=module','-',json.dumps(html),json.dumps(kwargs['stdin'])],
                input=program,capture_output=True,text=True,check=True,timeout=10)
            assert 'NEVER_RETURN' not in completed.stdout
            return {'result':json.loads(completed.stdout)}
        return {}
    mediator._operation=operation
    counts=mediator.describe_layout(ReadGrant('https://example.org/article'))['counts']
    assert counts['entry_scope_title_matches']==1 and counts['entry_scope_owned_headings']==0
    assert counts['container_scope_h1']==1 and counts['entry_scope_h2']==1
    assert all(type(value) is int and 0<=value<=1000 for value in counts.values())


def test_linkedin_reader_diagnostic_reports_only_fixed_counts(tmp_path):
    import json,subprocess
    mediator=make(tmp_path,{})
    url='https://www.linkedin.com/pulse/synthetic-article'
    html=('<html><body><main><article><h1>NEVER_RETURN_TITLE</h1>'
          '<time datetime="2026-08-29">NEVER_RETURN_DATE</time>'
          '<div class="reader-article-content"><p>NEVER_RETURN_BEGINNING</p>'
          '<p>NEVER_RETURN_ENDING</p></div></article>'
          '<article><p>NEVER_RETURN_COMMENT</p></article></main></body></html>')
    def operation(args,**kwargs):
        if kwargs.get('stdin')==mediator.location_projection:
            return {'result':{'schema_version':1,'url':url}}
        if args==['eval','--stdin']:
            program=r'''
import {parseHTML} from 'linkedom';
globalThis.document=parseHTML(JSON.parse(process.argv[2])).document;
globalThis.location=new URL('https://www.linkedin.com/pulse/synthetic-article');
console.log(JSON.stringify(eval(JSON.parse(process.argv[3]))));
'''
            completed=subprocess.run(['node','--input-type=module','-',json.dumps(html),json.dumps(kwargs['stdin'])],
                input=program,capture_output=True,text=True,check=True,timeout=10)
            assert 'NEVER_RETURN' not in completed.stdout
            return {'result':json.loads(completed.stdout)}
        return {}
    mediator._operation=operation
    result=mediator.describe_layout(ReadGrant(url))
    assert result['adapter']=='article'
    counts=result['counts']
    assert counts['li_reader_content']==1 and counts['li_reader_content_p']==2
    assert counts['li_feed_post']==0 and counts['li_article_h1']==1
    assert counts['li_article_p']==3
