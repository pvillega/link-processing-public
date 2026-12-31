from dataclasses import replace
from types import SimpleNamespace

import pytest

from link_processing.collect.egress import FetchResult
from link_processing.collect.hls_fetch import CaptionReadGrant, HLSCaptionCollector
from link_processing.collect.hls_captions import dispatch
from link_processing.contracts import canonical_json,sha256_bytes
from link_processing.security.promotion import seal_bytes
from link_processing.collect.scope import project_scope


BASE='https://video.twimg.com/amplify_video/123/'
MASTER='#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="s",NAME="English",LANGUAGE="en",DEFAULT=YES,AUTOSELECT=YES,URI="subs/en.m3u8?token=private"\n#EXT-X-STREAM-INF:BANDWIDTH=1000,SUBTITLES="s"\nvideo.m3u8\n'
PLAYLIST='#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:10,\n0.vtt?token=private\n#EXT-X-ENDLIST\n'
VTT='WEBVTT\n\n00:00:02.000 --> 00:00:03.000\nExact speech with <v Original>markup</v>.\n'
CANDIDATE={'url':BASE+'master.m3u8?token=private','media_kind':'amplify_video','media_id':'123'}


class Dispatcher:
    def __init__(self,path): self.quarantine=path; self.requests=[]
    def dispatch(self,kind,payload):
        assert kind=='hls_captions'; self.requests.append(payload)
        output=seal_bytes(canonical_json(dispatch(payload)),24*1024*1024)
        return SimpleNamespace(ok=True,output=output)


class Broker:
    def __init__(self,pages): self.pages=pages;self.calls=[]
    def fetch(self,grant,path):
        self.calls.append(grant.url)
        parsed=grant.validate_target(grant.url,redirect=False)
        text,kind=self.pages[parsed.url]
        raw=text.encode();path.write_bytes(raw)
        return FetchResult(path,sha256_bytes(raw),len(raw),kind,200,'','',(),(),private_resolved_url=parsed.url)


def collector(tmp_path,*,master=MASTER,playlist=PLAYLIST,vtt=VTT):
    broker=Broker({CANDIDATE['url']:(master,'application/vnd.apple.mpegurl'),
        BASE+'subs/en.m3u8?token=private':(playlist,'application/x-mpegurl'),
        BASE+'subs/0.vtt?token=private':(vtt,'text/vtt')})
    return HLSCaptionCollector(broker,Dispatcher(tmp_path)),broker


@pytest.mark.parametrize('target',[
    'http://video.twimg.com/amplify_video/123/a.m3u8',
    'https://video.twimg.com/amplify_video/999/a.m3u8',
    'https://video.twimg.com/amplify_video/123/a.mp4',
    'https://video.twimg.com/amplify_video/123/a.ts',
    'https://video.twimg.com/amplify_video/123/a.key',
    'https://video.twimg.com/amplify_video/123/%2Fother/a.m3u8',
    'https://video.twimg.com/amplify_video/123/a;other.m3u8',
    'https://127.0.0.1/amplify_video/123/a.m3u8',
    'https://other.example/amplify_video/123/a.m3u8',
])
def test_caption_grant_denies_private_crossvideo_and_audiovisual_targets_on_every_redirect(target):
    grant=CaptionReadGrant(CANDIDATE['url'],purpose='transcript',allow_transient_signature=True,media_kind='amplify_video',media_id='123')
    for redirect in (False,True):
        with pytest.raises(Exception): grant.validate_target(target,redirect=redirect)


@pytest.mark.parametrize('path',['/subtitles/amplify_video/123/0/0.vtt','/subtitles/amplify_video/123/en/file.webvtt'])
def test_caption_grant_accepts_same_video_subtitle_namespace(path):
    grant=CaptionReadGrant(BASE+'captions.vtt',purpose='transcript',media_kind='amplify_video',media_id='123',extension='.vtt')
    for redirect in (False,True): assert grant.validate_target('https://video.twimg.com'+path,redirect=redirect).path==path


