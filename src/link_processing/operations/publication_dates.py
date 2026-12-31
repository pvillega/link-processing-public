"""Source-date maintenance through authenticated readers and isolated capture."""
from collections import Counter
from dataclasses import asdict, replace
import shutil
import time
import re

from ..archive.fidelity import reconstruct_parts
from ..archive.metadata import use_metadata
from ..archive.render import parse_document
from ..collect.egress import ReadGrant
from ..collect.publication_dates import normalize_publication_date
from ..collect.url_policy import canonical_url
from ..contracts import Block, PipelineError, canonical_json, strict_json
from ..pipeline import bounded_code, capture_from_handle
from ..diagnostics import error_diagnostic
from ..review.capsules import make_capsule


_PUBLICATION_FIELDS=frozenset({'head-meta-publication','jsonld-publication','scoped-publication',
    'x-root-timestamp','x-story-publication','linkedin-publication','transcript-publication'})


def publication_capsule(capture):
    """Validate a worker-issued date receipt and expose only bounded evidence."""
    evidence=capture.metadata.get('publication_evidence')
    keys={'schema_version','source_url','source_kind','selected_date','conflict','candidates'}
    if not isinstance(evidence,dict) or set(evidence)!=keys or type(evidence['schema_version']) is not int or evidence['schema_version']!=1 or evidence['conflict'] is not False:
        raise PipelineError('invalid-publication-evidence')
    if evidence['source_kind']!=capture.kind or canonical_url(evidence['source_url'])!=canonical_url(capture.resolved_url):
        raise PipelineError('publication-identity-mismatch')
    candidates=evidence['candidates']
    if not isinstance(candidates,list) or not 1<=len(candidates)<=32:
        raise PipelineError('invalid-publication-evidence')
    selected=normalize_publication_date(evidence['selected_date'])
    if not selected or selected!=normalize_publication_date(capture.metadata.get('published_at')):
        raise PipelineError('invalid-publication-evidence')
    dates=[]
    for candidate in candidates:
        required={'raw_date','date','field','ownership'}
        if (not isinstance(candidate,dict) or set(candidate) not in (required,required|{'language'})
                or type(candidate['field']) is not str or candidate['field'] not in _PUBLICATION_FIELDS or candidate['ownership']!='source'):
            raise PipelineError('invalid-publication-evidence')
        language=candidate.get('language','')
        if (not isinstance(language,str) or len(language)>64 or
                language and not re.fullmatch(r'[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*',language)):
            raise PipelineError('invalid-publication-evidence')
        normalized=normalize_publication_date(candidate['raw_date'],language)
        if not normalized or normalized!=normalize_publication_date(candidate['date']):
            raise PipelineError('invalid-publication-evidence')
        dates.append(normalized)
        allowed={'article':{'head-meta-publication','jsonld-publication','scoped-publication'},
            'documentation':{'head-meta-publication','jsonld-publication','scoped-publication'},
            'repository':{'head-meta-publication','jsonld-publication','scoped-publication'},
            'podcast-transcript':{'head-meta-publication','jsonld-publication','scoped-publication','transcript-publication'},
            'video-transcript':{'transcript-publication'},'social-post':{'x-root-timestamp','linkedin-publication'},
            'social-story':{'x-story-publication'}}
        if candidate['field'] not in allowed.get(capture.kind,set()): raise PipelineError('invalid-publication-evidence')
    if selected!=dates[0] or len({value[:10] for value in dates})!=1:
        raise PipelineError('publication-evidence-conflict')
    raw=canonical_json({'capture_id':capture.capture_id,'source_url':capture.source_url,
        'resolved_url':capture.resolved_url,'publication_evidence':evidence}).decode()
    if len(raw.encode())>32768: raise PipelineError('invalid-publication-evidence')
    return make_capsule(capture.resource_id,(Block('publication-evidence','metadata',raw),)),selected


