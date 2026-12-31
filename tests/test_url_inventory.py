"""Verify archive identity checks without exposing captured source text."""
from dataclasses import replace
import json

import pytest

from link_processing.archive import filename
from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.manual_review import ManualReviewQueue
from link_processing.archive.render import render_parts
from link_processing.contracts import canonical_json, sha256_bytes
from link_processing.operations.inventory import check_urls, find_duplicates, pending_references, url_identity, url_metadata_inventory
from test_archive_audit import archive
from test_archive_writer import POLICY, add_content, add_interest, approve, bundle_for, empty_graph
from test_rejection_latches import current
from link_processing.state import new_id


def commit_records(archive, urls, *, body="NEVER_EXPOSE_BODY\n\nSecond paragraph.\n", interest=False, visits=None, resolved_url=None):
    writer, store, authority = archive
    graph = empty_graph()
    commit = new_id()
    all_files = []
    for url in urls:
        document, endpoint, files = add_content(graph, store, commit, body=body)
        metadata, _ = reconstruct_parts(tuple(store.read(file.object_handle, file.sha256, file.size)
                                               for file in files))
        metadata.update(source_url=url, resolved_url=resolved_url or url, title="NEVER_EXPOSE_TITLE",
                        visited_urls=visits or [])
        rendered = render_parts(metadata, body, max_bytes=30)
        graph["content"][document]["files"] = []
        for index, part in enumerate(rendered, 1):
            obj = store.put(part, role="markdown", policy_bindings=POLICY)
            file = replace(files[0], object_handle=obj.path, sha256=obj.sha256, size=obj.size, part=index)
            all_files.append(file)
            graph["content"][document]["files"].append({"name": filename(file), "sha256": file.sha256})
        graph["content"][document]["body_sha256"] = sha256_bytes(reconstruct_parts(rendered)[1])
    snapshot = add_interest(graph, commit) if interest else None
    bundle = bundle_for(graph, commit, tuple(all_files), snapshot=snapshot)
    writer.commit(bundle, approve(authority, bundle))
    return graph


def test_empty_archive_and_failed_attempt_are_unprocessed(archive):
    writer = archive[0]
    url = "https://example.com/pending"
    before = writer.state.connection.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
    report = check_urls(writer, [url])
    assert report["results"][0]["status"] == "not-found"
    assert report["unprocessed_urls"] == [url]
    assert writer.state.connection.execute("SELECT COUNT(*) FROM resources").fetchone()[0] == before
    writer.state.resource(url)
    assert check_urls(writer, [url])["results"][0]["status"] == "recorded-not-active"
    assert find_duplicates(writer)["counts"]["duplicate_groups"] == 0


def test_url_check_reports_bounded_latest_failure_without_granting_reuse(archive):
    writer = archive[0]
    url = "https://example.org/unavailable"
    resource = writer.state.resource(url)
    job = writer.state.allocate_job()
    writer.state.record_diagnostic(job, resource, "browser-time-budget", {
        "stage": "capture", "reason": "deadline", "retryable": True,
        "source_text": "NEVER_EXPOSE_SOURCE"})
    writer.state.record_diagnostic(job, resource, "phase-complete", {
        "stage": "capture", "elapsed_ms": 30000})
    before = writer.state.connection.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
    result = check_urls(writer, [url])["results"][0]
    assert result["recorded_resource_ids"] == [resource]
    assert result["latest_diagnostic"] == {
        "job_id": job, "resource_id": resource, "code": "browser-time-budget",
        "at": result["latest_diagnostic"]["at"],
        "diagnostic": {"stage": "capture", "reason": "deadline", "retryable": True}}
    assert result["processed"] is False and result["eligible_for_reuse"] is False
    assert writer.state.connection.execute("SELECT COUNT(*) FROM resources").fetchone()[0] == before
    assert "NEVER_EXPOSE" not in json.dumps(result)
    unknown = check_urls(writer, ["https://example.org/unknown"])["results"][0]
    assert unknown["recorded_resource_ids"] == [] and unknown["latest_diagnostic"] is None


