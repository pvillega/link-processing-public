import pytest

from link_processing.collect.scope import project_scope, ScopeError


def story():
    return {'platform':'x-story','url':'https://x.com/i/trending/123','title':'Exact story title',
        'story_id':'123','summary':'Exact publisher summary.','source_notice':'Exact publisher notice.',
        'top_posts':[{'post_id':str(i),'author_id':'author','url':f'https://x.com/author/status/{i}','rank':i} for i in range(1,5)],
        'references':[], 'hidden':[], 'observation':{'response_complete':True,'summary_expanded':True,
        'top_tab_verified':True,'selection_complete':True,'selection_limit':4,'observed_posts':4}}


def test_story_preserves_summary_and_order_with_separate_post_candidates():
    result=project_scope(story())
    assert result['complete'] and result['kind']=='social-story'
    assert result['body_markdown']=='Exact story title\n\nExact publisher summary.\n\nExact publisher notice.'
    assert [post['rank'] for post in result['metadata']['story_top_posts']]==[1,2,3,4]
    assert [candidate['url'] for candidate in result['candidates']]==[f'https://x.com/author/status/{i}' for i in range(1,5)]
    assert all(candidate['context']=='story-top-post' for candidate in result['candidates'])


@pytest.mark.parametrize('field',['top_tab_verified','summary_expanded','selection_complete'])
def test_unverified_story_remains_incomplete(field):
    data=story(); data['observation'][field]=False
    result=project_scope(data)
    assert not result['complete'] and result['capture_limitations']==['story-selection-incomplete']


@pytest.mark.parametrize('mutation',[
    lambda data: data.update(story_id='999'),
    lambda data: data['top_posts'][0].update(rank=2),
    lambda data: data['top_posts'][1].update(post_id='1',url='https://x.com/author/status/1'),
    lambda data: data['top_posts'][0].update(author_id='other'),
    lambda data: data['top_posts'].append({'post_id':'5','author_id':'author','url':'https://x.com/author/status/5','rank':5}),
])
def test_story_identity_duplicates_order_and_count_are_enforced(mutation):
    data=story(); mutation(data)
    with pytest.raises(ScopeError): project_scope(data)


def video_post():
    return {'platform':'x','url':'https://x.com/author/status/1','title':'Exact post', 'root_post_id':'1',
        'posts':[{'post_id':'1','author_id':'author','url':'https://x.com/author/status/1','text':'Exact post text.',
            'timestamp':'2026-01-01','reply_to_id':None,'quote_id':None,'expanded':True,'end_observed':True,
            'videos':[{'video_index':0,'tracks':[{'kind':'subtitles','label':'English','language':'en','complete':True,
                'cues':[{'text':'Exact speech.','start_seconds':0,'end_seconds':10}],
                'observation':{'stable_cues_observed':True,'resource_loaded':True,'duration_seconds':10,'earliest_available_seconds':0}}]}]}],
        'observation':{'response_complete':True,'thread_end_observed':True}}


def test_complete_video_captions_preserve_speech_and_owner_metadata():
    result=project_scope(video_post())
    assert '~~~text\nExact speech.\n~~~' in result['body_markdown']
    assert '[00:00:' not in result['body_markdown']
    assert result['metadata']['video_transcripts'][0]['source_url']=='https://x.com/author/status/1'
    assert result['metadata']['video_transcripts'][0]['status']=='available'


def test_native_caption_words_are_cleaned_without_losing_repeated_cues_or_raw_review():
    data=video_post()
    track=data['posts'][0]['videos'][0]['tracks'][0]
    payload='<X-word-ms ms=200 index=1 character_ranges=0-5><b>Hello</b> &amp; goodbye.</X-word-ms>'
    track['cues']=[{'text':payload,'start_seconds':0,'end_seconds':5},
                  {'text':payload,'start_seconds':5,'end_seconds':10}]
    result=project_scope(data)
    assert result['complete']
    assert 'Hello & goodbye.\n\nHello & goodbye.' in result['body_markdown']
    assert '<X-word-ms' not in result['body_markdown'] and '[00:00:' not in result['body_markdown']
    assert sum(b['kind']=='caption' and b['text']==payload for b in result['blocks']) == 2


@pytest.mark.parametrize('platform', ['youtube','podcast'])
def test_transcript_projection_drops_structured_and_embedded_time_labels(platform):
    url='https://youtube.com/watch?v=abcdefghijk' if platform=='youtube' else 'https://example.org/episode'
    data={'platform':platform,'url':url,'source_identity':'abcdefghijk' if platform=='youtube' else url,
          'transcript_source_url':url,'title':'Episode',
          'segments':[{'text':'[00:01] Keep 12:30 and &amp; literal text.','timestamp':'00:01','speaker':'Speaker','start_seconds':1},
                      {'text':'(00:02) Exact last line.','timestamp':'00:02','start_seconds':2}],
          'observation':{'response_complete':True,'identity_verified':True,'end_observed':True,'observed_segments':2}}
    result=project_scope(data)
    assert result['complete']
    assert result['body_markdown']=='Speaker: Keep 12:30 and &amp; literal text.\n\nExact last line.'
    assert any(b['text']==data['segments'][0]['text'] for b in result['blocks'])
    data['segments'][1]['start_seconds']=0
    with pytest.raises(ScopeError,match='transcript-order-mismatch'): project_scope(data)


def test_displayed_youtube_transcript_reports_source_boundary_and_requires_stability():
    data={'platform':'youtube','url':'https://youtube.com/watch?v=abcdefghijk','title':'Exact title',
        'source_identity':'abcdefghijk','transcript_source_url':'https://youtube.com/watch?v=abcdefghijk',
        'segments':[{'text':'Exact spoken text.','timestamp':'00:00'}],
        'observation':{'response_complete':True,'identity_verified':True,'end_observed':True,'observed_segments':1,
            'topology':'displayed-transcript','stable_transcript_observed':True}}
    result=project_scope(data)
    assert result['complete'] and result['metadata']['transcript_scope']=='displayed-transcript'
    assert 'transcript-source-completeness-unverified' in result['capture_limitations']
    data['observation']['stable_transcript_observed']=False
    assert not project_scope(data)['complete']


@pytest.mark.parametrize('available',[False,True])
def test_absent_or_partial_video_captions_are_gaps_and_still_reviewed(available):
    data=video_post(); track=data['posts'][0]['videos'][0]['tracks'][0]
    if available: track['observation']['stable_cues_observed']=False
    else: data['posts'][0]['videos'][0]['tracks']=[]
    result=project_scope(data)
    assert 'Exact speech.' not in result['body_markdown']
    assert 'video-caption-'+('incomplete' if available else 'unavailable') in result['capture_limitations']
    assert result['complete']  # Text post is intact; video gap is explicit.
    if available: assert any(block['text']=='Exact speech.' for block in result['blocks'])