def _checkpoint_key(pipeline, identifier, metadata, graph):
    return {'document_id':identifier,'generation_id':graph['generation_id'],
        'archive_capture_id':metadata.get('capture_id'),'source_url':canonical_url(metadata['source_url']),
        'body_sha256':graph['content'][identifier]['body_sha256'],'policy_bindings':pipeline.policy_bindings}


def _checkpoint_table(pipeline):
    pipeline.state.connection.execute('CREATE TABLE IF NOT EXISTS publication_date_checkpoints '
        '(binding_sha256 TEXT PRIMARY KEY,payload BLOB NOT NULL,signature TEXT NOT NULL)')


def _observed_urls(capture):
    urls=tuple(dict.fromkeys(canonical_url(url) for url in
        (capture.resolved_url,*(visit['url'] for visit in capture.visited_urls))))
    if not 1<=len(urls)<=256:
        raise PipelineError('invalid-publication-observations')
    return urls


def _source_guard_graph():
    from ..state import new_id
    return {'schema_version':1,'generation_id':new_id(),'base_generation':None,
        'content':{},'interest':None,'endpoints':{},'root_groups':{}}



def _manual_review_queue(pipeline):
    authority=getattr(pipeline,'authority',None)
    project_root=getattr(getattr(pipeline,'settings',None),'project_root',None)
    if authority is None or project_root is None:return None  # Minimal synthetic pipeline fixtures.
    from ..archive.manual_review import ManualReviewQueue
    return ManualReviewQueue(pipeline.state,authority,project_root)


def _assert_date_source_allowed(pipeline, identifier, metadata, graph, resource_ids, observed_urls=()):
    """Honor exact owner-reviewed saved content only for bounded date evidence.

    The minimal selection lets the signed ledger match the owner's existing
    body/provenance; unrelated denied sources and redirected resources remain
    independent guards. This never grants a fresh full-body capture approval.
    """
    guard = _source_guard_graph()
    queue=_manual_review_queue(pipeline)
    if queue is not None:
        for url in (metadata['source_url'],*observed_urls):
            queue.assert_source_allowed(canonical_url(url))
    selection = graph.get('content', {}).get(identifier)
    approved = getattr(pipeline.rejections, 'owner_approved', None)
    if (selection and callable(approved)
            and approved(metadata, selection['body_sha256'])):
        matches = [(key, endpoint) for key, endpoint in graph.get('endpoints', {}).items()
            if endpoint.get('kind') == 'content' and endpoint.get('document_id') == identifier
            and endpoint.get('resource_id') == selection['resource_id']]
        if len(matches) != 1:
            raise PipelineError('publication-current-identity-mismatch')
        endpoint_id, endpoint = matches[0]
        guard.update(generation_id=graph['generation_id'], base_generation=graph['base_generation'])
        guard['content'] = {identifier: selection}
        guard['endpoints'] = {endpoint_id: dict(endpoint, parents=[], references=[],
            pending_references=[], root_groups=[])}
    pipeline.rejections.assert_update_allowed(guard, resource_ids=tuple(resource_ids))

def _parser_runtime(pipeline):
    from hashlib import sha256
    manifest=getattr(getattr(getattr(pipeline,'settings',None),'security',None),'runtime_manifest',None)
    return sha256(manifest.read_bytes()).hexdigest() if manifest else getattr(pipeline, 'policy_bindings', {}).get('parser_runtime_sha256')


def _queue_source_rejection(pipeline, url, resource, identifier, code, job_id):
    from ..archive.manual_review import ManualReviewQueue
    queue=ManualReviewQueue(pipeline.state,pipeline.authority,pipeline.settings.project_root)
    queue.record(url,resource_id=resource,document_id=identifier,reason_code=code,job_id=job_id)
    queue.publish()


