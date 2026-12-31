"""Supplied-file parsing, constrained input transport and ordinary publication."""
import base64
import json
import os
from pathlib import Path
import subprocess

import pytest

from link_processing.collect.adapters import IsolatedDispatcher
from link_processing.collect.page_files import PageFileCollector, read_page_input
from link_processing.collect.egress import ReadGrant
from link_processing.contracts import PipelineError, RootInput, canonical_json, sha256_bytes, strict_json
from link_processing.input.page_files import parse_page_file
from link_processing.pipeline import capture_from_handle
from link_processing.security.errors import SecurityCode
from link_processing.security.launcher import WorkerResult
from link_processing.security.promotion import seal_bytes
import test_pipeline as fixtures


def request(text, format="markdown", metadata=None):
    return {"schema_version": 1, "format": format, "data_base64": base64.b64encode(text.encode()).decode(),
            "sidecar_base64": base64.b64encode(canonical_json(metadata)).decode() if metadata is not None else ""}


def markdown(body, source=fixtures.A, extra=""):
    return "---\nsource_url: " + source + "\n" + extra + "---\n" + body


def test_markdown_body_is_exact_and_links_use_a_real_parser():
    body = '# Exact café\n\n[Inline](/b) [Reference][ref] <https://example.com/c>\n\n[ref]: /d\n\n![Image](/image.png)\n\n```\n[Example](/excluded)\n```\n\n`[Code](/excluded-too)`\n<a href="/e">HTML reference</a>\n'
    page = parse_page_file(request(markdown(body,source="https://example.com/a")))
    assert page["body_markdown"] == body
    assert page["title"] == "Exact café"
    assert {item["url"] for item in page["candidates"]} == {"https://example.com/" + p for p in "bcde"}
    assert all(item["block_id"] == page["blocks"][-1]["block_id"] for item in page["candidates"])
    assert page["completeness_evidence"]["online_response_observed"] is False


@pytest.mark.parametrize("extra", ["approved: true\n", "output_path: /tmp/pwn\n", "tags: [safe]\n", "title: A\ntitle: B\n",
    "title: &a [*a]\n", "title: !!python/object:os.system [echo]\n", "authors: [{name: Author}]\n", "type: interest\n"])
def test_headers_cannot_supply_controls_or_unsafe_yaml(extra):
    with pytest.raises((PipelineError, ValueError)):
        parse_page_file(request(markdown("Exact source.", extra=extra)))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://127.0.0.1/private", "https://example.com/?token=secret", "https://user:password@example.com/a"])
def test_source_identity_rejects_unsafe_urls(url):
    with pytest.raises(ValueError):
        parse_page_file(request(markdown("Original body.", source=url)))


def test_date_claim_requires_visible_supplied_evidence():
    extra = "published: 2024-02-29\nauthors: [Original Author]\n"
    page = parse_page_file(request(markdown("Published: February 29, 2024\n\nOriginal text.", extra=extra)))
    assert page["metadata"]["published_at"] == "2024-02-29"
    assert page["metadata"]["authors"] == ["Original Author"]
    page = parse_page_file(request(markdown("Updated: 2024-02-29\n\nOriginal text.", extra=extra)))
    assert "published_at" not in page["metadata"]
    assert page["metadata"]["supplied_metadata"]["published"] == "2024-02-29"


def test_crlf_and_body_frontmatter_like_text_remain_exact():
    body = "\r\n# Exact\r\n\r\n---\r\nsource_url: this is source prose\r\n"
    page = parse_page_file(request("---\r\nsource_url: https://example.com/a\r\n---\r\n" + body))
    assert page["body_markdown"] == body


@pytest.mark.parametrize("format,text", [
    ("srt", "1\n00:00:01,000 --> 00:00:02,000\nFirst words.\n\n2\n00:00:03,000 --> 00:00:04,000\nSecond words.\n"),
    ("vtt", "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<v Speaker>First words.</v>\n\n00:00:03.000 --> 00:00:04.000\nSecond words.\n"),
    ("text", "[00:01] First words.\n00:03 Second words."),
])
def test_existing_transcripts_remove_timing_keep_words_and_original_evidence(format, text):
    page = parse_page_file(request(text, format, {"source_url": fixtures.A, "title": "Episode", "type": "podcast-transcript"}))
    assert "First words." in page["body_markdown"] and "Second words." in page["body_markdown"]
    assert "00:0" not in page["body_markdown"] and "<v " not in page["body_markdown"]
    assert any(block["text"] == text and block["emit"] is False for block in page["blocks"])
    if format == "vtt":
        assert "Speaker:" in page["body_markdown"]


@pytest.mark.parametrize("format", ["text", "html", "srt", "vtt"])
def test_non_markdown_inputs_require_an_explicit_sidecar(format):
    with pytest.raises(PipelineError, match="page-sidecar-required"):
        parse_page_file(request("Original text.", format))


@pytest.mark.parametrize("url", ["https://user:password@example.com/a", "https://example.com/a?token=credential"])
def test_secret_bearing_body_links_do_not_enter_public_output(url):
    with pytest.raises(PipelineError, match="source-secret-url"):
        parse_page_file(request(markdown("Original [link](" + url + ").")))