@pytest.mark.parametrize('path',[
    '/subtitles/amplify_video/999/0/0.vtt','/subtitles/ext_tw_video/123/0/0.vtt',
    '/subtitles/amplify_video/1234/0/0.vtt','/subtitles/amplify_video/123/0/file.mp4',
    '/subtitles/amplify_video/123/0/file.key','/subtitles/amplify_video/123/%2fother/file.vtt',
])
def test_subtitle_namespace_preserves_identity_and_caption_only_redirect_controls(path):
    grant=CaptionReadGrant(BASE+'captions.vtt',purpose='transcript',media_kind='amplify_video',media_id='123',extension='.vtt')
    for redirect in (False,True):
        with pytest.raises(Exception): grant.validate_target('https://video.twimg.com'+path,redirect=redirect)


def test_subtitle_namespace_is_not_a_playlist_or_audiovisual_grant():
    grant=CaptionReadGrant(CANDIDATE['url'],purpose='transcript',allow_transient_signature=True,media_kind='amplify_video',media_id='123')
    with pytest.raises(Exception): grant.validate_target('https://video.twimg.com/subtitles/amplify_video/123/a.m3u8',redirect=True)


def test_subtitle_namespace_fetch_preserves_owning_video(tmp_path):
    capture,broker=collector(tmp_path,playlist=PLAYLIST.replace('0.vtt?token=private','/subtitles/amplify_video/123/0/0.vtt?token=private'))
    broker.pages['https://video.twimg.com/subtitles/amplify_video/123/0/0.vtt?token=private']=(VTT,'text/vtt')
    result=capture.capture([CANDIDATE])
    assert result['status']=='available' and result['evidence']['media_id']=='123'
    assert result['cues'][0]['text']=='Exact speech with <v Original>markup</v>.'


def test_caption_fetch_only_subtitles_signed_private_resolution_and_hashes(tmp_path):
    capture,broker=collector(tmp_path)
    result=capture.capture([CANDIDATE])
    assert result['status']=='available'
    assert result['cues'][0]['text']=='Exact speech with <v Original>markup</v>.'
    assert len(broker.calls)==3 and all(not url.endswith(('.mp4','.ts')) for url in broker.calls)
    assert [proof['role'] for proof in result['evidence']['files']]==['master-playlist','subtitle-playlist','subtitle-segment']
    assert 'private' not in str(result) and 'video.twimg.com' not in str(result)
    assert not list(tmp_path.glob('*.caption'))


@pytest.mark.parametrize('code,extra,expected',[
    ('unsupported-master-directive',False,'unsupported-master-directive'),
    ('private-source-value',False,'invalid-caption-result'),
    ('unsupported-master-directive',True,'invalid-caption-result'),
])
def test_isolated_parser_rejections_allow_only_fixed_enums(tmp_path,code,extra,expected):
    capture,_=collector(tmp_path)
    def reject(kind,payload):
        value={'schema_version':1,'status':'unavailable','limitation':code}
        if extra: value['raw_url']=CANDIDATE['url']
        return SimpleNamespace(ok=True,output=seal_bytes(canonical_json(value),4096))
    capture.dispatcher.dispatch=reject
    assert capture.capture([CANDIDATE])=={'status':'unavailable','limitation':expected}


def test_no_subtitles_does_not_follow_variant(tmp_path):
    capture,broker=collector(tmp_path,master='#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nvideo.m3u8\n')
    assert capture.capture([CANDIDATE])['status']=='unavailable'
    assert broker.calls==[CANDIDATE['url']]


@pytest.mark.parametrize('empty',['WEBVTT\n\n','WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n   \n'])
def test_empty_complete_rendition_is_an_explicit_gap(tmp_path,empty):
    capture,_=collector(tmp_path,vtt=empty)
    assert capture.capture([CANDIDATE])=={'status':'unavailable','limitation':'caption-track-empty'}


@pytest.mark.parametrize('directive',['#EXT-X-KEY:METHOD=AES-128,URI="secret.key"','#EXT-X-MAP:URI="init.mp4"','#EXT-X-BYTERANGE:10@0','#EXT-X-DISCONTINUITY'])
def test_unsupported_playlist_never_requests_keys_init_or_av(tmp_path,directive):
    capture,broker=collector(tmp_path,playlist=PLAYLIST.replace('#EXTINF:10,',directive+'\n#EXTINF:10,'))
    assert capture.capture([CANDIDATE])['status']=='unavailable'
    assert len(broker.calls)==2


