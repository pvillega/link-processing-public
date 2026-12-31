"""Synthetic regressions for the independent implemented-code security audit."""
from pathlib import Path

import pytest

from link_processing.archive.objects import ObjectStore
from link_processing.archive.render import render_document, validate_inert_markdown
from link_processing.contracts import PipelineError, RootInput, canonical_json
from link_processing.state import StateStore


@pytest.mark.parametrize("body", [
    "![pixel][tracker]\n\n[tracker]: https://attacker.example/pixel\n",
    "![tracker][]\n\n[tracker]: //attacker.example/pixel\n",
    '<a href="javascript:alert(1)">Follow this</a>\n',
    '<details open ontoggle="alert(1)">Source text</details>\n',
    '<a\nhref="javascript:alert(1)">Follow this</a>\n',
    "![pixel](\nhttps://attacker.example/pixel\n)\n",
    "[Action](\njavascript:alert(1)\n)\n",
    "[Action][ref]\n\n[ref]: javascript&colon;alert(1)\n",
    '<a\nhref="javascript:alert(1)">Follow this\n',
])
def test_active_markdown_cannot_pass_terminal_render_gate(body):
    # Independently constructed output must fail even though the renderer can
    # safely represent some screened syntax as visible, reversible literal text.
    rendered = b'---\n' + canonical_json({"kind": "social-post"}) + b'\n---\n\n' + body.encode()
    with pytest.raises(PipelineError, match="active-markdown-output"):
        validate_inert_markdown(rendered)


def test_educational_active_markup_remains_inert_inside_fences():
    body = '```markdown\n![pixel][tracker]\n\n[tracker]: https://attacker.example/pixel\n<a href="javascript:alert(1)">Example</a>\n```\n'
    assert validate_inert_markdown(render_document({"kind": "article"}, body))[1] == body


def test_entity_encoded_educational_markup_is_inert_literal_text():
    body = "The literal tag &lt;script&gt; is an educational example.\n"
    assert validate_inert_markdown(render_document({"kind": "article"}, body))[1] == body


def test_terminal_rejection_removes_private_original_attachment():
    # Reuse the real coordinator/broker/writer test harness, with a synthetic
    # original media file. There is no network, live account or real source.
    from test_pipeline import PipelineTests, A
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A] = {"body": "Original author post.\n", "kind": "social-post", "media": [{
            "media_id": "synthetic", "kind": "presentation", "url": A,
            "caption": "Original presentation", "available": True,
            "trust": "untrusted", "inspection": "deferred",
            "download_candidate_id": "synthetic-download",
        }]}
        review = harness.broker.final_review
        def reject_rendered(capsule, **kwargs):
            if any(block.block_id.startswith("final-part-") for block in capsule.blocks):
                raise PipelineError("review-rejected")
            return review(capsule, **kwargs)
        harness.broker.final_review = reject_rendered
        report = harness.pipeline.ingest((RootInput("synthetic-root", A, intent="content"),))
        assert report.state == "incomplete"
        assert any(item["outcome"] == "manual-review-pending" for item in report.outcomes)
        assert not list((harness.project / "media").rglob("*.pdf"))
        assert list((harness.state._path / "objects").iterdir()) == []
        assert harness.state.connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0] == 0
        assert harness.pipeline.writer.read_current().generation_id is None
    finally:
        harness.tearDown()


def test_successful_publication_does_not_keep_private_staging_duplicates():
    from test_pipeline import PipelineTests, A
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A]["links"] = []
        harness.pipeline.ingest((RootInput("synthetic-root", A, intent="content"),))
        assert list((harness.state._path / "objects").iterdir()) == []
        assert harness.documents()[A][1].startswith(b"Substantive original")
    finally:
        harness.tearDown()