def test_pending_reference_urls_are_data_only_and_diagnostics_are_bounded(archive):
    writer, store, authority = archive
    graph, commit, group, root = empty_graph(), new_id(), new_id(), new_id()
    resource = writer.state.resource("https://example.org/reference")
    graph["root_groups"][group] = {"root_resource_id": root,
        "members": [{"resource_id": resource, "endpoint_id": None, "relation": "direct-reference",
                     "outcome": "pending", "safe_url": "https://example.org/reference"}]}
    document, endpoint, files = add_content(graph, store, commit, resource=root, pending=[resource], groups=[group])
    bundle = bundle_for(graph, commit, files)
    writer.commit(bundle, approve(authority, bundle))
    job = writer.state.allocate_job()
    writer.state.record_diagnostic(job, resource, "bot-challenge", {"stage": "capture", "retryable": False,
        "browser_status": "bot-challenge", "source_text": "NEVER_EXPOSE_TEXT"})
    report = pending_references(writer, document)
    assert report["count"] == 1 and report["new_requests"] is False
    reference = report["references"][0]
    assert reference["urls"] == ["https://example.org/reference"]
    assert reference["url_evidence"] == "current-inventory"
    assert reference["latest_diagnostic"]["code"] == "bot-challenge"
    assert "NEVER_EXPOSE" not in json.dumps(report)
    from link_processing.contracts import PipelineError
    with pytest.raises(PipelineError, match="unknown-current-document"):
        pending_references(writer, new_id())


def test_pending_reference_historical_urls_need_authentic_receipts(archive):
    from link_processing.archive.reference_receipts import CandidateReceipts
    from link_processing.contracts import PipelineError
    writer, store, authority = archive
    graph, commit = empty_graph(), new_id()
    resource = writer.state.resource("https://example.org/reference")
    document, _, files = add_content(graph, store, commit, pending=[resource])
    bundle = bundle_for(graph, commit, files)
    writer.commit(bundle, approve(authority, bundle))
    CandidateReceipts(writer.state, authority)
    payload = canonical_json({"parent_document": document, "target_resource": resource,
                              "url": "https://example.org/reference"})
    writer.state.connection.execute("INSERT INTO eligible_candidate_receipts VALUES(?,?,?,?)",
        (new_id(), document, payload, authority.sign(CandidateReceipts.DOMAIN, payload)))
    result = pending_references(writer, document)["references"][0]
    assert result["urls"] == ["https://example.org/reference"]
    assert result["url_evidence"] == "historical-reviewed-candidate"
    writer.state.connection.execute("UPDATE eligible_candidate_receipts SET signature='forged'")
    with pytest.raises(PipelineError, match="inauthentic-candidate-receipt"):
        pending_references(writer, document)


def test_saved_x_url_matches_share_variant_without_source_text(archive):
    url = "https://x.com/author/status/12345"
    commit_records(archive, [url])
    requested = "https://x.com/author/status/12345?s=20"
    report = check_urls(archive[0], [requested])
    result = report["results"][0]
    assert result["status"] == "processed-content" and result["processed"]
    assert result["matches"][0]["source_url"] == url
    assert result["matches"][0]["processed"] == "2026-10-12T00:00:00Z"
    assert report["new_requests"] is False and report["unprocessed_urls"] == []
    assert "NEVER_EXPOSE" not in json.dumps(report)


def test_url_identity_preserves_substantive_queries_and_distinct_paths():
    assert url_identity("https://x.com/author/status/123?s=20&t=share") == url_identity("https://twitter.com/other/status/123")
    assert url_identity("https://x.com/author/status/123?lang=en&s=20") != url_identity("https://x.com/author/status/123?lang=fr")
    assert url_identity("https://example.com/page?chapter=1") != url_identity("https://example.com/page?chapter=2")
    assert url_identity("https://example.com/page?utm_source=tracking#section") == "https://example.com/page"
    assert url_identity("https://example.com/docs") != url_identity("https://example.com/docs/")
    assert url_identity("https://x.com/i/trending/123") != url_identity("https://x.com/author/status/123")


def test_url_metadata_audit_checks_stored_values_before_normalization(archive):
    source = "https://example.com/page?chapter=2&UTM_SOURCE=NEVER_EXPOSE_CAMPAIGN&fbclid=click"
    commit_records(archive, [source], resolved_url="https://example.com/page?chapter=2",
                   visits=[{"url": "https://example.com/page?utm_custom=campaign", "role": "original", "outcome": "visited"}])
    report = url_metadata_inventory(archive[0])
    assert report["counts"]["documents"] == 1
    assert report["counts"]["affected_documents"] == 1
    assert report["counts"]["tracking_url_fields"] == 2
    assert report["counts"]["tracking_parameters"] == 3
    assert report["affected"][0]["changes"] == [
        {"field": "source_url", "clean_url": "https://example.com/page?chapter=2", "tracking_parameters": 2},
        {"field": "visited_urls", "clean_url": "https://example.com/page", "tracking_parameters": 1}]
    assert report["new_requests"] is False
    assert "NEVER_EXPOSE" not in json.dumps(report)