def _load_checkpoint(pipeline, identifier, metadata, graph, *, revalidate=False, job_id=None):
    from hashlib import sha256
    binding=_checkpoint_key(pipeline,identifier,metadata,graph)
    _checkpoint_table(pipeline)
    row=pipeline.state.connection.execute('SELECT payload,signature FROM publication_date_checkpoints WHERE binding_sha256=?',
        (sha256(canonical_json(binding)).hexdigest(),)).fetchone()
    replay=False
    rebound=False
    if row is None:
        rows=pipeline.state.connection.execute('SELECT payload,signature FROM publication_date_checkpoints '
            "WHERE json_extract(CAST(payload AS TEXT),'$.binding.document_id')=? ORDER BY rowid DESC LIMIT 128",(identifier,)).fetchall()
        for candidate_row in rows:
            candidate_payload=bytes(candidate_row[0])
            if not pipeline.authority.authenticated('publication-date-checkpoint-v1',candidate_payload,candidate_row[1]):
                raise PipelineError('inauthentic-publication-checkpoint')
            candidate=strict_json(candidate_payload,max_bytes=65536)
            old=candidate.get('binding',{})
            same_policy=old.get('policy_bindings')==binding['policy_bindings']
            if (candidate.get('parser_runtime_sha256')==_parser_runtime(pipeline)
                    and all(old.get(key)==binding[key] for key in ('document_id','archive_capture_id','source_url','body_sha256'))
                    and (same_policy or (revalidate and _parser_runtime(pipeline)
                        and old.get('policy_bindings',{}).get('transform')==binding['policy_bindings'].get('transform')))):
                # An unrelated graph activation does not alter exact source-date
                # evidence. Changed review bindings still need explicit replay.
                row=candidate_row;replay=not same_policy;rebound=same_policy;break
    if row is None:return None
    payload=bytes(row[0])
    if not pipeline.authority.authenticated('publication-date-checkpoint-v1',payload,row[1]):
        raise PipelineError('inauthentic-publication-checkpoint')
    receipt=strict_json(payload,max_bytes=65536)
    if isinstance(receipt,dict) and 'parser_runtime_sha256' in receipt and receipt['parser_runtime_sha256']!=_parser_runtime(pipeline):
        return None
    keys={'binding','capture_id','publication_evidence','review_digest','published_at','observed_urls'}
    if (not isinstance(receipt,dict) or set(receipt) not in (keys,keys|{'parser_runtime_sha256'})
            or (not replay and not rebound and receipt['binding']!=binding) or normalize_publication_date(receipt['published_at'])!=receipt['published_at']
            or not isinstance(receipt['review_digest'],str) or not receipt['review_digest']):
        raise PipelineError('invalid-publication-checkpoint')
    observed_urls=receipt['observed_urls']
    if (not isinstance(observed_urls,list) or not 1<=len(observed_urls)<=256
            or any(not isinstance(url,str) or canonical_url(url)!=url for url in observed_urls)
            or len(set(observed_urls))!=len(observed_urls)):
        raise PipelineError('invalid-publication-checkpoint')
    # HMAC authenticates the receipt issued only after strict evidence review.
    # Revalidate date/provenance relationships before replaying its one scalar.
    from ..contracts import Capture
    evidence=receipt['publication_evidence']
    if not isinstance(evidence,dict):raise PipelineError('invalid-publication-checkpoint')
    capture=Capture(receipt['capture_id'],graph['content'][identifier]['resource_id'],binding['source_url'],evidence.get('source_url',''),
        '','',evidence.get('source_kind',''),metadata={'published_at':receipt['published_at'],'publication_evidence':evidence},complete=True)
    _,date=publication_capsule(capture)
    if canonical_url(evidence['source_url']) not in observed_urls:
        raise PipelineError('invalid-publication-checkpoint')
    _assert_date_source_allowed(pipeline, identifier, metadata, graph,
        tuple(pipeline.state.resource(url) for url in observed_urls),observed_urls)
    if replay:
        capture=replace(capture,visited_urls=tuple({'url':url} for url in observed_urls))
        decision=_screen_date_capture(pipeline,capture,job_id)
        if decision.removed_block_ids:raise PipelineError('inseparable-injection')
        _save_checkpoint(pipeline,identifier,metadata,graph,capture,decision)
    return date


