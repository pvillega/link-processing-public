"""Discover all owned assets; spend acquisition budgets only for content."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from link_processing.cli import SelectedCollector
from link_processing.collect.adapters import ExtractionHandle
from link_processing.collect.embedded import read_worker
from link_processing.collect.scope import project_scope
from link_processing.contracts import PipelineError, RootInput
from test_embedded_resources import result
from test_extract_workers import run_node
from test_pipeline import A
from test_reference_policy import pipeline


ARTICLE = 'https://example.org/linked-page'
UNFOLLOWED = 'https://example.org/another-article'


def install(pipeline, tmp_path, *, pointer=False, count=40):
    original = pipeline.collector
    original.pages[A] = {'links': [ARTICLE]}
    assets = ''.join(f'<img src="/{index}.png" alt="Original image {index}">'
                     if pointer else f'<object data="/{index}.pdf" type="application/pdf"></object>'
                     for index in range(count))
    page = run_node(tmp_path, '<article><h1>Fixture page</h1><p>'
                    + ('POINTER service information.' if pointer else 'Exact article beginning.')
                    + '</p>' + assets + f'<a href="{UNFOLLOWED}">Original citation</a>'
                    + '<p>Exact article ending.</p></article>')

    class Dispatcher:
        quarantine = tmp_path

        def scope(self, value):
            return result(project_scope(value))

    class Browser:
        calls = []

        def capture(self, grant):
            self.calls.append(grant.url)
            if grant.url == A:
                handle = original.capture(grant)
                return replace(handle, worker_result=result(read_worker(handle.worker_result)))
            assert grant.url == ARTICLE
            return ExtractionHandle(result(page), None, 'article', 'html_extract',
                                    ARTICLE, (ARTICLE,), ('original',))

    browser = Browser()
    selected = SelectedCollector(SimpleNamespace(dispatcher=Dispatcher(), broker=None), browser, True)
    selected.capture_attachment = original.capture_attachment
    pipeline.pipeline.collector = selected
    return browser


def test_large_embed_inventory_can_be_classified_as_a_pointer_without_downloads(pipeline, tmp_path):
    browser = install(pipeline, tmp_path, pointer=True)
    report = pipeline.pipeline.ingest((RootInput('root', A, intent='content'),))
    assert report.document_count == 2  # Primary document and shared interest list.
    assert report.interest_count == 1 and ARTICLE not in pipeline.documents()
    assert pipeline.collector.attachment_calls == []
    assert browser.calls == [A, ARTICLE]
    assert pipeline.documents()[A][0]['pending_reference_ids'] == []


@pytest.mark.parametrize('secondary', [False, True])
def test_media_budget_preserves_full_content_and_marks_every_unacquired_asset(pipeline, tmp_path, secondary):
    browser = install(pipeline, tmp_path)
    pipeline.pipeline.settings = replace(pipeline.settings,
        limits=replace(pipeline.settings.limits, max_media_per_document=2))
    roots = (RootInput('root', A, intent='content'),) if secondary else (
        RootInput('primary', ARTICLE, intent='content'),)
    report = pipeline.pipeline.ingest(roots)
    assert report.document_count == (2 if secondary else 1)
    metadata, body = pipeline.documents()[ARTICLE]
    assert b'Exact article beginning.' in body and b'Exact article ending.' in body
    assert UNFOLLOWED.encode() in body
    assert len(pipeline.collector.attachment_calls) == 2
    assert len(metadata['attachments']) == 2 and len(metadata['media']) == 40
    assert all(item['available'] for item in metadata['media'][:2])
    assert all(not item['available'] and item['limitation'] == 'media-count-limit'
               for item in metadata['media'][2:])
    assert 'media-count-limit' in metadata['capture_limitations']
    assert [item['asset_url'] for item in metadata['media']] == [
        f'https://example.org/{index}.pdf' for index in range(40)]
    assert browser.calls == ([A, ARTICLE] if secondary else [ARTICLE])


def test_failed_downloads_still_spend_the_attempt_budget(pipeline, tmp_path):
    install(pipeline, tmp_path)
    pipeline.pipeline.settings = replace(pipeline.settings,
        limits=replace(pipeline.settings.limits, max_media_per_document=2))
    attempts = []

    def unavailable(candidate):
        attempts.append(candidate)
        raise PipelineError('media-unavailable')

    pipeline.pipeline.collector.capture_attachment = unavailable
    pipeline.pipeline.ingest((RootInput('primary', ARTICLE, intent='content'),))
    metadata, body = pipeline.documents()[ARTICLE]
    assert len(attempts) == 2
    assert b'Exact article ending.' in body
    assert [item['limitation'] for item in metadata['media'][:2]] == ['media-unavailable'] * 2
    assert [item['limitation'] for item in metadata['media'][2:]] == ['media-count-limit'] * 38


def test_attribute_evidence_after_the_old_limit_is_screened_before_downloads(pipeline, tmp_path):
    install(pipeline, tmp_path, pointer=True)
    pipeline.reviewer.reject_marker = 'Original image 39'
    report = pipeline.pipeline.ingest((RootInput('root', A, intent='content'),))
    assert ARTICLE not in pipeline.documents()
    assert pipeline.collector.attachment_calls == []
    assert pipeline.documents()[A][0]['pending_reference_ids']
    assert any(outcome['outcome'] == 'review-rejected' for outcome in report.outcomes)


def test_unavailable_entries_do_not_spend_attachment_attempts(pipeline):
    pipeline.pipeline.settings = replace(pipeline.settings,
        limits=replace(pipeline.settings.limits, max_media_per_document=1))
    pipeline.collector.pages[A] = {'media': [
        {'kind': 'document', 'url': A, 'caption': 'Unavailable', 'available': False},
        {'kind': 'document', 'url': A, 'caption': 'Available', 'available': True,
         'download_candidate_id': 'original'}]}
    pipeline.pipeline.ingest((RootInput('primary', A, intent='content'),))
    metadata, _ = pipeline.documents()[A]
    assert pipeline.collector.attachment_calls == ['original']
    assert metadata['media'][1]['available']
    assert 'media-count-limit' not in metadata['capture_limitations']
