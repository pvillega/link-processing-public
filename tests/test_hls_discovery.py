"""Only observed manifests matching an original player's thumbnail qualify."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from link_processing.collect.chrome_mediator import BrowserSettings, ExistingChromeMediator
from link_processing.collect.egress import ReadGrant
from test_x_stories import FixtureDispatcher, FixturePacing


HLS_DOM = r"""
const resourceNames=[
  'https://video.twimg.com/ext_tw_video/222/pu/pl/other.m3u8?token=OTHER_PRIVATE',
  'https://video.twimg.com/ext_tw_video/111/pu/pl/main.m3u8?token=PRIVATE_SIGNATURE',
  'https://video.twimg.com/ext_tw_video/111/pu/vid/segment.mp4',
  'https://evil.example/ext_tw_video/111/pu/pl/main.m3u8'];
globalThis.performance={getEntriesByType:type=>resourceNames.map(name=>({name}))};
const video={poster:'https://pbs.twimg.com/ext_tw_video_thumb/111/pu/img/frame.jpg',currentSrc:'blob:https://x.com/video',textTracks:[],duration:60,seekable:{length:0},querySelectorAll:()=>[],closest:()=>null};
let videos=[video];
const link={pathname:'/author/status/444',href:'https://x.com/author/status/444',querySelector:s=>s==='time'?{getAttribute:()=> '2026-01-01T00:00:00Z'}:null};
const root={querySelectorAll:s=>s==='a[href]'?[link]:s==='video'?videos:[],querySelector:()=>null};
globalThis.location={hostname:'x.com',pathname:'/author/status/444',href:'https://x.com/author/status/444'};
globalThis.window={scrollY:0,innerHeight:600};
globalThis.document={readyState:'complete',title:'Original media fixture',documentElement:{scrollHeight:600},querySelectorAll:()=>[root],querySelector:()=>null};
"""


def run_discovery(setup=''):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is required for browser projection fixtures')
    script = (Path(__file__).parents[1] / 'workers' / 'browser_scope_projection.js').read_text()
    process = subprocess.run([node, '-e', HLS_DOM + '\n' + setup + '\nconst result=' + script + '\nconsole.log(JSON.stringify(result));'], capture_output=True, text=True, timeout=5)
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


def test_hls_discovery_matches_only_observed_original_video_identity():
    value = run_discovery()
    assert value['private_video_playlists'] == [{
        'post_id': '444', 'video_index': 0, 'media_kind': 'ext_tw_video', 'media_id': '111',
        'url': 'https://video.twimg.com/ext_tw_video/111/pu/pl/main.m3u8?token=PRIVATE_SIGNATURE',
        'association': 'poster', 'observation': 'resource-timing'}]
    assert 'PRIVATE_SIGNATURE' not in json.dumps(value['data'])
    assert 'OTHER_PRIVATE' not in json.dumps(value)


def test_hls_discovery_requires_identity_even_when_current_source_is_manifest():
    value = run_discovery("video.poster='';video.currentSrc=resourceNames[1];")
    assert value['private_video_playlists'] == []


def test_hls_discovery_requires_exact_https_thumb_and_manifest_hosts():
    assert run_discovery("video.poster='https://pbs.twimg.com.evil.example/ext_tw_video_thumb/111/pu/img/frame.jpg';")['private_video_playlists'] == []
    assert run_discovery("video.poster='http://pbs.twimg.com/ext_tw_video_thumb/111/pu/img/frame.jpg';")['private_video_playlists'] == []
    value = run_discovery("resourceNames.splice(0,resourceNames.length,'https://video.twimg.com.evil.example/ext_tw_video/111/pl/main.m3u8');")
    assert value['private_video_playlists'] == []


def test_hls_discovery_can_match_amplify_identity_and_prefers_current_source():
    setup = "video.poster='https://pbs.twimg.com/amplify_video_thumb/333/img/frame.jpg';video.currentSrc='https://video.twimg.com/amplify_video/333/pl/main.m3u8';resourceNames.push(video.currentSrc);"
    value = run_discovery(setup)
    assert len(value['private_video_playlists']) == 1
    candidate = value['private_video_playlists'][0]
    assert candidate['media_kind'] == 'amplify_video' and candidate['media_id'] == '333'
    assert candidate['observation'] == 'current-src'


def test_hls_discovery_player_thumbnail_fallback_requires_unique_identity():
    setup = "video.poster='';const player={querySelectorAll:()=>[{currentSrc:'https://pbs.twimg.com/ext_tw_video_thumb/111/pu/img/frame.jpg'}]};video.closest=()=>player;"
    value = run_discovery(setup)
    assert value['private_video_playlists'][0]['association'] == 'player-thumbnail'
    setup += "player.querySelectorAll=()=>[{currentSrc:'https://pbs.twimg.com/ext_tw_video_thumb/111/pu/img/frame.jpg'},{currentSrc:'https://pbs.twimg.com/ext_tw_video_thumb/222/pu/img/frame.jpg'}];"
    assert run_discovery(setup)['private_video_playlists'] == []


def test_hls_discovery_never_assigns_quoted_video_to_commentary():
    setup = r"""
