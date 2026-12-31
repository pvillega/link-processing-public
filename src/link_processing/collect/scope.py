"""Installed platform scope projections over bounded collector observations.

This module runs inside scope_project workers. It never fetches URLs, executes
code, follows source instructions or manufactures absent transcripts.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import math
import re
import uuid
from urllib.parse import urlsplit, parse_qs
from link_processing.collect.url_policy import canonical_url, URLPolicyError
from link_processing.collect.publication_dates import normalize_publication_date
from link_processing.collect.video_transcripts import (
    normalize_caption_track, CaptionError, caption_plain_text,
    without_transcript_timestamps,
)


class ScopeError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)

_MAX_ITEMS=10000
_MAX_TEXT=16*1024*1024
EMBEDDED_YOUTUBE_REASONS=frozenset({'redirect-grant-required','bot-challenge',
    'access-denied','rate-limited','repeated-rate-limit','retry-budget',
    'browser-time-budget','embedded-transcript-browser-required',
    'embedded-transcript-incomplete','embedded-transcript-unavailable'})


def _string(value: object, maximum: int=_MAX_TEXT) -> str:
    if type(value) is not str or len(value.encode('utf-8')) > maximum or '\x00' in value: raise ScopeError('invalid-scope-text')
    return value


def _items(value: object) -> list:
    if not isinstance(value,list) or len(value)>_MAX_ITEMS: raise ScopeError('scope-item-limit')
    return value


def _block(kind: str, text: str, *, item: str | None=None, emit: bool=False) -> dict:
    return {'block_id':str(uuid.uuid4()),'kind':kind,'text':text,'source_item_id':item,'emit':emit,'sha256':hashlib.sha256(text.encode()).hexdigest()}


def _base(kind: str, title: str, metadata: dict | None=None) -> dict:
    title=_string(title)
    return {'schema_version':1,'kind':kind,'title':title,'body_markdown':'','blocks':[_block('metadata',title)],'candidates':[],'metadata':metadata or {},'media':[],'complete':False,'capture_limitations':[],'completeness_evidence':{}}


def _publication(result: dict, value: object, *, source_url: str, field: str, item: str | None=None) -> str | None:
    raw=_string(value,256)
    if raw: result['blocks'].append(_block('metadata',raw,item=item))
    normalized=normalize_publication_date(raw)
    if normalized:
        result['metadata']['published_at']=normalized
        result['metadata']['publication_evidence']={'schema_version':1,'source_url':canonical_url(source_url),
            'source_kind':result['kind'],'selected_date':normalized,'conflict':False,
            'candidates':[{'raw_date':raw,'date':normalized,'field':field,'ownership':'source'}]}
    return normalized


def _finish(result: dict, segments: list[str], *, complete: bool, evidence: dict) -> dict:
    body='\n\n'.join(segments)
    if len(body.encode())>_MAX_TEXT: raise ScopeError('scope-byte-limit')
    result['body_markdown']=body
    result['blocks'].append(_block('body',body,emit=True))
    result['complete']=complete
    evidence['ordered_block_ids']=[b['block_id'] for b in result['blocks']]
    result['completeness_evidence']=evidence
    return result


def source_identity(url: str, platform: str) -> str:
    p=urlsplit(canonical_url(url))
    if platform=='youtube':
        if p.hostname in {'youtu.be','www.youtu.be'}:
            ident=p.path.strip('/').split('/')[0]
        elif p.hostname in {'youtube.com','www.youtube.com','m.youtube.com'}:
            if p.path=='/watch': ident=parse_qs(p.query).get('v',[''])[0]
            elif p.path.startswith(('/shorts/','/embed/','/live/')): ident=p.path.split('/')[2]
            else: ident=''
        else: ident=''
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}',ident): raise ScopeError('transcript-identity-mismatch')
        return ident
    if platform=='x':
        if p.hostname not in {'x.com','www.x.com','twitter.com','www.twitter.com'}: raise ScopeError('social-identity-mismatch')
        match=re.fullmatch(r'/[^/]+/status/([0-9]+)(?:/[^/]*)?',p.path)
        if not match: raise ScopeError('social-identity-mismatch')
        return match.group(1)
    return canonical_url(url)


def project_transcript(data: dict) -> dict:
    allowed={'platform','url','title','source_identity','transcript_source_url','language','automatic_captions','channel','podcast_name','segments','observation','references','published_at'}
    if set(data)-allowed or data.get('platform') not in {'youtube','podcast'}: raise ScopeError('invalid-transcript-input')
    platform=data['platform']; source=canonical_url(_string(data['url'],8192))
    if data.get('source_identity')!=source_identity(source,platform): raise ScopeError('transcript-identity-mismatch')
    transcript_url=canonical_url(_string(data['transcript_source_url'],8192))
    metadata={'transcript_source_url':transcript_url}
    for key in ('language','channel','podcast_name'):
        if key in data: metadata['transcript_language' if key=='language' else key]=_string(data[key],4096)
    if 'automatic_captions' in data:
        if type(data['automatic_captions']) is not bool: raise ScopeError('invalid-caption-mode')
        metadata['automatic_captions']=data['automatic_captions']
    result=_base('video-transcript' if platform=='youtube' else 'podcast-transcript',data.get('title',''),metadata)
    if 'published_at' in data: _publication(result,data['published_at'],source_url=source,field='transcript-publication')
    segments=_items(data.get('segments',[]))
    if not segments:
        result['capture_limitations']=['transcript-unavailable']; return result
    rendered=[]; last_time=-1
    for segment in segments:
        if not isinstance(segment,dict) or not {'text'}<=set(segment)<={'text','timestamp','speaker','start_seconds'}: raise ScopeError('invalid-transcript-segment')
        text=_string(segment['text']); item=str(uuid.uuid4())
        prefix=[]
        if 'timestamp' in segment: _string(segment['timestamp'],64)
        if 'start_seconds' in segment:
            current=segment['start_seconds']
            if type(current) not in {int,float} or current<last_time or current<0: raise ScopeError('transcript-order-mismatch')
            last_time=current
        if 'speaker' in segment: prefix.append(_string(segment['speaker'],4096)+':')
        rendered.append((' '.join(prefix)+' ' if prefix else '')+without_transcript_timestamps(text))
        for key in ('timestamp','speaker'):
            if key in segment: result['blocks'].append(_block('metadata',segment[key],item=item))
        result['blocks'].append(_block('transcript-segment',text,item=item))
    observation=data.get('observation',{})
    complete=observation.get('response_complete') is True and observation.get('end_observed') is True and observation.get('observed_segments')==len(segments) and observation.get('identity_verified') is True
    if observation.get('topology')=='displayed-transcript':
        complete=complete and observation.get('stable_transcript_observed') is True
        result['capture_limitations'].append('transcript-source-completeness-unverified')
        metadata['transcript_scope']='displayed-transcript'
    if not complete: result['capture_limitations'].append('transcript-incomplete')
    _references(result,data.get('references',[]))
    return _finish(result,rendered,complete=complete,evidence={'identity_verified':observation.get('identity_verified') is True,'end_observed':observation.get('end_observed') is True,'observed_segments':len(segments),'source_identity':data['source_identity'],**({'stable_transcript_observed':observation.get('stable_transcript_observed') is True} if observation.get('topology')=='displayed-transcript' else {})})


def _references(result: dict, references: list) -> None:
    for ref in _items(references):
        if not isinstance(ref,dict) or not {'url','label'}<=set(ref)<={'url','label','category'}: raise ScopeError('invalid-source-reference')
        raw=_string(ref['url'],8192); label=_string(ref['label'],16384)
        block=_block('url',raw); result['blocks'].extend([block,_block('link-label',label)])
        category=ref.get('category','substantive')
        eligible=category in {'citation','substantive','project-overview','background'}
        try: url=canonical_url(raw)
        except URLPolicyError: url=None; eligible=False
        result['candidates'].append({'candidate_id':str(uuid.uuid4()),'url':url,'raw_url':raw,'block_id':block['block_id'],'label':label,'eligible':eligible,'purpose':'document'})


def project_x(data: dict) -> dict:
    allowed={'platform','url','title','root_post_id','posts','observation'}
    if set(data)-allowed or data.get('platform')!='x': raise ScopeError('invalid-x-input')
    root_id=source_identity(data['url'],'x')
    if data.get('root_post_id')!=root_id: raise ScopeError('social-identity-mismatch')
    posts=_items(data.get('posts',[])); indexed={}
    for post in posts:
        if not isinstance(post,dict) or not {'post_id','author_id','url','text','timestamp','reply_to_id','quote_id','expanded','end_observed'}<=set(post)<={'post_id','author_id','url','text','timestamp','reply_to_id','quote_id','expanded','end_observed','references','hidden','media','repost_id','videos','native_article_url','inline_article_url','images'}: raise ScopeError('invalid-x-post')
        ident=_string(post['post_id'],128)
        if ident in indexed or source_identity(post['url'],'x')!=ident: raise ScopeError('social-identity-mismatch')
        for field in ('author_id','text','timestamp'): _string(post[field])
        for field in ('expanded','end_observed'):
            if type(post[field]) is not bool: raise ScopeError('invalid-x-post')
        indexed[ident]=post
    if root_id not in indexed: raise ScopeError('missing-root-post')
    # Reposts resolve to the original rather than inventing commentary.
    if indexed[root_id].get('repost_id'):
        root_id=indexed[root_id]['repost_id']
        if root_id not in indexed: raise ScopeError('missing-repost-original')
    result=_base('social-post',data.get('title',''),{'platform':'x','source_items':[]})
    _publication(result,indexed[root_id]['timestamp'],source_url=data['url'],field='x-root-timestamp')
    rendered=[]; included=set(); complete=True
    def include_thread(start_id: str, quote_distance: int, ancestry: set[str]) -> None:
        nonlocal complete
        if start_id in ancestry: raise ScopeError('social-cycle')
        if start_id not in indexed:
            result['capture_limitations'].append('quote-unavailable'); return
        post=indexed[start_id]
        # Include known contiguous same-author ancestors and descend the unique chain.
        chain=[post]; seen={start_id}; author=post['author_id']
        cursor=post
        while cursor['reply_to_id'] in indexed and indexed[cursor['reply_to_id']]['author_id']==author:
            cursor=indexed[cursor['reply_to_id']]
            if cursor['post_id'] in seen: raise ScopeError('social-cycle')
            seen.add(cursor['post_id']); chain.insert(0,cursor)
        cursor=chain[-1]
        while True:
            children=[p for p in posts if p['reply_to_id']==cursor['post_id'] and p['author_id']==author]
            if not children: break
            if len(children)>1:
                complete=False; result['capture_limitations'].append('ambiguous-author-thread'); break
            cursor=children[0]
            if cursor['post_id'] in seen: raise ScopeError('social-cycle')
            seen.add(cursor['post_id']); chain.append(cursor)
        if any(chain[i]['timestamp']>chain[i+1]['timestamp'] for i in range(len(chain)-1)): raise ScopeError('thread-order-mismatch')
        for current in chain:
            ident=current['post_id']
            if ident in included: continue
            included.add(ident); item=str(uuid.uuid4())
            safe_url=canonical_url(current['url']); text=current['text']
            # Labels and bodies are source data and undergo independent review.
            rendered.extend([current['author_id']+' — '+safe_url,text])
            result['metadata']['source_items'].append({'item_id':item,'kind':'quote' if quote_distance else 'post','author':current['author_id'],'source_url':safe_url,'quote_distance':quote_distance})
            stamp=normalize_publication_date(current['timestamp'])
            if stamp: result['metadata']['source_items'][-1]['published_at']=stamp
            if current['timestamp']: result['blocks'].append(_block('metadata',current['timestamp'],item=item))
            result['blocks'].extend([_block('author',current['author_id'],item=item),_block('url',safe_url,item=item),_block('post',text,item=item)])
            for hidden in _items(current.get('hidden',[])): result['blocks'].append(_block('hidden',_string(hidden),item=item))
            _references(result,current.get('references',[]))
            if current.get('inline_article_url'):
                inline=canonical_url(current['inline_article_url'])
                if inline!=safe_url: raise ScopeError('social-identity-mismatch')
                result['metadata'].setdefault('embedded_objects',[]).append({'kind':'x-inline-article','url':inline})
            for image in _items(current.get('images',[])):
                if not isinstance(image,dict) or set(image)!={'url','caption'}: raise ScopeError('invalid-x-image')
                result['metadata'].setdefault('embedded_objects',[]).append({'kind':'image',
                    'url':canonical_url(_string(image['url'],8192)),'caption':_string(image['caption'])})
            if current.get('native_article_url'):
                native=canonical_url(current['native_article_url'])
                if urlsplit(native).hostname not in {'x.com','www.x.com','twitter.com','www.twitter.com'} or not re.fullmatch(r'/i/articles?/[0-9]+/?',urlsplit(native).path): raise ScopeError('invalid-native-article')
                result['metadata'].setdefault('embedded_objects',[]).append({'kind':'x-article','url':native})
            _video_captions(result,rendered,current.get('videos',[]),safe_url,item)
            if not current['expanded'] or not current['end_observed']:
                complete=False; result['capture_limitations'].append('unexpanded-post')
            quote_id=current['quote_id']
            if quote_id:
                if quote_distance>=2: result['capture_limitations'].append('quote-depth-limit')
                elif quote_id not in indexed: result['capture_limitations'].append('quote-unavailable')
                else: include_thread(quote_id,quote_distance+1,ancestry|{start_id})
    include_thread(root_id,0,set())
    observation=data.get('observation',{})
    topology=observation.get('topology')
    if topology in {'displayed-contiguous','unverified'}: result['capture_limitations'].append('thread-topology-unavailable')
    if topology in {'displayed-contiguous','explicit-replies','single-post'}:
        result['metadata']['thread_topology']={
            'relationship_evidence':topology if topology=='single-post' else 'explicit-reply-ids' if topology=='explicit-replies' else 'same-author-display-adjacency',
            'extent':'observed-display-only',
            'global_thread_completeness':'unverified',
            'limitation_reason':'none' if topology in {'explicit-replies','single-post'} else 'rendered-reply-parent-ids-unavailable',
        }
    if not (observation.get('response_complete') is True and observation.get('thread_end_observed') is True): complete=False; result['capture_limitations'].append('thread-incomplete')
    return _finish(result,rendered,complete=complete,evidence={'included_items':len(included),'quote_budget':2,'thread_end_observed':observation.get('thread_end_observed') is True})


def _video_captions(result: dict, rendered: list[str], videos: list, source_url: str, item: str) -> None:
    videos=_items(videos)
    if len(videos)>8: raise ScopeError('video-count-limit')
    for index,video in enumerate(videos):
        if not isinstance(video,dict) or not {'video_index','tracks'}<=set(video)<={'video_index','tracks','hls_captions'} or type(video['video_index']) is not int or video['video_index']!=index: raise ScopeError('invalid-video-caption-input')
        tracks=_items(video['tracks'])
        if len(tracks)>8: raise ScopeError('caption-track-limit')
        normalized=[]
        for track in tracks:
            try: normalized.append(normalize_caption_track(track))
            except CaptionError as error: raise ScopeError(error.code) from None
        complete_tracks=[track for track in normalized if track['complete']]
        hls=video.get('hls_captions')
        hls_available=isinstance(hls,dict) and hls.get('status')=='available'
        status='available' if complete_tracks or hls_available else 'incomplete' if any(track['status']=='incomplete' for track in normalized) else 'unavailable'
        entry={'source_url':source_url,'video_index':index,'status':status,'tracks':[{key:value for key,value in track.items() if key!='segments'} for track in normalized]}
        result['metadata'].setdefault('video_transcripts',[]).append(entry)
        # Partial captions still receive safety review, but never masquerade as
        # a complete transcript in the archived body.
        for track in normalized:
            result['blocks'].extend([_block('metadata',track['label'],item=item),_block('metadata',track['language'],item=item)])
            for segment in track['segments']: result['blocks'].append(_block('caption',segment['text'],item=item))
        if not complete_tracks and not hls_available:
            result['capture_limitations'].append('video-caption-'+status)
        if hls is not None: _hls_transcript(result,rendered,hls,entry,item)
        for track in ([] if hls_available else complete_tracks):
            rendered.append('Video transcript'+(' ('+track['language']+')' if track['language'] else ''))
            rendered.append(_caption_fence('\n\n'.join(caption_plain_text(segment['text']) for segment in track['segments'])))


def _caption_fence(transcript: str) -> str:
    # Spoken angle brackets or Markdown stay inert after entity decoding.
    fence='~'*max(3,1+max((len(run) for run in re.findall(r'~+',transcript)),default=0))
    return fence+'text\n'+transcript+'\n'+fence


def _hls_transcript(result: dict,rendered: list[str],hls:dict,entry:dict,item:str) -> None:
    if not isinstance(hls,dict): raise ScopeError('invalid-hls-caption-input')
    if hls.get('status')=='unavailable':
        if set(hls)!={'status','limitation'} or not re.fullmatch(r'[a-z0-9-]{1,80}',_string(hls['limitation'],80)): raise ScopeError('invalid-hls-caption-input')
        entry['hls']={'status':'unavailable','limitation':hls['limitation']}
        return
    if set(hls)!={'status','kind','label','language','automatic_captions','cues','timeline_basis','evidence'} or hls['status']!='available' or hls['kind']!='subtitles' or hls['timeline_basis'] not in {'mpegts','local'} or hls['automatic_captions'] is not None: raise ScopeError('invalid-hls-caption-input')
    label=_string(hls['label'],4096); language=_string(hls['language'],256); cues=_items(hls['cues'])
    evidence=hls['evidence']
    _validate_hls_evidence(evidence,hls['timeline_basis'])
    # Display only cue words, keeping repeats and source order. One JSON
    # evidence record per cue retains every raw field, including markup and
    # timing, without five separate UUID/origin records per cue. Never combine
    # cues: each block remains independently identifiable for review/removal,
    # and oversized records use the ordinary exact origin-span subdivision.
    lines=[]
    for cue_index,cue in enumerate(cues):
        if not isinstance(cue,dict) or set(cue)!={'text','start_seconds','end_seconds','timestamp','identifier','settings','source_segment_sequence','source_start_timestamp','source_end_timestamp'}: raise ScopeError('invalid-hls-caption-cue')
        text=_string(cue['text'],65536); stamp=_string(cue['timestamp'],64)
        if any(type(cue[key]) not in {int,float} or not math.isfinite(cue[key]) for key in ('start_seconds','end_seconds')) or not 0<=cue['start_seconds']<cue['end_seconds']<=1_000_000_000 or type(cue['source_segment_sequence']) is not int or cue['source_segment_sequence'] not in evidence['ordered_sequences'] or not re.fullmatch(r'[0-9]{2,}:[0-5][0-9]:[0-5][0-9]\.[0-9]{3}',stamp): raise ScopeError('invalid-hls-caption-cue')
        for key in ('identifier','settings','source_start_timestamp','source_end_timestamp'): _string(cue[key],4096)
        # Do not reduce this to plain cue words. Hidden/markup instructions,
        # identifiers and settings must reach the tool-free reviewer as data.
        record=json.dumps({'cue_index':cue_index,'cue':cue},ensure_ascii=False,
            allow_nan=False,sort_keys=True,separators=(',',':'))
        result['blocks'].append(_block('caption',record,item=item)); lines.append(caption_plain_text(text))
    transcript='\n\n'.join(lines)
    if len(transcript.encode())>2*1024*1024: raise ScopeError('caption-byte-limit')
    if transcript: rendered.append('Video transcript'+(' ('+language+')' if language else '')+'\n\n'+_caption_fence(transcript))
    entry['hls']={'status':'available','label':label,'language':language,'automatic_captions':None,
        'cue_count':len(cues),'timeline_basis':hls['timeline_basis'],'completeness_evidence':evidence}
    if hls['timeline_basis']=='mpegts':
        entry['hls']['timestamp_origin']='source-clock-video-origin-unverified'
        result['capture_limitations'].append('video-caption-timeline-origin-unverified')
    result['blocks'].extend([_block('metadata',label,item=item),_block('metadata',language,item=item)])


def _validate_hls_evidence(evidence:dict,basis:str) -> None:
    # Only pinned parser proofs can become metadata; reject extra strings/URLs.
    keys={'expected_segments','observed_segments','ordered_sequences','total_duration_seconds','timestamp_maps','complete','media_kind','media_id','rendition_count','rendition_selection','files'}
    if type(evidence) is not dict or set(evidence)!=keys or evidence['complete'] is not True: raise ScopeError('hls-caption-incomplete')
    count=evidence['observed_segments']
    if type(count) is not int or not 1<=count<=128 or type(evidence['expected_segments']) is not int or evidence['expected_segments']!=count or type(evidence['ordered_sequences']) is not list or evidence['ordered_sequences']!=list(range(count)) or any(type(seq) is not int for seq in evidence['ordered_sequences']): raise ScopeError('hls-caption-incomplete')
    duration=evidence['total_duration_seconds']
    if type(duration) not in {int,float} or not math.isfinite(duration) or not 0<duration<=604800 or evidence['media_kind'] not in {'amplify_video','ext_tw_video'} or not re.fullmatch(r'[0-9]{1,30}',_string(evidence['media_id'],30)) or type(evidence['rendition_count']) is not int or not 1<=evidence['rendition_count']<=128 or evidence['rendition_selection']!='publisher-default-autoselect-order': raise ScopeError('invalid-hls-caption-evidence')
    maps=_items(evidence['timestamp_maps'])
    if len(maps)!=(count if basis=='mpegts' else 0): raise ScopeError('invalid-hls-caption-evidence')
    for sequence,mapping in enumerate(maps):
        if type(mapping) is not dict or set(mapping)!={'sequence','local_seconds','mpegts','unwrapped_mpegts'} or type(mapping['sequence']) is not int or mapping['sequence']!=sequence or type(mapping['local_seconds']) not in {int,float} or not math.isfinite(mapping['local_seconds']) or not 0<=mapping['local_seconds']<=604800 or type(mapping['mpegts']) is not int or not 0<=mapping['mpegts']<2**33 or type(mapping['unwrapped_mpegts']) is not int or mapping['unwrapped_mpegts']<0: raise ScopeError('invalid-hls-caption-evidence')
    files=_items(evidence['files'])
    if len(files)!=count+2: raise ScopeError('invalid-hls-caption-evidence')
    for index,proof in enumerate(files):
        role='master-playlist' if index==0 else 'subtitle-playlist' if index==1 else 'subtitle-segment'
        types={'text/vtt','text/plain'} if index>=2 else {'application/vnd.apple.mpegurl','application/x-mpegurl','audio/mpegurl','audio/x-mpegurl','text/plain'}
        if type(proof) is not dict or set(proof)!={'role','sha256','size','content_type'} or proof['role']!=role or not re.fullmatch(r'[0-9a-f]{64}',_string(proof['sha256'],64)) or type(proof['size']) is not int or not 0<=proof['size']<=2*1024*1024 or proof['content_type'] not in types: raise ScopeError('invalid-hls-caption-evidence')


def project_x_story(data: dict) -> dict:
    allowed={'platform','url','title','story_id','summary','top_posts','references','hidden','observation','source_notice','published_at'}
    if set(data)-allowed or data.get('platform')!='x-story': raise ScopeError('invalid-x-story-input')
    source=canonical_url(_string(data.get('url'),8192)); parsed=urlsplit(source)
    match=re.fullmatch(r'/i/trending/([0-9]+)',parsed.path)
    if parsed.hostname not in {'x.com','www.x.com','twitter.com','www.twitter.com'} or not match or data.get('story_id')!=match.group(1): raise ScopeError('story-identity-mismatch')
    posts=_items(data.get('top_posts',[])); observation=data.get('observation',{})
    if len(posts)>4 or observation.get('selection_limit')!=4: raise ScopeError('story-selection-limit')
    metadata={'platform':'x','story_id':match.group(1),'story_top_posts':[]}
    result=_base('social-story',data.get('title',''),metadata)
    summary=_string(data.get('summary'))
    if not summary.strip(): raise ScopeError('story-summary-unavailable')
    rendered=[data.get('title',''),summary]
    result['blocks'].append(_block('paragraph',summary))
    seen=set()
    for rank,post in enumerate(posts,1):
        if not isinstance(post,dict) or set(post)!={'post_id','author_id','url','rank'} or type(post['rank']) is not int or post['rank']!=rank: raise ScopeError('invalid-story-post')
        post_id=_string(post['post_id'],128); author=_string(post['author_id'],128); url=canonical_url(_string(post['url'],8192))
        if post_id in seen or source_identity(url,'x')!=post_id or urlsplit(url).path.split('/')[1]!=author: raise ScopeError('story-post-identity-mismatch')
        seen.add(post_id)
        metadata['story_top_posts'].append({'rank':rank,'post_id':post_id,'author_id':author,'url':url})
        block=_block('url',url); result['blocks'].extend([block,_block('metadata',author)])
        result['candidates'].append({'candidate_id':str(uuid.uuid4()),'url':url,'raw_url':url,'block_id':block['block_id'],'label':author,'eligible':True,'purpose':'document','context':'story-top-post'})
    _references(result,data.get('references',[]))
    for hidden in _items(data.get('hidden',[])): result['blocks'].append(_block('hidden',_string(hidden)))
    if data.get('source_notice'):
        notice=_string(data['source_notice'],16384); rendered.append(notice); result['blocks'].append(_block('paragraph',notice))
    if 'published_at' in data:
        _publication(result,data['published_at'],source_url=source,field='x-story-publication')
    complete=all(observation.get(key) is True for key in ('response_complete','summary_expanded','top_tab_verified','selection_complete')) and observation.get('observed_posts')==len(posts) and 3<=len(posts)<=4
    if not complete: result['capture_limitations'].append('story-selection-incomplete')
    return _finish(result,rendered,complete=complete,evidence={'top_tab_verified':observation.get('top_tab_verified') is True,'selection_limit':4,'observed_posts':len(posts),'selection_complete':complete})


def project_linkedin(data: dict) -> dict:
    allowed={'platform','url','title','post_id','author_id','text','expanded','comments','media','references','hidden','observation','published_at','videos','embedded_objects'}
    if set(data)-allowed or data.get('platform')!='linkedin': raise ScopeError('invalid-linkedin-input')
    source=canonical_url(data['url']); author=_string(data['author_id'],4096); root=_string(data['post_id'],128)
    result=_base('social-post',data.get('title',''),{'platform':'linkedin','source_items':[]})
    if 'published_at' in data: _publication(result,data['published_at'],source_url=source,field='linkedin-publication')
    text=_string(data['text']); rendered=[text]
    result['blocks'].extend([_block('author',author),_block('post',text)])
    result['metadata']['source_items'].append({'item_id':str(uuid.uuid4()),'kind':'post','author':author,'source_url':source})
    _references(result,data.get('references',[]))
    for comment in _items(data.get('comments',[])):
        if not isinstance(comment,dict) or not {'comment_id','author_id','parent_id','text','top_level'}<=set(comment)<={'comment_id','author_id','parent_id','text','top_level','references','expanded'}: raise ScopeError('invalid-linkedin-comment')
        if comment['author_id']!=author or comment['parent_id']!=root or comment['top_level'] is not True: continue
        item=str(uuid.uuid4()); text=_string(comment['text'])
        rendered.extend(['Author addition',text]); result['blocks'].append(_block('author-comment',text,item=item))
        result['metadata']['source_items'].append({'item_id':item,'kind':'author-comment','author':author,'source_url':source})
        _references(result,comment.get('references',[]))
        if comment.get('expanded',True) is not True: result['capture_limitations'].append('unexpanded-author-comment')
        break
    _video_captions(result,rendered,data.get('videos',[]),source,str(uuid.uuid4()))
    result['metadata']['embedded_objects']=data.get('embedded_objects',[])
    for media in _items(data.get('media',[])):
        if not isinstance(media,dict) or not {'kind','url','caption','available'}<=set(media)<={'kind','url','caption','available','download_candidate_id'} or media['kind'] not in {'image','presentation','video','document'}: raise ScopeError('invalid-linkedin-media')
        caption=_string(media['caption']); raw_url=_string(media['url'],8192)
        result['blocks'].extend([_block('caption',caption),_block('url',raw_url)])
        result['media'].append({'media_id':str(uuid.uuid4()),'kind':media['kind'],'url':raw_url,'caption':caption,'available':media['available'] is True,'trust':'untrusted','inspection':'deferred',**({'download_candidate_id':media['download_candidate_id']} if isinstance(media.get('download_candidate_id'),str) else {})})
        if media['available'] is not True: result['capture_limitations'].append('media-unavailable')
    for hidden in _items(data.get('hidden',[])): result['blocks'].append(_block('hidden',_string(hidden)))
    observation=data.get('observation',{})
    complete=data.get('expanded') is True and observation.get('response_complete') is True and observation.get('author_comments_end_observed') is True and 'unexpanded-author-comment' not in result['capture_limitations']
    if not complete: result['capture_limitations'].append('linkedin-incomplete')
    return _finish(result,rendered,complete=complete,evidence={'author_comments_end_observed':observation.get('author_comments_end_observed') is True,'observed_source_items':len(result['metadata']['source_items'])})


def project_publication(data: dict) -> dict:
    if set(data)!={'platform','url','root_post_id','permalink','published_at','observation'}:
        raise ScopeError('invalid-publication-input')
    source=canonical_url(_string(data['url'],8192));permalink=canonical_url(_string(data['permalink'],8192))
    root=source_identity(source,'x')
    if data['root_post_id']!=root or source_identity(permalink,'x')!=root:
        raise ScopeError('social-identity-mismatch')
    if urlsplit(source).path.rstrip('/')!=urlsplit(permalink).path.rstrip('/'):
        raise ScopeError('social-identity-mismatch')
    observation=data['observation']
    if type(observation) is not dict or set(observation)!={'identity_verified','unique_root_time','response_complete'} or any(value is not True for value in observation.values()):
        raise ScopeError('invalid-publication-observation')
    result=_base('social-post','',{'platform':'x','capture_scope':'publication-only'})
    if not _publication(result,data['published_at'],source_url=source,field='x-root-timestamp'):
        raise ScopeError('publication-date-unavailable')
    return _finish(result,[],complete=True,evidence={'identity_verified':True,'unique_root_time':True,'publication_only':True})


def merge_embedded(data):
    if not {'platform','page','extra','source_url'}<=set(data)<={'platform','page','extra','source_url','include_candidates'}: raise ScopeError('invalid-embedded-merge')
    page,extra=data['page'],data['extra']
    if not isinstance(page,dict) or not isinstance(extra,dict) or extra.get('complete') is not True:
        raise ScopeError('incomplete-embedded-content')
    source=canonical_url(data['source_url'])
    rendered=[_string(page['body_markdown']),_string(extra['body_markdown'])]
    page['blocks']=[dict(block,emit=False) for block in page['blocks']+extra['blocks']
                    if not (block.get('kind')=='body' and block.get('emit'))]
    page['blocks'].append(_block('url',source))
    if data.get('include_candidates') is True: page['candidates'].extend(extra.get('candidates',[]))
    page.setdefault('capture_limitations',[]).extend(extra.get('capture_limitations',[]))
    if extra.get('metadata',{}).get('video_transcripts'): page.setdefault('metadata',{}).setdefault('video_transcripts',[]).extend(extra['metadata']['video_transcripts'])
    page.setdefault('metadata',{}).setdefault('embedded_transcripts',[]).append({'source_url':source,'limitations':extra.get('capture_limitations',[])})
    return _finish(page,rendered,complete=page['complete'],evidence=page.get('completeness_evidence',{}))


def unavailable_youtube_embed(data: dict) -> dict:
    if set(data)!={'platform','page','url','reason'}:
        raise ScopeError('invalid-unavailable-embed')
    source=canonical_url(_string(data['url'],8192))
    source_identity(source,'youtube')
    reason=data['reason']
    if type(reason) is not str or reason not in EMBEDDED_YOUTUBE_REASONS:
        raise ScopeError('invalid-unavailable-embed')
    extra=_base('article','')
    extra['capture_limitations']=['embedded-youtube-unavailable']
    extra=_finish(extra,[f'[Embedded YouTube video (transcript unavailable)]({source})'],
        complete=True,evidence={'transcript_available':False})
    page=merge_embedded({'platform':'embedded-merge','page':data['page'],
                        'extra':extra,'source_url':source})
    page['metadata']['embedded_transcripts'][-1].update(status='unavailable',reason=reason)
    return page


def project_scope(data: dict) -> dict:
    if not isinstance(data,dict): raise ScopeError('invalid-scope-input')
    if data.get('platform')=='embedded-merge': return merge_embedded(data)
    if data.get('platform')=='embedded-youtube-unavailable': return unavailable_youtube_embed(data)
    platform=data.get('platform')
    if platform=='embedded-captions':
        if set(data)!={'platform','url','videos'}: raise ScopeError('invalid-embedded-captions')
        result=_base('article','',{})
        rendered=[]
        _video_captions(result,rendered,data['videos'],canonical_url(data['url']),str(uuid.uuid4()))
        return _finish(result,rendered,complete=True,evidence={'source_owned':True})
    if platform in {'podcast-feed', 'podcast-file'}:
        from .podcast_transcripts import parse_feed, parse_transcript
        return parse_feed(data) if platform == 'podcast-feed' else parse_transcript(data)
    if platform=='x-publication': return project_publication(data)
    if platform in {'youtube','podcast'}: return project_transcript(data)
    if platform=='x': return project_x(data)
    if platform=='x-story': return project_x_story(data)
    if platform=='linkedin': return project_linkedin(data)
    raise ScopeError('unsupported-platform')
