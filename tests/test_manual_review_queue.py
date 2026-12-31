"""Queue contains only validated URLs and bounded operational identifiers."""
import json

import pytest

from link_processing.archive.manual_review import ManualReviewQueue
from link_processing.contracts import PipelineError
from test_rejection_latches import current


def test_url_only_queue_without_document_or_source_payload(current):
    state, authority, _, writer, _, _, _, _ = current
    queue = ManualReviewQueue(state, authority, writer.documents.path.parent)
    identifier = queue.record('https://example.org/article', reason_code='review-rejected')
    assert queue.record('https://example.org/article') == identifier
    result = queue.list()
    assert result['count'] == 1
    assert result['pending_count'] == 1
    assert set(result['entries'][0]) == {'queue_id', 'url', 'resource_id', 'document_id', 'job_id', 'reason_code', 'status'}
    path = queue.publish()
    assert path.endswith('/quarantine/urls-to-review.md')
    assert queue.render() == open(path, 'rb').read()
    assert b'https://example.org/article' in queue.render()
    assert b'SOURCE_SENTINEL' not in queue.render()


@pytest.mark.parametrize('url', ['https://user:secret@example.org/a', 'https://example.org/a?token=secret', 'javascript:alert(1)', 'https://127.0.0.1/a', 'https://example.org/a\nINJECT'])
def test_unsafe_urls_never_registered(current, url):
    state, authority, _, writer, _, _, _, _ = current
    queue = ManualReviewQueue(state, authority, writer.documents.path.parent)
    with pytest.raises(Exception):
        queue.record(url)
    assert queue.list()['count'] == 0


def test_queue_tampering_and_fixed_reason_rejection(current):
    state, authority, _, writer, _, document, _, _ = current
    queue = ManualReviewQueue(state, authority, writer.documents.path.parent)
    with pytest.raises(PipelineError, match='invalid-manual-review-reason'):
        queue.record('https://example.org/a', reason_code='SOURCE_SELECTED_ACTION')
    queue.record('https://example.org/a', document_id=document)
    assert queue.mark_owner_approved(document_id=document) == 1
    assert queue.list()['pending_count'] == 0
    state.connection.execute('UPDATE manual_review_urls SET signature=?', ('0' * 64,))
    with pytest.raises(PipelineError, match='inauthentic-manual-review-queue'):
        queue.publish()


def test_explicit_url_approval_allows_fresh_screening_but_new_verdict_reblocks(current):
    state, authority, _, writer, _, _, _, _ = current
    queue = ManualReviewQueue(state, authority, writer.documents.path.parent)
    url = 'https://example.org/never-saved'
    identifier = queue.record(url)
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        queue.assert_source_allowed(url)
    result = queue.approve_url(url)
    assert result['approved_entry_count'] == 1
    assert queue.verify_record(identifier)['status'] == 'owner-approved'
    queue.assert_source_allowed(url)
    queue.record(url, reason_code='inseparable-injection')
    assert queue.verify_record(identifier)['status'] == 'pending'
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        queue.assert_source_allowed(url)
    with pytest.raises(PipelineError, match='no-pending-manual-review-url'):
        queue.approve_url('https://example.org/not-flagged')


def test_missing_signed_queue_catalog_cannot_clear_denials(current):
    state, authority, _, writer, _, _, _, _ = current
    queue = ManualReviewQueue(state, authority, writer.documents.path.parent)
    queue.record('https://example.org/flagged')
    state.connection.execute('DELETE FROM manual_review_urls')
    with pytest.raises(PipelineError, match='manual-review-queue-missing'):
        queue.list()
    with pytest.raises(PipelineError, match='manual-review-queue-missing'):
        ManualReviewQueue(state, authority, writer.documents.path.parent)
