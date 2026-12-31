"""Story selection reads Top post identities; source bodies stay separate."""
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from link_processing.collect.adapters import AdapterError
from link_processing.collect.chrome_mediator import BrowserSettings, ExistingChromeMediator
from link_processing.collect.egress import ReadGrant


STORY_DOM = r"""
let tabClicks=0,summaryClicks=0;
const summary={innerText:'Exact story heading.\n\nExact story summary, without rewriting.',
  querySelectorAll:selector=>[],querySelector:selector=>wantExpansion?more:null};
const more={closest:()=>null,getAttribute:()=>null,click:()=>summaryClicks++};
const top={textContent:'Top',getAttribute:name=>name==='aria-selected'?(topSelected?'true':'false'):null,
  closest:()=>null,click:()=>{tabClicks++;topSelected=true;}};
const latest={textContent:'Latest',getAttribute:name=>name==='aria-selected'?'false':null};
const tablist={querySelectorAll:()=>[top,latest]};
function storyPost(id) {
  const permalink={pathname:`/author${id}/status/${id}/video/1`,href:`https://x.com/author${id}/status/${id}/video/1`,querySelector:s=>s==='time'?{}:null};
  return {querySelectorAll:s=>s==='a[href]'?[permalink]:[],
    querySelector:()=>{throw Error('Story projection read a post body');}};
}
let entries=['111','111','222','333','444','555'].map(storyPost);
let hasSummary=true;
const primary={querySelectorAll:s=>s==='article[data-testid="tweet"], h2'?entries:[],querySelector:s=>{
  if(s==='[role="tablist"]')return tablist;
  if(s.includes('storySummary'))return hasSummary?summary:null;
  if(s.includes('storyTitle'))return {innerText:'Publisher story title'};
  return null;
}};
globalThis.location={hostname:'x.com',pathname:'/i/trending/999',href:'https://x.com/i/trending/999'};
globalThis.window={scrollY:0,innerHeight:600};
globalThis.document={readyState:'complete',title:'Story title / X',documentElement:{scrollHeight:2000},
  querySelector:s=>s==='[data-testid="primaryColumn"]'?primary:null};
"""


def run_story_projection(name, *, expansion=False, top_selected=True, setup=''):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is required for browser projection fixtures')
    script = (Path(__file__).parents[1] / 'workers' / name).read_text()
    code = f'const wantExpansion={str(expansion).lower()};let topSelected={str(top_selected).lower()};\n'
    code += STORY_DOM + '\n' + setup
    code += '\nconst result=' + script + '\nconsole.log(JSON.stringify({result,tabClicks,summaryClicks}));'
    process = subprocess.run([node, '-e', code], capture_output=True, text=True, timeout=5, check=True)
    return json.loads(process.stdout)


def test_story_projection_preserves_summary_and_first_four_distinct_top_identities():
    value = run_story_projection('browser_scope_projection.js')['result']
    assert value['status'] == 'captured'
    assert value['data']['platform'] == 'x-story'
    assert value['data']['summary'] == 'Exact story heading.\n\nExact story summary, without rewriting.'
    assert value['data']['title'] == 'Publisher story title'
    assert [p['post_id'] for p in value['data']['top_posts']] == ['111', '222', '333', '444']
    assert [p['rank'] for p in value['data']['top_posts']] == [1, 2, 3, 4]
    assert value['data']['top_posts'][0]['url'] == 'https://x.com/author111/status/111'
    assert all('text' not in item for item in value['data']['top_posts'])
    assert value['data']['observation']['selection_complete'] is True


def test_story_projection_requires_known_summary_and_verified_top_tab():
    assert run_story_projection('browser_scope_projection.js', setup='hasSummary=false;')['result']['status'] == 'story-summary-unavailable'
    assert run_story_projection('browser_scope_projection.js', top_selected=False)['result']['status'] == 'story-top-scope-unverified'


def test_story_projection_does_not_claim_two_posts_as_complete():
    value = run_story_projection('browser_scope_projection.js', setup="entries=['111','222'].map(storyPost);")['result']
    assert value['data']['observation']['selection_complete'] is False
    assert value['data']['observation']['observed_posts'] == 2


def test_story_projection_accepts_three_only_with_observed_end():
    value = run_story_projection('browser_scope_projection.js', setup="entries=['111','222','333'].map(storyPost);document.documentElement.scrollHeight=600;")['result']
    assert value['data']['observation']['selection_complete'] is True