const quoteVideo={...video,poster:'https://pbs.twimg.com/ext_tw_video_thumb/222/pu/img/frame.jpg'};
videos.push(quoteVideo);
const quoted={contains:item=>item===quoteVideo,querySelectorAll:()=>[]};
root.querySelector=selector=>selector==='[data-testid="quoteTweet"]'?quoted:null;
"""
    value = run_discovery(setup)
    assert len(value['data']['posts'][0]['videos']) == 1
    assert [candidate['media_id'] for candidate in value['private_video_playlists']] == ['111']


def test_hls_discovery_excludes_video_only_role_link_quote_card():
    setup = r"""
const quoteVideo={...video,poster:'https://pbs.twimg.com/ext_tw_video_thumb/222/pu/img/frame.jpg'};
videos.push(quoteVideo);
const quoteLink={pathname:'/original/status/999',href:'https://x.com/original/status/999'};
const quoted={contains:item=>item===quoteVideo,querySelector:selector=>selector==='video'?quoteVideo:null,querySelectorAll:selector=>selector==='a[href]'?[quoteLink]:[]};
root.querySelectorAll=selector=>selector==='a[href]'?[link]:selector==='video'?videos:selector==='[role="link"]'?[quoted]:[];
"""
    value = run_discovery(setup)
    post = value['data']['posts'][0]
    assert post['quote_id'] == '999' and len(post['videos']) == 1
    assert [candidate['media_id'] for candidate in value['private_video_playlists']] == ['111']


def test_hls_discovery_is_bounded_per_original_video():
    setup = "resourceNames.splice(0,resourceNames.length,...Array.from({length:30},(_,i)=>`https://video.twimg.com/ext_tw_video/111/pu/pl/${i}.m3u8`));"
    assert len(run_discovery(setup)['private_video_playlists']) == 8


def mediator(tmp_path):
    return ExistingChromeMediator(BrowserSettings('ws://127.0.0.1:9222/devtools/browser/FIXTURE'), FixturePacing(), FixtureDispatcher(tmp_path), resolver=lambda _: ('8.8.8.8',))


def test_private_manifest_urls_are_removed_before_scope_observation_returns(tmp_path):
    collector = mediator(tmp_path)
    collector._operation = lambda *args, **kwargs: {'result': run_discovery()}
    value = collector._scope_observation('x')
    assert 'private_video_playlists' not in value and 'PRIVATE_SIGNATURE' not in json.dumps(value)
    assert collector._caption_playlist_candidates[('444', 0)][0]['url'].endswith('token=PRIVATE_SIGNATURE')


def test_private_manifest_registry_revalidates_identity_target_and_observed_video(tmp_path):
    collector = mediator(tmp_path)
    base = run_discovery()
    candidate = base['private_video_playlists'][0]
    forged = [dict(candidate, media_id='222'), dict(candidate, video_index=1),
              dict(candidate, url='https://evil.example/ext_tw_video/111/pl/main.m3u8'),
              dict(candidate, media_kind='other'), dict(candidate, association='model-guessed')]
    base['private_video_playlists'] = forged
    collector._register_caption_playlists(base)
    assert collector._caption_playlist_candidates == {}
    assert 'private_video_playlists' not in base


def test_private_manifest_registry_augments_snapshots_and_resets_next_capture(tmp_path):
    collector = mediator(tmp_path)
    collector._register_caption_playlists(run_discovery())
    collector._register_caption_playlists(run_discovery())
    assert len(collector._caption_playlist_candidates[('444', 0)]) == 1
    blank = run_discovery("video.poster='';")
    def operation(args, **kwargs):
        if kwargs.get('stdin')==collector.location_projection:
            return {'result':{'schema_version':1,'url':'https://x.com/author/status/444'}}
        if kwargs.get('stdin') == collector.expansion:
            return {'result': {'expanded': False}}
        if args == ['eval', '--stdin']:
            return {'result': deepcopy(blank)}
        return {}
    collector._operation = operation
    collector.capture(ReadGrant('https://x.com/author/status/444'))
    assert collector._caption_playlist_candidates == {}
    assert 'PRIVATE_SIGNATURE' not in json.dumps(collector.dispatcher.observations)


def test_private_video_identity_is_available_when_performance_entries_are_empty(tmp_path):
    collector = mediator(tmp_path)
    value = run_discovery('resourceNames.length=0;')
    assert value['private_video_playlists'] == []
    assert value['private_video_identities'] == [{'post_id': '444', 'video_index': 0,
                                                'media_kind': 'ext_tw_video', 'media_id': '111', 'association': 'poster'}]
    collector._register_caption_playlists(value)
    assert 'private_video_identities' not in value
    assert collector._caption_video_identities[('444', 0)]['media_id'] == '111'


def test_network_manifest_discovery_uses_only_current_capture_gets_for_observed_video(tmp_path):
    collector = mediator(tmp_path)
    value = run_discovery('resourceNames.length=0;')
    collector._register_caption_playlists(value)
    now = int(time.time() * 1000)
    collector._caption_request_started_ms = now - 1000
    base = {'url': 'https://video.twimg.com/ext_tw_video/111/pu/pl/main.m3u8?token=PRIVATE_SIGNATURE',
            'timestamp': now, 'method': 'GET', 'status': 200, 'headers': {'Cookie': 'NEVER_RETAIN_COOKIE'},
            'responseHeaders': {'Authorization': 'NEVER_RETAIN_AUTH'}, 'postData': 'NEVER_RETAIN_BODY'}
    records = [dict(base, timestamp=now - 1001), dict(base, timestamp=now + 100000), dict(base, method='POST'),
               dict(base, status=403), dict(base, url='https://video.twimg.com/ext_tw_video/222/pl/main.m3u8'), base]
    calls = []
    def operation(args, **kwargs):
        calls.append(args); return {'requests': records}
    collector._operation = operation
    collector._register_network_caption_playlists(value['data'])
    assert calls == [['network', 'requests', '--filter', '.m3u8']]
    saved = collector._caption_playlist_candidates[('444', 0)]
    assert len(saved) == 1 and saved[0]['observation'] == 'network-request'
    assert saved[0]['url'].endswith('token=PRIVATE_SIGNATURE')
    assert 'NEVER_RETAIN' not in json.dumps(saved) and 'PRIVATE_SIGNATURE' not in json.dumps(value)


def test_conflicting_snapshot_video_identities_deny_network_log_assignment(tmp_path):
    collector = mediator(tmp_path)
    value = run_discovery('resourceNames.length=0;')
    collector._register_caption_playlists(value)
    changed = run_discovery("resourceNames.length=0;video.poster='https://pbs.twimg.com/ext_tw_video_thumb/222/pu/img/frame.jpg';")
    collector._register_caption_playlists(changed)
    collector._caption_request_started_ms = int(time.time() * 1000) - 1000
    collector._operation = lambda *args, **kwargs: pytest.fail('Conflicting player identities must not read request logs')
    collector._register_network_caption_playlists(value['data'])
    assert collector._caption_playlist_candidates == {} and collector._caption_video_identities[('444', 0)] is None


def test_conflicting_video_snapshots_clear_existing_manifests_and_deny_future_candidates(tmp_path):
    collector = mediator(tmp_path)
    first = run_discovery()
    collector._register_caption_playlists(first)
    assert collector._caption_playlist_candidates[('444', 0)][0]['media_id'] == '111'
    second = run_discovery("video.poster='https://pbs.twimg.com/ext_tw_video_thumb/222/pu/img/frame.jpg';")
    assert second['private_video_playlists'][0]['media_id'] == '222'
    collector._register_caption_playlists(second)
    assert collector._caption_video_identities[('444', 0)] is None
    assert ('444', 0) not in collector._caption_playlist_candidates
    collector._register_caption_playlists(run_discovery())
    collector._register_caption_playlists(run_discovery("video.poster='https://pbs.twimg.com/ext_tw_video_thumb/222/pu/img/frame.jpg';"))
    assert collector._caption_video_identities[('444', 0)] is None
    assert ('444', 0) not in collector._caption_playlist_candidates


def test_manifest_candidate_must_match_confirmed_identity_without_affecting_valid_candidates(tmp_path):
    collector = mediator(tmp_path)
    value = run_discovery()
    candidate = value['private_video_playlists'][0]
    value['private_video_playlists'].insert(0, dict(candidate, media_id='222', url='https://video.twimg.com/ext_tw_video/222/pu/pl/other.m3u8'))
    collector._register_caption_playlists(value)
    saved = collector._caption_playlist_candidates[('444', 0)]
    assert len(saved) == 1 and saved[0]['media_id'] == '111'
    assert collector._caption_video_identities[('444', 0)]['media_id'] == '111'


def test_manifest_without_confirmed_video_identity_is_never_registered(tmp_path):
    collector = mediator(tmp_path)
    value = run_discovery()
    value['private_video_identities'] = []
    collector._register_caption_playlists(value)
    assert collector._caption_playlist_candidates == {}


def test_caption_request_tracking_is_enabled_before_navigation_and_urls_stay_private(tmp_path):
    collector = mediator(tmp_path)
    captured = []
    collector.captions_collector = type('CaptionsCollector', (), {'capture': lambda self, candidates: captured.extend(candidates) or {'schema_version': 1, 'status': 'unavailable'}})()
    calls = []
    def operation(args, **kwargs):
        calls.append(args)
        if args == ['eval', '--stdin']:
            if kwargs['stdin']==collector.location_projection:
                return {'result':{'schema_version':1,'url':'https://x.com/author/status/444'}}
            if kwargs['stdin'] == collector.expansion:
                return {'result': {'expanded': False}}
            return {'result': run_discovery('resourceNames.length=0;')}
        if args == ['network', 'requests', '--filter', '.m3u8']:
            return {'requests': [{'url': 'https://video.twimg.com/ext_tw_video/111/pu/pl/main.m3u8?token=PRIVATE_SIGNATURE',
                                 'timestamp': int(time.time()*1000), 'method': 'GET', 'status': 200,
                                 'headers': {'Cookie': 'NEVER_RETAIN_COOKIE'}}]}
        return {}
    collector._operation = operation
    collector.capture(ReadGrant('https://x.com/author/status/444'))
    assert calls[0][-1] == 'about:blank'
    assert calls[1:4] == [['network', 'requests', '--filter', '.m3u8'], ['network', 'requests', '--clear'],
                          ['open', 'https://x.com/author/status/444']]
    assert len(captured) == 1 and captured[0]['observation'] == 'network-request'
    assert 'PRIVATE_SIGNATURE' not in json.dumps(collector.dispatcher.observations)


@pytest.mark.parametrize('identity_mode,expected', [
    ('missing', 'caption-video-identity-unavailable'),
    ('conflict', 'caption-video-identity-conflict'),
    ('observed', 'caption-playlist-not-observed'),
])
def test_missing_caption_candidates_have_fixed_distinct_diagnostics(tmp_path, identity_mode, expected):
    collector = mediator(tmp_path)
    collector.captions_collector = type('CaptionsCollector', (), {
        'capture': lambda self, candidates: pytest.fail('Absent candidates must not guess a request URL')})()
    setup = 'resourceNames.length=0;'
    if identity_mode == 'missing':
        setup += "video.poster='';"
    observations = 0
    def operation(args, **kwargs):
        nonlocal observations
        if args == ['eval', '--stdin']:
            if kwargs['stdin']==collector.location_projection:
                return {'result':{'schema_version':1,'url':'https://x.com/author/status/444'}}
            if kwargs['stdin'] == collector.expansion:
                return {'result': {'expanded': False}}
            observations += 1
            current_setup = setup
            if identity_mode == 'conflict' and observations > 1:
                current_setup += "video.poster='https://pbs.twimg.com/ext_tw_video_thumb/222/pu/img/frame.jpg';"
            return {'result': run_discovery(current_setup)}
        if args == ['network', 'requests', '--filter', '.m3u8']:
            return {'requests': []}
        return {}
    collector._operation = operation
    collector.capture(ReadGrant('https://x.com/author/status/444'))
    scope = collector.dispatcher.observations[-1]
    video = scope['posts'][0]['videos'][0]
    assert video['hls_captions'] == {'status': 'unavailable', 'limitation': expected}
    assert 'PRIVATE_SIGNATURE' not in json.dumps(scope)
