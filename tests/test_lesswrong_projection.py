"""Synthetic LessWrong boundaries; source text never enters diagnostics."""
import json
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://www.lesswrong.com/posts/Synthetic123/synthetic-title'


def project(html, url=URL, *, access=False):
    script = r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
const {document}=parseHTML(JSON.parse(process.argv[2]));
const sourceURL=new URL(process.argv[3]);
globalThis.document=document;globalThis.location=sourceURL;
// Linkedom has no layout engine: give this synthetic fixture normal rendered
// boxes. The production code still checks hidden/CSS ancestors separately.
for(const node of document.querySelectorAll('*')) {
  const rect={x:0,y:0,top:0,left:0,right:800,bottom:100,width:800,height:100};
  node.getClientRects=()=>[rect];node.getBoundingClientRect=()=>rect;
}
globalThis.fetch=()=>{throw Error('Offline fixture');};
console.log(JSON.stringify(eval(fs.readFileSync('./workers/browser_projection.js','utf8'))(JSON.parse(process.argv[4]),eval(fs.readFileSync('./workers/browser_x_article.js','utf8')))));
'''
    process = subprocess.run(['node', '--input-type=module', '-', json.dumps(html), url, json.dumps(access)],
        input=script, text=True, capture_output=True, check=True, timeout=10, cwd=ROOT)
    return json.loads(process.stdout)


def page(*, header=None, body=None):
    if header is None:
        header = ('<div class="PostsPage-title"><h1 class="PostsPageTitle-root">Exact title</h1>'
                  '<a href="/users/synthetic">Synthetic Author</a>'
                  '<time datetime="2026-10-12T09:00:00Z">Oct 12, 2026</time>'
                  '<div role="dialog"><h1>Excluded modal</h1></div></div>')
    if body is None:
        body = ('<div class="PostsPage-postContent"><p>Exact beginning.</p>'
                '<h2>Exact section</h2><blockquote>Exact quotation.</blockquote>'
                '<ul><li>Exact item.</li></ul><p>Exact ending with '
                '<a href="/posts/Direct123/direct">direct source</a>.</p>'
                '<div hidden>Exact review evidence.</div></div>')
    return ('<html><head><title>Exact title</title></head><body><nav>Excluded navigation</nav>'
            + header + body + '<div class="CommentsList-root"><h1>Excluded comments</h1>'
            '<p>Excluded reader.</p></div></body></html>')


def extract(tmp_path, projection):
    source = tmp_path / 'input.json'
    output = tmp_path / 'output.json'
    source.write_text(json.dumps({'schema_version': 1, 'html': projection['html'],
        'url': projection['url'], 'kind': 'article', 'observation': {
        'response_complete': True, 'expected_pages': 1, 'observed_pages': 1,
        'end_observed': projection['complete'] and projection['end_observed']}}))
    subprocess.run(['node', str(ROOT / 'workers/html_extract.mjs'), str(source), str(output)],
        capture_output=True, check=True, timeout=10, cwd=ROOT)
    return json.loads(output.read_text())


def test_verified_title_byline_and_whole_body_preserve_order_and_fidelity(tmp_path):
    projection = project(page())
    assert projection['status'] == 'captured' and projection['complete'] and projection['end_observed']
    assert 'Excluded' not in projection['html']
    result = extract(tmp_path, projection)
    assert result['complete'] and result['completeness_evidence']['body_preserved']
    assert result['metadata']['authors'] == ['Synthetic Author']
    assert result['metadata']['published_at'] == '2026-10-12T09:00:00.000Z'
    body = result['body_markdown']
    assert body.startswith('# Exact title\n\n')
    assert body.index('Exact beginning.') < body.index('## Exact section') < body.index('Exact ending')
    assert '> Exact quotation.' in body and '- Exact item.' in body
    assert '[direct source](https://www.lesswrong.com/posts/Direct123/direct)' in body
    assert any(block['kind'] == 'hidden' and block['text'] == 'Exact review evidence.' for block in result['blocks'])


@pytest.mark.parametrize('mutation', ['two-headers', 'two-bodies',
    'two-titles', 'missing-title', 'missing-body', 'comment-body', 'body-in-header', 'empty-body'])
def test_ambiguous_and_unverified_layouts_stay_pending(mutation):
    html = page()
    url = URL
    if mutation == 'host': url = URL.replace('www.lesswrong.com', 'example.org')
    elif mutation == 'path': url = 'https://www.lesswrong.com/allPosts'
    elif mutation == 'two-headers': html = page(header='<div class="PostsPage-title"><h1 class="PostsPageTitle-root">Title</h1></div>' * 2)
    elif mutation == 'two-bodies': html = page(body='<div class="PostsPage-postContent"><p>Body.</p></div>' * 2)
    elif mutation == 'two-titles': html = page(header='<div class="PostsPage-title"><h1 class="PostsPageTitle-root">One</h1><h1 class="PostsPageTitle-root">Two</h1></div>')
    elif mutation == 'missing-title': html = page(header='')
    elif mutation == 'missing-body': html = page(body='')
    elif mutation == 'comment-body': html = page(body='<div class="CommentsList-root"><div class="PostsPage-postContent"><p>Comment.</p></div></div>')
    elif mutation == 'body-in-header': html = page(header='<div class="PostsPage-title"><h1 class="PostsPageTitle-root">Title</h1><div class="PostsPage-postContent"><p>Body.</p></div></div>', body='')
    elif mutation == 'empty-body': html = page(body='<div class="PostsPage-postContent"><span>Unverified body.</span></div>')
    assert project(html, url) == {'schema_version': 1, 'status': 'unsupported-main-scope'}


@pytest.mark.parametrize('attribute,key', [('data-truncated="true"', 'complete'), ('aria-busy="true"', 'end_observed')])
def test_body_root_loading_or_truncation_blocks_completion(tmp_path, attribute, key):
    projection = project(page(body='<div class="PostsPage-postContent" ' + attribute + '><p>Partial body.</p></div>'))
    assert projection[key] is False
    assert extract(tmp_path, projection)['complete'] is False


def test_modified_or_ambiguous_header_dates_do_not_supply_publication(tmp_path):
    header = ('<div class="PostsPage-title"><h1 class="PostsPageTitle-root">Exact title</h1>'
              '<span class="updated"><time datetime="2026-10-12">Updated</time></span></div>')
    result = extract(tmp_path, project(page(header=header)))
    assert result['complete'] and 'published_at' not in result['metadata']
    header = header.replace('<span class="updated">', '<span>')
    header = header.replace('</span>', '</span><time datetime="2026-10-13">Other date</time>')
    result = extract(tmp_path, project(page(header=header)))
    assert result['complete'] and 'published_at' not in result['metadata']


def test_hidden_background_captcha_does_not_block_readable_article():
    html = page().replace('</body>', '<div class="grecaptcha-badge" hidden></div></body>')
    assert project(html)['status'] == 'captured'


@pytest.mark.parametrize('widget', [
    '<div hidden><iframe src="https://www.google.com/recaptcha/api2/bframe"></iframe></div>',
    '<div style="display:none" class="captcha">Background widget.</div>',
    '<div style="visibility:hidden" class="captcha">Background widget.</div>',
    '<div class="grecaptcha-badge"><iframe src="https://www.google.com/recaptcha/api2/anchor?size=invisible"></iframe></div>',
])
def test_inactive_widgets_do_not_block_capture_and_diagnostics_are_payload_free(widget):
    body = '<div class="PostsPage-postContent"><p>' + 'Exact original sentence. ' * 20 + '</p></div>'
    html = page(body=body).replace('</body>', widget + '</body>')
    assert project(html)['status'] == 'captured'
    access = project(html, access=True)
    assert set(access) == {'schema_version', 'status', 'counts'}
    assert access['status'] == 'readable' and access['counts']['blocking_captcha_nodes'] == 0
    assert all(type(value) is int for value in access['counts'].values())
    assert 'Exact original' not in json.dumps(access)


@pytest.mark.parametrize('challenge', [
    '<iframe src="https://www.google.com/recaptcha/api2/bframe"></iframe>',
    '<div class="captcha">Complete this challenge.</div>',
    '<div role="dialog">Verify you are human</div>',
])
def test_visible_challenges_still_block_readable_articles(challenge):
    html = page().replace('</body>', challenge + '</body>')
    assert project(html) == {'schema_version': 1, 'status': 'bot-challenge'}
    assert project(html, access=True)['status'] == 'bot-challenge'


def test_educational_challenge_phrase_is_not_a_blocking_interstitial():
    body = '<div class="PostsPage-postContent"><p>Access denied is a common error. ' + 'Exact article words. ' * 20 + '</p></div>'
    html = page(body=body)
    assert project(html)['status'] == 'captured'
    counts = project(html, access=True)['counts']
    assert counts['scope_phrase'] == 1 and counts['content_ready'] == 1


def test_denial_without_readable_article_and_unverified_scope_do_not_resume():
    html = '<html><body><main><h1>Access denied</h1><p>Verify you are human</p></main></body></html>'
    assert project(html, access=True)['status'] == 'bot-challenge'
    assert project('<html><body>Not an article</body></html>', access=True)['status'] == 'unverified'


def test_long_access_denial_with_substantive_markup_remains_blocked():
    html = '<html><body><main><h1>Access denied</h1><p>' + 'Detailed denial explanation. ' * 20 + '</p></main></body></html>'
    assert project(html, access=True)['status'] == 'bot-challenge'


def test_split_article_structure_works_on_other_publishers():
    assert project(page(),url='https://example.org/posts/synthetic')['status']=='captured'