def _save_checkpoint(pipeline, identifier, metadata, graph, capture, decision):
    from hashlib import sha256
    binding=_checkpoint_key(pipeline,identifier,metadata,graph)
    _,date=publication_capsule(capture)
    receipt={'binding':binding,'capture_id':capture.capture_id,'publication_evidence':capture.metadata['publication_evidence'],
        'review_digest':decision.final_review_digest,'published_at':date,'observed_urls':list(_observed_urls(capture))}
    runtime=_parser_runtime(pipeline)
    if runtime:receipt['parser_runtime_sha256']=runtime
    payload=canonical_json(receipt)
    if len(payload)>65536: raise PipelineError('invalid-publication-checkpoint')
    signature=pipeline.authority.sign('publication-date-checkpoint-v1',payload)
    _checkpoint_table(pipeline)
    with pipeline.state.transaction() as connection:
        connection.execute('INSERT OR REPLACE INTO publication_date_checkpoints VALUES(?,?,?)',
            (sha256(canonical_json(binding)).hexdigest(),payload,signature))


def _records(writer, *, inventory=None):
    with use_metadata(writer.metadata_store):
        base,parts,snapshot=writer.read_archive_for_review()
        graph=strict_json(base.graph_manifest) if base.graph_manifest else None
        if inventory is not None:
            inventory['interest_notes']=sum(bool(item.get('user_note')) for entry in parse_document(snapshot)[0].get('entries',[]) for item in entry.get('observations',[]) if isinstance(item,dict)) if snapshot else 0
        for identifier in sorted(graph['content']) if graph else ():
            metadata,_=reconstruct_parts(parts[identifier])
            if inventory is not None:
                formats=['legacy_json' if part.split(b'\n',1)[1].lstrip().startswith(b'{') else 'flat_yaml' for part in parts[identifier]]
                for kind in set(formats):inventory[kind+'_documents']+=1
                for kind in formats:inventory[kind+'_parts']+=1
            yield identifier,metadata,graph


def metadata_inventory(writer):
    documents=[]
    inventory=Counter()
    for identifier,metadata,graph in _records(writer,inventory=inventory):
        source=metadata.get('source_metadata',{})
        publication=normalize_publication_date(source.get('published_at')) if isinstance(source,dict) else None
        documents.append({'document_id':identifier,**({'source_url':canonical_url(metadata['source_url'])} if metadata.get('source_url') else {}),
            'published_at':publication,'processed':normalize_publication_date(metadata.get('captured_at')),
            'body_sha256':graph['content'][identifier]['body_sha256'],
            'captured_at_valid':normalize_publication_date(metadata.get('captured_at')) is not None,
            'notes_document':metadata.get('kind')=='note',
            'associated_notes':sum(bool(item.get('user_note')) for item in metadata.get('observations',[]) if isinstance(item,dict)) + int(bool(metadata.get('note')) and not any(item.get('user_note')==metadata.get('note') for item in metadata.get('observations',[]) if isinstance(item,dict))),
            'note_entries':len(metadata.get('note_entries',[])) if isinstance(metadata.get('note_entries',[]),list) else 0,
            'path':f"documents/{graph['content'][identifier]['commit_id']}/{graph['content'][identifier]['files'][0]['name']}"})
    return {'status':'authenticated-date-inventory','documents':documents,
        'counts':{'documents':len(documents),'publication_known':sum(row['published_at'] is not None for row in documents),
                  'publication_missing':sum(row['published_at'] is None for row in documents),
                  'notes_documents':sum(row['notes_document'] for row in documents),
                  'associated_notes':sum(row['associated_notes'] for row in documents)+inventory['interest_notes'],
                  **{key:inventory[key] for key in ('flat_yaml_documents','legacy_json_documents','flat_yaml_parts','legacy_json_parts')},
                  'note_entries':sum(row['note_entries'] for row in documents)}}


