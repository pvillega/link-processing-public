"""Conservative legacy browser scopes, using synthetic offline HTML only."""
import json
from pathlib import Path
import subprocess

import pytest


ROOT=Path(__file__).resolve().parents[1]


def project(html, *, host="example.org"):
    script=r'''
import fs from 'node:fs';
import {parseHTML} from 'linkedom';
const {document}=parseHTML(JSON.parse(process.argv[2]));
globalThis.document=document;
globalThis.location={hostname:'example.org',pathname:'/2026/10/12/article/',href:'https://example.org/2026/10/12/article/'};
globalThis.location.hostname=JSON.parse(process.argv[3]);
globalThis.fetch=()=>{throw Error('Synthetic projection must stay offline');};
const result=eval(fs.readFileSync('./workers/browser_projection.js','utf8'))();
console.log(JSON.stringify(result));
'''
    process=subprocess.run(['node','--input-type=module','-',json.dumps(html),json.dumps(host)],input=script,text=True,capture_output=True,check=True,timeout=10,cwd=ROOT)
    return json.loads(process.stdout)


def extract(tmp_path,projection):
    payload={'schema_version':1,'html':projection['html'],'url':projection['url'],'kind':'article',
             'observation':{'response_complete':True,'expected_pages':1,'observed_pages':1,'end_observed':projection['complete'] and projection['end_observed']}}
    source=tmp_path/'input.json'; output=tmp_path/'output.json'; output.touch()
    source.write_text(json.dumps(payload))
    subprocess.run(['node',str(ROOT/'workers/html_extract.mjs'),str(source),str(output)],capture_output=True,check=True,timeout=10,cwd=ROOT)
    return json.loads(output.read_text())


def post(*,post_class='post',body_class='post-content',extra='',title='<h1>Exact legacy heading</h1>'):
    return ('<div class="'+post_class+'"><header>'+title+'<p>Fixture author · 2026-10-12</p></header>'
            '<div class="'+body_class+'"><p>Exact first paragraph.</p><h2>Exact section</h2>'
            '<pre><code>print("inert fixture code")</code></pre><blockquote>Exact quotation.</blockquote>'
            '<ol><li>Exact first item.</li><li>Exact second item.</li></ol>'
            '<p>Exact final paragraph.</p>'+extra+'</div>'
            '<div id="comments"><h1>Excluded reader heading</h1><p>Excluded reader comment.</p></div></div>')


def page(content):
    return '<html><head><title>Exact legacy heading</title></head><body><nav>Excluded navigation.</nav>'+content+'<aside>Excluded sidebar.</aside></body></html>'


@pytest.mark.parametrize('post_class,body_class',[('post','post-content'),('hentry','entry-content'),('post hentry','entry-content')])
def test_single_legacy_post_preserves_title_date_body_format_and_scoped_evidence(tmp_path,post_class,body_class):
    hidden='<div hidden>Exact hidden review evidence.<span>Exact nested evidence.</span></div><!-- Exact scoped comment evidence. -->'
    projection=project(page(post(post_class=post_class,body_class=body_class,extra=hidden)))
    assert projection['status']=='captured' and projection['complete'] and projection['end_observed']
    assert '<article>' in projection['html'] and hidden in projection['html']
    assert 'Excluded' not in projection['html']
    output=extract(tmp_path,projection)
    assert output['complete'] and output['completeness_evidence']['text_preserved'] and output['completeness_evidence']['structure_preserved']
    body=output['body_markdown']
    assert '# Exact legacy heading' in body and 'Fixture author · 2026-10-12' in body
    assert '## Exact section' in body and 'print("inert fixture code")' in body and '> Exact quotation.' in body
    assert '1. Exact first item.' in body and '2. Exact second item.' in body
    assert body.index('Exact first paragraph.')<body.index('Exact section')<body.index('Exact final paragraph.')
    assert 'Excluded' not in body and 'hidden review evidence' not in body
    assert any(block['kind']=='hidden' and 'Exact hidden review evidence.' in block['text'] for block in output['blocks'])
    assert any(block['kind']=='comment' and 'Exact scoped comment evidence.' in block['text'] for block in output['blocks'])


