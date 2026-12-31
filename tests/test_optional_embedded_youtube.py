"""Unavailable secondary embeds must not discard a complete linked article."""
from types import SimpleNamespace

import pytest

from link_processing.cli import SelectedCollector
from link_processing.collect.adapters import AdapterError, ExtractionHandle
from link_processing.collect.embedded import read_worker
from link_processing.collect.egress import FetchError
from link_processing.collect.pacing import PacingStopped
from link_processing.collect.scope import ScopeError, project_scope
from link_processing.contracts import RootInput
from test_embedded_resources import result
from test_extract_workers import run_node
from test_pipeline import A, FixtureCollector
from test_reference_policy import pipeline


ARTICLE = 'https://example.org/linked-article'
VIDEO = 'https://www.youtube.com/watch?v=abcdefghijk'


def install(pipeline, tmp_path, failure=None):
    page = run_node(tmp_path, '''<html><body><article><h1>Linked article</h1>
    <p>Exact article beginning.</p><iframe src="https://www.youtube.com/embed/abcdefghijk"></iframe>
    <p>Exact article ending.</p></article></body></html>''')
    roots = FixtureCollector({A: {'links': [ARTICLE]}})

    class Dispatcher:
        quarantine = tmp_path

        def scope(self, value):
            return result(project_scope(value))

    class Browser:
        calls = []

        def capture(self, grant):
            self.calls.append(grant.url)
            if grant.url == A:
                handle = roots.capture(grant)
                return ExtractionHandle(result(read_worker(handle.worker_result)), handle.fetch_result,
                                        handle.adapter, handle.worker_kind)
            if grant.url == ARTICLE:
                return ExtractionHandle(result(page), None, 'article', 'html_extract',
                                        ARTICLE, (ARTICLE,), ('original',))
            assert grant.url == VIDEO
            if failure is not None:
                raise failure
            extra = project_scope({'platform': 'youtube', 'url': VIDEO, 'title': 'Embedded video',
                'source_identity': 'abcdefghijk', 'transcript_source_url': VIDEO,
                'segments': [{'text': 'Exact available speech.', 'start_seconds': 0}],
                'observation': {'response_complete': True, 'identity_verified': True,
                                'end_observed': True, 'observed_segments': 1}})
            return ExtractionHandle(result(extra), None, 'youtube', 'scope_project',
                                    VIDEO, (VIDEO,), ('original',))

    browser = Browser()
    pipeline.pipeline.collector = SelectedCollector(SimpleNamespace(dispatcher=Dispatcher(), broker=None), browser, True)
    return browser


def redirect_failure():
    return FetchError('redirect-grant-required', pending_redirect={
        'source_url': VIDEO, 'target_url': 'https://www.google.com/sorry/index',
        'validation': 'public-dns-validated', 'target_observed': True})


@pytest.mark.parametrize('failure', [redirect_failure(), AdapterError('bot-challenge'),
    PacingStopped('bot-challenge'), AdapterError('embedded-transcript-incomplete')])
def test_unavailable_embed_keeps_secondary_article_and_original_video_link(pipeline, tmp_path, failure):
    browser = install(pipeline, tmp_path, failure)
    report = pipeline.pipeline.ingest((RootInput('root', A, intent='content'),))
    assert report.document_count == 2
    metadata, body = pipeline.documents()[ARTICLE]
    assert b'Exact article beginning.' in body and b'Exact article ending.' in body
    assert VIDEO.encode() in body and b'transcript unavailable' in body
    assert 'embedded-youtube-unavailable' in metadata['capture_limitations']
    entry = metadata['source_metadata']['embedded_transcripts'][0]
    assert entry['source_url'] == VIDEO and entry['status'] == 'unavailable'
    assert 'www.google.com' not in str(metadata) + body.decode()
    assert pipeline.documents()[A][0]['pending_reference_ids'] == []
    assert browser.calls == [A, ARTICLE, VIDEO]


def test_available_secondary_transcript_is_still_captured(pipeline, tmp_path):
    browser = install(pipeline, tmp_path)
    pipeline.pipeline.ingest((RootInput('root', A, intent='content'),))
    metadata, body = pipeline.documents()[ARTICLE]
    assert b'Exact available speech.' in body
    assert b'transcript unavailable' not in body
    assert 'embedded-youtube-unavailable' not in metadata['capture_limitations']
    assert browser.calls == [A, ARTICLE, VIDEO]


@pytest.mark.parametrize('roots', [
    (RootInput('primary-article', ARTICLE, intent='content'),),
    (RootInput('root', A, intent='content'), RootInput('primary-article', ARTICLE, intent='content')),
    (RootInput('primary-video', VIDEO, intent='content'),),
])
def test_independently_supplied_sources_keep_required_capture_behavior(pipeline, tmp_path, roots):
    install(pipeline, tmp_path, redirect_failure())
    report = pipeline.pipeline.ingest(roots)
    documents = pipeline.documents() if report.document_count else {}
    assert ARTICLE not in documents and VIDEO not in documents
    assert any(outcome['outcome'] == 'redirect-grant-required' for outcome in report.outcomes)


@pytest.mark.parametrize('failure', [FetchError('content-rejection-latched'),
    AdapterError('browser-target-changed'), AdapterError('browser-batch-action-budget'),
    PacingStopped('invalid-pacing-state')])
def test_secondary_fallback_does_not_swallow_safety_or_browser_boundary_failures(pipeline, tmp_path, failure):
    install(pipeline, tmp_path, failure)
    report = pipeline.pipeline.ingest((RootInput('root', A, intent='content'),))
    assert ARTICLE not in pipeline.documents()
    assert pipeline.documents()[A][0]['pending_reference_ids']
    assert any(outcome['outcome'] == failure.code for outcome in report.outcomes)


def test_secondary_article_and_gap_still_receive_source_screening(pipeline, tmp_path):
    install(pipeline, tmp_path, redirect_failure())
    pipeline.reviewer.reject_marker = 'Exact article ending.'
    report = pipeline.pipeline.ingest((RootInput('root', A, intent='content'),))
    assert ARTICLE not in pipeline.documents()
    assert any(outcome['outcome'] == 'review-rejected' for outcome in report.outcomes)


@pytest.mark.parametrize('change', [{'url': 'https://example.org/not-a-video'},
    {'reason': 'arbitrary source text'}, {'unexpected': 'field'}])
def test_unavailable_embed_wrapper_validates_identity_and_fixed_reason(change):
    with pytest.raises(ScopeError):
        project_scope({'platform': 'embedded-youtube-unavailable', 'page': {},
                       'url': VIDEO, 'reason': 'bot-challenge'} | change)