def test_url_metadata_audit_ignores_fragments_and_substantive_queries(archive):
    commit_records(archive, ["https://example.com/page?chapter=2&chapter=3#section"], interest=True)
    report = url_metadata_inventory(archive[0])
    assert report["counts"]["tracking_url_fields"] == 0
    assert report["counts"]["interest_entries"] == 1
    assert report["affected"] == []


def test_tracking_variants_identify_saved_documents_and_duplicate_candidates(archive):
    commit_records(archive, ["https://example.com/page?utm_source=one", "https://example.com/page?utm_source=two"])
    result = check_urls(archive[0], ["https://example.com/page?utm_source=three"])
    assert result["results"][0]["processed"]
    assert len(result["results"][0]["matches"]) == 2
    assert find_duplicates(archive[0])["counts"]["duplicate_groups"] == 1


def test_old_generic_article_does_not_skip_required_transcript_capture(archive):
    commit_records(archive,["https://t.co/fixture"],resolved_url="https://www.youtube.com/watch?v=abcdefghijk")
    result=check_urls(archive[0],["https://t.co/fixture"])["results"][0]
    assert result["processed"] is True
    assert result["eligible_for_reuse"] is False
    assert result["matches"][0]["adapter_gap"]=="youtube"


def test_interest_entry_is_saved_but_a_reference_mention_is_not(archive):
    commit_records(archive, ["https://example.com/content"], interest=True)
    report = check_urls(archive[0], ["https://example.com/service", "https://example.com/unvisited"])
    assert report["results"][0]["status"] == "processed-interest"
    assert report["results"][0]["matches"][0]["paths"] == ["documents/links-to-review.md"]
    assert report["results"][1]["processed"] is False
    assert "NEVER_EXPOSE" not in canonical_json(report).decode()


def test_saved_manual_review_item_is_processed_but_cannot_be_reused(archive):
    writer = archive[0]
    url = "https://x.com/author/status/12345"
    commit_records(archive, [url])
    queue = ManualReviewQueue(writer.state, writer.authority, writer.documents.path.parent)
    queue.record(url)
    result = check_urls(writer, [url + "?s=20"])["results"][0]
    assert result["status"] == "pending-manual-review" and result["processed"] is True
    assert result["manual_review_pending"] and result["eligible_for_reuse"] is False
    assert result["matches"]


def test_unsaved_manual_review_item_is_unprocessed(archive):
    writer = archive[0]
    url = "https://example.com/denied"
    queue = ManualReviewQueue(writer.state, writer.authority, writer.documents.path.parent)
    queue.record(url)
    report = check_urls(writer, [url])
    result = report["results"][0]
    assert result["status"] == "pending-manual-review" and not result["processed"]
    assert report["unprocessed_urls"] == report["manual_review_urls"] == [url]


def test_pending_source_flag_blocks_resolved_alias_reuse(archive):
    writer = archive[0]
    source = "https://example.com/source"
    resolved = "https://example.org/resolved"
    commit_records(archive, [source], resolved_url=resolved)
    queue = ManualReviewQueue(writer.state, writer.authority, writer.documents.path.parent)
    queue.record(source)
    result = check_urls(writer, [resolved])["results"][0]
    assert result["processed"] and result["manual_review_pending"]
    assert result["eligible_for_reuse"] is False


def test_unresolved_content_latch_blocks_reuse_without_queue_entry(current):
    from test_rejection_latches import rejected_job, rejection
    state, _, _, writer, _, document, resource, ledger = current
    ledger.record(rejected_job(state), rejection(document, resource))
    metadata, _ = reconstruct_parts(writer.read_content_for_review(document))
    result = check_urls(writer, [metadata["source_url"]])["results"][0]
    assert result["processed"] and result["content_rejection_latched"]
    assert result["eligible_for_reuse"] is False


