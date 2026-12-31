"""Synthetic integration and adversarial checks for owner organization."""
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

import pytest
import test_pipeline as fixtures
from test_pipeline import A, B, C, RootInput
from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.manual_review import ManualReviewQueue
from link_processing.archive.metadata import use_metadata
from link_processing.archive.organization import OwnerDecisions, organize_graph
from link_processing.archive.render import parse_document
from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.operations.organization import preview_organization, apply_organization
from link_processing.state import new_id
from link_processing.review.policy import ReviewCode, ReviewError


@pytest.fixture
def fixture():
    value = fixtures.PipelineTests()
    value.setUp()
    value.collector.pages[A] = {"links": [B]}
    value.collector.pages[B] = {}
    yield value
    value.tearDown()


def manifest(value, document, action="review", url_only=()):
    graph = value.graph()
    return {"scope": "this-import", "root_groups": sorted(graph["root_groups"]),
            "actions": [{"document_id": document, "action": action}] if document else [], "url_only": list(url_only)}


def document_for(value, url):
    resource = value.state.resource(url)
    return next(document for document, selected in value.graph()["content"].items() if selected["resource_id"] == resource)


def test_convert_nonleaf_preserves_exact_survivor_notes_and_history(fixture):
    value = fixture
    value.pipeline.ingest((RootInput("a", A, intent="content", note="Literal note **keep**."),))
    old_graph = value.graph()
    document = document_for(value, A)
    request = manifest(value, document)
    preview = preview_organization(value.pipeline.writer, request)
    value.pipeline.policy_bindings["reviewer"] = "new-compatible-reviewer"
    result = apply_organization(value.pipeline, request, expected_generation=preview["generation_id"])
    graph = value.graph()
    assert document not in graph["content"]
    target = result["review_pointers"][0]
    assert graph["endpoints"][target]["kind"] == "interest"
    child = document_for(value, B)
    assert target in graph["endpoints"][child]["parents"]
    assert child in graph["endpoints"][target]["references"]
    assert value.documents()[B][1] == b"Substantive original " + B.encode() + b"\n"
    with use_metadata(value.pipeline.writer.metadata_store):
        parts = [reconstruct_parts(value.pipeline.writer.read_content_for_review(identifier)) for identifier in graph["content"]]
        notes = next(meta["note_entries"] for meta, body in parts if "note_entries" in meta)
        assert notes[0]["body"] == "Literal note **keep**."
        assert notes[0]["source_path"] == "../links-to-review.md#" + target
        assert value.pipeline.writer._read_content(old_graph["content"][document])
    value.pipeline.writer.recover()


def test_exclude_does_not_reschedule_resource_or_delete_descendants(fixture):
    value = fixture
    value.pipeline.ingest((RootInput("a", A, intent="content"),))
    document = document_for(value, B)
    preview = preview_organization(value.pipeline.writer, manifest(value, document, "exclude"))
    apply_organization(value.pipeline, manifest(value, document, "exclude"), expected_generation=preview["generation_id"])
    graph = value.graph()
    assert document not in graph["content"]
    parent = document_for(value, A)
    assert value.state.resource(B) not in graph["endpoints"][parent]["pending_references"]
    assert any(member["resource_id"] == value.state.resource(B) and member["outcome"] == "skipped" for group in graph["root_groups"].values() for member in group["members"])
    assert value.state.resource(B) in OwnerDecisions(value.state, value.pipeline.authority).excluded_resources(scope="this-import")
    assert not OwnerDecisions(value.state, value.pipeline.authority).excluded_resources(scope="future-import")


def test_stale_preview_does_not_change_selection(fixture):
    value = fixture
    value.pipeline.ingest((RootInput("a", A, intent="content"),))
    request = manifest(value, document_for(value, B), "exclude")
    before = value.graph()
    with pytest.raises(PipelineError, match="stale-organization-preview"):
        apply_organization(value.pipeline, request, expected_generation=new_id())
    assert value.graph() == before


def test_changed_body_cannot_pass_organization_permit(fixture):
    value = fixture
    value.pipeline.ingest((RootInput("a", A, intent="content"),))
    request = manifest(value, document_for(value, B), "exclude")
    preview = preview_organization(value.pipeline.writer, request)
    before = value.graph()
    from link_processing.operations import organization
    render = organization._render_encoded
    with patch.object(organization, "_render_encoded", side_effect=lambda meta, body: render(meta, body + "Changed source text.\n")):
        with pytest.raises(PipelineError, match="organization-body-change|current-content-fidelity-mismatch"):
            apply_organization(value.pipeline, request, expected_generation=preview["generation_id"])
    assert value.graph() == before


