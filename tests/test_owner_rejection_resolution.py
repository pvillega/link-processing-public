"""Explicit owner decisions bind exact existing bytes and preserve all denials."""
from copy import deepcopy

import pytest

from link_processing.archive.fidelity import reconstruct_parts
from link_processing.contracts import PipelineError
from link_processing.state import new_id
from test_rejection_latches import current, rejected_job, rejection


def test_owner_resolution_retains_history_and_unblocks_only_exact_current(current):
    state, _, _, writer, graph, document, resource, ledger = current
    ledger.record(rejected_job(state), rejection(document, resource))
    result = ledger.approve_current(writer, document, graph['generation_id'])
    assert result['resolved_latch_count'] == 1
    report = ledger.report(graph)
    assert report['rejection_latch_count'] == 1
    assert report['resolved_latch_count'] == 1
    assert report['blocked_document_count'] == 0
    ledger.assert_update_allowed(graph)
    altered = deepcopy(graph)
    altered['content'][document]['body_sha256'] = 'b' * 64
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        ledger.assert_update_allowed(altered)
    # An explicit new request with no current selection is still denied.
    empty = {**graph, 'content': {}, 'endpoints': {}, 'root_groups': {}}
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        ledger.assert_update_allowed(empty, resource_ids=(resource,))


def test_resolution_generation_binding_and_signature(current):
    state, _, _, writer, graph, document, resource, ledger = current
    ledger.record(rejected_job(state), rejection(document, resource))
    with pytest.raises(PipelineError, match='stale-owner-review-generation'):
        ledger.approve_current(writer, document, new_id())
    ledger.approve_current(writer, document, graph['generation_id'])
    state.connection.execute('UPDATE owner_rejection_resolutions SET signature=?', ('0' * 64,))
    with pytest.raises(PipelineError, match='inauthentic-owner-resolution'):
        ledger.assert_update_allowed(graph)


def test_new_denial_is_not_covered_by_previous_owner_resolution(current):
    state, _, _, writer, graph, document, resource, ledger = current
    ledger.record(rejected_job(state), rejection(document, resource))
    ledger.approve_current(writer, document, graph['generation_id'])
    ledger.record(rejected_job(state), rejection(document, resource, reviewed_object_sha256='c' * 64))
    report = ledger.report(graph)
    assert report['resolved_latch_count'] == 1
    assert report['unresolved_latch_count'] == 1
    with pytest.raises(PipelineError, match='content-rejection-latched'):
        ledger.assert_update_allowed(graph)