LIVE_HEADER = r"""
hasSummary=false;
const headerTitle={textContent:'Exact live story title'};
const regionTitle={textContent:'Exact live story title'};
const region={querySelector:s=>s===':scope > h1'?regionTitle:null,
  querySelectorAll:s=>s==='article[data-testid="tweet"], h2'?entries:[]};
const summaryPart={innerText:'Exact live publisher summary.',querySelector:s=>s==='div > span'?{}:null,querySelectorAll:()=>[]};
const noticePart={textContent:'Publisher notice, captured without changing its words.'};
const timestamp={getAttribute:name=>name==='datetime'?'2026-10-12T00:00:00Z':null};
const headerParts=[{querySelector:s=>s==='span'?headerTitle:null},{querySelector:s=>s==='time'?timestamp:null},summaryPart,noticePart];
const header={localName:'div',children:headerParts,querySelector:()=>null,previousElementSibling:null};
const spacer={localName:'div',children:[],previousElementSibling:header};
const nav={localName:'nav',querySelectorAll:()=>[top,latest],previousElementSibling:spacer};
primary.querySelector=s=>s==='nav'?nav:s==='section[role="region"]'?region:null;
"""


def test_story_live_header_shape_is_anchored_to_region_title_and_top_navigation():
    value = run_story_projection('browser_scope_projection.js', setup=LIVE_HEADER)['result']
    assert value['status'] == 'captured'
    assert value['data']['title'] == 'Exact live story title'
    assert value['data']['summary'] == 'Exact live publisher summary.'
    assert value['data']['source_notice'] == 'Publisher notice, captured without changing its words.'
    assert value['data']['published_at'] == '2026-10-12T00:00:00Z'
    value = run_story_projection('browser_scope_projection.js', setup=LIVE_HEADER + "\nregionTitle.textContent='Different timeline';")['result']
    assert value['status'] == 'story-summary-unavailable'


def test_story_header_uses_navigation_ancestor_when_tablist_is_nested():
    setup = LIVE_HEADER + r"""
const nestedTabs={localName:'div',querySelectorAll:()=>[top,latest],closest:s=>s==='nav'?nav:null};
primary.querySelector=s=>s==='[role="tablist"]'?nestedTabs:s==='nav'?nav:s==='section[role="region"]'?region:null;
"""
    value = run_story_projection('browser_scope_projection.js', setup=setup)['result']
    assert value['status'] == 'captured'
    assert value['data']['summary'] == 'Exact live publisher summary.'
    assert value['data']['source_notice'] == 'Publisher notice, captured without changing its words.'


def test_story_projection_stops_before_recommendation_heading():
    setup = LIVE_HEADER + "\nentries=[storyPost('111'),storyPost('222'),storyPost('333'),{localName:'h2'},storyPost('444')];"
    value = run_story_projection('browser_scope_projection.js', setup=setup)['result']
    assert [p['post_id'] for p in value['data']['top_posts']] == ['111', '222', '333']
    assert value['data']['observation']['selection_complete'] is False


def test_story_expansion_only_switches_top_or_expands_summary():
    value = run_story_projection('browser_expand.js', top_selected=False)
    assert value['result'] == {'schema_version': 1, 'expanded': True, 'control': 'story-top-tab'}
    assert value['tabClicks'] == 1 and value['summaryClicks'] == 0
    value = run_story_projection('browser_expand.js', expansion=True)
    assert value['result'] == {'schema_version': 1, 'expanded': True, 'control': 'story-summary'}
    assert value['summaryClicks'] == 1 and value['tabClicks'] == 0


def test_story_expansion_rejects_form_or_navigation_controls():
    value = run_story_projection('browser_expand.js', top_selected=False, setup="top.getAttribute=name=>name==='href'?'/i/trending/999/unsafe':name==='aria-selected'?'false':null;")
    assert value['result']['expanded'] is False and value['tabClicks'] == 0


class FixturePacing:
    def __init__(self):
        self.challenges = []

    @contextmanager
    def operation(self, *args):
        feedback = type('Feedback', (), {'challenge': False})()
        try:
            yield feedback
        finally:
            self.challenges.append(feedback.challenge)


class FixtureDispatcher:
    def __init__(self, tmp_path):
        self.quarantine = tmp_path
        self.observations = []

    def scope(self, data):
        self.observations.append(deepcopy(data))
        return 'private-worker'


