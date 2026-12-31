import json
from pathlib import Path
import subprocess

from link_processing.collect.scope import project_scope

ROOT=Path(__file__).resolve().parents[1]


def project(*,loading=False,dates=True):
    def comment(identifier,author,text,stamp='',nested=''):
        return f'<div class="comments-comment-item" data-id="{identifier}"><a class="comments-post-meta__profile-link" href="/in/{author}"></a><time datetime="{stamp}"></time><div class="comments-comment-item__main-content">{text}</div>{nested}</div>'
    nested=comment('nested','author','NEVER READ NESTED')
    first=comment('first','author','First author source. <a href="https://example.org/first">Source</a>','2026-10-01T01:00:00Z' if dates else '',nested)
    second=comment('second','author','NEVER READ SECOND','2026-10-02T01:00:00Z' if dates else '')
    other=comment('other','reader','NEVER READ READER')
    html='<html><body><div class="feed-shared-update-v2" data-urn="post123"><a class="update-components-actor__meta-link" href="/in/author"></a><div class="feed-shared-update-v2__description">Exact post.</div><div class="comments-comments-list">'+second+other+first+('</div><button class="comments-comments-list__load-more-comments-button">Load more</button>' if loading else '</div>')+'</div></body></html>'
    script=r'''
import fs from 'node:fs';import {parseHTML} from 'linkedom';
const {document}=parseHTML(JSON.parse(process.argv[2]));
globalThis.document=document;globalThis.location=new URL('https://www.linkedin.com/posts/author_post');
for(const a of document.querySelectorAll('a[href]')){const u=new URL(a.getAttribute('href'),location);Object.defineProperty(a,'pathname',{value:u.pathname});Object.defineProperty(a,'href',{value:u.href});}
for(const node of document.querySelectorAll('.comments-comment-item__main-content')) {
 const allowed=node.parentElement.getAttribute('data-id')==='first' && !JSON.parse(process.argv[3]);
 if(!allowed)for(const prop of ['innerText','textContent'])Object.defineProperty(node,prop,{get(){throw Error('Excluded comment body read');}});
}
console.log(JSON.stringify(eval(fs.readFileSync('workers/browser_scope_projection.js','utf8'))));
'''
    process=subprocess.run(['node','--input-type=module','-',json.dumps(html),json.dumps(loading or not dates)],input=script,text=True,capture_output=True,check=True,cwd=ROOT)
    return json.loads(process.stdout)


def test_first_author_comment_is_chronological_and_other_bodies_are_never_read():
    data=project()['data']
    assert [c['comment_id'] for c in data['comments']]==['first']
    assert data['comments'][0]['references'][0]['url']=='https://example.org/first'
    output=project_scope(data)
    assert output['complete']
    assert 'First author source.' in output['body_markdown'] and 'NEVER READ' not in output['body_markdown']


def test_ranked_subset_or_ambiguous_chronology_never_supplies_a_first_comment():
    for data in [project(loading=True)['data'],project(dates=False)['data']]:
        assert data['comments']==[]
        assert not data['observation']['author_comments_end_observed']
        assert not project_scope(data)['complete']