def _screen_date_capture(pipeline, capture, job_id):
    previous = pipeline.broker.progress_callback
    started = time.monotonic()
    if job_id:
        pipeline.state.record_diagnostic(job_id, capture.resource_id, 'phase-start',
                                        {'stage': 'screen', 'review_object': 'original-source', 'elapsed_ms': 0})
        pipeline.broker.progress_callback = lambda resource, detail: pipeline.state.record_diagnostic(
            job_id, resource, 'fragment-progress', detail)
    try:
        capsule,_=publication_capsule(capture)
        return pipeline.broker.screen(capsule)
    finally:
        pipeline.broker.progress_callback = previous
        if job_id:
            pipeline.state.record_diagnostic(job_id, capture.resource_id, 'phase-complete',
                {'stage': 'screen', 'review_object': 'original-source',
                 'elapsed_ms': int((time.monotonic() - started) * 1000)})


def checkpoint_publication_updates(pipeline):
    """Apply only still-matching reviewed dates; no source collection or inference."""
    updates={}
    for identifier,metadata,graph in _records(pipeline.writer):
        if not metadata.get('source_url') or metadata.get('kind')=='attachment':
            continue
        source=metadata.get('source_metadata',{})
        if isinstance(source,dict) and normalize_publication_date(source.get('published_at')):
            continue
        resource=pipeline.state.resource(canonical_url(metadata['source_url']))
        try:
            _assert_date_source_allowed(pipeline, identifier, metadata, graph, (resource,))
        except PipelineError as error:
            if error.code == 'content-rejection-latched':
                continue
            raise
        publication=_load_checkpoint(pipeline,identifier,metadata,graph)
        if publication:
            updates[identifier]=publication
    return updates


