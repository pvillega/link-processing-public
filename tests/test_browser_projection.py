"""Fixed browser projections must exclude reader text before reading it."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


DOM = r"""
let rootClicks=0;
function article(author,id,reader=false) {
  const time={getAttribute:()=> '2026-01-01T00:00:00Z'};
  const link={pathname:`/${author}/status/${id}`,href:`https://x.com/${author}/status/${id}`,
              querySelector:selector=>selector==='time'?time:null};
  const content={innerText:'Original fixture post.',querySelectorAll:()=>[]};
  const button={closest:()=>null,getAttribute:()=>null,click:()=>rootClicks++};
  return {
    querySelectorAll:selector=>selector==='a[href]'?[link]:[],
    querySelector:selector=>{
      if(reader && (selector.includes('tweetText') || selector.includes('show-more'))) {
        throw Error('Reader comment text or expansion accessed');
      }
      if(selector==='[data-testid="tweetText"]') return content;
      if(selector==='[data-testid="tweet-text-show-more-link"]') return wantExpansion?button:null;
      return null;
    }
  };
}
const entries=[article('author','111'),article('reader','222',true),article('author','333',true)];
globalThis.location={hostname:'x.com',pathname:'/author/status/111',href:'https://x.com/author/status/111'};
globalThis.window={scrollY:0,innerHeight:600};
globalThis.document={readyState:'complete',title:'Fixture post',documentElement:{scrollHeight:2000},
  querySelectorAll:selector=>selector==='article[data-testid="tweet"]'?entries:[],
  querySelector:selector=>{
    if(selector==='[role=progressbar]') throw Error('Unrelated global loading indicator accessed');
    return null;
  }};
"""


def run_projection(name, *, expansion=False, setup=''):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is required for browser projection fixtures')
    script = (Path(__file__).parents[1] / 'workers' / name).read_text()
    code = f'const wantExpansion={str(expansion).lower()};\n' + DOM + '\n' + setup
    code += '\nconst result=' + script + '\nconsole.log(JSON.stringify({result,rootClicks}));'
    process = subprocess.run([node, '-e', code], capture_output=True, text=True, timeout=5, check=True)
    return json.loads(process.stdout)


def test_x_projection_uses_author_boundary_without_reading_comments():
    result = run_projection('browser_scope_projection.js')['result']
    assert result['status'] == 'captured'
    assert [post['post_id'] for post in result['data']['posts']] == ['111']
    assert result['display_observation']['boundary_observed'] is True
    assert result['display_observation']['loading'] is False


def test_x_projection_stops_at_explicit_unrelated_author_reply_before_text_access():
    setup = r"""
entries.splice(1,0,article('author','444',true));
entries[1].getAttribute=name=>name==='data-reply-to-id'?'999':null;
"""
    result=run_projection('browser_scope_projection.js',setup=setup)['result']
    assert [post['post_id'] for post in result['data']['posts']]==['111']
    assert result['display_observation']['ambiguous_relationship'] is True


def test_x_projection_preserves_explicit_author_reply_parent_id():
    setup = r"""
entries.splice(1,0,article('author','444'));
entries[1].getAttribute=name=>name==='data-in-reply-to-status-id'?'111':null;
"""
    result=run_projection('browser_scope_projection.js',setup=setup)['result']
    assert [post['post_id'] for post in result['data']['posts']]==['111','444']
    assert result['data']['posts'][1]['reply_to_id']=='111'


def test_x_expansion_only_clicks_the_requested_main_post():
    output = run_projection('browser_expand.js', expansion=True)
    assert output['result']['expanded'] is True
    assert output['rootClicks'] == 1


def test_x_quote_role_wrapper_with_video_permalink_keeps_original_identity():
    setup = r"""
const quoteLink={pathname:'/original/status/444/video/1',href:'https://x.com/original/status/444/video/1'};
const quoteWrapper={querySelector:()=>({}),querySelectorAll:selector=>selector==='a[href]'?[quoteLink]:[]};
const originalQuery=entries[0].querySelectorAll;
entries[0].querySelectorAll=selector=>selector==='[role="link"]'?[quoteWrapper]:originalQuery(selector);
"""
    result = run_projection('browser_scope_projection.js', setup=setup)['result']
    assert result['data']['posts'][0]['quote_id'] == '444'
    assert result['quote_urls'] == {'444': 'https://x.com/original/status/444'}


def test_middle_thread_includes_explicit_same_author_ancestors():
    setup=r'''
entries.splice(1,0,article('author','444'));
entries[1].getAttribute=name=>name==='data-in-reply-to-status-id'?'111':null;
location.pathname='/author/status/444';location.href='https://x.com/author/status/444';
'''
    data=run_projection('browser_scope_projection.js',setup=setup)['result']
    assert [p['post_id'] for p in data['data']['posts']]==['111','444']
    assert data['display_observation']['start_observed']


def test_adjacent_author_posts_without_a_reply_edge_are_not_read():
    setup=r'''
entries.splice(1,0,article('author','444',true));
'''
    data=run_projection('browser_scope_projection.js',setup=setup)['result']
    assert [p['post_id'] for p in data['data']['posts']]==['111']
    assert data['display_observation']['ambiguous_relationship']