def story_envelope(count=4, *, selected=True):
    posts = [{'post_id': str(i), 'author_id': f'author{i}', 'url': f'https://x.com/author{i}/status/{i}', 'rank': i}
             for i in range(1, count + 1)]
    return {'schema_version': 1, 'status': 'captured', 'mode': 'scope',
            'display_observation': {'post_ids': [p['post_id'] for p in posts], 'loading': False, 'viewport_at_end': False},
            'data': {'platform': 'x-story', 'url': 'https://x.com/i/trending/999', 'title': 'Original publisher title',
                     'story_id': '999', 'summary': 'Exact original publisher summary.', 'top_posts': posts,
                     'references': [], 'hidden': [], 'observation': {'response_complete': True, 'summary_expanded': True,
                     'top_tab_verified': True, 'selection_complete': selected, 'selection_limit': 4, 'observed_posts': count}}}


def test_story_mediator_keeps_post_reads_separate_and_never_follows_selected_urls(tmp_path):
    dispatcher = FixtureDispatcher(tmp_path)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), FixturePacing(), dispatcher, resolver=lambda _: ('8.8.8.8',))
    calls = []
    def operation(args, **kwargs):
        calls.append((args, kwargs.get('stdin')))
        if kwargs.get('stdin') == mediator.location_projection:
            return {'result': {'schema_version':1,'url': 'https://x.com/i/trending/999'}}
        if kwargs.get('stdin') == mediator.expansion:
            return {'result': {'expanded': False}}
        if kwargs.get('stdin') == mediator.scrolling:
            raise AssertionError('Complete four-post story must not scroll')
        if args == ['eval', '--stdin']:
            return {'result': story_envelope()}
        return {}
    mediator._operation = operation
    handle = mediator.capture(ReadGrant('https://x.com/i/trending/999'))
    assert handle.worker_result == 'private-worker'
    assert handle.visited_urls == ('https://x.com/i/trending/999',)
    assert dispatcher.observations[0]['observation']['selection_complete'] is True
    assert all(args[1] == 'https://x.com/i/trending/999' for args, _ in calls if args[0] == 'open')


def test_story_mediator_scrolling_is_finite_and_requires_same_selected_ids(tmp_path):
    dispatcher = FixtureDispatcher(tmp_path)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), FixturePacing(), dispatcher, resolver=lambda _: ('8.8.8.8',))
    projections = [story_envelope(2, selected=False), story_envelope(4), story_envelope(4)]
    scrolls = []
    def operation(args, **kwargs):
        if kwargs.get('stdin') == mediator.location_projection:
            return {'result': {'schema_version':1,'url': 'https://x.com/i/trending/999'}}
        if kwargs.get('stdin') == mediator.expansion:
            return {'result': {'expanded': False}}
        if kwargs.get('stdin') == mediator.scrolling:
            scrolls.append(1); return {'result': {'scrolled': True}}
        if args == ['eval', '--stdin']:
            return {'result': projections.pop(0)}
        return {}
    mediator._operation = operation
    mediator.capture(ReadGrant('https://x.com/i/trending/999'))
    assert len(scrolls) == 1
    assert dispatcher.observations[0]['observation']['selection_complete'] is True


def test_story_mediator_preserves_earliest_rank_when_virtualized_posts_leave_dom(tmp_path):
    dispatcher = FixtureDispatcher(tmp_path)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), FixturePacing(), dispatcher, resolver=lambda _: ('8.8.8.8',))
    later = story_envelope(4)
    later['data']['top_posts'] = [dict(p, post_id=str(i), author_id=f'author{i}', url=f'https://x.com/author{i}/status/{i}')
                                for p, i in zip(later['data']['top_posts'], [3, 4, 5, 6])]
    later['display_observation']['post_ids'] = ['3', '4', '5', '6']
    projections = [story_envelope(2, selected=False), deepcopy(later), deepcopy(later)]
    def operation(args, **kwargs):
        if kwargs.get('stdin') == mediator.location_projection:
            return {'result': {'schema_version':1,'url': 'https://x.com/i/trending/999'}}
        if kwargs.get('stdin') == mediator.expansion:
            return {'result': {'expanded': False}}
        if kwargs.get('stdin') == mediator.scrolling:
            return {'result': {'scrolled': True}}
        if args == ['eval', '--stdin']:
            return {'result': projections.pop(0)}
        return {}
    mediator._operation = operation
    mediator.capture(ReadGrant('https://x.com/i/trending/999'))
    assert [p['post_id'] for p in dispatcher.observations[0]['top_posts']] == ['1', '2', '3', '4']
    assert [p['rank'] for p in dispatcher.observations[0]['top_posts']] == [1, 2, 3, 4]
    assert dispatcher.observations[0]['observation']['selection_complete'] is True