def refresh_publication_dates(pipeline, *, job_id=None, check_only=False, document_ids=(), limit=None):
    """Revisit only missing-date source URLs; do not traverse references or replace bodies.

    The caller creates the production baseline-bound broker and collector, just
    as for ingestion. Every capture passes the exact runtime preflight first.
    Returned data includes normalized dates and fixed outcomes only.
    """
    pipeline.preflight()
    updates={}; outcomes=[]; captured_bytes=0; stop_code=None
    records=list(_records(pipeline.writer))
    if type(check_only) is not bool or (limit is not None and (type(limit) is not int or limit<1)):
        raise PipelineError('invalid-publication-selection')
    if document_ids:
        requested=set(document_ids)
        if requested-{identifier for identifier,_,_ in records}:raise PipelineError('unknown-current-document')
        records=[record for record in records if record[0] in requested]
    if limit is not None:records=records[:limit]
    if len(records)>pipeline.settings.limits.max_documents: raise PipelineError('document-limit')
    for identifier,metadata,graph in records:
        source=metadata.get('source_metadata',{})
        if isinstance(source,dict) and normalize_publication_date(source.get('published_at')):
            outcomes.append({'document_id':identifier,'outcome':'publication-known'}); continue
        if metadata.get('kind')=='attachment' or not metadata.get('source_url'):
            outcomes.append({'document_id':identifier,'outcome':'publication-unavailable'}); continue
        quarantine=pipeline.quarantine_dir
        existing=set(quarantine.iterdir()) if quarantine is not None and quarantine.exists() else set()
        try:
            url=canonical_url(metadata['source_url']); resource=pipeline.state.resource(url)
            _assert_date_source_allowed(pipeline, identifier, metadata, graph, (resource,))
            cached=_load_checkpoint(pipeline,identifier,metadata,graph,revalidate=True,job_id=job_id)
            if cached:
                updates[identifier]=cached
                outcomes.append({'document_id':identifier,'outcome':'publication-restored','published_at':cached});continue
            if stop_code:
                outcomes.append({'document_id':identifier,'outcome':'publication-deferred'});continue
            if job_id is not None:
                pipeline.state.record_diagnostic(job_id,resource,'phase-start',{'stage':'capture','elapsed_ms':0})
            capture_started=time.monotonic()
            try:
                capture_method=getattr(pipeline.collector,'capture_publication',pipeline.collector.capture)
                queue=_manual_review_queue(pipeline)
                handle=capture_method(ReadGrant(url,approved_redirects=pipeline.state.approved_redirects(url),
                    redirect_allowed_hosts=pipeline.settings.redirect_allowed_hosts,
                    denied_urls=queue.pending_urls() if queue is not None else ()))
                capture,binary,_=capture_from_handle(handle,resource,url,maximum=pipeline.settings.security.max_output_bytes)
            finally:
                if job_id is not None:
                    pipeline.state.record_diagnostic(job_id,resource,'phase-complete',{'stage':'capture',
                        'elapsed_ms':int((time.monotonic()-capture_started)*1000)})
            captured_bytes+=len(canonical_json(asdict(capture)))+len(binary or b'')
            if captured_bytes>pipeline.settings.limits.max_capture_bytes: raise PipelineError('capture-byte-limit')
            observed=tuple(pipeline.state.resource(value) for value in _observed_urls(capture))
            _assert_date_source_allowed(pipeline, identifier, metadata, graph, observed,
                _observed_urls(capture))
            publication=normalize_publication_date(capture.metadata.get('published_at'))
            if not publication:
                outcomes.append({'document_id':identifier,'outcome':'publication-unavailable'}); continue
            if not capture.complete: raise PipelineError('incomplete-capture')
            decision=_screen_date_capture(pipeline,capture,job_id)
            # Date evidence must remain intact. A redacted source cannot silently
            # authorize metadata derived from the removed provenance.
            if decision.removed_block_ids: raise PipelineError('inseparable-injection')
            if not capture.complete: raise PipelineError('incomplete-capture')
            if publication:
                _save_checkpoint(pipeline,identifier,metadata,graph,capture,decision)
                updates[identifier]=publication
                outcomes.append({'document_id':identifier,'outcome':'publication-observed','published_at':publication})
            else: outcomes.append({'document_id':identifier,'outcome':'publication-unavailable'})
        except Exception as error:
            code=bounded_code(error)
            outcomes.append({'document_id':identifier,'outcome':code})
            detail=error_diagnostic(error)
            if code in {'review-rejected','inseparable-injection','content-rejection-latched','metadata-review-rejected'}:
                _queue_source_rejection(pipeline,url,resource,identifier,code,job_id)
            if job_id is not None:
                pipeline.state.record_diagnostic(job_id,resource,code,detail)
            if detail.get("browser_operation")=="create-tab":
                stop_code=code
            if code in {'capture-byte-limit','byte-budget','time-budget','request-budget','access-denied','bot-challenge','rate-limited','repeated-rate-limit','browser-unconfigured','bridge-unreachable','bridge-timeout','bridge-connect-failed'} or detail.get('reason') in {'bridge-unreachable','bridge-timeout','bridge-connect-failed','executable-unavailable','executable-denied','process-launch-failed'}:
                stop_code=code
        finally:
            if quarantine is not None and quarantine.exists():
                for path in set(quarantine.iterdir())-existing:
                    if path.is_dir() and not path.is_symlink(): shutil.rmtree(path)
                    else: path.unlink()
    result=({'status':'publication-dates-checked','job_id':job_id,'publication_updates':updates}
        if check_only else asdict(pipeline.migrate_archive(publication_updates=updates,job_id=job_id)))
    result['publication_dates']={'outcomes':outcomes,'counts':dict(sorted(Counter(row['outcome'] for row in outcomes).items()))}
    return result
