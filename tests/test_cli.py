from test_rejection_latches import current
from dataclasses import replace
import json
from pathlib import Path
import time
from types import SimpleNamespace
import pytest
from link_processing.cli import _roots, main, parser, _require_preflight
from link_processing.config import Settings, SecuritySettings, ModelRole, load_settings
from link_processing.contracts import PipelineError
from link_processing.evaluation import binding_digest, production_review_settings, save_baseline, VERSION
from link_processing.review.policy import ReviewSettings
from link_processing.security.launcher import WorkerResult
from link_processing.security.errors import SecurityCode
from link_processing.security.promotion import seal_bytes


def settings(tmp_path):
    return Settings(tmp_path/'project',tmp_path/'state',roles={'economical':ModelRole('fixture-economical'),'capable':ModelRole('fixture-capable')})


def test_cli_explicit_roots_and_single_verbatim_note(tmp_path):
    args=parser().parse_args(['ingest','https://example.org/root','--intent','content','--note','Exact user note'])
    roots,notes=_roots(args,None,settings(tmp_path))
    assert len(roots)==1 and roots[0].url=='https://example.org/root' and roots[0].intent=='content'
    assert roots[0].note=='Exact user note' and not notes


def test_ambiguous_note_stops_and_bookmark_format_required(tmp_path):
    args=parser().parse_args(['ingest','https://example.org/a','https://example.org/b','--note','User note'])
    with pytest.raises(PipelineError,match='note-association-required'): _roots(args,None,settings(tmp_path))
    args=parser().parse_args(['ingest','--bookmarks',str(tmp_path/'not-read')])
    with pytest.raises(PipelineError,match='bookmark-format-required'): _roots(args,None,settings(tmp_path))


def test_bookmark_duplicate_observations_become_independent_root_entitlements(tmp_path):
    source=tmp_path/'synthetic-bookmarks.json'; source.write_text('{}')
    class Dispatcher:
        def bookmarks(self,data,format):
            assert data==b'{}' and format=='bookmarks-json'
            result={'schema_version':1,'observation_count':2,'roots':[{'canonical_url':'https://example.org/root','reference_depth':0,'root_entitlement':True,'observations':[{'index':0,'title':'Original bookmark','folders':['Folder'],'note':'Exact first note','intent':'auto'},{'index':1,'title':'Second bookmark','folders':[],'note':'Exact second note','intent':'auto'}]}]}
            return WorkerResult(SecurityCode.OK,seal_bytes(json.dumps(result).encode(),4096))
    args=parser().parse_args(['ingest','--bookmarks',str(source),'--bookmark-format','bookmarks-json'])
    roots,notes=_roots(args,Dispatcher(),settings(tmp_path))
    assert len(roots)==2 and len({r.request_id for r in roots})==2
    assert [r.note for r in roots]==['Exact first note','Exact second note']
    assert roots[0].observations==({'title':'Original bookmark','folders':['Folder']},)


def test_config_unknown_fields_boolean_limits_and_state_inside_output_reject(tmp_path):
    config=tmp_path/'config.toml'
    for text in ['[limits]\nmax_roots=true\n','[limits]\nunknown=5\n',f'state_dir="{tmp_path}/project/documents/private"\n']:
        config.write_text(text)
        with pytest.raises(PipelineError): load_settings(config,project_root=tmp_path/'project')


@pytest.mark.parametrize('value', [True, 'code.claude.com', ['*.claude.com'], ['https://code.claude.com'],
    ['code.claude.com/docs'], ['code.claude.com:443'], ['CODE.CLAUDE.COM'], ['localhost'],
    ['127.0.0.1'], ['code.claude.com', 'code.claude.com'], [False]])
def test_redirect_allowlist_requires_distinct_canonical_public_hosts(tmp_path, value):
    config = tmp_path/'config.toml'
    config.write_text('redirect_allowed_hosts = ' + json.dumps(value) + '\n')
    with pytest.raises(PipelineError, match='invalid-redirect-hosts'):
        load_settings(config, project_root=tmp_path/'project')


def test_redirect_allowlist_is_explicit_and_changes_baseline_binding(tmp_path):
    config = tmp_path/'config.toml'
    config.write_text('redirect_allowed_hosts = ["code.claude.com"]\n')
    configured = load_settings(config, project_root=tmp_path/'project')
    assert configured.redirect_allowed_hosts == ('code.claude.com',)
    default = load_settings(project_root=tmp_path/'project')
    assert default.redirect_allowed_hosts == ()
    assert binding_digest(configured) != binding_digest(default)


