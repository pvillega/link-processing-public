"""Existing personal Chrome bridge with fixed, task-scoped operations.

This is the explicitly chosen normal-browser consumption mode. It validates
agent navigation and constrains agent actions; personal-profile page scripts,
extensions, other tabs and normal subresource traffic remain outside this gate.
No browser snapshots/evaluation output is returned to the coordinating agent.
"""
from __future__ import annotations
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import selectors
import signal
import socket
import time
import subprocess
import uuid
from urllib.parse import urlsplit
from typing import Callable

from link_processing.collect.adapters import AdapterError, IsolatedDispatcher, ExtractionHandle, adapter_for_url
from link_processing.collect.egress import ReadGrant, PublicHTTPBroker, FetchResult
from link_processing.collect.pacing import PacingGate
from link_processing.collect.url_policy import resolve_public, parse_url
from link_processing.diagnostics import safe_diagnostic


class BrowserError(AdapterError):
    """Operational diagnostics from trusted code; never subprocess/source prose."""
    def __init__(self, code: str, diagnostic: dict):
        self.diagnostic = safe_diagnostic(diagnostic)
        super().__init__(code)


def _process_error(code: str, reason: str, started: float, size: int, **detail) -> BrowserError:
    return BrowserError(code, {"stage": "capture", "browser_phase": "process", "reason": reason,
        "elapsed_ms": max(0, int((time.monotonic()-started)*1000)), "response_bytes": size,
        "retryable": reason == "deadline", **detail})


def _bounded_browser_process(argv:list[str],input_data:bytes|None,timeout:float,max_bytes:int,environment:dict[str,str]) -> bytes:
    """Bound pipes before allocation; discard all stderr and raw error text."""
    started=time.monotonic()
    try:
        process=subprocess.Popen(argv,stdin=subprocess.PIPE if input_data else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=environment,start_new_session=True)
    except FileNotFoundError:
        raise _process_error('browser-operation-failed','executable-unavailable',started,0) from None
    except PermissionError:
        raise _process_error('browser-operation-failed','executable-denied',started,0) from None
    except OSError:
        raise _process_error('browser-operation-failed','process-launch-failed',started,0) from None
    selector=selectors.DefaultSelector(); output=bytearray(); deadline=started+timeout
    pending_input=memoryview(input_data or b''); input_offset=0
    try:
        if input_data:
            # Installed scripts may exceed pipe capacity. Deliver them without
            # blocking so a stalled CLI cannot defeat the total deadline.
            os.set_blocking(process.stdin.fileno(),False)
            selector.register(process.stdin,selectors.EVENT_WRITE,'stdin')
        os.set_blocking(process.stdout.fileno(),False)
        selector.register(process.stdout,selectors.EVENT_READ,'stdout')
        while selector.get_map():
            remaining=deadline-time.monotonic()
            if remaining<=0: raise _process_error('browser-time-budget','deadline',started,len(output),timeout_ms=int(timeout*1000))
            for key,_ in selector.select(min(.1,remaining)):
                if key.data=='stdin':
                    try:
                        sent=os.write(key.fileobj.fileno(),pending_input[input_offset:input_offset+65536])
                    except BlockingIOError:
                        continue
                    input_offset+=sent
                    if input_offset==len(pending_input):
                        selector.unregister(key.fileobj)
                        process.stdin.close()
                    continue
                try:
                    chunk=os.read(key.fileobj.fileno(),min(65536,max_bytes-len(output)+1))
                except BlockingIOError:
                    continue
                if not chunk: selector.unregister(key.fileobj); continue
                if len(output)+len(chunk)>max_bytes: raise _process_error('browser-output-budget','response-byte-limit',started,len(output)+len(chunk))
                output.extend(chunk)
        remaining=deadline-time.monotonic()
        if remaining<=0: raise _process_error('browser-time-budget','deadline',started,len(output),timeout_ms=int(timeout*1000))
        status=process.wait(timeout=remaining)
        if status!=0:
            detail={'process_exit_code':status} if status>0 else {'process_signal':-status}
            raise _process_error('browser-operation-failed','command-exit',started,len(output),**detail)
        return bytes(output)
    except subprocess.TimeoutExpired:
        raise _process_error('browser-time-budget','deadline',started,len(output),timeout_ms=int(timeout*1000)) from None
    except (OSError,subprocess.SubprocessError):
        raise _process_error('browser-operation-failed','process-io-failed',started,len(output)) from None
    finally:
        selector.close()
        try: os.killpg(process.pid,signal.SIGKILL)
        except ProcessLookupError: pass
        process.wait()
        if process.stdout: process.stdout.close()
        if process.stdin and not process.stdin.closed: process.stdin.close()


@dataclass(frozen=True)
class BrowserSettings:
    endpoint: str
    session: str = 'laptop-links'
    accepted_mode: str = 'existing-session-constrained'
    executable: str = 'agent-browser'
    timeout_seconds: int = 30
    max_actions: int = 24  # Per resource, including its same-document quote reads.
    max_total_actions: int = 2400  # Aggregate allowance for one supervisor invocation.
    max_output_bytes: int = 24*1024*1024