def test_scoped_object_cleanup_preserves_other_jobs_and_pending_intents(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with StateStore(tmp_path / "private", project_root=project) as state:
        objects = ObjectStore(state)
        try:
            own = objects.put(b"rejected original", role="attachment", policy_bindings={"policy": "synthetic"})
            other = objects.put(b"other invocation", role="markdown", policy_bindings={"policy": "synthetic"})
            pending = objects.put(b"recovery-owned", role="markdown", policy_bindings={"policy": "synthetic"})
            payload = canonical_json({"envelope": {"descriptor": {"files": [{"object_id": pending.object_id}]}}})
            state.connection.execute("INSERT INTO intents VALUES(?,?,?,?,?)", ("synthetic-intent", "synthetic-generation", None, payload, "prepared"))
            objects.discard((own, pending))
            assert not own.path.exists()
            assert other.path.read_bytes() == b"other invocation"
            assert pending.path.read_bytes() == b"recovery-owned"
        finally:
            objects.close()


@pytest.mark.parametrize("extra", [
    '<script type="application/ld+json">{"image":"https://cdn.example/x?token=SYNTHETICSECRET",}</script>',
    '<img srcset="https://cdn.example/a?size=1 1x, https://cdn.example/b?token=SYNTHETICSECRET 2x" alt="Figure">',
])
def test_secret_attachment_urls_do_not_cross_html_inference_boundary(tmp_path, extra):
    import json
    import subprocess
    import shutil
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node unavailable")
    repo = Path(__file__).resolve().parents[1]
    if not (repo / "node_modules").is_dir():
        pytest.skip("Locked offline parser dependencies unavailable")
    source = tmp_path / "input.json"
    destination = tmp_path / "result.json"
    source.write_text(json.dumps({"schema_version": 1, "html": '<html><head>' + extra + '</head><body><article><h1>Title</h1><p>Substantive original text.</p>' + extra + '</article></body></html>',
        "url": "https://example.com/article", "kind": "article", "observation": {
            "response_complete": True, "expected_pages": 1, "observed_pages": 1, "end_observed": True}}))
    process = subprocess.run([node, str(repo / "workers/html_extract.mjs"), str(source), str(destination)],
        capture_output=True, check=False, timeout=30)
    assert process.returncode == 0
    assert "SYNTHETICSECRET" not in destination.read_text()


def test_expired_cleanup_uses_job_ownership_and_skips_live_invocations(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with StateStore(tmp_path / "private", project_root=project) as state:
        objects = ObjectStore(state)
        try:
            expired_job = state.allocate_job()
            live_job = state.allocate_job()
            expired_quarantine = state._path / "quarantine" / "expired-synthetic"
            live_quarantine = state._path / "quarantine" / "live-synthetic"
            for directory in (expired_quarantine, live_quarantine):
                directory.mkdir(parents=True)
                (directory / "synthetic-capture").write_bytes(b"private source")
            state.register_quarantine(expired_job, expired_quarantine)
            state.register_quarantine(live_job, live_quarantine)
            abandoned = objects.put(b"abandoned original", role="attachment", policy_bindings={"policy": "synthetic"}, job_id=expired_job)
            active = objects.put(b"live original", role="attachment", policy_bindings={"policy": "synthetic"}, job_id=live_job)
            state.connection.execute("UPDATE jobs SET created=0")
            with state.job_lock(live_job):
                result = objects.cleanup_expired(1, now=100)
                assert result == {"removed_objects": 1, "removed_quarantines": 1, "live_jobs_skipped": 1}
                assert not abandoned.path.exists()
                assert active.path.read_bytes() == b"live original"
                assert not expired_quarantine.exists()
                assert live_quarantine.is_dir()
            result = objects.cleanup_expired(1, now=100)
            assert result["removed_objects"] == 1
            assert not live_quarantine.exists()
        finally:
            objects.close()


def test_missing_owned_write_can_be_cleaned_after_crash(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with StateStore(tmp_path / "private", project_root=project) as state:
        objects = ObjectStore(state)
        try:
            job = state.allocate_job()
            staged = objects.put(b"private staging", role="markdown", policy_bindings={"policy": "synthetic"}, job_id=job)
            staged.path.unlink()  # Registered-before-write crash boundary.
            result = objects.cleanup_expired(1, include_unexpired=True)
            assert result["removed_objects"] == 1
            assert state.connection.execute("SELECT COUNT(*) FROM object_jobs").fetchone()[0] == 0
        finally:
            objects.close()


def test_partial_owned_write_can_be_cleaned_after_crash(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with StateStore(tmp_path / "private", project_root=project) as state:
        objects = ObjectStore(state)
        try:
            job = state.allocate_job()
            staged = objects.put(b"private staging", role="markdown", policy_bindings={"policy": "synthetic"}, job_id=job)
            staged.path.chmod(0o600)
            staged.path.write_bytes(b"partial")
            result = objects.cleanup_expired(1, include_unexpired=True)
            assert result["removed_objects"] == 1
            assert not staged.path.exists()
        finally:
            objects.close()
def test_input_handoff_keeps_job_live_and_quarantine_owned(tmp_path):
    from link_processing.state import StateStore, new_id
    from link_processing.archive import ObjectStore
    private = tmp_path / "private"
    with StateStore(private) as state:
        objects = ObjectStore(state)
        try:
            job = state.allocate_job()
            quarantine = private / "quarantine" / new_id()
            quarantine.mkdir(parents=True, mode=0o700)
            (quarantine / "source").write_bytes(b"synthetic bookmark capture")
            with state.job_lock(job):
                state.register_quarantine(job, quarantine)
                with state.job_lock(job):
                    state.register_quarantine(job, quarantine)
                    counters = objects.cleanup_expired(1, include_unexpired=True)
                    assert counters["live_jobs_skipped"] == 1
                    assert (quarantine / "source").exists()
            objects.cleanup_expired(1, include_unexpired=True)
            assert not quarantine.exists()
        finally:
            objects.close()


def test_final_rejected_primary_does_not_block_healthy_sibling_or_publish_media():
    from link_processing.archive.manual_review import ManualReviewQueue
    from test_pipeline import PipelineTests, A, B
    harness = PipelineTests()
    harness.setUp()
    try:
        rejected_text = 'Original rejected author post.\n'
        healthy_text = 'Healthy sibling preserved exactly.\n'
        harness.collector.pages = {
            A: {'body': rejected_text, 'kind': 'social-post', 'media': [{
                'media_id': 'synthetic', 'kind': 'presentation', 'url': A,
                'caption': 'Original presentation', 'available': True,
                'trust': 'untrusted', 'inspection': 'deferred',
                'download_candidate_id': 'synthetic-download',
            }]},
            B: {'body': healthy_text},
        }
        rejected_resource = harness.state.resource(A)
        delegate = harness.broker.review_document
        def reject_one(capsule, **kwargs):
            if capsule.resource_id == rejected_resource:
                raise PipelineError('review-rejected')
            return delegate(capsule, **kwargs)
        harness.broker.review_document = reject_one
        report = harness.pipeline.ingest((RootInput('rejected', A, intent='content'), RootInput('healthy', B, intent='content')))
        assert report.state == 'raw-cleaned'
        assert harness.collector.calls == [A, B]
        assert set(harness.documents()) == {B}
        assert harness.documents()[B][1] == healthy_text.encode()
        assert not list((harness.project / 'media').rglob('*.pdf'))
        assert harness.state.connection.execute('SELECT COUNT(*) FROM objects').fetchone()[0] == 0
        queue = ManualReviewQueue(harness.state, harness.pipeline.authority, harness.project)
        assert any(entry['url'] == A and entry['status'] == 'pending' for entry in queue.list()['entries'])
        public_bytes = b''.join(path.read_bytes() for path in (harness.project / 'documents').rglob('*.md'))
        assert rejected_text.encode() not in public_bytes
        assert rejected_text.encode() not in queue.render()
    finally:
        harness.tearDown()