def test_thread_visit_is_distinct_from_an_independent_capture(archive):
    thread = "https://x.com/author/status/456"
    quote = "https://x.com/another/status/789"
    failed = "https://x.com/author/status/999"
    visits = [{"url": thread, "role": "thread", "outcome": "visited"},
              {"url": quote, "role": "quote", "outcome": "visited"},
              {"url": failed, "role": "thread", "outcome": "failed"}]
    commit_records(archive, ["https://x.com/author/status/123"], visits=visits)
    report = check_urls(archive[0], [thread, quote, failed])
    assert report["results"][0]["status"] == "included-in-document"
    assert report["results"][0]["included_in"] and not report["results"][0]["processed"]
    assert [result["status"] for result in report["results"][1:]] == ["not-found", "not-found"]


def test_duplicate_sources_and_body_hashes_do_not_remove_files(archive):
    writer = archive[0]
    commit_records(archive, ["https://x.com/author/status/123", "https://x.com/author/status/123?s=20"])
    before = set(writer.documents.path.rglob("*.md"))
    report = find_duplicates(writer)
    assert report["counts"]["duplicate_groups"] == 1
    assert len(report["duplicate_groups"][0]) == 2
    assert len(report["identical_body_groups"][0]) == 2
    assert report["removed_documents"] == 0
    assert before == set(writer.documents.path.rglob("*.md"))
    assert "NEVER_EXPOSE" not in json.dumps(report)


def test_same_body_on_distinct_urls_is_only_a_candidate(archive):
    commit_records(archive, ["https://example.com/a", "https://example.com/b"])
    report = find_duplicates(archive[0])
    assert report["duplicate_groups"] == []
    assert len(report["identical_body_groups"]) == 1


def test_content_and_interest_for_same_url_can_coexist(archive):
    commit_records(archive, ["https://example.com/service"], interest=True)
    report = find_duplicates(archive[0])
    assert report["duplicate_groups"] == []
    result = check_urls(archive[0], ["https://example.com/service"])["results"][0]
    assert {match["kind"] for match in result["matches"]} == {"content", "interest"}


def test_old_revisions_and_multipart_files_are_not_duplicate_documents(archive):
    writer = archive[0]
    graph = commit_records(archive, ["https://example.com/revised"])
    next_graph = dict(graph, generation_id=new_id(), base_generation=graph["generation_id"])
    # Reuse the exact authenticated selection in a new generation.
    bundle = bundle_for(next_graph, new_id(), ())
    writer.commit(bundle, approve(archive[2], bundle))
    report = find_duplicates(writer)
    assert report["counts"]["documents"] == 1
    assert report["duplicate_groups"] == []


def test_tampered_active_file_fails_closed(archive):
    writer = archive[0]
    graph = commit_records(archive, ["https://example.com/source"])
    selected = next(iter(graph["content"].values()))
    path = writer.documents.path / selected["commit_id"] / selected["files"][0]["name"]
    path.chmod(0o600)
    path.write_bytes(b"forged")
    from link_processing.contracts import PipelineError
    with pytest.raises(PipelineError):
        check_urls(writer, ["https://example.com/source"])
    with pytest.raises(PipelineError):
        find_duplicates(writer)


@pytest.mark.parametrize("command", [["check-urls", "https://example.com/source"], ["duplicates"], ["url-metadata"]])
def test_cli_inventory_never_starts_collection_or_model_review(archive, monkeypatch, command):
    import link_processing.cli as cli
    import link_processing.archive as archive_module
    from link_processing.config import Settings
    writer = archive[0]
    commit_records(archive, ["https://example.com/source"])
    configured = Settings(writer.documents.path.parent, writer.state._path)
    real_writer = archive_module.ArchiveWriter
    monkeypatch.setattr(archive_module, "ArchiveWriter", lambda state, documents, media:
                        real_writer(state, documents, media, test_mode=True))
    monkeypatch.setattr(cli, "load_settings", lambda *args: configured)

    def forbidden(*args, **kwargs):
        pytest.fail("Inventory started source collection or model review")

    monkeypatch.setattr(cli, "_require_preflight", forbidden)
    monkeypatch.setattr(cli, "CodexSessionProvider", forbidden)
    monkeypatch.setattr(cli, "PublicHTTPBroker", forbidden)
    result = cli.execute(cli.parser().parse_args(command))
    assert result["new_requests"] is False
    assert "NEVER_EXPOSE" not in json.dumps(result)