class ExistingChromeMediator:
    def __init__(self,settings:BrowserSettings,pacing:PacingGate,dispatcher:IsolatedDispatcher,*,resolver:Callable=resolve_public,attachment_broker:PublicHTTPBroker|None=None,captions_collector=None,reference_policy=None):
        try:
            endpoint=urlsplit(settings.endpoint)
            port=endpoint.port
        except (TypeError,ValueError):
            raise AdapterError('invalid-browser-setup') from None
        if port is not None and not 1<=port<=65535: raise AdapterError('invalid-browser-setup')
        if endpoint.scheme not in {'ws','wss'} or endpoint.hostname not in {'127.0.0.1','::1','localhost'} or endpoint.username or endpoint.password or not endpoint.path.startswith('/devtools/browser/') or settings.accepted_mode!='existing-session-constrained' or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',settings.session): raise AdapterError('invalid-browser-setup')
        if not 1<=settings.timeout_seconds<=60 or not 1<=settings.max_actions<=100 or not 1<=settings.max_total_actions<=100000: raise AdapterError('invalid-browser-budget')
        self.settings,self.pacing,self.dispatcher,self.resolver=settings,pacing,dispatcher,resolver
        self.actions=0; self.total_actions=0; self.target_id=None; self.tab_created=False
        self._bridge_checked=False
        self.attachment_broker=attachment_broker
        self.captions_collector=captions_collector
        self.reference_policy=reference_policy
        self._media_candidates:dict[str,str]={}
        self._caption_playlist_candidates:dict[tuple[str,int],list[dict]]={}
        self._caption_video_identities:dict[tuple[str,int],dict|None]={}
        self._caption_request_started_ms:int|None=None
        self._action_location:str|None=None
        self._pacing_host:str|None=None
        worker_root=Path(__file__).resolve().parents[3]/'workers'
        article_scope=(worker_root/'browser_x_article.js').read_text()
        self.article_scope=article_scope
        projection=(worker_root/'browser_projection.js').read_text()
        self.projection='('+projection+')(false,'+article_scope+')'
        self.access_projection='('+projection+')(true,'+article_scope+')'
        self._checking_challenge=False
        self._last_pacing_count=None
        social=(worker_root/'browser_scope_projection.js').read_text()
        self.social_projection='(() => { const access='+self.access_projection+'; if(access.status==="bot-challenge")return {schema_version:1,status:"bot-challenge"}; const article=('+article_scope+')(); if(article?.standalone)return {schema_version:1,status:"captured",mode:"article",data:{platform:"x-article",url:location.href}}; return ('+social+'); })()'
        popup=(worker_root/'browser_substack.js').read_text()
        self.popup_inspect='('+popup+')(false)'
        self.popup_dismiss='(() => { const access='+self.access_projection+'; if(access.status==="bot-challenge")return {schema_version:1,status:"bot-challenge"}; return ('+popup+')(true); })()'
        cookies=(worker_root/'browser_cookies.js').read_text()
        self.cookie_inspect='('+cookies+')(false)'
        self.cookie_reject='(() => { const access='+self.access_projection+'; if(access.status==="bot-challenge")return {schema_version:1,status:"bot-challenge"}; return ('+cookies+')(true); })()'
        aggregator=(worker_root/'browser_aggregator.js').read_text()
        self.aggregator_projection='(() => { const access='+self.access_projection+'; if(access.status==="bot-challenge")return {schema_version:1,status:"bot-challenge"}; return ('+aggregator+'); })()'
        self.publication_projection=(worker_root/'browser_publication_projection.js').read_text()
        self.expansion=(worker_root/'browser_expand.js').read_text()
        self.scrolling=(worker_root/'browser_scroll.js').read_text()
        # Installed URL-only read. It precedes all expansion/content projection
        # so an approved short-link redirect selects the destination adapter.
        self.location_projection='(() => ({schema_version:1,url:location.href}))()'

    def _adapter(self,url):
        adapter=adapter_for_url(url,self.reference_policy)
        if adapter=='unsupported-repository-route': raise AdapterError('unsupported-repository-route')
        return adapter

    def _bridge_preflight(self) -> None:
        """TCP health of the configured loopback control endpoint, not CDP health."""
        endpoint=urlsplit(self.settings.endpoint)
        started=time.monotonic()
        try:
            with socket.create_connection((endpoint.hostname,endpoint.port or (443 if endpoint.scheme=='wss' else 80)),
                                          timeout=min(2,self.settings.timeout_seconds)):
                pass
        except TimeoutError:
            raise BrowserError('browser-operation-failed',{'stage':'capture','browser_phase':'bridge',
                'reason':'bridge-timeout','elapsed_ms':max(0,int((time.monotonic()-started)*1000)), 'retryable':True}) from None
        except ConnectionRefusedError:
            raise BrowserError('browser-operation-failed',{'stage':'capture','browser_phase':'bridge',
                'reason':'bridge-unreachable','elapsed_ms':max(0,int((time.monotonic()-started)*1000)), 'retryable':True}) from None
        except OSError:
            raise BrowserError('browser-operation-failed',{'stage':'capture','browser_phase':'bridge',
                'reason':'bridge-connect-failed','elapsed_ms':max(0,int((time.monotonic()-started)*1000)), 'retryable':True}) from None
        self._bridge_checked=True

    def _operation_name(self,args:list[str],stdin:str|None) -> str:
        if args[:2]==['tab','new']: return 'create-tab'
        if len(args)==2 and args[0]=='tab': return 'create-tab'
        if args[:1]==['open']: return 'navigate'
        if args[:1]==['wait']: return 'wait-ready'
        if args[:2]==['network','requests']: return 'network-clear' if '--clear' in args else 'network-observe'
        if args==['eval','--stdin']:
            if stdin==self.location_projection: return 'observe-location'
            if stdin in {self.projection,self.aggregator_projection}: return 'project-main'
            if stdin==self.access_projection: return 'observe-access'
            if stdin==self.social_projection: return 'project-social'
            if stdin==self.publication_projection: return 'project-social'
            if stdin in {self.expansion,self.popup_inspect,self.popup_dismiss,self.cookie_inspect,self.cookie_reject}: return 'expand'
            if stdin==self.scrolling: return 'scroll'
        return 'unknown'

    def _browser_error(self,code:str,phase:str,reason:str,**detail) -> BrowserError:
        return BrowserError(code,{'stage':'capture','browser_phase':phase,'reason':reason,
            'browser_actions':self.actions,'browser_total_actions':self.total_actions,'retryable':False,**detail})

    @staticmethod
    def _stable_caption_observation(current:dict,previous:dict) -> None:
        """Two exact passive snapshots are evidence, never transcript invention."""
        prior_posts={post.get('post_id'):post for post in previous.get('posts',[]) if isinstance(post,dict)}
        for post in current.get('posts',[]):
            prior=prior_posts.get(post.get('post_id'),{})
            prior_videos={video.get('video_index'):video for video in prior.get('videos',[]) if isinstance(video,dict)}
            for video in post.get('videos',[]):
                previous_tracks=prior_videos.get(video.get('video_index'),{}).get('tracks',[])
                for track in video.get('tracks',[]):
                    key=tuple(track.get(field) for field in ('kind','language','label'))
                    matches=[other for other in previous_tracks if tuple(other.get(field) for field in ('kind','language','label'))==key]
                    if len(matches)!=1: continue
                    before=matches[0]
                    comparable=lambda value:{field:item for field,item in value.items() if field!='observation'}|{'observation':{field:item for field,item in value.get('observation',{}).items() if field!='stable_cues_observed'}}
                    track['observation']['stable_cues_observed']=comparable(track)==comparable(before)

    def _pacing_platform(self, platform: str) -> str:
        if platform == 'x-article':
            return 'x'
        if platform in {'x','linkedin','youtube'}:
            return platform
        if self._pacing_host is None:
            raise AdapterError('browser-pacing-host-unavailable')
        return 'host:'+self._pacing_host

    def _operation(self,args:list[str],*,platform:str,stdin:str|None=None) -> dict:
        operation=self._operation_name(args,stdin)
        guarded=stdin in {self.expansion,self.scrolling,self.access_projection,self.popup_inspect,self.popup_dismiss,self.cookie_inspect,self.cookie_reject}
        if guarded:
            if self._action_location is None:
                raise self._browser_error('browser-target-changed','tab','target-changed',browser_operation=operation)
            # This check and the installed action execute in the same JS task.
            # An asynchronous redirect cannot swap the validated page between
            # the guard and a click/scroll. The URL is data in a JSON literal;
            # no source-selected script, selector or operation is evaluated.
            stdin='(() => { if (location.href !== '+json.dumps(self._action_location)+') return {schema_version:1,target_changed:true}; return (\n'+stdin+'\n); })()'
        self.actions+=1
        if self.actions>self.settings.max_actions:
            raise self._browser_error('browser-action-budget','process','action-budget',browser_operation=operation)
        if self.total_actions>=self.settings.max_total_actions:
            raise self._browser_error('browser-batch-action-budget','process','batch-action-budget',browser_operation=operation)
        self.total_actions+=1
        # Only internal callers can choose these fixed commands. There is no public
        # eval/action method taking a source/model command, selector or script.
        base=[self.settings.executable,'--session',self.settings.session,'--pin-tab','--cdp',self.settings.endpoint,'--json','--no-webmcp','--no-auto-dialog']
        try:
            if not self._bridge_checked: self._bridge_preflight()
            with self.pacing.operation(self._pacing_platform(platform),'configured-laptop',
                                       **({'inspect_challenge':True} if self._checking_challenge else {})) as feedback:
                environment={k:v for k,v in os.environ.items() if k in {'PATH','HOME','XDG_RUNTIME_DIR','XDG_CONFIG_HOME','XDG_CACHE_HOME','LANG'}}
                output=_bounded_browser_process(base+args,stdin.encode() if stdin else None,self.settings.timeout_seconds,self.settings.max_output_bytes,environment)
            self._last_pacing_count=getattr(feedback,'operation_count',None)
        except BrowserError as error:
            detail=dict(error.diagnostic)
            # A cached healthy control port may have dropped mid-job. Recheck
            # only after command failure, without parsing any CLI error prose.
            if detail.get('reason')=='command-exit':
                try: self._bridge_preflight()
                except BrowserError as bridge_error: detail.update(bridge_error.diagnostic)
            detail.update(browser_operation=operation,browser_actions=self.actions,browser_total_actions=self.total_actions)
            raise BrowserError(error.code,detail) from None
        try: envelope=json.loads(output)
        except (ValueError,UnicodeError,RecursionError):
            raise self._browser_error('browser-operation-failed','protocol','invalid-envelope-json',
                                      browser_operation=operation,response_bytes=len(output)) from None
        if not isinstance(envelope,dict) or 'success' in envelope and type(envelope['success']) is not bool:
            raise self._browser_error('browser-operation-failed','protocol','invalid-envelope-shape',browser_operation=operation)
        if envelope.get('success') is False:
            raise self._browser_error('browser-operation-failed','protocol','command-reported-failure',browser_operation=operation)
        data=envelope.get('data',envelope)
        if not isinstance(data,dict):
            raise self._browser_error('browser-operation-failed','protocol','invalid-command-data',browser_operation=operation)
        if guarded and isinstance(data.get('result'),dict) and data['result'].get('target_changed') is True:
            raise self._browser_error('browser-target-changed','tab','target-changed',browser_operation=operation)
        # agent-browser pinned target fails if closed instead of switching tabs.
        target=data.get('targetId')
        if target:
            if type(target) is not str or len(target)>256:
                raise self._browser_error('browser-operation-failed','protocol','invalid-command-data',browser_operation=operation)
            if self.target_id is not None and target!=self.target_id:
                raise self._browser_error('browser-target-changed','tab','target-changed',browser_operation=operation)
            self.target_id=target
        return data

    def _scope_observation(self,platform:str) -> dict:
        """Installed passive SPA-readiness retries, bounded by action budgets."""
        transient={'unsupported-platform-scope','story-summary-unavailable','story-top-scope-unverified','transcript-unavailable'}
        for attempt in range(4):
            captured=self._operation(['eval','--stdin'],platform=platform,stdin=self.social_projection)
            value=captured.get('result',captured) if isinstance(captured,dict) else {}
            if not isinstance(value,dict):
                raise self._browser_error('browser-projection-failed','projection','projection-shape',browser_operation='project-social')
            if not isinstance(value.get('status'),str) or 'data' in value and not isinstance(value['data'],dict):
                raise self._browser_error('browser-projection-failed','projection','projection-shape',browser_operation='project-social')
            if value.get('status')=='bot-challenge':
                with self.pacing.operation(platform,'configured-laptop') as feedback: feedback.challenge=True
                raise self._browser_error('bot-challenge','projection','projection-status',browser_operation='project-social',browser_status='bot-challenge')
            # Media request URLs can carry transient signatures. Strip this
            # separate private channel before any scoped review/worker output.
            self._register_caption_playlists(value)
            if value.get('status') not in transient or attempt==3: return value
            # Every next passive observation waits through the shared randomized
            # platform pacing gate; no busy loop or source-selected operation.
        raise self._browser_error('browser-projection-failed','projection','projection-status',browser_operation='project-social')

    def _register_caption_playlists(self,projection:dict) -> None:
        candidates=projection.pop('private_video_playlists',[])
        identities=projection.pop('private_video_identities',[])
        if not isinstance(candidates,list) or len(candidates)>64 or not isinstance(identities,list) or len(identities)>64: raise AdapterError('scope-byte-limit')
        data=projection.get('data',{})
        if data.get('platform')!='x': return
        observed={(post.get('post_id'),video.get('video_index')) for post in data.get('posts',[]) if isinstance(post,dict)
                  for video in post.get('videos',[]) if isinstance(video,dict)}
        for identity in identities:
            if not isinstance(identity,dict) or set(identity)!={'post_id','video_index','media_kind','media_id','association'}: continue
            key=(identity['post_id'],identity['video_index'])
            if type(key[0]) is not str or type(key[1]) is not int or key not in observed: continue
            if identity['media_kind'] not in {'ext_tw_video','amplify_video'} or type(identity['media_id']) is not str or not re.fullmatch(r'[0-9]{1,30}',identity['media_id']) or identity['association'] not in {'poster','player-thumbnail'}: continue
            if key in self._caption_video_identities:
                if self._caption_video_identities[key]!=identity:
                    self._caption_video_identities[key]=None
                    self._caption_playlist_candidates.pop(key,None)
            elif len(self._caption_video_identities)<64: self._caption_video_identities[key]=dict(identity)
        for candidate in candidates:
            if not isinstance(candidate,dict) or set(candidate)!={'post_id','video_index','media_kind','media_id','url','association','observation'}: continue
            key=(candidate['post_id'],candidate['video_index'])
            if type(key[0]) is not str or type(key[1]) is not int or key not in observed: continue
            confirmed=self._caption_video_identities.get(key)
            if confirmed is None or any(candidate.get(field)!=confirmed[field] for field in ('media_kind','media_id','association')): continue
            if candidate['media_kind'] not in {'ext_tw_video','amplify_video'} or type(candidate['media_id']) is not str or not re.fullmatch(r'[0-9]{1,30}',candidate['media_id']): continue
            if candidate['association'] not in {'poster','player-thumbnail'} or candidate['observation'] not in {'current-src','resource-timing','network-request'}: continue
            raw=candidate['url']
            if type(raw) is not str or len(raw)>8192: continue
            try: target=urlsplit(raw)
            except ValueError: continue
            expected=r'/'+candidate['media_kind']+'/'+candidate['media_id']+r'/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.m3u8'
            if target.scheme!='https' or target.netloc!='video.twimg.com' or target.username or target.password or not re.fullmatch(expected,target.path): continue
            stored=self._caption_playlist_candidates.setdefault(key,[])
            if len(stored)>=8 or any(item['url']==raw for item in stored): continue
            if sum(len(items) for items in self._caption_playlist_candidates.values())>=64: continue
            stored.append(dict(candidate))

    def _register_network_caption_playlists(self,scope:dict) -> None:
        """Use pinned-tab request URLs only, never request detail or bodies.

        Verified agent-browser 0.38.1 tracks the active page and its active
        iframe sessions; timestamps are host UNIX milliseconds. A capture-time
        lower bound and original player's observed media ID reject stale logs.
        """
        if self._caption_request_started_ms is None: return
        observed={(post.get('post_id'),video.get('video_index')) for post in scope.get('posts',[]) if isinstance(post,dict)
                  for video in post.get('videos',[]) if isinstance(video,dict)}
        identities=[identity for key,identity in self._caption_video_identities.items() if key in observed and identity is not None]
        if not identities: return
        data=self._operation(['network','requests','--filter','.m3u8'],platform='x')
        records=data.get('requests',[]) if isinstance(data,dict) else []
        if not isinstance(records,list) or len(records)>4096: raise AdapterError('browser-output-budget')
        now_ms=int(time.time()*1000);candidates=[]
        for record in records:
            if not isinstance(record,dict): continue
            # Read only these primitive fields. Headers, cookies, postData and
            # response headers/bodies cannot enter registries or source scope.
            raw=record.get('url');stamp=record.get('timestamp');method=record.get('method');status=record.get('status')
            if type(raw) is not str or len(raw)>8192 or type(stamp) is not int or not self._caption_request_started_ms<=stamp<=now_ms: continue
            if method!='GET' or status is not None and (type(status) is not int or not 200<=status<300): continue
            for identity in identities:
                try: target=urlsplit(raw)
                except ValueError: continue
                expected=r'/'+identity['media_kind']+'/'+identity['media_id']+r'/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.m3u8'
                if target.scheme!='https' or target.netloc!='video.twimg.com' or target.username or target.password or not re.fullmatch(expected,target.path): continue
                candidates.append({**identity,'url':raw,'observation':'network-request'})
                if len(candidates)==64: break
            if len(candidates)==64: break
        data=None;records=[]
        self._register_caption_playlists({'data':scope,'private_video_playlists':candidates})

    def _validated_destination(self,grant:ReadGrant,origin,url:str):
        """Validate a browser-observed destination without exposing page data."""
        from .egress import FetchError, pending_redirect
        from .url_policy import parse_url
        try:
            # An unchanged independently supplied document address is an
            # observation of the existing grant, not a page-derived redirect.
            # New destinations and all secondary reads retain action checks.
            unchanged=(grant.purpose=='document'
                and parse_url(url).url==origin.url==parse_url(grant.url).url)
            destination=grant.validate_target(url,redirect=not unchanged)
            if not grant.permits_redirect_edge(origin,destination):
                raise FetchError('redirect-grant-required')
        except Exception as error:
            if getattr(error,'code',None)=='redirect-grant-required':
                raise FetchError('redirect-grant-required',pending_redirect=pending_redirect(origin.url,url,self.resolver,target_observed=True)) from None
            raise
        self.resolver(destination)
        return destination

    def _observed_destination(self,grant:ReadGrant,origin,platform:str):
        data=self._operation(['eval','--stdin'],platform=platform,stdin=self.location_projection)
        value=data.get('result',data) if isinstance(data,dict) else None
        if (not isinstance(value,dict) or set(value)!={'schema_version','url'}
                or type(value['schema_version']) is not int or value['schema_version']!=1
                or not isinstance(value['url'],str) or len(value['url'])>8192):
            raise self._browser_error('browser-projection-failed','projection','projection-shape',browser_operation='observe-location')
        destination=self._validated_destination(grant,origin,value['url'])
        # Keep the actual observed URL privately: canonical identity removes
        # tracking/fragment fields and cannot bind a same-evaluation action.
        self._action_location=value['url']
        self._pacing_host=destination.host
        return destination

    def capture_publication(self,grant:ReadGrant) -> ExtractionHandle:
        """Only an X original permalink/time; other platforms use normal capture."""
        if self._adapter(grant.url)!='x' or not re.fullmatch(r'/[^/]+/status/[0-9]+/?',urlsplit(grant.url).path):
            return self.capture(grant)
        self.actions=0;self._action_location=None
        parsed=grant.validate_target(grant.url,redirect=False);self.resolver(parsed)
        if not self.tab_created:
            self._operation(['tab','new','--label','links-task-'+uuid.uuid4().hex,parsed.url],platform='x')
            self.tab_created=True
        else:self._operation(['open',parsed.url],platform='x')
        self._operation(['wait','--load','domcontentloaded'],platform='x')
        destination=self._observed_destination(grant,parsed,'x')
        if self._adapter(destination.url)!='x':raise AdapterError('capture-adapter-mismatch')
        for attempt in range(4):
            raw=self._operation(['eval','--stdin'],platform='x',stdin=self.publication_projection)
            value=raw.get('result',raw) if isinstance(raw,dict) else None
            if not isinstance(value,dict) or value.get('schema_version')!=1:raise AdapterError('browser-projection-failed')
            if value.get('status')=='captured':break
            if value.get('status')=='bot-challenge':
                with self.pacing.operation('x','configured-laptop') as feedback:feedback.challenge=True
                raise AdapterError('bot-challenge')
            if value.get('status')!='unsupported-platform-scope':raise AdapterError('browser-projection-failed')
        else:raise AdapterError('publication-date-unavailable')
        data=value.get('data')
        if not isinstance(data,dict) or data.get('platform')!='x-publication' or data.get('url')!=destination.url:
            raise AdapterError('publication-identity-mismatch')
        worker=self.dispatcher.scope(data)
        visits=(parsed.url,) if parsed.url==destination.url else (parsed.url,destination.url)
        return ExtractionHandle(worker,None,'x','scope_project',destination.url,visits,
            ('original',) if len(visits)==1 else ('original','redirect'))

    def capture(self,grant:ReadGrant) -> ExtractionHandle:
        # Each supplied or permitted reference resource gets its own finite
        # action budget. Roots/reference limits bound the overall batch; one
        # resource cannot spend another resource's expansion/quote allowance.
        self.actions=0
        self._caption_playlist_candidates.clear()
        self._caption_video_identities.clear()
        self._caption_request_started_ms=None
        self._action_location=None
        parsed=grant.validate_target(grant.url,redirect=False)
        self._pacing_host=parsed.host
        self.resolver(parsed)  # Validate agent-selected destination, normal rendering remains allowed.
        platform=self._adapter(grant.url)
        observe_requests=platform=='x' and self.captions_collector is not None
        created=not self.tab_created
        if created:
            self._operation(['tab','new','--label','links-task-'+uuid.uuid4().hex,'about:blank' if observe_requests else parsed.url],platform=platform)
            self.tab_created=True
        if observe_requests:
            # Enable URL logging before opening the source, then discard prior
            # task navigation records. These fixed operations read no bodies.
            self._operation(['network','requests','--filter','.m3u8'],platform='x')
            self._operation(['network','requests','--clear'],platform='x')
            self._caption_request_started_ms=int(time.time()*1000)
            self._operation(['open',parsed.url],platform=platform)
        elif not created:
            self._operation(['open',parsed.url],platform=platform)
        self._operation(['wait','--load','domcontentloaded'],platform=platform)
        destination=self._observed_destination(grant,parsed,platform)
        platform=self._adapter(destination.url)
        # A redirect to X can be discovered only after navigation. Begin
        # bounded passive logging now; never replay navigation or guess media.
        if platform=='x' and self.captions_collector is not None and not observe_requests:
            self._operation(['network','requests','--filter','.m3u8'],platform='x')
            self._operation(['network','requests','--clear'],platform='x')
            self._caption_request_started_ms=int(time.time()*1000)
            observe_requests=True
        self._dismiss_substack(platform, destination.url)
        if platform in {'x','linkedin','youtube'}:
            for _ in range(min(4,max(0,self.settings.max_actions-self.actions-2))):
                step=self._operation(['eval','--stdin'],platform=platform,stdin=self.expansion)
                step=step.get('result',step) if isinstance(step,dict) else {}
                if step.get('expanded') is not True: break
        observations=[]; previous_scope={}; story_posts=[]; story_seen=set()
        def observe_story(sample:dict) -> None:
            for post in sample.get('data',{}).get('top_posts',[]):
                ident=post.get('post_id')
                if ident in story_seen or len(story_posts)>=4: continue
                story_seen.add(ident);story_posts.append(dict(post,rank=len(story_posts)+1))
        is_story=platform=='x' and re.fullmatch(r'/i/trending/[0-9]+',urlsplit(destination.url).path) is not None
        if platform in {'x','linkedin','youtube'}:
            # Observe the main post twice without scrolling reader replies.
            # An unresolved known thread remains pending rather than widening
            # the capture to the comment timeline.
            sample=self._scope_observation(platform)
            observations.append(sample.get('display_observation',{}))
            previous_scope=sample.get('data',{})
            if is_story:
                observe_story(sample)
                # Only the story's Top timeline may be scrolled, never a post's
                # reply timeline. A fixed small allowance seeks four identities;
                # individual post content is collected as separate references.
                for _ in range(3):
                    story=sample.get('data',{})
                    if story.get('platform')!='x-story' or len(story_posts)>=4: break
                    if self.settings.max_actions-self.actions<3: break
                    step=self._operation(['eval','--stdin'],platform='x',stdin=self.scrolling)
                    step=step.get('result',step) if isinstance(step,dict) else {}
                    if step.get('scrolled') is not True: break
                    sample=self._scope_observation('x')
                    observations.append(sample.get('display_observation',{}))
                    observe_story(sample)
        data=self._scope_observation(platform) if platform in {'x','linkedin','youtube'} else self._operation(['eval','--stdin'],platform=platform,stdin=self.aggregator_projection if platform=='aggregator' else self.projection)
        # Verified agent-browser eval returns result as data.result.
        projection=data.get('result',data) if isinstance(data,dict) else None
        operation='project-social' if platform in {'x','linkedin','youtube'} else 'project-main'
        if not isinstance(projection,dict):
            raise self._browser_error('browser-projection-failed','projection','projection-shape',browser_operation=operation)
        if type(projection.get('schema_version')) is not int or projection['schema_version']!=1:
            raise self._browser_error('browser-projection-failed','projection','projection-schema',browser_operation=operation)
        if projection.get('status')=='bot-challenge':
            with self.pacing.operation(self._pacing_platform(platform),'configured-laptop') as feedback: feedback.challenge=True
            raise self._browser_error('bot-challenge','projection','projection-status',browser_operation=operation,browser_status='bot-challenge')
        status=projection.get('status')
        if status!='captured':
            code=status if isinstance(status,str) and status in {'unsupported-main-scope','scope-byte-limit','story-summary-unavailable','story-top-scope-unverified','story-post-selection-incomplete'} else 'browser-projection-failed'
            raise self._browser_error(code,'projection','projection-status',browser_operation=operation,browser_status=status)
        if (platform=='x' and projection.get('mode')=='article'
                and projection.get('data')==previous_scope
                and projection['data']=={'platform':'x-article','url':destination.url}):
            from dataclasses import replace
            handle=self._read_inline_article(destination)
            urls=(parsed.url,) if parsed.url==destination.url else (parsed.url,destination.url)
            roles=('original',) if len(urls)==1 else ('original','redirect')
            return replace(handle,adapter='x-article',visited_urls=urls,visit_roles=roles)
        if (platform in {'x','linkedin','youtube'} and (projection.get('mode')!='scope' or not isinstance(projection.get('data'),dict))
                or platform not in {'x','linkedin','youtube'} and (not isinstance(projection.get('html'),str) or not isinstance(projection.get('url'),str))):
            raise self._browser_error('browser-projection-failed','projection','projection-shape',browser_operation=operation)
        visit_urls=[parsed.url]; visit_roles=['original']
        if destination.url!=parsed.url: visit_urls.append(destination.url); visit_roles.append('redirect')
        projected_url=projection.get('data',{}).get('url','') if projection.get('mode')=='scope' else projection.get('url','')
        resolved=destination if projected_url==destination.url else self._validated_destination(grant,destination,projected_url)
        if self._adapter(resolved.url)!=platform: raise AdapterError('capture-adapter-mismatch')
        if resolved.url!=destination.url: visit_urls.append(resolved.url); visit_roles.append('redirect')
        if platform=='x' and projection.get('data',{}).get('platform')=='x':
            posts=projection['data'].get('posts',[])
            root=next((post for post in posts if post.get('post_id')==projection['data'].get('root_post_id')),None)
            previous=next((post for post in previous_scope.get('posts',[]) if root and post.get('post_id')==root.get('post_id')),None)
            # X renders standalone native articles at status URLs too. Their
            # read view has its own complete article scope; the reply timeline
            # is not evidence of article pagination or of an author thread.
            if (len(posts)==1 and root==previous and root is not None
                    and root.get('inline_article_url')==resolved.url and root.get('text')==''
                    and not any(root.get(key) for key in ('reply_to_id','quote_id','videos','images','native_article_url'))
                    and not projection.get('thread_navigation')):
                from dataclasses import replace
                handle=self._read_inline_article(resolved)
                return replace(handle,adapter='x-article',visited_urls=tuple(visit_urls),visit_roles=tuple(visit_roles))
        if platform in {'x','linkedin','youtube'}:
            if projection['data'].get('platform') not in ({'x','x-story'} if platform=='x' else {platform}):
                raise AdapterError('capture-adapter-mismatch')
            if platform=='linkedin':
                self._stable_caption_observation({'posts':[projection['data']]},{'posts':[previous_scope]})
            if platform=='youtube':
                transcript=projection['data']
                fields=('url','title','source_identity','transcript_source_url','segments','language','automatic_captions','channel')
                stable=bool(transcript.get('segments')) and all(transcript.get(field)==previous_scope.get(field) for field in fields)
                transcript['observation']['end_observed']=stable and transcript['observation'].get('end_observed') is True
                transcript['observation']['stable_transcript_observed']=stable
                # Two full visible-panel observations cannot prove server-side
                # caption completeness; preserve this exact capture boundary.
                transcript['observation']['topology']='displayed-transcript'
            elif platform=='x' and projection['data'].get('platform')=='x-story':
                story=projection['data']
                observe_story(projection)
                story['top_posts']=story_posts
                selected=story_posts
                previous=observations[-1] if observations else {}
                display=projection.get('display_observation',{})
                stable=display.get('post_ids')==previous.get('post_ids')
                terminal=len(selected)==4 or len(selected)>=3 and display.get('viewport_at_end') is True and display.get('loading') is False
                story['observation']['selection_complete']=stable and terminal and display.get('loading') is False
                story['observation']['observed_posts']=len(selected)
                if not is_story: raise AdapterError('browser-projection-failed')
            elif platform=='x':
                self._stable_caption_observation(projection['data'],previous_scope)
                display=projection.get('display_observation',{})
                posts=projection['data'].get('posts',[])
                stable=bool(observations and display.get('post_ids')==observations[-1].get('post_ids'))
                projection,thread_visits=self._complete_thread(projection,grant,destination,stable=stable)
                visit_urls.extend(thread_visits);visit_roles.extend(['thread']*len(thread_visits))
                posts=projection['data'].get('posts',[])
                display=projection.get('display_observation',{})
                terminal=display.get('boundary_observed') is True or display.get('viewport_at_end') is True
                if any(posts[i].get('reply_to_id') and posts[i]['reply_to_id']!=posts[i-1]['post_id'] for i in range(1,len(posts))): raise AdapterError('thread-relationship-mismatch')
                explicit=all(posts[i].get('reply_to_id')==posts[i-1]['post_id'] for i in range(1,len(posts)))
                projection['data']['observation']['thread_end_observed']=bool(display.get('stable_endpoints') is True and explicit and terminal and
                    display.get('loading') is False and display.get('ambiguous_relationship') is not True and
                    display.get('start_observed') is True)
                projection['data']['observation']['topology']=('explicit-replies' if len(posts)>1 else 'single-post') if explicit and display.get('stable_endpoints') else 'unverified'
                if observe_requests: self._register_network_caption_playlists(projection['data'])
                # Source-observed quote permalinks are private data; only the
                # fixed quote FSM can issue a validated read navigation. All
                # thread posts inherit the containing document's remaining2.
                quoted_registry=dict(projection.get('quote_urls',{}))
                queue=[(p.get('quote_id'),1) for p in posts if p.get('quote_id')]
                included={p['post_id'] for p in posts}; followed=set()
                quote_visits=0
                while queue and quote_visits<2:
                    quoted_id,distance=queue.pop(0)
                    if distance>2 or quoted_id in included or quoted_id in followed: continue
                    followed.add(quoted_id)
                    quoted_url=quoted_registry.get(quoted_id)
                    if not quoted_url: continue
                    try:
                        quote_grant=ReadGrant(quoted_url,purpose='quote',allowed_hosts=(resolved.host,),platform='x',account=grant.account,denied_urls=grant.denied_urls)
                        target=quote_grant.validate_target(quoted_url,redirect=True)
                        self.resolver(target)
                        from link_processing.collect.scope import source_identity
                        if source_identity(target.url,'x')!=quoted_id: continue
                        self._operation(['open',target.url],platform='x')
                        quote_visits+=1; visit_urls.append(target.url); visit_roles.append('quote')
                        self._operation(['wait','--load','domcontentloaded'],platform='x')
                        quote_destination=self._observed_destination(quote_grant,target,'x')
                        if source_identity(quote_destination.url,'x')!=quoted_id: continue
                        self._operation(['eval','--stdin'],platform='x',stdin=self.expansion)
                        prior_capture=self._scope_observation('x')
                        captured=self._scope_observation('x')
                        if captured.get('status')!='captured' or captured.get('mode')!='scope': continue
                        actual=captured.get('data',{})
                        self._stable_caption_observation(actual,prior_capture.get('data',{}))
                        actual_url=quote_grant.validate_target(actual.get('url',''),redirect=True)
                        if actual_url.url!=target.url: visit_urls.append(actual_url.url); visit_roles.append('redirect')
                        self.resolver(actual_url)
                        if actual.get('root_post_id')!=quoted_id: continue
                        quote_posts=actual.get('posts',[])
                        if not quote_posts or quote_posts[0].get('post_id')!=quoted_id: continue
                        ordered_quotes=all(quote_posts[i].get('timestamp','')<=quote_posts[i+1].get('timestamp','') for i in range(len(quote_posts)-1))
                        if not ordered_quotes: continue
                        if any(quote_posts[i].get('reply_to_id') and quote_posts[i]['reply_to_id']!=quote_posts[i-1]['post_id'] for i in range(1,len(quote_posts))): continue
                        quote_explicit=bool(len(quote_posts)>1 and all(quote_posts[i].get('reply_to_id')==quote_posts[i-1]['post_id'] for i in range(1,len(quote_posts))))
                        if not quote_explicit: projection['data']['observation']['topology']='displayed-contiguous'
                        if observe_requests: self._register_network_caption_playlists(actual)
                        for post in quote_posts:
                            if post['post_id'] not in included:
                                posts.append(post); included.add(post['post_id'])
                            if post.get('quote_id'): queue.append((post['quote_id'],distance+1))
                        quoted_registry.update(captured.get('quote_urls',{}))
                    except AdapterError as error:
                        if error.code in {'bot-challenge','browser-action-budget','browser-batch-action-budget','browser-target-changed'}: raise
                        continue
                    except ValueError: continue

            for media in projection['data'].get('media',[]):
                raw=media.get('url','')
                candidate=str(uuid.uuid4())
                try:
                    if media.get('available') is not True: raise ValueError('media-unavailable')
                    parse_url(raw,allow_secret_query=True,derived=True)
                    self._media_candidates[candidate]=raw
                    media['download_candidate_id']=candidate
                except ValueError:
                    media['available']=False
                media['url']=resolved.url
            if platform=='x' and self.captions_collector is not None:
                for post in projection['data'].get('posts',[]):
                    for video in post.get('videos',[]):
                        candidates=self._caption_playlist_candidates.get((post['post_id'],video['video_index']),[])
                        if candidates:
                            video['hls_captions']=self.captions_collector.capture(candidates)
                        else:
                            key=(post['post_id'],video['video_index'])
                            # No request is guessed from a thumbnail. These fixed
                            # outcomes make missing observation distinct from a
                            # publisher playlist with no subtitle rendition.
                            limitation=('caption-video-identity-unavailable' if key not in self._caption_video_identities
                                else 'caption-video-identity-conflict' if self._caption_video_identities[key] is None
                                else 'caption-playlist-not-observed')
                            video['hls_captions']={'status':'unavailable','limitation':limitation}
            worker=self.dispatcher.scope(projection['data'])
            return ExtractionHandle(worker,None,platform,'scope_project',resolved.url,tuple(visit_urls),tuple(visit_roles))
        if projection.get('videos'):
            previous=projection
            second=self._operation(['eval','--stdin'],platform=platform,stdin=self.aggregator_projection if platform=='aggregator' else self.projection)
            second=second.get('result',second)
            if second.get('status')!='captured' or second.get('url')!=resolved.url: raise AdapterError('embedded-video-scope-changed')
            projection=second
            self._stable_caption_observation({'posts':[projection]},{'posts':[previous]})
        worker=self.dispatcher.html(projection['html'],resolved.url,platform if platform in {'repository','documentation','podcast'} else 'article',response_complete=True,expected_pages=1,observed_pages=1,end_observed=projection.get('end_observed') is True and projection.get('complete') is True)
        handle=ExtractionHandle(worker,None,platform,'html_extract',resolved.url,tuple(visit_urls),tuple(visit_roles))
        if platform in {'aggregator','x-article'} or projection.get('videos'):
            from .embedded import read_worker, reseal
            value=read_worker(worker)
            if platform in {'aggregator','x-article'}: value['kind']='social-post'
            if projection.get('videos'): value.setdefault('metadata',{})['embedded_dom_videos']=projection['videos']
            return reseal(handle,value)
        return handle

    def capture_inline_article(self, grant: ReadGrant) -> ExtractionHandle:
        """Read only the unique native article owned by the requested post."""
        self.actions=0
        target=grant.validate_target(grant.url,redirect=False)
        if self._adapter(target.url)!='x' or not re.fullmatch(r'/[^/]+/status/[0-9]+/?',urlsplit(target.url).path):
            raise AdapterError('invalid-inline-article')
        self._pacing_host=target.host;self.resolver(target)
        if not self.tab_created:
            self._operation(['tab','new','--label','links-task-'+uuid.uuid4().hex,target.url],platform='x')
            self.tab_created=True
        else:self._operation(['open',target.url],platform='x')
        self._operation(['wait','--load','domcontentloaded'],platform='x')
        destination=self._observed_destination(grant,target,'x')
        if destination.url!=target.url:raise AdapterError('social-identity-mismatch')
        return self._read_inline_article(target)

    def _read_inline_article(self, target) -> ExtractionHandle:
        """Project the unique owned read view in the already validated tab."""
        previous=None
        # A fixed settling allowance handles late hydration without publishing
        # any prefix. Each read still consumes the ordinary paced action budget.
        for _ in range(4):
            raw=self._operation(['eval','--stdin'],platform='x',stdin=self.projection)
            value=raw.get('result',raw) if isinstance(raw,dict) else {}
            if not isinstance(value,dict):
                raise self._browser_error('inline-article-unavailable','projection','projection-shape',browser_operation='project-main')
            if value.get('status')=='bot-challenge':
                with self.pacing.operation('x','configured-laptop') as feedback:feedback.challenge=True
                raise AdapterError('bot-challenge')
            if value.get('schema_version')!=1:
                raise self._browser_error('inline-article-unavailable','projection','projection-schema',browser_operation='project-main')
            if value.get('status')!='captured':
                raise self._browser_error('inline-article-unavailable','projection','projection-status',browser_operation='project-main',browser_status=value.get('status'))
            if value.get('url')!=target.url or not isinstance(value.get('html'),str):
                raise self._browser_error('inline-article-unavailable','projection','projection-shape',browser_operation='project-main')
            fields=('html','url','complete','end_observed')
            if previous is not None:
                if (all(value.get(key)==previous.get(key) for key in fields)
                        and value.get('complete') is True and value.get('end_observed') is True):
                    break
            previous=value
        else:
            raise self._browser_error('inline-article-unavailable','projection','projection-shape',browser_operation='project-main',
                browser_status='captured',completeness_flags={'identity_verified':value.get('url')==target.url,
                                                            'end_observed':value.get('end_observed') is True})
        worker=self.dispatcher.html(value['html'],target.url,'article',response_complete=True,
            expected_pages=1,observed_pages=1,end_observed=value.get('complete') is True and value.get('end_observed') is True)
        from .embedded import read_worker, reseal
        handle=ExtractionHandle(worker,None,'x-inline-article','html_extract',target.url,(target.url,),('same-document-page',))
        content=read_worker(worker)
        content['kind']='social-post'
        return reseal(handle,content)

    def _complete_thread(self, projection, grant, destination, *, stable=False):
        """Finite reads from observed same-author thread controls; no profile crawl."""
        from copy import deepcopy
        result=deepcopy(projection)
        root=result['data']['root_post_id']
        posts={p['post_id']:p for p in result['data']['posts']}
        author=posts[root]['author_id'].lower()
        seen={destination.url};visits=[];sample=projection
        starts=set();ends=set();pending={};uncertain=False
        def observe(value, stable):
            nonlocal uncertain
            values=value.get('data',{}).get('posts',[])
            if not values or any(not isinstance(p,dict) or not re.fullmatch(r'[0-9]{1,30}',str(p.get('post_id',''))) for p in values):
                raise AdapterError('thread-navigation-identity-mismatch')
            display=value.get('display_observation',{})
            certain=stable and display.get('loading') is False and display.get('ambiguous_relationship') is not True
            if certain and display.get('start_observed') is True: starts.add(values[0]['post_id'])
            if certain and (display.get('boundary_observed') is True or display.get('viewport_at_end') is True): ends.add(values[-1]['post_id'])
            uncertain=uncertain or display.get('ambiguous_relationship') is True
            choices=value.get('thread_navigation',[])
            if not isinstance(choices,list) or len(choices)>64: raise AdapterError('invalid-thread-navigation')
            for item in choices:
                if not isinstance(item,dict) or not isinstance(item.get('url'),str): raise AdapterError('invalid-thread-navigation')
                pending[item['url']]=item
        observe(projection,stable)
        for _ in range(4):
            choice=next((item for url,item in pending.items() if url not in seen),None)
            if choice is None or self.settings.max_actions-self.actions<6: break
            target=grant.validate_target(choice['url'],redirect=False)
            match=re.fullmatch(r'/([^/]+)/status/([0-9]+)/?',urlsplit(target.url).path)
            if target.host!=destination.host or not match or match[1].lower()!=author or match[2]!=choice.get('post_id'):
                raise AdapterError('thread-navigation-identity-mismatch')
            self.resolver(target)
            self._operation(['open',target.url],platform='x')
            self._operation(['wait','--load','domcontentloaded'],platform='x')
            observed=self._observed_destination(grant,target,'x')
            if observed.url!=target.url: raise AdapterError('thread-navigation-identity-mismatch')
            self._operation(['eval','--stdin'],platform='x',stdin=self.expansion)
            first=self._scope_observation('x')
            sample=self._scope_observation('x')
            if sample.get('status')!='captured' or sample.get('data',{}).get('platform')!='x':
                raise AdapterError('thread-continuation-unavailable')
            if sample['data'].get('url')!=target.url or sample['data'].get('root_post_id')!=match[2]:
                raise AdapterError('thread-navigation-identity-mismatch')
            values=sample['data'].get('posts',[])
            display=sample.get('display_observation',{})
            stable_sample=(first.get('data')==sample.get('data') and first.get('display_observation')==display)
            observe(sample,stable_sample)
            if any(p.get('author_id','').lower()!=author for p in values): raise AdapterError('thread-author-mismatch')
            # A control is navigation evidence, not proof of reply connectivity.
            connected=any(p['post_id'] in posts or p.get('reply_to_id') in posts for p in values)
            connected=connected or any(p.get('reply_to_id') in {v['post_id'] for v in values} for p in posts.values())
            if not connected: raise AdapterError('thread-relationship-unverified')
            self._stable_caption_observation(sample['data'],first.get('data',{}))
            for post in values: posts[post['post_id']]=post
            if len(posts)>64: raise AdapterError('thread-post-budget')
            result.setdefault('quote_urls',{}).update(sample.get('quote_urls',{}))
            seen.add(target.url);visits.append(target.url)
        result['data']['posts']=sorted(posts.values(),key=lambda p:(p['timestamp'],int(p['post_id'])))
        ordered=result['data']['posts']
        unresolved=any(url not in seen and item.get('post_id') not in posts for url,item in pending.items())
        verified=(ordered[0]['post_id'] in starts and ordered[-1]['post_id'] in ends and not unresolved and not uncertain)
        result['display_observation']={'post_ids':[p['post_id'] for p in ordered],
            'start_observed':ordered[0]['post_id'] in starts,'boundary_observed':ordered[-1]['post_id'] in ends,
            'stable_endpoints':verified,'loading':unresolved,'ambiguous_relationship':uncertain}
        return result,visits

    def _dismiss_substack(self, platform, url):
        host=urlsplit(url).hostname
        if host!='substack.com' and not host.endswith('.substack.com'):
            return {'status':'not-applicable'}
        access=self._operation(['eval','--stdin'],platform=platform,stdin=self.access_projection)
        access=access.get('result',access) if isinstance(access,dict) else None
        if not isinstance(access,dict) or not isinstance(access.get('status'),str) or access['status'] not in {'readable','unverified','bot-challenge'}:
            raise AdapterError('browser-projection-failed')
        if access['status']=='bot-challenge':
            with self.pacing.operation(self._pacing_platform(platform),'configured-laptop') as feedback: feedback.challenge=True
            raise AdapterError('bot-challenge')
        value=self._operation(['eval','--stdin'],platform=platform,stdin=self.popup_inspect)
        value=value.get('result',value)
        if value.get('status')=='not-present': return value
        if value.get('status')!='dismissible': raise AdapterError('subscription-popup-ambiguous')
        clicked=self._operation(['eval','--stdin'],platform=platform,stdin=self.popup_dismiss)
        if clicked.get('result',clicked).get('status')!='clicked': raise AdapterError('subscription-popup-unresolved')
        self._operation(['wait','--load','domcontentloaded'],platform=platform)
        after=self._operation(['eval','--stdin'],platform=platform,stdin=self.popup_inspect)
        if after.get('result',after).get('status')!='not-present': raise AdapterError('subscription-popup-unresolved')
        return {'status':'dismissed','before_counts':value.get('counts')}

    def describe_access(self,grant:ReadGrant,*,resume:bool=False) -> dict:
        """One owner-requested access check; no source payload or challenge action."""
        self.actions=0
        target=grant.validate_target(grant.url,redirect=False)
        self._pacing_host=target.host
        self.resolver(target)
        platform=self._adapter(target.url)
        key=self._pacing_platform(platform)
        prior=self.pacing.stopped_reason(key,'configured-laptop')
        self._checking_challenge=True
        try:
            if not self.tab_created:
                self._operation(['tab','new','--label','links-task-'+uuid.uuid4().hex,target.url],platform=platform)
                self.tab_created=True
            else:
                self._operation(['open',target.url],platform=platform)
            self._operation(['wait','--load','domcontentloaded'],platform=platform)
            destination=self._observed_destination(grant,target,platform)
            data=self._operation(['eval','--stdin'],platform=platform,stdin=self.access_projection)
        finally:
            self._checking_challenge=False
        value=data.get('result',data) if isinstance(data,dict) else None
        count_keys={'captcha_nodes','hidden_captcha_nodes','passive_captcha_nodes','blocking_captcha_nodes',
                    'scope_paragraphs','scope_text_chars','scope_phrase','overlay_phrase','heading_phrase','content_ready'}
        if (not isinstance(value,dict) or set(value)!={'schema_version','status','counts'}
                or type(value['schema_version']) is not int or value['schema_version']!=1
                or not isinstance(value['status'],str) or value['status'] not in {'readable','unverified','bot-challenge'}
                or not isinstance(value['counts'],dict) or set(value['counts'])!=count_keys
                or any(type(count) is not int or not 0<=count<=1000 for count in value['counts'].values())):
            raise AdapterError('browser-projection-failed')
        counts=value['counts']
        verified=(value['status']=='readable' and counts['content_ready']==1 and counts['scope_paragraphs']>0
                  and counts['scope_text_chars']>=256 and counts['blocking_captcha_nodes']==0
                  and counts['overlay_phrase']==0 and counts['heading_phrase']==0)
        resumed=False
        if resume and prior=='bot-challenge' and verified and destination.host==target.host:
            self.pacing.resume_challenge(key,'configured-laptop',expected_count=self._last_pacing_count)
            resumed=True
        if value['status']=='bot-challenge' and prior is None:
            with self.pacing.operation(key,'configured-laptop') as feedback:feedback.challenge=True
        return {'resolved_url':destination.url,'status':value['status'],'counts':counts,
                'previous_stop':prior,'resumed':resumed}

    def describe_popup(self,grant,*,dismiss=False,fresh_context=False,settle_seconds=0):
        """Payload-free structural diagnostic for the installed Substack action."""
        if type(settle_seconds) is not int or not 0<=settle_seconds<=min(20,self.settings.timeout_seconds-2):
            raise AdapterError('invalid-browser-budget')
        self.actions=0
        target=grant.validate_target(grant.url,redirect=False)
        host=target.host
        if host!='substack.com' and not host.endswith('.substack.com'): raise AdapterError('subscription-popup-host-unsupported')
        self._pacing_host=host;self.resolver(target)
        platform=self._adapter(target.url)
        if fresh_context:
            from .browser_test_context import fresh_browser_target
            self._bridge_preflight()
            # The helper creates only a blank target in a disposable context.
            # All page navigation/actions still use the pinned, paced mediator.
            with self.pacing.operation(self._pacing_platform(platform),'configured-laptop'):pass
            with fresh_browser_target(self.settings.endpoint) as target_id:
                self.target_id=target_id
                try:
                    self._operation(['tab',target_id],platform=platform)
                    self.tab_created=True
                    result=self.describe_popup(grant,dismiss=dismiss,settle_seconds=settle_seconds)
                finally:
                    self.target_id=None;self.tab_created=False
            return {**result,'fresh_context':'disposed'}
        if not self.tab_created:
            self._operation(['tab','new','--label','links-task-'+uuid.uuid4().hex,target.url],platform=platform)
            self.tab_created=True
        else: self._operation(['open',target.url],platform=platform)
        self._operation(['wait','--load','domcontentloaded'],platform=platform)
        destination=self._observed_destination(grant,target,platform)
        if settle_seconds:
            self._operation(['wait',str(settle_seconds*1000)],platform=platform)
        if dismiss:
            value=self._dismiss_substack(platform,destination.url)
            observed=self._operation(['eval','--stdin'],platform=platform,stdin=self.popup_inspect)
            observation=observed.get('result',observed)
        else:
            observed=self._operation(['eval','--stdin'],platform=platform,stdin=self.popup_inspect)
            value=observed.get('result',observed)
            observation=value
        if (not isinstance(value,dict) or not isinstance(value.get('status'),str) or
                value['status'] not in {'not-applicable','not-present','dismissible','dismissed','ambiguous'}):
            raise AdapterError('browser-projection-failed')
        counts=observation.get('counts') if isinstance(observation,dict) else None
        count_keys={'visible_dialogs','visible_email_inputs','visible_dismissal_controls','matched_prompts','eligible_controls'}
        if (not isinstance(counts,dict) or set(counts)!=count_keys or
                any(type(count) is not int or not 0<=count<=1000 for count in counts.values())):
            raise AdapterError('browser-projection-failed')
        before=value.get('before_counts')
        if before is not None and (not isinstance(before,dict) or set(before)!=count_keys or
                any(type(count) is not int or not 0<=count<=1000 for count in before.values())):
            raise AdapterError('browser-projection-failed')
        result={'resolved_url':destination.url,'popup_status':value['status'],
            'candidate_count':value.get('candidate_count',0) if type(value.get('candidate_count',0)) is int and 0<=value.get('candidate_count',0)<=100 else 0,
            'counts':counts}
        if before is not None:result['before_counts']=before
        access=self._operation(['eval','--stdin'],platform=platform,stdin=self.access_projection)
        access=access.get('result',access)
        if (not isinstance(access,dict) or not isinstance(access.get('status'),str) or
                access['status'] not in {'readable','unverified','bot-challenge'}):
            raise AdapterError('browser-projection-failed')
        result['access_status']=access['status']
        return result

    def describe_cookies(self,grant:ReadGrant,*,reject=False) -> dict:
        """Explicit, payload-free cookie rejection; never automatic in ingestion."""
        self.actions=0
        target=grant.validate_target(grant.url,redirect=False)
        self._pacing_host=target.host;self.resolver(target)
        platform=self._adapter(target.url)
        if not self.tab_created:
            self._operation(['tab','new','--label','links-task-'+uuid.uuid4().hex,target.url],platform=platform)
            self.tab_created=True
        else:self._operation(['open',target.url],platform=platform)
        self._operation(['wait','--load','domcontentloaded'],platform=platform)
        destination=self._observed_destination(grant,target,platform)
        access=self._operation(['eval','--stdin'],platform=platform,stdin=self.access_projection)
        access=access.get('result',access) if isinstance(access,dict) else None
        if not isinstance(access,dict) or not isinstance(access.get('status'),str) or access['status'] not in {'readable','unverified','bot-challenge'}:
            raise AdapterError('browser-projection-failed')
        if access['status']=='bot-challenge':
            with self.pacing.operation(self._pacing_platform(platform),'configured-laptop') as feedback:feedback.challenge=True
            raise AdapterError('bot-challenge')
        def inspect(script):
            result=self._operation(['eval','--stdin'],platform=platform,stdin=script)
            value=result.get('result',result) if isinstance(result,dict) else None
            if (not isinstance(value,dict) or set(value)!={'schema_version','status','counts'}
                    or type(value['schema_version']) is not int or value['schema_version']!=1
                    or not isinstance(value['status'],str) or value['status'] not in {'not-present','dismissible','clicked','ambiguous'}
                    or not isinstance(value['counts'],dict) or set(value['counts'])!={'matched_banners','eligible_controls',
                        'visible_controls','reject_labels','reject_prefix_labels','disabled_controls','submit_controls','navigation_controls','fragment_links','script_links'}
                    or any(type(count) is not int or not 0<=count<=1000 for count in value['counts'].values())):
                raise AdapterError('browser-projection-failed')
            return value
        observed=inspect(self.cookie_inspect)
        status=observed['status']
        if reject and status=='dismissible':
            if inspect(self.cookie_reject)['status']!='clicked':raise AdapterError('cookie-rejection-unresolved')
            self._operation(['wait','--load','domcontentloaded'],platform=platform)
            observed=inspect(self.cookie_inspect)
            if observed['status']!='not-present':raise AdapterError('cookie-rejection-unresolved')
            status='dismissed'
        return {'resolved_url':destination.url,'cookie_status':status,'counts':observed['counts']}

    def describe_layout(self,grant:ReadGrant) -> dict:
        """Installed structural counts only, never page text or arbitrary labels."""
        self.actions=0
        target=grant.validate_target(grant.url,redirect=False)
        self._pacing_host=target.host
        self.resolver(target)
        platform=self._adapter(target.url)
        if not self.tab_created:
            self._operation(['tab','new','--label','links-task-'+uuid.uuid4().hex,target.url],platform=platform)
            self.tab_created=True
        else:
            self._operation(['open',target.url],platform=platform)
        self._operation(['wait','--load','domcontentloaded'],platform=platform)
        destination=self._observed_destination(grant,target,platform)
        selectors={'article':'article','main':'main,[role="main"]','post':'.post',
                   'hentry':'.hentry','post_content':'.post-content','entry_content':'.entry-content',
                   'post_content_h1':'.post-content h1','post_content_h2':'.post-content h2',
                   'post_content_p':'.post-content p','entry_content_h1':'.entry-content h1',
                   'entry_content_p':'.entry-content p',
                   'content_id':'#content','main_id':'#main','content_class':'.content',
                   'entry_scope':'.entry','entry_scope_h1':'.entry h1','entry_scope_p':'.entry p',
                   'entry_scope_h2':'.entry h2','entry_scope_heading_links':'.entry h1 a[href],.entry h2 a[href]',
                   'blog_post_scope':'.blog-post','blog_post_scope_h1':'.blog-post h1','blog_post_scope_p':'.blog-post p',
                   'article_content_scope':'.article-content','article_content_scope_h1':'.article-content h1','article_content_scope_p':'.article-content p',
                   'blog_content_scope':'.blog-content','blog_content_scope_h1':'.blog-content h1','blog_content_scope_p':'.blog-content p',
                   'markdown_scope':'.markdown-body','markdown_scope_h1':'.markdown-body h1','markdown_scope_p':'.markdown-body p',
                   'prose_scope':'.prose','prose_scope_h1':'.prose h1','prose_scope_p':'.prose p',
                   'main_content_scope':'#main-content','main_content_scope_h1':'#main-content h1','main_content_scope_p':'#main-content p',
                   'primary_scope':'#primary','primary_scope_h1':'#primary h1','primary_scope_p':'#primary p',
                   'container_scope':'.container,.container-lg','container_scope_h1':'.container h1,.container-lg h1','container_scope_p':'.container p,.container-lg p',
                   'wrapper_scope':'.wrapper','wrapper_scope_h1':'.wrapper h1','wrapper_scope_p':'.wrapper p',
                   'post_title':'.post-title','h1':'h1','h2':'h2',
                   'post_h1':'.post h1','post_h2':'.post h2','post_p':'.post p',
                   'content_h1':'#content h1','content_h2':'#content h2','content_p':'#content p',
                   'class_content_h1':'.content h1','class_content_p':'.content p',
                   'class_content_comments':'.content .comments,.content #comments',
                   'class_content_nav':'.content nav,.content aside',
                   'class_content_h3':'.content h3','class_content_article':'.content article',
                   'article_date':'article .date,article .post-date',
                   'main_date':'main .date,main .post-date',
                   'class_content_date':'.content .date,.content .post-date',
                   'article_time':'article time[datetime]',
                   'head_publication_meta':'head meta[property="article:published_time"],head meta[itemprop="datePublished"]',
                   'canonical_link':'head link[rel="canonical"][href]',
                   'citation_publication_meta':'head meta[name="citation_publication_date"]',
                   'citation_date_meta':'head meta[name="citation_date"]',
                   'lw_post_content':'.PostsPage-postContent',
                   'lw_title':'.PostsPage-title',
                   'lw_content_p':'.PostsPage-postContent p',
                   'lw_content_comments':'.PostsPage-postContent .comments,.PostsPage-postContent .CommentsList-root',
                   'lw_body_busy':'.PostsPage-postContent [aria-busy="true"],.PostsPage-postContent [data-loading="true"]',
                   'lw_body_truncated':'.PostsPage-postContent [data-truncated="true"]',
                   'lw_title_body':'.PostsPage-title .PostsPage-postContent',
                   'lw_title_time':'.PostsPage-title time[datetime]',
                   'lw_title_root_h1':'h1.PostsPageTitle-root,.PostsPageTitle-root h1',
                   'lw_title_users':'.PostsPage-title a[href^="/users/"]',
                   'x_tweet':'article[data-testid="tweet"]',
                   'x_tweet_text':'article[data-testid="tweet"] [data-testid="tweetText"]',
                   'x_status_time':'article[data-testid="tweet"] a[href*="/status/"] time',
                   'x_native_article':'article[data-testid="tweet"] a[href^="/i/article"]',
                   'x_empty_state':'[data-testid="emptyState"]',
                   'x_error':'[data-testid="error-detail"],[data-testid="error"]',
                   'x_loading':'[data-testid="primaryColumn"] [role="progressbar"],[data-testid="primaryColumn"] [aria-busy="true"]'}
        selectors.update({
            'li_reader_content':'.reader-article-content,.reader-content',
            'li_reader_content_p':'.reader-article-content p,.reader-content p',
            'li_reader_header':'.reader-article-header',
            'li_reader_main':'.reader-main-container,.reader-container',
            'li_article_body':'.article-content__body,[data-test-id="article-content"]',
            'li_article_blocks':'[data-test-id="article-content-blocks"],.reader-content-blocks',
            'li_view_content':'[data-view-name="article-content"]',
            'li_itemprop_body':'[itemprop="articleBody"]',
            'li_main_h1':'main h1,[role="main"] h1',
            'li_article_h1':'article h1',
            'li_main_p':'main p,[role="main"] p',
            'li_article_p':'article p',
            'li_feed_post':'.feed-shared-update-v2[data-urn],[data-view-name="feed-full-update"]',
            'li_content_heading':'[data-test-id="article-content-blocks"] h1,[data-test-id="article-content-blocks"] h2',
            'li_content_paragraph':'[data-test-id="article-content-blocks"] p',
            'li_content_section':'[data-test-id="article-content-blocks"] section',
        })
        article_keys={'entry_scope_owned_headings','entry_scope_title_matches'}
        structure_keys={'structure_titles'}|{'structure_a'+str(depth)+'_'+field for depth in range(12)
            for field in ('tag','p','prose','h1','h2','time','children','article','section')}
        date_keys={'content_date_before_sections','content_date_owned_before_sections','content_date_iso','content_date_english','content_date_publication_prefix','content_date_byline_prefix','content_date_datetime','content_date_time','content_date_self_permalink','content_date_iso_prefix','content_date_iso_utc','content_date_before_comments','content_comment_heading','content_date_english_substring','content_date_weekday_prefix','content_date_clock','content_date_utc_suffix'}
        date_keys.update({'main_time','main_date_class','main_publication_property','main_numeric_date','main_danish_date','main_numeric_date_class','main_numeric_date_before_sections'})
        x_keys={'x_root_time','x_root_first_time','x_root_text','x_root_photo','x_root_video','x_root_article','x_root_quote','x_root_card',
                'x_root_article_read','x_root_richtext','x_root_draft_blocks','x_root_characters',
                'x_after_same_author','x_after_different_author','x_after_reply_parent',
                'x_between_more_articles','x_between_more_from','x_between_discover_more','x_between_replies'}
        x_keys.update({'x_reader','x_reader_title','x_reader_richtext','x_reader_draft','x_reader_blocks',
                       'x_reader_primary','x_reader_dialog','x_reader_editable','x_reader_iframe',
                       'x_reader_body','x_reader_body_children'})
        x_keys.update({'x_reader_title_hyphen','x_reader_title_camel','x_reader_in_tweet','x_reader_in_article',
                       'x_reader_title_inside','x_reader_richtext_inside','x_reader_outer_richtext',
                       'x_reader_blocks_inside','x_reader_h1_inside','x_reader_h2_inside','x_reader_p_inside',
                       'x_reader_time_inside','x_reader_author_inside','x_reader_own_status_inside',
                       'x_reader_title_in_richtext','x_reader_photos_inside','x_reader_canonical_matches'})
        scope_keys={'x_scope_captured','x_scope_posts','x_scope_start','x_scope_boundary',
                    'x_scope_viewport_end','x_scope_loading','x_scope_ambiguous','x_scope_navigation',
                    'x_article_failure','x_article_standalone'}
        date_script=(Path(__file__).resolve().parents[3]/'workers'/'browser_date_structure.js').read_text()
        x_script=(Path(__file__).resolve().parents[3]/'workers'/'browser_x_structure.js').read_text()
        structure_script=(Path(__file__).resolve().parents[3]/'workers'/'browser_article_structure.js').read_text()
        article_script='(() => {const headings=[...document.querySelectorAll(".entry h1,.entry h2")].filter(node=>!node.closest("nav,aside,blockquote,.comments,#comments,.recommendations")); const owned=headings.filter(node=>[...node.querySelectorAll("a[href]")].some(link=>{try{return new URL(link.getAttribute("href"),location.href).href===location.href;}catch{return false;}})); const titles=[document.title,...[...document.querySelectorAll("head meta[property=\\"og:title\\"]")].map(node=>node.getAttribute("content")||"")].map(text=>text.replace(/\\s+/g," ").trim()); const matches=headings.filter(node=>titles.includes((node.textContent||"").replace(/\\s+/g," ").trim())); return {entry_scope_owned_headings:Math.min(1000,owned.length),entry_scope_title_matches:Math.min(1000,matches.length)};})()'
        script='(() => { if(location.href !== '+json.dumps(self._action_location)+') return {target_changed:true}; const selectors='+json.dumps(selectors)+'; const dates=('+date_script+'); const social=('+x_script+'); const article=('+article_script+'); const structure=('+structure_script+'); return {...Object.fromEntries(Object.entries(selectors).map(([key,selector])=>[key,Math.min(1000,document.querySelectorAll(selector).length)])),...dates,...social,...article,...structure}; })()'
        if platform=='x' and re.fullmatch(r'/[^/]+/status/[0-9]+/?',urlsplit(destination.url).path):
            script='(() => { const counts=('+script+'); if(counts.target_changed)return counts; const article=('+self.article_scope+')(true); const scope=('+self.social_projection+'); const display=scope.display_observation||{}; return {...counts,x_article_failure:article.failure,x_article_standalone:Number(article.standalone),x_scope_captured:Number(scope.status==="captured"),x_scope_posts:Math.min(1000,scope.data?.posts?.length||0),x_scope_start:Number(display.start_observed===true),x_scope_boundary:Number(display.boundary_observed===true),x_scope_viewport_end:Number(display.viewport_at_end===true),x_scope_loading:Number(display.loading===true),x_scope_ambiguous:Number(display.ambiguous_relationship===true),x_scope_navigation:Math.min(1000,scope.thread_navigation?.length||0)}; })()'
        else:
            script='(() => { const counts=('+script+'); return counts.target_changed?counts:{...counts,...'+json.dumps(dict.fromkeys(sorted(scope_keys),0))+'}; })()'
        data=self._operation(['eval','--stdin'],platform=platform,stdin=script)
        value=data.get('result',data) if isinstance(data,dict) else None
        if isinstance(value,dict) and value.get('target_changed') is True:
            raise AdapterError('browser-target-changed')
        if (not isinstance(value,dict) or set(value)!=set(selectors)|date_keys|x_keys|scope_keys|article_keys|structure_keys
                or any(type(count) is not int or not 0<=count<=1000 for count in value.values())):
            raise AdapterError('browser-projection-failed')
        return {"counts":value,"resolved_url":destination.url,"adapter":self._adapter(destination.url)}

    def capture_attachment(self,candidate_id:str) -> ExtractionHandle:
        if candidate_id not in self._media_candidates or self.attachment_broker is None: raise AdapterError('media-unavailable')
        raw=self._media_candidates[candidate_id]
        destination=self.dispatcher.quarantine/(str(uuid.uuid4())+'.media')
        response=self.attachment_broker.fetch(ReadGrant(raw,purpose='attachment',allow_transient_signature=True,platform='linkedin'),destination)
        worker=self.dispatcher.binary(destination.read_bytes(),response.content_type)
        return ExtractionHandle(worker,response,'attachment','file_type_probe')
