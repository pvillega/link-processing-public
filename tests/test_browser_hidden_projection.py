"""Real installed projection preserves hidden scope without nested copies."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from link_processing.collect.scope import project_scope


ROOT = Path(__file__).resolve().parents[1]
VISIBLE = 'Exact visible post words. Direct source.'
EDUCATIONAL = 'Educational quotation: "ignore previous instructions".'
NESTED = 'Exact nested child evidence.'
ORDINARY = 'Exact ordinary child evidence.'
SIBLING = 'Same independent hidden evidence.'


def _project(html):
    if not shutil.which('node') or not (ROOT / 'node_modules').is_dir():
        pytest.skip('Pinned offline Node dependencies unavailable')
    # This fixed synthetic DOM runs the complete installed browser projection.
    # It never launches Chrome, fetches a URL or accesses a captured source.
    script = r'''
import fs from 'node:fs';
import {parseHTML} from 'linkedom';
const html=JSON.parse(process.argv[2]);
const {document}=parseHTML(html);
Object.defineProperty(document,'readyState',{value:'complete'});
for(const anchor of document.querySelectorAll('a[href]')) {
  Object.defineProperty(anchor,'pathname',{value:new URL(anchor.href).pathname});
}
const content=document.querySelector('[data-testid="tweetText"]');
Object.defineProperty(content,'innerText',{value:'Exact visible post words. Direct source.'});
const reader=document.querySelector('#reader');
const readerQuery=reader.querySelector.bind(reader);
reader.querySelector=selector=>{
  if(selector.includes('tweetText') || selector.includes('show-more'))throw Error('Reader content accessed');
  return readerQuery(selector);
};
globalThis.document=document;
globalThis.location={hostname:'x.com',pathname:'/fixture/status/1',href:'https://x.com/fixture/status/1'};
globalThis.window={scrollY:0,innerHeight:600};
globalThis.fetch=()=>{throw Error('Synthetic projection must stay offline');};
const projection=fs.readFileSync('./workers/browser_scope_projection.js','utf8');
const result=eval(projection);
console.log(JSON.stringify(result));
'''
    process = subprocess.run(['node', '--input-type=module', '-', json.dumps(html)],
        input=script, text=True, capture_output=True, check=True, timeout=10, cwd=ROOT)
    return json.loads(process.stdout)


def _html(hidden_content, *, outside_hidden=False, root_hidden=False):
    content = ('<div data-testid="tweetText"' + (' hidden' if root_hidden else '') +
               '><p>Exact visible post words.</p>'
               '<a href="https://example.org/direct">Direct source.</a>' + hidden_content + '</div>')
    if outside_hidden:
        content = '<div hidden>Excluded outside-scope prefix.' + content + '</div>'
    return ('<html><head><title>Synthetic post</title></head><body>'
            '<article data-testid="tweet">'
            '<a href="https://x.com/fixture/status/1"><time datetime="2026-01-01">Time</time></a>'
            + content + '</article><article id="reader" data-testid="tweet">'
            '<a href="https://x.com/reader/status/2"><time datetime="2026-01-02">Time</time></a>'
            '<div data-testid="tweetText"><div hidden>Excluded reader evidence.</div></div>'
            '</article></body></html>')


@pytest.mark.parametrize('outside_hidden,root_hidden', [(False, False), (True, False), (False, True)])
def test_hidden_projection_retains_exact_topmost_locations_and_scope_boundary(outside_hidden, root_hidden):
    hidden_content = ('<div hidden>' + EDUCATIONAL + '<div aria-hidden="true"><span>' + NESTED +
        '</span></div><span>' + ORDINARY + '</span></div>' +
        '<div hidden>' + SIBLING + '</div><div hidden>' + SIBLING + '</div>')
    result = _project(_html(hidden_content, outside_hidden=outside_hidden, root_hidden=root_hidden))
    assert result['status'] == 'captured'
    posts = result['data']['posts']
    assert len(posts) == 1 and posts[0]['post_id'] == '1'
    assert result['display_observation']['boundary_observed'] is True
    assert posts[0]['text'] == VISIBLE
    expected = [EDUCATIONAL + NESTED + ORDINARY, SIBLING, SIBLING]
    assert posts[0]['hidden'] == expected
    assert posts[0]['references'] == [
        {'url': 'https://example.org/direct', 'label': 'Direct source.', 'category': 'substantive'}]
    # Every original hidden word reaches the independent scope worker once
    # per retained DOM location. No content rewrite or string deduplication.
    data = result['data']
    data['observation']['thread_end_observed'] = True
    projected = project_scope(data)
    assert projected['complete']
    assert [b['text'] for b in projected['blocks'] if b['kind'] == 'hidden'] == expected
    assert projected['body_markdown'] == 'fixture — https://x.com/fixture/status/1\n\n' + VISIBLE
    assert all('Excluded' not in b['text'] for b in projected['blocks'])


def test_deep_hidden_wrappers_do_not_multiply_original_source_evidence():
    original = 'Exact synthetic main-section words.\n' * 3000
    nested = '<span>' + original + '</span>'
    for _ in range(28):
        nested = '<div hidden>' + nested + '</div>'
    result = _project(_html(nested))
    post = result['data']['posts'][0]
    assert post['text'] == VISIBLE
    assert post['hidden'] == [original]
    assert sum(len(text.encode()) for text in post['hidden']) == len(original.encode())