def test_caption_stability_requires_exact_passive_track_snapshot():
    track = {'kind': 'subtitles', 'label': 'English', 'language': 'en', 'complete': True,
             'cues': [{'text': 'Exact spoken fixture.', 'start_seconds': 0, 'end_seconds': 3}],
             'observation': {'stable_cues_observed': False, 'resource_loaded': True, 'duration_seconds': 3,
                             'earliest_available_seconds': 0}}
    previous = {'posts': [{'post_id': '111', 'videos': [{'video_index': 0, 'tracks': [deepcopy(track)]}]}]}
    current = deepcopy(previous)
    ExistingChromeMediator._stable_caption_observation(current, previous)
    assert current['posts'][0]['videos'][0]['tracks'][0]['observation']['stable_cues_observed'] is True
    current = deepcopy(previous)
    current['posts'][0]['videos'][0]['tracks'][0]['cues'][0]['end_seconds'] = 4
    ExistingChromeMediator._stable_caption_observation(current, previous)
    assert current['posts'][0]['videos'][0]['tracks'][0]['observation']['stable_cues_observed'] is False


def test_native_video_projection_preserves_cues_and_never_exposes_resource_urls():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is required for browser projection fixtures')
    script = (Path(__file__).parents[1] / 'workers' / 'browser_scope_projection.js').read_text()
    setup = r"""
const track={kind:'subtitles',label:'English',language:'en',cues:[{text:'Exact spoken caption.',startTime:0,endTime:3}]};
const video={textTracks:[track],duration:3,seekable:{length:1,start:()=>0},currentSrc:'https://example.org/video?signature=SECRET',querySelectorAll:s=>s==='track'?[{track,readyState:2,src:'https://example.org/captions?signature=SECRET'}]:[]};
const link={pathname:'/author/status/111',href:'https://x.com/author/status/111',querySelector:s=>s==='time'?{getAttribute:()=> '2026-01-01T00:00:00Z'}:null};
const root={querySelectorAll:s=>s==='a[href]'?[link]:s==='video'?[video]:[],querySelector:()=>null};
globalThis.location={hostname:'x.com',pathname:'/author/status/111',href:'https://x.com/author/status/111'};
globalThis.window={scrollY:0,innerHeight:600};
globalThis.document={readyState:'complete',title:'Video-only fixture',documentElement:{scrollHeight:600},querySelectorAll:()=>[root],querySelector:()=>null};
"""
    process = subprocess.run([node, '-e', setup + '\nconst result=' + script + '\nconsole.log(JSON.stringify(result));'], capture_output=True, text=True, timeout=5, check=True)
    value = json.loads(process.stdout)
    assert value['status'] == 'captured'
    post = value['data']['posts'][0]
    assert post['text'] == '' and post['references'] == [] and post['hidden'] == []
    assert post['videos'][0]['tracks'][0]['cues'][0] == {'text': 'Exact spoken caption.', 'start_seconds': 0, 'end_seconds': 3}
    assert post['videos'][0]['tracks'][0]['observation']['resource_loaded'] is True
    assert 'SECRET' not in process.stdout and 'currentSrc' not in process.stdout


def test_fixed_native_caption_projection_has_no_fetch_playback_or_profile_access():
    script = (Path(__file__).parents[1] / 'workers' / 'browser_scope_projection.js').read_text()
    assert 'fetch(' not in script and 'XMLHttpRequest' not in script
    assert '.play(' not in script and '.pause(' not in script and 'currentTime=' not in script
    assert 'document.cookie' not in script and 'localStorage' not in script and 'track.src' not in script


