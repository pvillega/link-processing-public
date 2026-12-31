"""Fixed adapter selection and isolated extraction dispatch.

Workers emit private content files; callers receive only launcher handles. URL
selection/grants and the complete review/publication gate belong to supervisor.
"""
from __future__ import annotations
from dataclasses import dataclass
import base64
import json
import os
import re
from pathlib import Path
import uuid
from urllib.parse import urlsplit, parse_qsl
from typing import Protocol, Any
from link_processing.collect.egress import PublicHTTPBroker, ReadGrant, FetchResult
from link_processing.collect.url_policy import canonical_url

WORKER_KINDS=frozenset({'bookmarks','html_extract','normalize_text','render_markdown','file_type_probe','scope_project','hls_captions','page_file','embedded_document','image_text'})

class WorkerRunner(Protocol):
    def run(self, worker_kind: str, input_path: Path, output_dir: Path) -> Any: ...

class AdapterError(RuntimeError):
    def __init__(self,code:str): self.code=code; super().__init__(code)

@dataclass(frozen=True)
class ExtractionHandle:
    worker_result: Any
    fetch_result: FetchResult | None
    adapter: str
    worker_kind: str
    resolved_url: str | None = None
    visited_urls: tuple[str, ...] = ()
    visit_roles: tuple[str, ...] = ()


def git_host_route(url: str) -> str:
    """Distinguish README scopes from files/actions without guessing a body."""
    parsed = urlsplit(canonical_url(url))
    parts = [part for part in parsed.path.split('/') if part]
    if parsed.hostname in {'github.com', 'www.github.com', 'codeberg.org'}:
        if len(parts) == 2 and parts[0] not in {'settings','marketplace','features','topics','collections','orgs','users'}:
            return 'repository-root'
        if len(parts) >= 4 and parts[2] == 'tree':
            return 'repository-directory'
        if len(parts) >= 5 and parts[2] == 'blob':
            return 'repository-readme' if parts[-1].lower() in {'readme','readme.md','readme.markdown','readme.rst'} else 'repository-artifact'
        return 'unsupported'
    if parsed.hostname in {'gitlab.com', 'www.gitlab.com'}:
        if '-' not in parts and len(parts) >= 2:
            return 'repository-root'
        if '-' in parts:
            index = parts.index('-')
            if index >= 2 and len(parts) > index + 2 and parts[index + 1] == 'tree':
                return 'repository-directory'
            if index >= 2 and len(parts) > index + 3 and parts[index + 1] == 'blob':
                return 'repository-readme' if parts[-1].lower().startswith('readme.') else 'repository-artifact'
    return 'unsupported'


def adapter_for_url(url: str, reference_policy=None) -> str:
    parsed=urlsplit(canonical_url(url)); host=parsed.hostname; path=parsed.path
    if host in {'x.com','www.x.com','twitter.com','www.twitter.com'}:
        return 'x-article' if re.fullmatch(r'/i/articles?/[0-9]+/?',path) else 'x'
    if host in {'linkedin.com','www.linkedin.com'}:
        # Long-form articles use the shared HTML article extractor. Feed-post
        # topology and author-comment requirements apply only to post routes.
        return 'article' if re.fullmatch(r'/pulse/[^/]+/?',path) else 'linkedin'
    if host in {'youtube.com','www.youtube.com','m.youtube.com','youtu.be'}: return 'youtube'
    if host in {'github.com','www.github.com','gitlab.com','www.gitlab.com','codeberg.org'}:
        # Rendered files require path/revision fidelity not provided by the
        # README extractor. Keep them explicit gaps rather than save another README.
        return 'repository' if git_host_route(url) in {'repository-root','repository-directory'} else 'unsupported-repository-route'
    from .reference_policy import ReferencePolicy
    if (reference_policy or ReferencePolicy()).platform(url): return 'aggregator'
    if path.lower().endswith(('.pdf','.png','.jpg','.jpeg','.webp','.gif')): return 'attachment'
    if re.fullmatch(r'/episodes/[^/]+/?',path): return 'podcast'
    if host.startswith('docs.') or path.lower().split('/')[1:2] in [['docs'], ['documentation'], ['manual']]:
        return 'documentation'
    return 'article'


