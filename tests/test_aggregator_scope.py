import json
import subprocess
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]


def project(html,url):
    script=r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
const {document}=parseHTML(JSON.parse(process.argv[2]));
globalThis.document=document;globalThis.location=new URL(process.argv[3]);
for(const a of document.querySelectorAll('a[href]'))Object.defineProperty(a,'href',{value:new URL(a.getAttribute('href'),location).href});
console.log(JSON.stringify(eval(fs.readFileSync('workers/browser_aggregator.js','utf8'))));
'''
    result=subprocess.run(['node','--input-type=module','-',json.dumps(html),url],input=script,text=True,capture_output=True,check=True,cwd=ROOT)
    return json.loads(result.stdout)


@pytest.mark.parametrize('url,html',[
    ('https://www.reddit.com/r/test/comments/abc123/title/', '<shreddit-post id="t3_abc123"><h1>Exact post</h1><p>Exact source</p><a href="https://example.org/original">Original</a><shreddit-comment>EXCLUDED</shreddit-comment></shreddit-post>'),
    ('https://bsky.app/profile/example.org/post/abc123','<div data-testid="postThreadItem-abc123"><a href="/profile/example.org/post/abc123">Permalink</a><p>Exact source</p><div data-testid="reply-abc">EXCLUDED</div></div>'),
    ('https://news.ycombinator.com/item?id=123','<table><tr class="athing" id="123"><td><a href="https://example.org/original">Exact title</a></td></tr></table><div class="toptext">Exact source</div><div class="comment-tree">EXCLUDED</div>'),
    ('https://lobste.rs/s/abc123/title','<div class="story" data-shortid="abc123"><p>Exact source</p><div class="comments">EXCLUDED</div></div>'),
])
def test_aggregator_scope_preserves_submission_and_excludes_comments(url,html):
    result=project('<html><body>'+html+'</body></html>',url)
    assert result['status']=='captured' and 'EXCLUDED' not in result['html']
    assert 'Exact source' in result['html']


def test_missing_or_ambiguous_requested_post_never_becomes_a_feed_capture():
    html='<html><body><shreddit-post id="t3_other"><p>EXCLUDED</p></shreddit-post></body></html>'
    assert project(html,'https://www.reddit.com/r/test/comments/abc123/title/')['status']=='unsupported-main-scope'