def test_protocol_relative_credential_links_are_rejected_too():
    with pytest.raises(PipelineError, match="source-secret-url"):
        parse_page_file(request(markdown('[Original](//user:password@example.com/a)')))


def test_escaped_caption_markup_remains_literal_spoken_text():
    original = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nSay &lt;b&gt;literally&lt;/b&gt;.\n"
    page = parse_page_file(request(original, "vtt", {"source_url": fixtures.A}))
    assert page["body_markdown"] == "Say <b>literally</b>."


class FixtureRunner:
    """Runs only synthetic fixture parsers; actual confinement is tested separately."""
    def run(self, kind, path, output_dir):
        if kind == "page_file":
            try:
                value = {"status": "ok", "page": parse_page_file(strict_json(path.read_bytes()))}
            except Exception as error:
                value = {"status": "failed", "code": getattr(error, "code", "invalid-page-file")}
            return WorkerResult(SecurityCode.OK, seal_bytes(canonical_json(value), 64 * 1024 * 1024))
        assert kind == "html_extract"
        result = subprocess.run(["node", str(Path(__file__).resolve().parents[1] / "workers/html_extract.mjs"),
                                 str(path), str(output_dir / "result.json")], capture_output=True)
        assert result.returncode == 0
        return WorkerResult(SecurityCode.OK, seal_bytes((output_dir / "result.json").read_bytes(), 64 * 1024 * 1024))


@pytest.fixture
def archive():
    fixture = fixtures.PipelineTests()
    fixture.setUp()
    yield fixture
    fixture.tearDown()


def collector(archive):
    return PageFileCollector(IsolatedDispatcher(FixtureRunner(), archive.project / "scratch"),
                             archive.project, archive.collector, maximum=64 * 1024 * 1024)


def supplied(archive, name, text):
    directory = archive.project / "inputs" / "pages"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text)
    return path


def test_import_uses_normal_screening_writer_and_one_hop_references(archive):
    body = "# Original\n\nOriginal [source](/b).\n"
    path = supplied(archive, "article.md", markdown(body, extra="published: 2024-02-29\n"))
    files = collector(archive)
    url = files.prepare(path)
    assert list(files.dispatcher.quarantine.iterdir()) == []
    archive.pipeline.collector = files
    report = archive.pipeline.ingest((RootInput("manual", url, intent="content"),))
    assert report.state == "raw-cleaned"
    assert archive.collector.calls == []  # Imported article links remain preserved, without traversal.
    meta, stored = archive.documents()[fixtures.A]
    assert stored == body.encode()
    assert meta["source_metadata"]["manual_import"]["input_sha256"] == sha256_bytes(path.read_bytes())
    assert meta["source_metadata"]["manual_import"]["completeness_basis"] == "owner-supplied"
    assert meta["visited_urls"] == []
    assert meta["captured_at"]


def test_pending_reference_import_keeps_original_parent_and_never_traverses_child(archive):
    archive.pipeline.ingest((RootInput("parent", fixtures.A, intent="content"),), defer_references=True)
    parent = archive.state.representation(archive.state.resource(fixtures.A), "content")
    groups_before = set(archive.graph()["root_groups"])
    archive.collector.calls.clear()
    path = supplied(archive, "reference.md", markdown("# Child\n\n[Grandchild](/d)", source=fixtures.B))
    files = collector(archive)
    url = files.prepare(path)
    archive.pipeline.collector = files
    report = archive.pipeline.repair_references(parent, target_resource_ids=(archive.state.resource(url),))
    assert report.state == "raw-cleaned" and archive.collector.calls == []
    graph = archive.graph()
    child = archive.state.representation(archive.state.resource(fixtures.B), "content")
    assert graph["endpoints"][child]["parents"] == [parent]
    assert graph["endpoints"][child]["reference_depth"] == 1
    assert graph["endpoints"][child]["references"] == []
    assert set(graph["root_groups"]) == groups_before


def test_reference_import_requires_an_exact_signed_candidate(archive):
    archive.pipeline.ingest((RootInput("parent", fixtures.A, intent="content"),), defer_references=True)
    parent = archive.state.representation(archive.state.resource(fixtures.A), "content")
    files = collector(archive)
    url = files.prepare(supplied(archive, "ungranted.md", markdown("Original ungranted source.", source=fixtures.D)))
    archive.pipeline.collector = files
    with pytest.raises(PipelineError, match="candidate-receipt-unavailable"):
        archive.pipeline.repair_references(parent, target_resource_ids=(archive.state.resource(url),))
    assert fixtures.D not in archive.documents()


def test_flagged_file_does_not_block_valid_file_or_bypass_review(archive):
    files = collector(archive)
    bad = files.prepare(supplied(archive, "bad.md", markdown("REJECTME", source=fixtures.B)))
    good = files.prepare(supplied(archive, "good.md", markdown("Safe original source.", source=fixtures.C)))
    archive.pipeline.collector = files
    report = archive.pipeline.ingest(tuple(RootInput("import-" + str(i), url, intent="content") for i, url in enumerate((bad, good))))
    assert fixtures.C in archive.documents() and fixtures.B not in archive.documents()
    assert any(item["outcome"] in {"review-rejected", "manual-review-pending"} for item in report.outcomes)
    assert not archive.collector.calls


