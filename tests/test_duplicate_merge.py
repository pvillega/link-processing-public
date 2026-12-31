"""Synthetic exact coverage, entitlement preservation and writer rejection."""
from copy import deepcopy
from unittest.mock import patch

import pytest
import test_pipeline as fixtures
from test_pipeline import A, B, RootInput

from link_processing.archive.duplicates import merge_graph
from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.metadata import use_metadata
from link_processing.contracts import PipelineError
from link_processing.operations.duplicates import apply_merge, preview_merge
from link_processing.operations.inventory import check_urls, find_duplicates
from link_processing.state import new_id

ALIAS = A + "?s=20"


@pytest.fixture
def fixture():
    value = fixtures.PipelineTests()
    value.setUp()
    value.collector.pages[A] = {"body": "Identical complete source body.\n", "links": [B]}
    value.collector.pages[ALIAS] = deepcopy(value.collector.pages[A])
    value.collector.pages[B] = {"body": "POINTER useful service\n"}
    yield value
    value.tearDown()


def setup_pair(value):
    value.pipeline.ingest((RootInput("old", ALIAS, intent="content", note="Keep old **literal note**."),))
    value.pipeline.ingest((RootInput("new", A, intent="content", note="Keep new note."),))
    graph = value.graph()
    documents = {selection["resource_id"]: document for document, selection in graph["content"].items()}
    return documents[value.state.resource(ALIAS)], documents[value.state.resource(A)]


def test_merge_preserves_bodies_notes_root_entitlements_relationships_and_history(fixture):
    value = fixture
    removed, retained = setup_pair(value)
    before = value.graph()
    preview = preview_merge(value.pipeline.writer, removed, retained)
    assert preview["coverage"] == "complete-equivalent-authenticated-attachment-paths"
    result = apply_merge(value.pipeline, removed, retained, expected_generation=preview["generation_id"])
    graph = value.graph()
    assert result["status"] == "duplicate-merged"
    assert removed not in graph["content"] and retained in graph["content"]
    assert len(graph["content"]) == len(before["content"]) - 1
    assert graph["root_groups"].keys() == before["root_groups"].keys()
    assert {g: v["root_resource_id"] for g, v in graph["root_groups"].items()} == {g: v["root_resource_id"] for g, v in before["root_groups"].items()}
    assert set(graph["endpoints"][retained]["observation_ids"]) == set(before["endpoints"][removed]["observation_ids"] + before["endpoints"][retained]["observation_ids"])
    assert set(graph["endpoints"][retained]["root_groups"]) == set(before["endpoints"][removed]["root_groups"] + before["endpoints"][retained]["root_groups"])
    with use_metadata(value.pipeline.writer.metadata_store):
        metadata, body = reconstruct_parts(value.pipeline.writer.read_content_for_review(retained))
        assert body == b"Identical complete source body.\n"
        assert metadata["source_url"] == A
        notes = next(reconstruct_parts(value.pipeline.writer.read_content_for_review(document))[0]["note_entries"] for document in graph["content"] if document not in {retained})
        assert [entry["body"] for entry in notes] == ["Keep old **literal note**.", "Keep new note."]
        assert all(entry["source_id"] == retained for entry in notes)
        assert all(entry["source_path"].startswith("../" + graph["content"][retained]["commit_id"] + "/") for entry in notes)
        value.pipeline.writer._read_content(before["content"][removed])
    assert len(check_urls(value.pipeline.writer, [ALIAS, A])["unprocessed_urls"]) == 0
    assert find_duplicates(value.pipeline.writer)["counts"]["duplicate_groups"] == 0
    value.pipeline.writer.recover()


def test_equivalent_authenticated_attachment_paths_are_accepted(fixture):
    value = fixture
    item = {"media_id": "fixture-media", "kind": "presentation", "url": A, "caption": "Original presentation",
            "available": True, "trust": "untrusted", "inspection": "deferred", "download_candidate_id": "fixture-download"}
    for url in (A, ALIAS):
        value.collector.pages[url]["media"] = [item]
    removed, retained = setup_pair(value)
    with use_metadata(value.pipeline.writer.metadata_store):
        old = reconstruct_parts(value.pipeline.writer.read_content_for_review(removed))
        keep = reconstruct_parts(value.pipeline.writer.read_content_for_review(retained))
        assert old[1] != keep[1]
        assert old[0]["attachments"][0]["sha256"] == keep[0]["attachments"][0]["sha256"]
    preview = preview_merge(value.pipeline.writer, removed, retained)
    apply_merge(value.pipeline, removed, retained, expected_generation=preview["generation_id"])
    with use_metadata(value.pipeline.writer.metadata_store):
        assert reconstruct_parts(value.pipeline.writer.read_content_for_review(retained))[1] == keep[1]


def test_body_difference_blocks_merge(fixture):
    value = fixture
    value.collector.pages[ALIAS]["body"] += "Additional important knowledge.\n"
    removed, retained = setup_pair(value)
    before = value.graph()
    with pytest.raises(PipelineError, match="duplicate-body-coverage-mismatch"):
        preview_merge(value.pipeline.writer, removed, retained)
    with pytest.raises(PipelineError, match="duplicate-body-coverage-mismatch"):
        apply_merge(value.pipeline, removed, retained, expected_generation=before["generation_id"])
    assert value.graph() == before


def test_stale_preview_blocks_merge(fixture):
    removed, retained = setup_pair(fixture)
    before = fixture.graph()
    with pytest.raises(PipelineError, match="stale-duplicate-merge-preview"):
        apply_merge(fixture.pipeline, removed, retained, expected_generation=new_id())
    assert fixture.graph() == before


def test_writer_rejects_changed_body_even_with_valid_permit(fixture):
    value = fixture
    removed, retained = setup_pair(value)
    before = value.graph()
    from link_processing.operations import duplicates
    render = duplicates._render_encoded
    with patch.object(duplicates, "_render_encoded", side_effect=lambda meta, body: render(meta, body + "Changed source.\n")):
        with pytest.raises(PipelineError):
            apply_merge(value.pipeline, removed, retained, expected_generation=before["generation_id"])
    assert value.graph() == before


def test_graph_merge_cannot_remove_unrelated_entitlements(fixture):
    removed, retained = setup_pair(fixture)
    before = fixture.graph()
    result = merge_graph(before, removed, retained, generation_id=new_id())
    assert set(result["root_groups"]) == set(before["root_groups"])
    assert all(group["members"] for group in result["root_groups"].values())
    with pytest.raises(PipelineError, match="invalid-duplicate-target"):
        merge_graph(before, retained, retained, generation_id=new_id())


def test_pending_reference_receipts_cannot_be_orphaned(fixture):
    removed, retained = setup_pair(fixture)
    before = fixture.graph()
    before["endpoints"][removed]["pending_references"] = [new_id()]
    with pytest.raises(PipelineError, match="duplicate-merge-pending-references"):
        merge_graph(before, removed, retained, generation_id=new_id())


def test_manual_review_flag_blocks_removing_its_resource(fixture):
    from link_processing.archive.manual_review import ManualReviewQueue
    removed, retained = setup_pair(fixture)
    before = fixture.graph()
    ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project).record(
        ALIAS, document_id=removed, resource_id=fixture.state.resource(ALIAS))
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        preview_merge(fixture.pipeline.writer, removed, retained)
    with pytest.raises(PipelineError, match="content-rejection-latched"):
        apply_merge(fixture.pipeline, removed, retained, expected_generation=before["generation_id"])
    assert fixture.graph() == before
