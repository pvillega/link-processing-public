"""Caption-only acquisition; hostile playlists/VTT are parsed offline in workers.

Acquisition URLs (including transient CDN signatures) never become provenance.
Every network operation is an HTTPS read under the owning video's exact CDN
identity. This module never requests AV variants, keys, initialization media,
browser cookies or authenticated platform APIs.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import uuid

from link_processing.collect.egress import ReadGrant, PublicHTTPBroker
from link_processing.collect.adapters import AdapterError, IsolatedDispatcher
from link_processing.collect.hls_captions import CAPTION_LIMITATIONS
from link_processing.contracts import strict_json, sha256_bytes


PLAYLIST_TYPES=('application/vnd.apple.mpegurl','application/x-mpegurl','audio/mpegurl','audio/x-mpegurl','text/plain')
VTT_TYPES=('text/vtt','text/plain')
MAX_SEGMENTS=128
MAX_CAPTION_BYTES=2*1024*1024


@dataclass(frozen=True)
class CaptionReadGrant(ReadGrant):
    media_kind: str = ''
    media_id: str = ''
    extension: str = '.m3u8'

    def validate_target(self,target:str,*,redirect:bool):
        parsed=super().validate_target(target,redirect=redirect)
        if self.media_kind not in {'ext_tw_video','amplify_video'} or not re.fullmatch(r'[0-9]{1,30}',self.media_id) or self.extension not in {'.m3u8','.vtt'}:
            raise AdapterError('invalid-caption-grant')
        prefix='/'+self.media_kind+'/'+self.media_id+'/'
        prefixes=(prefix,'/subtitles/'+self.media_kind+'/'+self.media_id+'/') if self.extension=='.vtt' else (prefix,)
        matched=next((value for value in prefixes if parsed.path.startswith(value)),None)
        suffix=parsed.path[len(matched):] if matched else ''
        endings=('.vtt','.webvtt') if self.extension=='.vtt' else ('.m3u8',)
        if parsed.scheme!='https' or parsed.host!='video.twimg.com' or matched is None or not re.fullmatch(r'(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+',suffix) or any(part in {'.','..'} for part in suffix.split('/')) or not suffix.endswith(endings):
            raise AdapterError('caption-target-denied')
        return parsed


class HLSCaptionCollector:
    def __init__(self,broker:PublicHTTPBroker,dispatcher:IsolatedDispatcher):
        self.broker,self.dispatcher=broker,dispatcher

    def _parse(self,payload:dict) -> dict:
        result=self.dispatcher.dispatch('hls_captions',payload)
        if not result.ok or result.output is None: raise AdapterError('caption-parser-failed')
        try: value=strict_json(result.output.read(),max_bytes=24*1024*1024)
        finally: result.output.close()
        if not isinstance(value,dict) or value.get('schema_version')!=1: raise AdapterError('invalid-caption-result')
        if value.get('status')=='unavailable':
            if set(value)!={'schema_version','status','limitation'} or value['limitation'] not in CAPTION_LIMITATIONS: raise AdapterError('invalid-caption-result')
            raise AdapterError(value['limitation'])
        return value

    def _read(self,url:str,candidate:dict,*,extension:str,role:str):
        grant=CaptionReadGrant(url,purpose='transcript',allowed_hosts=('video.twimg.com',),
            allow_transient_signature=True,platform='x',account='configured-laptop',
            expected_content_types=PLAYLIST_TYPES if extension=='.m3u8' else VTT_TYPES,
            media_kind=candidate['media_kind'],media_id=candidate['media_id'],extension=extension)
        grant.validate_target(url,redirect=False)
        path=self.dispatcher.quarantine/(uuid.uuid4().hex+'.caption')
        try:
            response=self.broker.fetch(grant,path)
            if response.size>MAX_CAPTION_BYTES or not response.response_complete: raise AdapterError('caption-byte-limit')
            if response.content_type not in grant.expected_content_types: raise AdapterError('unverified-content-type')
            raw=response.path.read_bytes()
            if len(raw)!=response.size or sha256_bytes(raw)!=response.sha256: raise AdapterError('caption-fidelity-mismatch')
            try: text=raw.decode('utf-8-sig','strict')
            except UnicodeError: raise AdapterError('invalid-caption-encoding') from None
            evidence={'role':role,'sha256':response.sha256,'size':response.size,'content_type':response.content_type}
            return text,evidence,response.private_resolved_url or response.resolved_url
        finally: path.unlink(missing_ok=True)

    def capture(self,candidates:list[dict]) -> dict:
        if not isinstance(candidates,list) or len(candidates)>8: raise AdapterError('caption-candidate-limit')
        last='caption-playlist-unavailable'; best_progress=-1
        for candidate in candidates:
            progress=0
            try:
                master,master_evidence,master_url=self._read(candidate['url'],candidate,extension='.m3u8',role='master-playlist')
                parsed=self._parse({'operation':'master','text':master,'base_url':master_url})
                progress=1
                renditions=parsed['renditions']
                if not renditions: raise AdapterError('caption-no-subtitle-rendition')
                # Capture the publisher's default subtitle rendition, then its
                # autoselect choice, then source order; report language explicitly.
                eligible=[r for r in renditions if not r['forced']]
                if not eligible: raise AdapterError('caption-forced-only')
                selected=next((r for r in eligible if r['default']),None) or next((r for r in eligible if r['autoselect']),None) or eligible[0]
                playlist,playlist_evidence,playlist_url=self._read(selected['url'],candidate,extension='.m3u8',role='subtitle-playlist')
                manifest=self._parse({'operation':'playlist','text':playlist,'base_url':playlist_url})
                progress=2
                segments=manifest['segments']
                if manifest.get('endlist') is not True or manifest.get('media_sequence')!=0 or not 1<=len(segments)<=MAX_SEGMENTS: raise AdapterError('caption-playlist-incomplete')
                pieces=[]; proofs=[master_evidence,playlist_evidence]; total=0
                for segment in segments:
                    text,proof,_=self._read(segment['url'],candidate,extension='.vtt',role='subtitle-segment')
                    total+=proof['size']
                    if total>MAX_CAPTION_BYTES: raise AdapterError('caption-byte-limit')
                    pieces.append({'text':text,'duration_seconds':segment['duration_seconds'],'sequence':segment['sequence']})
                    proofs.append(proof)
                assembled=self._parse({'operation':'assemble','segments':pieces,'expected_segments':len(segments)})
                progress=3
                if assembled['evidence'].get('complete') is not True: raise AdapterError('caption-playlist-incomplete')
                if not any(cue['text'].strip() for cue in assembled['cues']): raise AdapterError('caption-track-empty')
                return {'status':'available','kind':'subtitles','label':selected['name'],'language':selected['language'],
                    'automatic_captions':None,'cues':assembled['cues'],'timeline_basis':assembled['timeline_basis'],
                    'evidence':dict(assembled['evidence'],media_kind=candidate['media_kind'],media_id=candidate['media_id'],
                        rendition_count=len(renditions),rendition_selection='publisher-default-autoselect-order',files=proofs)}
            except Exception as error:
                code=getattr(error,'code','caption-acquisition-failed')
                code=code if isinstance(code,str) and re.fullmatch(r'[a-z0-9-]{1,80}',code) else 'caption-acquisition-failed'
                # Shared pacing stops subsequent browser/media work after denial
                # or rate limits. Do not try alternate identities or endpoints.
                if code in {'access-denied','rate-limited','repeated-rate-limit','retry-budget','bot-challenge','request-budget','time-budget','byte-budget'}:
                    last=code; break
                # Observed media variants are not masters. Their later parser
                # failures must not hide a genuine subtitle acquisition error.
                if progress>=best_progress: last=code; best_progress=progress
        return {'status':'unavailable','limitation':last}