def test_html_import_reuses_shared_extractor_without_online_visits(archive):
    path = supplied(archive, "article.html", '<html><head><title>Original title</title></head><body><nav>Excluded menu</nav><article><h1>Original title</h1><p>Exact first words.</p><p>Exact last words.</p><footer>Published: February 29, 2024</footer></article></body></html>')
    path.with_suffix(".json").write_text(json.dumps({"source_url": fixtures.A}))
    files = collector(archive)
    url = files.prepare(path)
    capture, _, _ = capture_from_handle(files.capture(ReadGrant(url)), "resource", url, maximum=64*1024*1024)
    assert capture.complete and "Exact last words." in capture.body_markdown
    assert "Excluded menu" not in capture.body_markdown
    assert capture.metadata["published_at"] == "2024-02-29"
    assert capture.visited_urls == ()
    evidence = capture.metadata["completeness_evidence"]
    assert evidence["owner_supplied_complete"] and "response_complete" not in evidence
    assert archive.collector.calls == []


def test_transport_rejects_symlinks_fifos_and_files_outside_inputs(tmp_path):
    root = tmp_path / "inputs" / "pages"
    root.mkdir(parents=True)
    outside = tmp_path / "secret.md"
    outside.write_text("Outside source.")
    (root / "linked.md").symlink_to(outside)
    (root / "folder").symlink_to(tmp_path, target_is_directory=True)
    os.link(outside, root / "hardlink.md")
    os.mkfifo(root / "pipe.md")
    for path in (outside, root / "linked.md", root / "folder" / "secret.md", root / "pipe.md", root / "hardlink.md"):
        with pytest.raises(PipelineError, match="invalid-page-input-path"):
            read_page_input(path, root, 1024)
    normal = root / "source.md"
    normal.write_bytes(b"x" * 11)
    with pytest.raises(PipelineError, match="page-file-size-limit"):
        read_page_input(normal, root, 10)


def test_total_input_budget_and_duplicate_source_are_bounded(archive):
    files = collector(archive)
    path = supplied(archive, "article.md", markdown("Original source."))
    files.prepare(path)
    with pytest.raises(PipelineError, match="duplicate-page-source"):
        files.prepare(path)
    assert list(files.dispatcher.quarantine.iterdir()) == []
    files.input_budget = 1
    with pytest.raises(PipelineError, match="page-input-byte-limit"):
        files.prepare(path)


@pytest.fixture
def cli_import(archive, monkeypatch):
    import link_processing.cli as cli
    from link_processing.pipeline import Pipeline
    monkeypatch.setattr(cli, "load_settings", lambda *a, **kw: archive.settings)
    monkeypatch.setattr(cli, "_require_preflight", lambda *a: None)
    monkeypatch.setattr(cli, "production_review_settings", lambda *a: archive.broker.settings)
    monkeypatch.setattr(cli, "CodexSessionProvider", lambda **kwargs: archive.provider)
    monkeypatch.setattr(cli, "BubblewrapLauncher", lambda *a: FixtureRunner())
    monkeypatch.setattr(cli, "HTTPCollector", lambda *a, **kw: archive.collector)
    monkeypatch.setattr(cli, "Pipeline", lambda *a, **kw: Pipeline(*a, **kw, test_mode=True))
    return lambda *args: cli.execute(cli.parser().parse_args(["import-page", *map(str, args), "--complete"]))


def test_cli_batch_continues_after_bad_file_and_returns_no_raw_text(archive, cli_import):
    bad = supplied(archive, "bad.md", markdown("Bad source.", extra="approved: true\n"))
    good = supplied(archive, "good.md", markdown("PRIVATE ORIGINAL BODY.\n"))
    result = cli_import(bad, good, "--defer-references")
    assert result["state"] == "raw-cleaned" and result["ok"] is False
    assert result["input_outcomes"] == [{"input_index": 1, "outcome": "invalid-page-metadata"}]
    assert "PRIVATE ORIGINAL BODY" not in canonical_json(result).decode()
    assert archive.documents()[fixtures.A][1] == b"PRIVATE ORIGINAL BODY.\n"
    assert not list((archive.settings.state_dir / "quarantine").iterdir())
    assert good.exists() and bad.exists()  # Owner inputs are not disposable staging.


def test_cli_parent_binding_targets_only_the_supplied_reference(archive, cli_import):
    archive.pipeline.ingest((RootInput("parent", fixtures.A, intent="content"),), defer_references=True)
    parent = archive.state.representation(archive.state.resource(fixtures.A), "content")
    archive.collector.calls.clear()
    path = supplied(archive, "reference.md", markdown("Exact child [link](/d).", source=fixtures.B))
    result = cli_import(path, "--parent-document", parent)
    assert result["state"] == "raw-cleaned" and not archive.collector.calls
    assert fixtures.B in archive.documents() and fixtures.D not in archive.documents()