def test_story_mediator_limits_scroll_attempts_when_feed_stays_incomplete(tmp_path):
    dispatcher = FixtureDispatcher(tmp_path)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), FixturePacing(), dispatcher, resolver=lambda _: ('8.8.8.8',))
    scrolls = []
    def operation(args, **kwargs):
        if kwargs.get('stdin') == mediator.location_projection:
            return {'result': {'schema_version':1,'url': 'https://x.com/i/trending/999'}}
        if kwargs.get('stdin') == mediator.expansion:
            return {'result': {'expanded': False}}
        if kwargs.get('stdin') == mediator.scrolling:
            scrolls.append(1); return {'result': {'scrolled': True}}
        if args == ['eval', '--stdin']:
            return {'result': story_envelope(2, selected=False)}
        return {}
    mediator._operation = operation
    mediator.capture(ReadGrant('https://x.com/i/trending/999'))
    assert len(scrolls) == 3
    assert dispatcher.observations[0]['observation']['selection_complete'] is False


def test_youtube_mediator_requires_stable_exact_visible_transcript(tmp_path):
    dispatcher = FixtureDispatcher(tmp_path)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), FixturePacing(), dispatcher, resolver=lambda _: ('8.8.8.8',))
    def transcript(text='Exact caption text.'):
        return {'schema_version': 1, 'status': 'captured', 'mode': 'scope', 'data': {
            'platform': 'youtube', 'url': 'https://www.youtube.com/watch?v=abcdefghijk',
            'title': 'Original fixture title', 'source_identity': 'abcdefghijk',
            'transcript_source_url': 'https://www.youtube.com/watch?v=abcdefghijk', 'channel': 'Fixture channel',
            'segments': [{'timestamp': '0:00', 'text': text}], 'references': [],
            'observation': {'response_complete': True, 'identity_verified': True, 'end_observed': True, 'observed_segments': 1}}}
    projections = [transcript(), transcript()]
    def operation(args, **kwargs):
        if kwargs.get('stdin') == mediator.location_projection:
            return {'result': {'schema_version':1,'url': 'https://www.youtube.com/watch?v=abcdefghijk'}}
        if kwargs.get('stdin') == mediator.expansion:
            return {'result': {'expanded': False}}
        if args == ['eval', '--stdin']:
            return {'result': projections.pop(0)}
        return {}
    mediator._operation = operation
    mediator.capture(ReadGrant('https://www.youtube.com/watch?v=abcdefghijk'))
    observation = dispatcher.observations[-1]['observation']
    assert observation['end_observed'] is True and observation['stable_transcript_observed'] is True
    assert observation['topology'] == 'displayed-transcript'
    projections = [transcript(), transcript('Changed caption text.')]
    mediator.capture(ReadGrant('https://www.youtube.com/watch?v=abcdefghijk'))
    assert dispatcher.observations[-1]['observation']['end_observed'] is False


def test_browser_passive_readiness_retries_are_fixed_and_bounded(tmp_path):
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), FixturePacing(), FixtureDispatcher(tmp_path), resolver=lambda _: ('8.8.8.8',))
    statuses = ['story-summary-unavailable', 'story-top-scope-unverified', 'captured']
    calls = []
    def operation(args, **kwargs):
        calls.append((args, kwargs))
        status = statuses.pop(0)
        return {'result': story_envelope() if status == 'captured' else {'schema_version': 1, 'status': status}}
    mediator._operation = operation
    assert mediator._scope_observation('x')['status'] == 'captured'
    assert len(calls) == 3 and all(args == ['eval', '--stdin'] and kwargs['stdin'] == mediator.social_projection for args, kwargs in calls)
    calls.clear(); statuses[:] = ['story-summary-unavailable'] * 5
    assert mediator._scope_observation('x')['status'] == 'story-summary-unavailable'
    assert len(calls) == 4 and len(statuses) == 1


def test_first_pass_browser_challenge_stops_before_any_further_source_action(tmp_path):
    pacing = FixturePacing()
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), pacing, FixtureDispatcher(tmp_path), resolver=lambda _: ('8.8.8.8',))
    calls = []
    def operation(args, **kwargs):
        calls.append((args, kwargs))
        return {'result': {'schema_version': 1, 'status': 'bot-challenge'}}
    mediator._operation = operation
    with pytest.raises(AdapterError, match='bot-challenge'):
        mediator._scope_observation('x')
    assert len(calls) == 1 and pacing.challenges == [True]