@pytest.mark.parametrize('content',[
    post()+post(),
    post(title='<h1>First title</h1><h1>Second title</h1>'),
    post(title='<h2>Unverified title</h2>'),
    '<div class="post"><h1>Title</h1><div class="post-content"><p>First.</p></div><div class="entry-content"><p>Second.</p></div></div>',
    '<div class="comments">'+post()+'</div>',
    '<div class="post-content"><p>Body with title outside omitted.</p></div>',
    '<h1>Title outside</h1><div class="entry-content"><p>Body only.</p></div>',
    '<div class="post"><h1>Title</h1><div class="post-content"><span>No substantive body structure.</span></div></div>',
])
def test_ambiguous_or_unverified_legacy_scopes_remain_pending(content):
    assert project(page(content))=={'schema_version':1,'status':'unsupported-main-scope'}


def test_semantic_article_scope_retains_priority_over_legacy_candidates(tmp_path):
    projection=project(page('<article><h1>Semantic article</h1><p>Exact semantic content.</p></article>'+post()+post()))
    assert projection['status']=='captured' and 'Exact semantic content.' in projection['html']
    assert 'Exact first paragraph.' not in projection['html']
    assert extract(tmp_path,projection)['complete']


@pytest.mark.parametrize('attribute,field',[('data-truncated="true"','complete'),('aria-busy="true"','end_observed')])
def test_legacy_truncation_or_loading_does_not_claim_complete_capture(tmp_path,attribute,field):
    projection=project(page(post(extra='<div '+attribute+'><p>Exact pending tail.</p></div>')))
    assert projection['status']=='captured' and projection[field] is False
    output=extract(tmp_path,projection)
    assert not output['complete'] and not output['completeness_evidence']['end_observed']


def test_nested_duplicate_legacy_classes_do_not_create_a_second_article(tmp_path):
    html='<div class="post"><div class="hentry"><h1>Exact title</h1><div class="entry-content"><div class="post-content"><p>Exact nested body.</p></div></div></div></div>'
    projection=project(page(html))
    assert projection['status']=='captured'
    output=extract(tmp_path,projection)
    assert output['complete'] and output['body_markdown'].count('Exact nested body.')==1


@pytest.mark.parametrize("host", ["personal.example", "unrelated.example"])
@pytest.mark.parametrize("container", ["content", "post-content", "entry-content"])
def test_generic_content_container_preserves_whole_article(tmp_path,host,container):
    html=page('<div class="'+container+'"><h1>Fixture title</h1><p>Exact beginning.</p>'
              '<h3>Section</h3><p>Exact ending.</p><div hidden>Exact hidden evidence.</div></div>')
    projection=project(html,host=host)
    assert projection["status"]=="captured"
    output=extract(tmp_path,projection)
    assert output["complete"] and "Exact ending." in output["body_markdown"]
    assert output["body_markdown"].startswith('# Fixture title\n\nExact beginning.')
    assert 'Excluded' not in output['body_markdown']
    assert any(block['kind']=='hidden' and block['text']=='Exact hidden evidence.' for block in output['blocks'])


@pytest.mark.parametrize("content", [
    '<div class="content"><h1>One</h1><h1>Two</h1><p>A.</p><p>B.</p></div>',
    '<div class="content"><h1>Title</h1><p>A.</p></div>',
    '<div class="content"><h1>One</h1><p>A.</p><p>B.</p></div>'*2,
])
@pytest.mark.parametrize("container", ["content", "post-content", "entry-content"])
def test_ambiguous_generic_content_scope_stays_pending(content,container):
    assert project(page(content.replace('class="content"','class="'+container+'"')))["status"]=="unsupported-main-scope"


def test_nested_content_classes_preserve_one_complete_outer_scope(tmp_path):
    html=page('<div class="content"><h1>Fixture title</h1><p>Exact beginning.</p>'
              '<div class="post-content"><p>Exact ending.</p></div></div>')
    output=extract(tmp_path,project(html))
    assert output['complete'] and output['body_markdown'].count('Exact ending.')==1


@pytest.mark.parametrize('container',['container','container-lg'])
def test_single_container_article_preserves_owned_title_and_complete_body(tmp_path,container):
    html=page('<div class="'+container+'"><h1>Exact article title</h1>'
              '<p>Exact beginning.</p><h2>Exact section</h2><p>Exact ending.</p>'
              '<div hidden>Exact hidden evidence.</div></div>')
    projection=project(html)
    assert projection['status']=='captured'
    output=extract(tmp_path,projection)
    assert output['complete'] and output['body_markdown'].startswith('# Exact article title\n\nExact beginning.')
    assert output['body_markdown'].endswith('Exact ending.')
    assert any(block['kind']=='hidden' and block['text']=='Exact hidden evidence.' for block in output['blocks'])
    assert 'Excluded' not in output['body_markdown']