class IsolatedDispatcher:
    def __init__(self,runner:WorkerRunner,quarantine:Path):
        self.runner,self.quarantine=runner,Path(quarantine)
        self.quarantine.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.quarantine.is_symlink(): raise AdapterError('invalid-quarantine')

    def dispatch(self,worker_kind:str,payload:dict) -> Any:
        if worker_kind not in WORKER_KINDS: raise AdapterError('unknown-worker')
        operation=self.quarantine/str(uuid.uuid4()); operation.mkdir(mode=0o700)
        input_path=operation/'input.json'; output_dir=operation/'output'; output_dir.mkdir(mode=0o700)
        fd=os.open(input_path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as stream: json.dump(payload,stream,ensure_ascii=False,allow_nan=False)
        return self.runner.run(worker_kind,input_path,output_dir)

    def bookmarks(self,data:bytes,format:str) -> Any:
        if len(data)>8*1024*1024: raise AdapterError('input-size-limit')
        return self.dispatch('bookmarks',{'format':format,'data_base64':base64.b64encode(data).decode('ascii')})

    def html(self,html:str,url:str,kind:str,*,response_complete:bool,expected_pages:int,observed_pages:int,end_observed:bool) -> Any:
        return self.dispatch('html_extract',{'schema_version':1,'html':html,'url':canonical_url(url),'kind':kind,'observation':{'response_complete':response_complete,'expected_pages':expected_pages,'observed_pages':observed_pages,'end_observed':end_observed}})

    def scope(self,data:dict) -> Any: return self.dispatch('scope_project',data)

    def document_text(self,data:bytes,content_type:str) -> Any:
        return self.dispatch('embedded_document',{'data_base64':base64.b64encode(data).decode('ascii'),'content_type':content_type})

    def image_text(self,data:bytes,content_type:str) -> Any:
        return self.dispatch('image_text',{'data_base64':base64.b64encode(data).decode('ascii'),'content_type':content_type})

    def binary(self,data:bytes,content_type:str) -> Any:

        return self.dispatch('file_type_probe',{'data_base64':base64.b64encode(data).decode('ascii'),'content_type':content_type})

    def normalize_text(self,text:str,kind:str='note') -> Any: return self.dispatch('normalize_text',{'text':text,'kind':kind})

    def render(self,blocks:list[dict],removed_spans:list[dict]) -> Any: return self.dispatch('render_markdown',{'blocks':blocks,'removed_spans':removed_spans})


def pagination_successor(current_url:str,next_url:str) -> bool:
    """Installed same-document pagination grammar, not a same-host crawl grant."""
    import re
    current=urlsplit(canonical_url(current_url)); following=urlsplit(canonical_url(next_url))
    if (current.scheme,current.netloc)!=(following.scheme,following.netloc): return False
    current_pairs=parse_qsl(current.query,keep_blank_values=True); next_pairs=parse_qsl(following.query,keep_blank_values=True)
    page_keys={'page','p','pg'}
    if current.path==following.path:
        identity=lambda pairs:[(key,value) for key,value in pairs if key not in page_keys]
        before=[value for key,value in current_pairs if key in page_keys]
        after=[value for key,value in next_pairs if key in page_keys]
        return identity(current_pairs)==identity(next_pairs) and len(before)<=1 and len(after)==1 and after[0].isascii() and after[0].isdigit() and (not before or before[0].isascii() and before[0].isdigit()) and int(after[0])==(int(before[0]) if before else 1)+1
    if current_pairs!=next_pairs: return False
    match=re.fullmatch(r'(.*?)(?:/page/|/)([0-9]+)',current.path)
    if match:
        number=int(match.group(2)); return following.path in {match.group(1)+'/page/'+str(number+1),match.group(1)+'/'+str(number+1)}
    if re.fullmatch(r'.*/[0-9]+',following.path): return following.path==current.path.rstrip('/')+'/2'
    match=re.fullmatch(r'(.*?)(-part)([0-9]+)',current.path)
    return bool(match and following.path==match.group(1)+match.group(2)+str(int(match.group(3))+1))


class HTTPCollector:
    def __init__(self,broker:PublicHTTPBroker,dispatcher:IsolatedDispatcher,*,max_pages:int=8,reference_policy=None):
        if not 1<=max_pages<=64: raise AdapterError('invalid-pagination-budget')
        self.broker,self.dispatcher,self.max_pages=broker,dispatcher,max_pages
        self.reference_policy=reference_policy

    def capture(self,grant:ReadGrant) -> ExtractionHandle:
        from link_processing.contracts import strict_json
        from link_processing.security.launcher import WorkerResult
        from link_processing.security.errors import SecurityCode
        from link_processing.security.promotion import seal_bytes
        if adapter_for_url(grant.url,self.reference_policy) == 'unsupported-repository-route': raise AdapterError('unsupported-repository-route')
        if adapter_for_url(grant.url,self.reference_policy) in {'x','x-article','linkedin','youtube','aggregator'}: raise AdapterError('structured-or-browser-adapter-required')
        adapter=None
        response=None; first_response=None; parsed_pages=[]; visits=[]; redirects=[]; seen=set(); current=grant; previous_url=None
        for page_number in range(self.max_pages):
            destination=self.dispatcher.quarantine/(str(uuid.uuid4())+'.response')
            response=self.broker.fetch(current,destination)
            first_response=first_response or response
            visits.extend(response.visited_urls); redirects.extend(response.redirect_edges)
            # The broker validates every redirect before requesting it. Select
            # extraction from that observed destination, never from a short URL.
            resolved=current.validate_target(response.resolved_url,redirect=True)
            observed_adapter=adapter_for_url(resolved.url,self.reference_policy)
            if observed_adapter == 'unsupported-repository-route': raise AdapterError('unsupported-repository-route')
            if observed_adapter in {'x','x-article','linkedin','youtube','aggregator'}:
                raise AdapterError('structured-or-browser-adapter-required')
            if adapter is None:
                adapter=observed_adapter
            elif observed_adapter!=adapter:
                raise AdapterError('pagination-adapter-mismatch')
            if parsed_pages and not pagination_successor(previous_url,resolved.url):
                raise AdapterError('pagination-identity-unverified')
            if response.content_type in {'application/pdf','image/png','image/jpeg','image/webp','image/gif'}:
                if parsed_pages: raise AdapterError('pagination-type-mismatch')
                result=self.dispatcher.binary(destination.read_bytes(),response.content_type)
                return ExtractionHandle(result,response,'attachment','file_type_probe')
            if response.content_type not in {'text/html','application/xhtml+xml'}: raise AdapterError('unsupported-content-type')
            try: html=destination.read_bytes().decode('utf-8',errors='strict')
            except UnicodeError: raise AdapterError('unsupported-source-encoding') from None
            result=self.dispatcher.html(html,response.resolved_url,adapter,response_complete=response.response_complete,expected_pages=1,observed_pages=1,end_observed=response.response_complete)
            if not result.ok or result.output is None: return ExtractionHandle(result,response,adapter,'html_extract')
            try: page=strict_json(result.output.read(),max_bytes=64*1024*1024)
            finally: result.output.close()
            parsed_pages.append(page); seen.add(response.resolved_url); previous_url=resolved.url
            next_pages=page.get('pagination_candidates',[])
            if not next_pages: break
            if len(next_pages)!=1: raise AdapterError('ambiguous-pagination')
            next_url=next_pages[0]['url']
            if next_url in seen: raise AdapterError('pagination-cycle')
            if not pagination_successor(response.resolved_url,next_url): raise AdapterError('pagination-identity-unverified')
            # Installed rel-next structure authorizes only same-host read pages;
            # it does not become an external reference entitlement or a crawl.
            current=ReadGrant(next_url,purpose='same-document-page',allowed_hosts=(resolved.host,),path_prefixes=grant.path_prefixes,platform=adapter,account=grant.account,approved_redirects=grant.approved_redirects,redirect_allowed_hosts=grant.redirect_allowed_hosts,denied_urls=grant.denied_urls)
        else: raise AdapterError('pagination-budget')
        if not parsed_pages or response is None or first_response is None: raise AdapterError('empty-capture')
        output=dict(parsed_pages[0]); limitations=[]
        for page in parsed_pages: limitations.extend(x for x in page['capture_limitations'] if x!='pagination-incomplete')
        output['body_markdown']='\n\n'.join(page['body_markdown'] for page in parsed_pages)
        # Retain each exact page's emitted body and all review-only evidence.
        # Exact page bodies are present once in the assembled body. Preserve
        # every non-body wrapper; duplicate page-body evidence adds no coverage.
        output['blocks']=[dict(block,emit=False) for page in parsed_pages for block in page['blocks']
                          if not (block['kind']=='body' and block.get('emit') is True)]
        assembled_id=str(uuid.uuid4())
        output['blocks'].append({'block_id':assembled_id,'kind':'body','text':output['body_markdown'],'source_item_id':None,'emit':True,'sha256':__import__('hashlib').sha256(output['body_markdown'].encode()).hexdigest()})
        output['candidates']=[candidate for page in parsed_pages for candidate in page['candidates']]
        output['capture_limitations']=list(dict.fromkeys(limitations))
        output['complete']=not limitations and all(page.get('completeness_evidence',{}).get('body_preserved') is True and page.get('completeness_evidence',{}).get('end_observed') is True for page in parsed_pages)
        output['completeness_evidence']={'response_complete':True,'expected_pages':len(parsed_pages),'observed_pages':len(parsed_pages),'end_observed':not parsed_pages[-1].get('pagination_candidates'),'body_preserved':all(page.get('completeness_evidence',{}).get('body_preserved') is True for page in parsed_pages),'page_digests':[page.get('source_sha256') for page in parsed_pages],'ordered_block_ids':[block['block_id'] for block in output['blocks']]}
        for flag in ('text_preserved', 'structure_preserved'):
            values = [page.get('completeness_evidence', {}).get(flag) for page in parsed_pages]
            if all(type(value) is bool for value in values):
                output['completeness_evidence'][flag] = all(values)
        payload=json.dumps(output,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
        result=WorkerResult(SecurityCode.OK,seal_bytes(payload,64*1024*1024),result.runtime_sha256)
        fetched=FetchResult(first_response.path,first_response.sha256,first_response.size,first_response.content_type,first_response.status,first_response.source_url,first_response.resolved_url,tuple(dict.fromkeys(visits)),tuple(redirects))
        return ExtractionHandle(result,fetched,adapter,'html_extract')