def test_fixed_scroll_script_refuses_x_post_reply_timelines():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is required for browser projection fixtures')
    script = (Path(__file__).parents[1] / 'workers' / 'browser_scroll.js').read_text()
    setup = "globalThis.location={hostname:'x.com',pathname:'/author/status/111'};globalThis.window={scrollBy:()=>{throw Error('Reply timeline scrolled');}};"
    process = subprocess.run([node, '-e', setup + '\nconst result=' + script + '\nconsole.log(JSON.stringify(result));'], capture_output=True, text=True, timeout=5, check=True)
    assert json.loads(process.stdout) == {'schema_version': 1, 'scrolled': False}


QUOTE_ONLY_DOM = r"""
let quoteClicks=0;
const quoteText={get innerText(){throw Error('Nested quote text attributed to quoting author');},querySelectorAll:()=>[]};
const more={closest:()=>null,getAttribute:()=>null,click:()=>quoteClicks++};
const original={pathname:'/original/status/333',href:'https://x.com/original/status/333',querySelector:()=>null};
const quote={contains:node=>node===quoteText||node===more,querySelector:s=>s.includes('tweetText')?quoteText:null,querySelectorAll:s=>s==='a[href]'?[original]:[]};
const link={pathname:'/quoting/status/111',href:'https://x.com/quoting/status/111',querySelector:s=>s==='time'?{getAttribute:()=> '2026-01-01T00:00:00Z'}:null};
const root={querySelectorAll:s=>s==='a[href]'?[link,original]:s==='[role="link"]'?[quote]:[],querySelector:s=>s.includes('tweetText')?quoteText:s.includes('show-more')?more:null};
globalThis.location={hostname:'x.com',pathname:'/quoting/status/111',href:'https://x.com/quoting/status/111'};
globalThis.window={scrollY:0,innerHeight:600};
globalThis.document={readyState:'complete',title:'Quote-only fixture',documentElement:{scrollHeight:600},querySelectorAll:()=>[root],querySelector:()=>null};
"""


def run_quote_only_projection(name):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is required for browser projection fixtures')
    script = (Path(__file__).parents[1] / 'workers' / name).read_text()
    process = subprocess.run([node, '-e', QUOTE_ONLY_DOM + '\nconst result=' + script + '\nconsole.log(JSON.stringify({result,quoteClicks}));'], capture_output=True, text=True, timeout=5, check=True)
    return json.loads(process.stdout)


def test_quote_only_post_never_reads_original_body_as_quoting_author_content():
    value = run_quote_only_projection('browser_scope_projection.js')['result']
    assert value['status'] == 'captured'
    post = value['data']['posts'][0]
    assert post['author_id'] == 'quoting' and post['post_id'] == '111'
    assert post['text'] == '' and post['references'] == [] and post['hidden'] == []
    assert post['quote_id'] == '333' and post['expanded'] is True and post['end_observed'] is True


def test_expansion_never_clicks_nested_quote_show_more_on_quoting_post():
    value = run_quote_only_projection('browser_expand.js')
    assert value['result']['expanded'] is False and value['quoteClicks'] == 0


def test_browser_batch_budget_is_aggregate_and_resource_budget_resets(tmp_path, monkeypatch):
    dispatcher = FixtureDispatcher(tmp_path)
    mediator = ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE', max_actions=6, max_total_actions=12), FixturePacing(), dispatcher, resolver=lambda _: ('8.8.8.8',))
    calls = []
    def process(argv, input_data, *args):
        calls.append(argv)
        if input_data and input_data.decode() == mediator.location_projection:
            return json.dumps({'data': {'result': {'schema_version':1,'url':'https://x.com/i/trending/999'}}}).encode()
        if input_data and input_data.decode() == mediator.expansion:
            return json.dumps({'data': {'result': {'expanded': False}}}).encode()
        if argv[-2:] == ['eval', '--stdin']:
            return json.dumps({'data': {'result': story_envelope()}}).encode()
        return b'{"data":{}}'
    monkeypatch.setattr('link_processing.collect.chrome_mediator._bounded_browser_process', process)
    monkeypatch.setattr(mediator, '_bridge_preflight', lambda: setattr(mediator, '_bridge_checked', True))
    mediator.capture(ReadGrant('https://x.com/i/trending/999'))
    mediator.capture(ReadGrant('https://x.com/i/trending/999'))
    assert mediator.actions == 6 and mediator.total_actions == 12 and len(calls) == 12
    with pytest.raises(AdapterError, match='browser-batch-action-budget'):
        mediator.capture(ReadGrant('https://x.com/i/trending/999'))
    assert len(calls) == 12