def test_signed_registry_missing_or_modified_fails_closed(fixture):
    value = fixture
    value.pipeline.ingest((RootInput("a", A, intent="content"),))
    request = manifest(value, document_for(value, B), "exclude")
    plan = preview_organization(value.pipeline.writer, request)
    decisions = OwnerDecisions(value.state, value.pipeline.authority)
    decisions.record("this-import", plan["generation_id"], plan["actions"])
    value.state.connection.execute("DELETE FROM owner_organization")
    with pytest.raises(PipelineError, match="inauthentic-organization-registry"):
        decisions.read()


def test_label_gap_keeps_only_affected_content_and_reports_its_identity(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'),))
    first, second = document_for(value, A), document_for(value, B)
    request = manifest(value, first)
    request['actions'].append({'document_id': second, 'action': 'review'})
    original = value.provider.callback
    def fail_one(call):
        if call.purpose == 'label' and call.schema['properties']['resource_id']['enum'] == [value.state.resource(A)]:
            raise ReviewError(ReviewCode.NEEDS_LABEL_EVIDENCE)
        return original(call)
    value.provider.callback = fail_one
    result = apply_organization(value.pipeline, request, expected_generation=value.graph()['generation_id'])
    assert first in value.graph()['content'] and second not in value.graph()['content']
    assert result['pending'] == [{'document_id': first, 'resource_id': value.state.resource(A), 'code': 'needs-label-evidence'}]
    assert any(r['resource_id'] == value.state.resource(A) for r in value.state.diagnostic_records(result['job_id']))


def test_completed_label_is_reused_after_unrelated_publication_failure(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'),))
    request = manifest(value, document_for(value, B))
    base = value.graph()['generation_id']
    original = value.provider.callback
    def fail_graph(call):
        if call.purpose == 'final_review' and strict_json(call.data).get('resource_id') == 'graph-generation':
            raise ReviewError(ReviewCode.PROVIDER_FAILED)
        return original(call)
    value.provider.callback = fail_graph
    with pytest.raises(PipelineError, match='provider-failed'):
        apply_organization(value.pipeline, request, expected_generation=base)
    value.provider.callback = original
    before = sum(r.purpose == 'label' for r in value.provider.requests)
    apply_organization(value.pipeline, request, expected_generation=base)
    assert sum(r.purpose == 'label' for r in value.provider.requests) == before


def test_shared_other_import_keeps_its_content(fixture):
    value = fixture
    value.pipeline.ingest((RootInput("a", A, intent="content"),))
    first = set(value.graph()["root_groups"])
    value.pipeline.ingest((RootInput("b", B, intent="content"),))
    document = document_for(value, B)
    request = manifest(value, document)
    request["root_groups"] = sorted(first)
    preview = preview_organization(value.pipeline.writer, request)
    assert document in preview["retained_shared_documents"]
    result = apply_organization(value.pipeline, request, expected_generation=preview["generation_id"])
    graph = value.graph()
    assert document in graph["content"]
    assert not set(graph["endpoints"][document]["root_groups"]).intersection(first)
    assert result["review_pointers"]


def test_flagged_url_only_pointer_never_approves_body(fixture):
    value = fixture
    value.collector.pages[A] = {}
    value.collector.pages[B] = {"body": "REJECTME"}
    value.pipeline.ingest((RootInput("a", A, intent="content"), RootInput("b", B, intent="content")))
    queue = ManualReviewQueue(value.state, value.pipeline.authority, value.project)
    before_flags = queue._entries()
    assert any(entry["url"] == B and entry["status"] == "pending" for entry in before_flags)
    request = manifest(value, None, url_only=(B,))
    preview = preview_organization(value.pipeline.writer, request)
    value.collector.calls.clear()
    result = apply_organization(value.pipeline, request, expected_generation=preview["generation_id"])
    assert value.collector.calls == []
    assert queue._entries() == before_flags
    assert not any(selected["resource_id"] == value.state.resource(B) for selected in value.graph()["content"].values())
    with use_metadata(value.pipeline.writer.metadata_store):
        meta, body = parse_document(value.pipeline.writer.read_interest_for_review())
        entry = next(entry for entry in meta["entries"] if entry["entry_id"] == result["review_pointers"][0])
        assert entry["owner_url_only"] is True
        assert "REJECTME" not in canonical_json(meta).decode() + body
    value.pipeline.writer.recover()


def test_exclude_uncaptured_url_preserves_archive_and_future_entitlement(fixture):
    from link_processing.operations.inventory import check_urls
    value=fixture
    value.collector.pages[A]={}
    value.collector.pages[B]={'complete':False,'limitations':['scope-incomplete']}
    value.pipeline.ingest((RootInput('a',A,intent='content'),RootInput('b',B,intent='content')))
    before=value.documents()
    request=manifest(value,None)
    request['exclude_urls']=[B]
    preview=preview_organization(value.pipeline.writer,request)
    value.collector.calls.clear()
    apply_organization(value.pipeline,request,expected_generation=preview['generation_id'])
    assert value.collector.calls==[]
    after=value.documents()
    assert set(after)==set(before)
    for url,(old_meta,old_body) in before.items():
        new_meta,new_body=after[url]
        assert new_body==old_body
        changed={'generation_id','revision_id'}
        assert {key:item for key,item in old_meta.items() if key not in changed}=={
            key:item for key,item in new_meta.items() if key not in changed}
    assert any(member['resource_id']==value.state.resource(B) and member['outcome']=='skipped'
               for group in value.graph()['root_groups'].values() for member in group['members'])
    decisions=OwnerDecisions(value.state,value.pipeline.authority)
    assert value.state.resource(B) in decisions.excluded_resources(scope='this-import')
    assert not decisions.excluded_resources(scope='future-import')
    result=check_urls(value.pipeline.writer,[B],organization_scope='this-import')['results'][0]
    assert result['organization_actions']==['exclude'] and not result['processed']
    value.pipeline.writer.recover()


def test_exclude_uncaptured_flagged_url_does_not_approve_it(fixture):
    value=fixture
    value.collector.pages[A]={}
    value.collector.pages[B]={'body':'REJECTME'}
    value.pipeline.ingest((RootInput('a',A,intent='content'),RootInput('b',B,intent='content')))
    queue=ManualReviewQueue(value.state,value.pipeline.authority,value.project)
    before=queue._entries()
    request=manifest(value,None)
    request['exclude_urls']=[B]
    preview=preview_organization(value.pipeline.writer,request)
    apply_organization(value.pipeline,request,expected_generation=preview['generation_id'])
    assert queue._entries()==before


def test_url_exclusion_cannot_remove_saved_content_or_unrelated_url(fixture):
    value=fixture
    value.pipeline.ingest((RootInput('a',A,intent='content'),))
    before=value.graph()
    for url in [A,C]:
        request=manifest(value,None)
        request['exclude_urls']=[url]
        with pytest.raises(PipelineError):
            preview_organization(value.pipeline.writer,request)
        assert value.graph()==before


@pytest.mark.parametrize('action',['exclude','review'])
def test_scope_inventory_distinguishes_owner_choices_without_a_future_filter(fixture,action):
    from link_processing.operations.inventory import check_urls
    value=fixture
    value.pipeline.ingest((RootInput('a',A,intent='content'),))
    request=manifest(value,document_for(value,B),action)
    apply_organization(value.pipeline,request,expected_generation=value.graph()['generation_id'])
    graph_before=deepcopy(value.graph())
    report=check_urls(value.pipeline.writer,[B],organization_scope='this-import')
    assert report['organization_scope']=='this-import'
    assert report['results'][0]['organization_actions']==[action]
    future=check_urls(value.pipeline.writer,[B],organization_scope='future-import')
    assert future['results'][0]['organization_actions']==[]
    ordinary=check_urls(value.pipeline.writer,[B])
    assert 'organization_actions' not in ordinary['results'][0] and 'organization_scope' not in ordinary
    assert value.graph()==graph_before


def test_scope_inventory_does_not_assign_decisions_through_unsigned_aliases(fixture):
    from link_processing.operations.inventory import check_urls
    value=fixture
    value.pipeline.ingest((RootInput('a',A,intent='content'),))
    request=manifest(value,document_for(value,B),'exclude')
    apply_organization(value.pipeline,request,expected_generation=value.graph()['generation_id'])
    value.state.add_verified_alias(value.state.resource(B),C)
    result=check_urls(value.pipeline.writer,[C],organization_scope='this-import')['results'][0]
    assert result['recorded_resource_ids']==[value.state.resource(B)]
    assert result['organization_actions']==[]