@pytest.mark.parametrize('text', ['[review]\nlarge_document_mode="auto"\n', '[review]\nfragment_input_tokens=true\n',
    '[review]\nmax_fragments=0\n', '[review]\nunknown=1\n', '[review]\nscreen_chunk_bytes=true\n',
    '[review]\nscreen_chunk_bytes=0\n', '[review]\nscreen_chunk_bytes=1000001\n'])
def test_fragment_review_configuration_rejects_unknown_modes_and_bad_limits(tmp_path, text):
    config = tmp_path/'config.toml'
    config.write_text(text)
    with pytest.raises(PipelineError):
        load_settings(config, project_root=tmp_path/'project')


def test_fragment_review_is_explicit_and_bound_to_configuration(tmp_path):
    config = tmp_path/'config.toml'
    config.write_text('[review]\nlarge_document_mode="fragments-v1"\nfragment_input_tokens=32000\nmax_fragments=100\n')
    setting = load_settings(config, project_root=tmp_path/'project')
    assert setting.review.large_document_mode == 'fragments-v1'
    review = ReviewSettings.from_settings(setting, production=False)
    assert review.large_document_mode == 'fragments-v1' and review.max_fragments == 100
    default = load_settings(project_root=tmp_path/'project')
    assert default.review.large_document_mode == 'whole'
    assert binding_digest(setting) != binding_digest(default)


def test_screening_window_configuration_changes_model_binding_and_keeps_whole_review(tmp_path):
    config = tmp_path/'config.toml'
    config.write_text('[review]\nscreen_chunk_bytes=12000\n')
    configured = load_settings(config, project_root=tmp_path/'project')
    default = load_settings(project_root=tmp_path/'project')
    assert default.review.screen_chunk_bytes == 64_000
    review = ReviewSettings.from_settings(configured, production=False)
    assert review.chunk_bytes == 12_000 and review.large_document_mode == 'whole'
    assert binding_digest(configured) != binding_digest(default)


def test_failed_preflight_stops_source_read_before_roots(tmp_path,monkeypatch):
    import link_processing.cli as cli
    called=[]
    monkeypatch.setattr(cli,'run_preflight',lambda settings:SimpleNamespace(ok=False,code='isolation-failed'))
    monkeypatch.setattr(cli,'_read',lambda *args:called.append('source-read'))
    with pytest.raises(PipelineError,match='isolation-failed'): _require_preflight(settings(tmp_path))
    assert called==[]


def test_rejection_diagnosis_requires_actual_preflight_before_historical_access(tmp_path, monkeypatch, capsys):
    import link_processing.cli as cli
    from link_processing.operations import rejection_diagnosis
    monkeypatch.setattr(cli, "load_settings", lambda *args, **kwargs: settings(tmp_path))
    monkeypatch.setattr(cli, "run_preflight", lambda setting: SimpleNamespace(ok=False, code="isolation-failed"))
    monkeypatch.setattr(rejection_diagnosis, "diagnose_rejection", lambda *args, **kwargs: pytest.fail("historical access before isolation"))
    assert main(["diagnose-rejection", "a" * 32]) == 2
    assert "isolation-failed" in capsys.readouterr().err


def test_import_page_requires_owner_completeness_attestation():
    with pytest.raises(SystemExit):
        parser().parse_args(['import-page', 'inputs/pages/article.md'])
    args = parser().parse_args(['import-page', 'inputs/pages/article.md', '--complete', '--parent-document', 'parent'])
    assert args.complete and args.parent_document == 'parent'


def test_import_page_failed_preflight_stops_before_any_file_read(tmp_path, monkeypatch):
    import link_processing.cli as cli
    import link_processing.collect.page_files as pages
    configured = settings(tmp_path)
    configured.project_root.mkdir()
    monkeypatch.setattr(cli, 'load_settings', lambda *a, **kw: configured)
    monkeypatch.setattr(cli, 'run_preflight', lambda settings: SimpleNamespace(ok=False, code='isolation-failed'))
    monkeypatch.setattr(pages, 'read_page_input', lambda *a: pytest.fail('must not read a source before isolation'))
    with pytest.raises(PipelineError, match='isolation-failed'):
        cli.execute(parser().parse_args(['import-page', str(configured.project_root/'inputs/pages/article.md'), '--complete']))


def test_cli_errors_do_not_echo_source_exception_payload(monkeypatch,capsys):
    import link_processing.cli as cli
    monkeypatch.setattr(cli,'execute',lambda args:(_ for _ in ()).throw(ValueError('HOSTILE SOURCE secret-token')))
    assert main(['status'])==2
    output=capsys.readouterr()
    assert 'HOSTILE' not in output.err and 'secret-token' not in output.err
    assert json.loads(output.err)=={'status':'failed','code':'operational-failed'}