def test_entry_h2_title_requires_exact_head_title_binding_and_preserves_source_heading(tmp_path):
    html=page('<h1>Excluded site masthead</h1><div class="entry"><h2>Exact legacy heading</h2>'
              '<p>Exact beginning.</p><h3>Exact section</h3><p>Exact ending.</p>'
              '<div hidden>Exact hidden evidence.</div></div>')
    projection=project(html)
    assert projection['status']=='captured'
    output=extract(tmp_path,projection)
    assert output['complete'] and output['title']=='Exact legacy heading'
    assert output['body_markdown'].startswith('## Exact legacy heading\n\nExact beginning.')
    assert output['body_markdown'].endswith('Exact ending.')
    assert 'Excluded' not in output['body_markdown']
    assert any(block['kind']=='hidden' and block['text']=='Exact hidden evidence.' for block in output['blocks'])


@pytest.mark.parametrize('content',[
    '<div class="entry"><h2>Unmatched section heading</h2><p>A.</p><p>B.</p></div>',
    '<div class="entry"><blockquote><h2>Exact legacy heading</h2></blockquote><p>A.</p><p>B.</p></div>',
    '<div class="entry"><h2>Exact legacy heading</h2><p>A.</p></div>',
    '<div class="entry"><h2>Exact legacy heading</h2><p>A.</p><p>B.</p></div>'*2,
    '<div class="container"><h1>First</h1><h1>Second</h1><p>A.</p><p>B.</p></div>',
    '<div class="container"><h1>First</h1><p>A.</p><p>B.</p></div>'*2,
])
def test_unverified_container_or_entry_title_stays_pending(content):
    assert project(page(content))['status']=='unsupported-main-scope'


def structural_page(*,tail='',second_title='',wrapper='div'):
    paragraph='Exact substantive article paragraph with enough original wording to distinguish prose from a navigation label. '
    return ('<html><head><title>Shared article title | Fixture publisher</title></head><body>'
            '<'+wrapper+'><header><nav>Excluded navigation</nav></header><section><header>'
            '<h1>Shared article title</h1><p>Exact subtitle.</p>'
            '<time datetime="2026-08-29">August 29, 2026</time></header></section>'
            '<div><figure><img alt="Exact cover" src="/cover.png"></figure></div>'
            '<section><p>'+paragraph+'Beginning.</p><h2>First section</h2><p>'+paragraph+'Middle.</p></section>'
            '<section><h2>Sources consulted</h2><p>'+paragraph+'Ending.</p>'
            '<ul><li><a href="https://reference.example/">Exact source link</a></li></ul>'
            '<div hidden>Exact hidden article evidence.</div></section>'+tail+second_title+
            '<footer><p>Excluded publisher footer.</p></footer></'+wrapper+'></body></html>')


@pytest.mark.parametrize('host',['first.example','second.example'])
@pytest.mark.parametrize('wrapper',['div','section'])
def test_heading_association_preserves_split_sections_gap_and_final_sources(tmp_path,host,wrapper):
    projection=project(structural_page(wrapper=wrapper),host=host)
    assert projection['status']=='captured'
    output=extract(tmp_path,projection)
    assert output['complete'] and output['completeness_evidence']['structure_preserved']
    body=output['body_markdown']
    assert body.startswith('# Shared article title')
    assert 'Exact subtitle.' in body and 'August 29, 2026' in body
    assert 'Beginning.' in body and 'Middle.' in body and 'Ending.' in body
    assert '## Sources consulted' in body and '[Exact source link](https://reference.example/)' in body
    assert 'Excluded' not in body
    assert any(block['kind']=='hidden' and block['text']=='Exact hidden article evidence.' for block in output['blocks'])


def test_generic_heading_scope_includes_long_tail_outside_intro_wrapper(tmp_path):
    html=structural_page(tail='<section><h2>Last section</h2><p>Exact final call to action.</p></section>')
    body=extract(tmp_path,project(html))['body_markdown']
    assert body.endswith('Exact final call to action.') and body.count('Beginning.')==1


@pytest.mark.parametrize('change',['two-titles','no-title-binding','body-only'])
def test_generic_heading_association_requires_unique_identity_and_nonbody_scope(change):
    html=structural_page(second_title='<h1>Other article</h1>') if change=='two-titles' else structural_page()
    if change=='no-title-binding':html=html.replace('Shared article title | Fixture publisher','Other head title')
    if change=='body-only':html=html.replace('<body><div>','<body>').replace('</footer></div></body>','</footer></body>')
    assert project(html)['status']=='unsupported-main-scope'
