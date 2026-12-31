"""Audit operational counts without exposing authenticated captured data."""
from dataclasses import replace

import pytest

from link_processing.archive.metadata import use_metadata
from link_processing.archive import ApprovalAuthority, ArchiveWriter, ObjectStore, filename
from link_processing.archive.audit import _adapter_gap, _caption_counts, _document_text_counts, _read_date_valid, audit_current
from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.render import render_parts
from link_processing.contracts import PipelineError, canonical_json, sha256_bytes
from link_processing.state import StateStore, new_id
from test_archive_writer import POLICY, add_content, approve, bundle_for, empty_graph


@pytest.fixture
def archive(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with StateStore(tmp_path / "private", project_root=project) as state:
        store = ObjectStore(state)
        authority = ApprovalAuthority(state, test_mode=True)
        writer = ArchiveWriter(state, project / "documents", project / "media",
                               authority=authority, object_store=store)
        metadata_scope = use_metadata(writer.metadata_store)
        metadata_scope.__enter__()
        try:
            yield writer, store, authority
        finally:
            metadata_scope.__exit__(None, None, None)
            writer.close()
            store.close()


def commit_capture(archive, *, body="Exact hostile-but-inert body.\n", date="2026-10-13T00:00:00Z"):
    writer, store, authority = archive
    graph = empty_graph()
    commit = new_id()
    document, endpoint, files = add_content(graph, store, commit)
    metadata, _ = reconstruct_parts(tuple(store.read(file.object_handle, file.sha256, file.size) for file in files))
    metadata["captured_at"] = date
    metadata["title"] = "NEVER_EXPOSE_SOURCE_TITLE"
    metadata["source_url"] = "https://example.com/NEVER_EXPOSE_SOURCE_URL"
    metadata["source_metadata"] = {"video_transcripts": [
        {"source_url": "NEVER_EXPOSE_VIDEO_SOURCE", "video_index": 0, "status": "available", "tracks": [],
         "hls": {"status": "available", "cue_count": 5, "label": "NEVER_EXPOSE_TRACK_LABEL", "language": "en"}},
        {"video_index": 1, "status": "unavailable", "tracks": [],
         "hls": {"status": "unavailable", "limitation": "caption-no-subtitle-rendition"}},
        {"video_index": 2, "status": "unavailable", "tracks": [],
         "hls": {"status": "unavailable", "limitation": "NEVER_EXPOSE_PROVIDER_REASON"}},
        {"video_index": 3, "status": "incomplete", "tracks": []},
    ]}
    rendered = render_parts(metadata, body, max_bytes=30)
    replacement = []
    graph["content"][document]["files"] = []
    for index, part in enumerate(rendered, 1):
        obj = store.put(part, role="markdown", policy_bindings=POLICY)
        file = replace(files[0], object_handle=obj.path, sha256=obj.sha256, size=obj.size, part=index)
        replacement.append(file)
        graph["content"][document]["files"].append({"name": filename(file), "sha256": file.sha256})
    graph["content"][document]["body_sha256"] = sha256_bytes(reconstruct_parts(tuple(rendered))[1])
    bundle = bundle_for(graph, commit, tuple(replacement))
    writer.commit(bundle, approve(authority, bundle))
    return graph, document


def test_audit_empty_authenticated_archive(archive):
    result = audit_current(archive[0])
    assert result["generation_id"] is None
    assert result["documents"] == []
    assert result["counts"]["documents"] == 0
    assert result["caption_counts"]["videos"] == 0


def test_audit_counts_verified_parts_without_source_text(archive):
    graph, document = commit_capture(archive, body="NEVER_EXPOSE_BODY\u200b.\n\nSecond paragraph.\n")
    result = audit_current(archive[0])
    assert result["generation_id"] == graph["generation_id"]
    assert result["counts"] == {"documents": 1, "parts": 2, "interest_entries": 0,
                                 "pending_references": 0, "read_dates_valid": 1, "read_dates_invalid": 0}
    assert result["encoding_versions"] == {"visible-unicode-v1": 1}
    assert result["caption_counts"] == {"videos": 4, "available": 1, "incomplete": 1, "unavailable": 2,
                                          "dom_complete_tracks": 0, "hls_available_tracks": 1, "hls_cues": 5}
    assert result["caption_limitations"] == {"caption-no-subtitle-rendition": 1,
                                               "legacy-caption-detail-unavailable": 1,
                                               "unknown-caption-limitation": 1}
    assert result["documents"][0]["document_id"] == document
    assert "NEVER_EXPOSE" not in canonical_json(result).decode()
    assert "https:" not in canonical_json(result).decode()
    assert "2026-10-13" not in canonical_json(result).decode()


def test_audit_rejects_modified_approved_file(archive):
    graph, document = commit_capture(archive)
    writer = archive[0]
    selection = graph["content"][document]
    path = writer.documents.path / selection["commit_id"] / selection["files"][0]["name"]
    path.chmod(0o600)
    path.write_bytes(b"forged captured source")
    with pytest.raises(PipelineError):
        audit_current(writer)


def test_native_yaml_audit_binds_its_own_private_metadata_store(archive):
    commit_capture(archive, body="NEVER_EXPOSE_NATIVE_BODY\n")
    # CLI callers do not supply the fixture's ambient metadata context.
    with use_metadata(None):
        result = audit_current(archive[0])
    assert result["counts"]["documents"] == 1
    assert result["counts"]["read_dates_valid"] == 1
    assert "NEVER_EXPOSE" not in canonical_json(result).decode()


def test_audit_invalid_read_date_is_bounded_count(archive):
    commit_capture(archive, date="NEVER_EXPOSE_INVALID_DATE")
    result = audit_current(archive[0])
    assert result["counts"]["read_dates_invalid"] == 1
    assert result["documents"][0]["captured_at_valid"] is False
    assert "NEVER_EXPOSE" not in canonical_json(result).decode()


def test_audit_text_probe_returns_only_booleans_and_restores_inert_encoding(archive):
    commit_capture(archive,body="NEVER_EXPOSE\u200b_TEXT\n\nExact ending.\n")
    result=audit_current(archive[0],contains_text=("NEVER_EXPOSE\u200b_TEXT Exact ending.","Absent sentence."))
    assert result['documents'][0]['text_matches']==[True,False]
    assert "NEVER_EXPOSE" not in canonical_json(result).decode()


@pytest.mark.parametrize("value", [None, 123, {}, "invalid date", "2026-10-13T00:00:00", "2026-10-13T00:00:00Zjunk"])
def test_read_date_invalid_inputs(value):
    assert _read_date_valid(value) is False


@pytest.mark.parametrize("value", ["2026-10-13T00:00:00Z", "2026-10-13T20:37:08.971327+00:00", "2026-10-13T00:00:00-04:00"])
def test_read_date_valid_timezone_inputs(value):
    assert _read_date_valid(value) is True


def test_caption_audit_unknown_values_never_escape():
    result = _caption_counts({"source_metadata": {"video_transcripts": [
        {"status": "NEVER_EXPOSE_STATUS", "video_index": "NEVER_EXPOSE_INDEX", "tracks": [],
         "hls": {"status": "unavailable", "limitation": {"NEVER_EXPOSE_REASON": 1}}},
        {"status": "available", "video_index": True, "tracks": [{"complete": True}],
         "hls": {"status": "available", "cue_count": True}},
    ]}})
    assert result["counts"]["dom_complete_tracks"] == 1
    assert result["counts"]["hls_cues"] == 0
    assert result["limitations"] == {"unknown-caption-limitation": 1}
    assert "NEVER_EXPOSE" not in canonical_json(result).decode()


def test_document_text_audit_detects_missing_pages_without_exposing_text():
    from link_processing.collect.scope import _caption_fence
    from link_processing.archive.text_encoding import encode_representation
    pages = ["NEVER_EXPOSE_FIRST\u200b", "", "NEVER_EXPOSE_LAST"]
    metadata = {"source_metadata": {"attachment": {"extracted_document": {
        "format": "pdf", "pages": pages}}}}
    body = "".join(f"\nDocument page {index}\n\n" + _caption_fence(page) + "\n"
                   for index, page in enumerate(pages, 1))
    encoded, encoded_body = encode_representation(metadata, body)
    result = _document_text_counts(encoded, encoded_body)
    assert result["page_text_preserved_in_order"] is True
    assert result["pages"] == 3 and result["text_pages"] == 2
    assert "NEVER_EXPOSE" not in canonical_json(result).decode()
    assert _document_text_counts(metadata, "")["page_text_preserved_in_order"] is False
    assert _document_text_counts(metadata, body.replace(pages[-1], ""))["page_text_preserved_in_order"] is False


@pytest.mark.parametrize("extraction", [None, {"format": "NEVER_EXPOSE", "pages": ["NEVER_EXPOSE"]},
                                      {"format": "pdf", "pages": [123]}])
def test_document_text_audit_unknown_values_never_escape(extraction):
    result = _document_text_counts({"source_metadata": {"attachment": {
        "extracted_document": extraction}}}, "NEVER_EXPOSE")
    assert "NEVER_EXPOSE" not in canonical_json(result).decode()


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/fixture/project", "repository"),
    ("https://www.youtube.com/watch?v=abcdefghijk", "youtube"),
    ("https://www.knuckleup.co/episodes/fixture", "podcast"),
    ("https://example.org/article", None),
    ("NEVER_EXPOSE_INVALID_URL", None),
])
def test_generic_article_at_typed_destination_remains_a_capture_gap(url,expected):
    assert _adapter_gap({"kind":"article","source_url":"https://t.co/fixture", "resolved_url":url})==expected
    assert _adapter_gap({"kind":"repository","resolved_url":url}) is None