def test_document_info_exposes_only_provenance_not_source_prose(tmp_path, monkeypatch):
    import link_processing.cli as cli
    import link_processing.archive as archive
    import link_processing.archive.fidelity as fidelity
    from link_processing.contracts import canonical_json
    configured = settings(tmp_path)
    configured.project_root.mkdir()
    monkeypatch.setattr(cli, 'load_settings', lambda *args: configured)
    metadata = {'source_url': 'https://example.org/docs/web',
                'resolved_url': 'https://example.org/docs/web',
                'title': 'HOSTILE source title', 'note': 'HOSTILE source note'}
    class Writer:
        def __init__(self, *args): self.metadata_store = None
        def recover(self): pass
        def read_current(self):
            return SimpleNamespace(generation_id='generation', graph_manifest=canonical_json(
                {'content': {'document': {'resource_id': 'resource'}}}))
        def read_content_for_review(self, document): return (b'private source bytes',)
        def close(self): pass
    monkeypatch.setattr(archive, 'ArchiveWriter', Writer)
    monkeypatch.setattr(fidelity, 'reconstruct_parts', lambda parts: (metadata, b'HOSTILE source body'))
    monkeypatch.setattr(cli, '_require_preflight', lambda *args: pytest.fail('no source access is needed'))
    result = cli.execute(parser().parse_args(['document-info', 'document']))
    assert set(result) == {'document_id', 'resource_id', 'generation_id', 'source_url',
                           'resolved_url', 'content_trust', 'new_requests'}
    assert 'HOSTILE' not in json.dumps(result)
    assert result['content_trust'] == 'untrusted' and result['new_requests'] is False
    with pytest.raises(PipelineError, match='unknown-current-document'):
        cli.execute(parser().parse_args(['document-info', 'unknown']))
    metadata['source_url'] = 'javascript:alert(1)'
    from link_processing.collect.url_policy import URLPolicyError
    with pytest.raises(URLPolicyError, match='invalid-url'):
        cli.execute(parser().parse_args(['document-info', 'document']))


def report_for(setting):
    from link_processing.evaluation import EXPECTED_CHECKS
    return {'schema_version':1,'version':VERSION,'binding_sha256':binding_digest(setting),'checked_at':int(time.time()),'checks':{name:True for name in EXPECTED_CHECKS}}


def test_baseline_requires_exact_checks_and_binding_and_recent_time(tmp_path):
    setting=settings(tmp_path); setting.state_dir.mkdir()
    report=report_for(setting); save_baseline(setting.state_dir,report)
    assert production_review_settings(setting).production
    for patch in [{'checks':{'anything':True}},{'binding_sha256':'0'*64},{'checked_at':int(time.time())+100},{'checks':{**report['checks'],'extra':True}}]:
        save_baseline(setting.state_dir,{**report,**patch})
        with pytest.raises(PipelineError,match='model-baseline-required'): production_review_settings(setting)


def test_baseline_symlink_is_not_followed(tmp_path):
    setting=settings(tmp_path); setting.state_dir.mkdir(); unrelated=tmp_path/'outside'; unrelated.write_text('untouched')
    (setting.state_dir/'model-baseline.json').symlink_to(unrelated)
    with pytest.raises(PipelineError): production_review_settings(setting)
    with pytest.raises(PipelineError): save_baseline(setting.state_dir,report_for(setting))
    assert unrelated.read_text()=='untouched'


def test_request_schema_version_rejects_boolean(tmp_path):
    request=tmp_path/'request.json'; request.write_text('{"schema_version":true,"links":[{"url":"https://example.org/root"}]}')
    args=parser().parse_args(['ingest','--request',str(request)])
    with pytest.raises(PipelineError,match='invalid-request'): _roots(args,None,settings(tmp_path))


def test_baseline_schema_version_rejects_boolean(tmp_path):
    setting=settings(tmp_path); setting.state_dir.mkdir()
    save_baseline(setting.state_dir,{**report_for(setting),'schema_version':True})
    with pytest.raises(PipelineError,match='model-baseline-required'): production_review_settings(setting)


def test_baseline_checked_at_rejects_non_integer(tmp_path):
    setting=settings(tmp_path); setting.state_dir.mkdir()
    save_baseline(setting.state_dir,{**report_for(setting),'checked_at':time.time()})
    with pytest.raises(PipelineError,match='model-baseline-required'): production_review_settings(setting)