def test_wrong_mime_or_corrupt_hash_never_yields_captions(tmp_path):
    capture,broker=collector(tmp_path)
    url=BASE+'subs/0.vtt?token=private'
    broker.pages[url]=(VTT,'video/mp2t')
    assert capture.capture([CANDIDATE])=={'status':'unavailable','limitation':'unverified-content-type'}
    capture,broker=collector(tmp_path)
    original=broker.fetch
    broker.fetch=lambda grant,path:replace(original(grant,path),sha256='0'*64)
    assert capture.capture([CANDIDATE])=={'status':'unavailable','limitation':'caption-fidelity-mismatch'}


def test_later_media_variant_failure_does_not_hide_subtitle_file_error(tmp_path):
    capture,broker=collector(tmp_path)
    variant=dict(CANDIDATE,url=BASE+'variant.m3u8')
    broker.pages[variant['url']]=(PLAYLIST,'application/x-mpegurl')
    broker.pages[BASE+'subs/0.vtt?token=private']=(VTT,'video/mp2t')
    assert capture.capture([CANDIDATE,variant])=={'status':'unavailable','limitation':'unverified-content-type'}


def test_fully_fetched_vtt_with_silence_is_rendered_inert_and_reviewed(tmp_path):
    capture,_=collector(tmp_path);hls=capture.capture([CANDIDATE])
    post={'post_id':'1','author_id':'author','url':'https://x.com/author/status/1','text':'Exact post.','timestamp':'2026','reply_to_id':None,'quote_id':None,'expanded':True,'end_observed':True,
        'videos':[{'video_index':0,'tracks':[],'hls_captions':hls}]}
    output=project_scope({'platform':'x','url':post['url'],'root_post_id':'1','title':'Exact post','posts':[post],'observation':{'response_complete':True,'thread_end_observed':True}})
    assert '~~~text\nExact speech with markup.\n~~~' in output['body_markdown']
    assert '[00:00:' not in output['body_markdown'] and '<v Original>' not in output['body_markdown']
    assert output['metadata']['video_transcripts'][0]['status']=='available'
    assert 'video-caption-unavailable' not in output['capture_limitations']
    assert any(block['kind']=='caption' and '<v Original>' in block['text'] for block in output['blocks'])
    from link_processing.archive.render import render_document,validate_inert_markdown
    validate_inert_markdown(render_document({},output['body_markdown']))


@pytest.mark.parametrize('mutation',['extra-url','nonfinite-cue','boolean-count','wrong-file-role'])
def test_scope_rejects_forged_hls_metadata_or_cue_values(tmp_path,mutation):
    from link_processing.collect.scope import ScopeError
    capture,_=collector(tmp_path);hls=capture.capture([CANDIDATE])
    if mutation=='extra-url': hls['evidence']['url']=CANDIDATE['url']
    elif mutation=='nonfinite-cue': hls['cues'][0]['start_seconds']=float('nan')
    elif mutation=='boolean-count': hls['evidence']['observed_segments']=True
    else: hls['evidence']['files'][2]['role']='video'
    post={'post_id':'1','author_id':'author','url':'https://x.com/author/status/1','text':'Exact post.','timestamp':'2026','reply_to_id':None,'quote_id':None,'expanded':True,'end_observed':True,'videos':[{'video_index':0,'tracks':[],'hls_captions':hls}]}
    with pytest.raises(ScopeError): project_scope({'platform':'x','url':post['url'],'root_post_id':'1','title':'Exact post','posts':[post],'observation':{'response_complete':True,'thread_end_observed':True}})


def test_mpegts_clock_is_not_claimed_as_video_relative(tmp_path):
    from link_processing.collect.scope import _hls_transcript
    capture,_=collector(tmp_path,vtt=VTT.replace('WEBVTT\n','WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:900000\n'))
    hls=capture.capture([CANDIDATE]);result={'blocks':[],'capture_limitations':[]};rendered=[];entry={}
    _hls_transcript(result,rendered,hls,entry,'fixture')
    assert 'Exact speech with markup.' in rendered[0] and '[00:00:' not in rendered[0]
    assert entry['hls']['timestamp_origin']=='source-clock-video-origin-unverified'
    assert result['capture_limitations']==['video-caption-timeline-origin-unverified']