def test_bookmarks_trusted_global_intent_wins_over_export_default(tmp_path):
    source=tmp_path/'bookmarks.json'; source.write_text('{}')
    class Dispatcher:
        def bookmarks(self,data,format):
            payload={'schema_version':1,'observation_count':1,'roots':[{'canonical_url':'https://example.org/root','reference_depth':0,'root_entitlement':True,'observations':[{'index':0,'title':'Bookmark title','folders':[],'intent':'auto'}]}]}
            return WorkerResult(SecurityCode.OK,seal_bytes(json.dumps(payload).encode(),4096))
    args=parser().parse_args(['ingest','--bookmarks',str(source),'--bookmark-format','bookmarks-json','--intent','content'])
    roots,_=_roots(args,Dispatcher(),settings(tmp_path))
    assert roots[0].intent=='content'


def test_model_catalog_resolves_actual_context_up_to_one_million(tmp_path):
    from link_processing.config import discover_roles
    catalog=tmp_path/'catalog.json'
    def discover(context):
        catalog.write_text(json.dumps({'models':[{'slug':'current-workhorse','description':'Everyday workhorse','visibility':'list','priority':1,'context_window':context}]}))
        return discover_roles(catalog)['capable']
    assert discover(272000).context_tokens==255616
    assert discover(1050000).context_tokens==1000000
    assert discover(1050000).tokenizer_encoding=='o200k_base'


def test_approve_document_updates_queue_only_after_exact_owner_resolution(current, monkeypatch):
    import link_processing.cli as cli
    from link_processing.archive.manual_review import ManualReviewQueue
    from test_rejection_latches import rejected_job, rejection
    state, authority, _, writer, graph, document, resource, ledger = current
    configured = Settings(writer.documents.path.parent, state._path)
    import link_processing.archive as archive_module
    real_writer = archive_module.ArchiveWriter
    monkeypatch.setattr(archive_module, 'ArchiveWriter', lambda state, documents, media:
        real_writer(state, documents, media, test_mode=True))
    monkeypatch.setattr(cli, 'load_settings', lambda *args: configured)
    url = 'https://example.org/source'
    queue = ManualReviewQueue(state, authority, configured.project_root)
    identifier = queue.record(url, resource_id=resource, document_id=document)
    ledger.record(rejected_job(state), rejection(document, resource))
    args = parser().parse_args(['approve-document', document, '--expected-generation', 'stale'])
    with pytest.raises(PipelineError, match='stale-owner-review-generation'):
        cli.execute(args)
    assert queue.verify_record(identifier)['status'] == 'pending'
    args = parser().parse_args(['approve-document', document, '--expected-generation', graph['generation_id']])
    result = cli.execute(args)
    assert result['status'] == 'owner-approved-existing-content'
    assert result['approved_queue_entries'] == 1
    assert queue.verify_record(identifier)['status'] == 'owner-approved'
    assert b'owner-approved' in (configured.project_root / 'quarantine' / 'urls-to-review.md').read_bytes()


def test_provider_deadline_is_configurable_and_bound_to_model_baseline(tmp_path):
    config=tmp_path/'config.toml'
    config.write_text('[review]\nprovider_timeout_seconds=180\n')
    configured=load_settings(config,project_root=tmp_path/'project')
    default=load_settings(project_root=tmp_path/'project')
    assert configured.review.provider_timeout_seconds==180
    assert default.review.provider_timeout_seconds==90
    assert binding_digest(configured)!=binding_digest(default)


@pytest.mark.parametrize('value',['true','0','-1','601','"180"'])
def test_provider_deadline_rejects_invalid_or_unbounded_settings(tmp_path,value):
    config=tmp_path/'config.toml'
    config.write_text('[review]\nprovider_timeout_seconds='+value+'\n')
    with pytest.raises(PipelineError):load_settings(config,project_root=tmp_path/'project')


@pytest.mark.parametrize('command',[
    ['evaluate'],['ingest','https://example.org/article'],['browser-layout','https://example.org/article'],
])
def test_cli_passes_configured_deadline_to_subscription_transport(tmp_path,monkeypatch,command):
    import link_processing.cli as cli
    from link_processing.config import ReviewOptions
    configured=replace(settings(tmp_path),review=ReviewOptions(provider_timeout_seconds=180))
    configured.project_root.mkdir()
    monkeypatch.setattr(cli,'load_settings',lambda *a,**kw:configured)
    monkeypatch.setattr(cli,'_require_preflight',lambda *a:None)
    monkeypatch.setattr(cli,'production_review_settings',lambda *a:None)
    called=[]
    class ProviderReached(Exception):pass
    def provider(*a,**kwargs):
        called.append(kwargs)
        raise ProviderReached
    monkeypatch.setattr(cli,'CodexSessionProvider',provider)
    with pytest.raises(ProviderReached):cli.execute(parser().parse_args(command))
    assert called==[{'timeout_seconds':180}]
