"""Synthetic proof of the native-YAML metadata migration boundary."""
from __future__ import annotations

from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.metadata import use_metadata
from link_processing.contracts import RootInput, strict_json, PipelineError, Capture, canonical_json
from link_processing.operations.publication_dates import _save_checkpoint, checkpoint_publication_updates
from types import SimpleNamespace
from link_processing.review.provider import FakeProvider, ProviderReply
from link_processing.review.policy import ReviewCode, ReviewError
from pathlib import Path
from link_processing.operations.metadata_migration import migrate_metadata
from link_processing.archive.composition import MetadataMigrationPermit, verify_metadata_migration
from link_processing.archive.manual_review import ManualReviewQueue
from dataclasses import replace
import test_pipeline
import pytest


def test_mechanical_migration_does_not_resubmit_approved_metadata():
    """An injected/invalid maintenance verdict must not eject approved sources."""
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent="content"),))
        before = fixture.graph()

        def unavailable(*args, **kwargs):
            pytest.fail("Mechanical migration must validate exact changes without model calls")

        fixture.pipeline.broker.review_document = unavailable
        fixture.pipeline.broker.final_review = unavailable
        result = migrate_metadata(fixture.pipeline)
        assert result["document_count"] == len(before["content"])
        assert not ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project).pending_urls()
    finally:
        fixture.tearDown()


@pytest.mark.parametrize("intent", ["content", "interest"])
@pytest.mark.parametrize("policy", ["review", "transform"])
def test_migration_policy_compatibility(intent, policy):
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent=intent),))
        generation = fixture.pipeline.writer.read_current().generation_id
        fixture.pipeline.policy_bindings[policy] = f"fixture-new-{policy}-policy"
        if policy == "transform":
            with pytest.raises(PipelineError, match="incompatible-migration-policy"):
                migrate_metadata(fixture.pipeline)
            assert fixture.pipeline.writer.read_current().generation_id == generation
        else:
            def forbidden(*args, **kwargs):
                pytest.fail("Unchanged authenticated content needs no new model review")
            fixture.pipeline.broker.review_document = forbidden
            fixture.pipeline.broker.final_review = forbidden
            assert migrate_metadata(fixture.pipeline)["state"] == "raw-cleaned"
            assert fixture.pipeline.writer.read_current().generation_id != generation
    finally:
        fixture.tearDown()


def test_migration_preserves_exact_body_and_source_provenance():
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent="content"),))
        with use_metadata(fixture.pipeline.writer.metadata_store):
            base, parts, _ = fixture.pipeline.writer.read_archive_for_review()
            before = {document: reconstruct_parts(content) for document, content in parts.items()}
        result = migrate_metadata(fixture.pipeline)
        assert result["state"] == "raw-cleaned"
        envelope = strict_json(bytes(fixture.state.connection.execute(
            "SELECT envelope FROM generations WHERE id=?", (result["generation_id"],)).fetchone()[0]))
        permit = MetadataMigrationPermit(**envelope["metadata_migration_permit"])
        graph = envelope["manifest"]
        digest = envelope["approval"]["bundle_sha256"]
        with pytest.raises(PipelineError, match="inauthentic-metadata-migration-permit"):
            verify_metadata_migration(fixture.pipeline.authority, replace(permit, signature="0" * 64),
                bundle_sha256=digest, graph=graph)
        stale = strict_json(base.graph_manifest)
        stale["generation_id"] = "different-generation"
        with pytest.raises(PipelineError, match="stale-metadata-migration-permit"):
            verify_metadata_migration(fixture.pipeline.authority, permit,
                bundle_sha256=digest, graph=graph, base=stale)
        with use_metadata(fixture.pipeline.writer.metadata_store):
            current, parts, _ = fixture.pipeline.writer.read_archive_for_review()
            for document, content in parts.items():
                metadata, body = reconstruct_parts(content)
                old_metadata, old_body = before[document]
                assert body == old_body
                assert metadata["source_metadata"] == old_metadata["source_metadata"]
                assert metadata.get("attachments") == old_metadata.get("attachments")
                assert not any(part[4:].lstrip().startswith(b"{") for part in content)
            assert strict_json(current.graph_manifest)["base_generation"] == base.generation_id
    finally:
        fixture.tearDown()


def test_pending_source_only_queue_entry_detaches_matching_saved_document():
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent="content"),))
        queue = ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project)
        queue_id = queue.record(test_pipeline.B, reason_code="review-rejected")
        result = migrate_metadata(fixture.pipeline)
        assert result["state"] == "raw-cleaned"
        with use_metadata(fixture.pipeline.writer.metadata_store):
            _, parts, _ = fixture.pipeline.writer.read_archive_for_review()
            assert all(reconstruct_parts(content)[0]["source_url"] != test_pipeline.B for content in parts.values())
        assert queue.verify_record(queue_id)["status"] == "pending"
        assert len(queue.pending_for_url(test_pipeline.B)) == 1
    finally:
        fixture.tearDown()


@pytest.mark.parametrize("mutation", ["title", "captured_at", "source_url", "body", "source_metadata"])
def test_mechanical_migration_rejects_unapproved_changes(monkeypatch, mutation):
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent="content"),))
        before = fixture.pipeline.writer.read_current().generation_id
        from link_processing.operations import metadata_migration as operation
        render = operation._render_encoded

        def changed(metadata, body):
            from copy import deepcopy
            metadata = deepcopy(metadata)
            if mutation == "body":
                body += "Unapproved extra content."
            elif mutation == "source_metadata":
                metadata["source_metadata"]["unapproved"] = "changed"
            else:
                metadata[mutation] = "https://different.example/source" if mutation == "source_url" else "Unapproved change"
            return render(metadata, body)

        monkeypatch.setattr(operation, "_render_encoded", changed)
        with pytest.raises(PipelineError):
            migrate_metadata(fixture.pipeline)
        assert fixture.pipeline.writer.read_current().generation_id == before
        assert not ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project).pending_urls()
    finally:
        fixture.tearDown()


def test_pending_alias_cannot_screen_through_redirect():
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        queue = ManualReviewQueue(fixture.state, fixture.pipeline.authority, fixture.project)
        queue.record(test_pipeline.B, reason_code="review-rejected")
        capture = fixture.collector.capture
        from dataclasses import replace

        def redirected(grant):
            assert test_pipeline.B in grant.denied_urls
            handle = capture(grant)
            return replace(handle, fetch_result=SimpleNamespace(visited_urls=(test_pipeline.A, test_pipeline.B),
                resolved_url=test_pipeline.B))

        fixture.collector.capture = redirected
        original_screen = fixture.pipeline.broker.screen
        screened = []

        def record_screen(*args, **kwargs):
            screened.append(True)
            return original_screen(*args, **kwargs)

        fixture.pipeline.broker.screen = record_screen
        report = fixture.pipeline.ingest((RootInput("alias", test_pipeline.A, intent="content"),))
        assert not screened
        assert any(item["outcome"] == "content-rejection-latched" for item in report.outcomes)
        assert queue.pending_for_url(test_pipeline.B)
    finally:
        fixture.tearDown()


def test_signed_publication_checkpoint_allows_only_date_scalar_change():
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent="content"),))
        with use_metadata(fixture.pipeline.writer.metadata_store):
            base, parts, _ = fixture.pipeline.writer.read_archive_for_review()
            graph = strict_json(base.graph_manifest)
            document = next(identifier for identifier, content in parts.items()
                if reconstruct_parts(content)[0]["source_url"] == test_pipeline.A)
            old_metadata, old_body = reconstruct_parts(parts[document])
        date = "2026-05-12"
        evidence = {"schema_version": 1, "source_url": test_pipeline.A, "source_kind": "article",
            "selected_date": date, "conflict": False, "candidates": [
                {"raw_date": date, "date": date, "field": "head-meta-publication", "ownership": "source"}]}
        capture = Capture(old_metadata["capture_id"], old_metadata["resource_id"], test_pipeline.A,
            test_pipeline.A, "", "Fixture", "article", metadata={"published_at": date,
                "publication_evidence": evidence}, complete=True)
        _save_checkpoint(fixture.pipeline, document, old_metadata, graph, capture,
            SimpleNamespace(final_review_digest="a" * 64))
        updates = checkpoint_publication_updates(fixture.pipeline)
        assert updates == {document: date}
        result = migrate_metadata(fixture.pipeline, publication_updates=updates)
        assert result["state"] == "raw-cleaned"
        with use_metadata(fixture.pipeline.writer.metadata_store):
            _, current_parts, _ = fixture.pipeline.writer.read_archive_for_review()
            metadata, body = reconstruct_parts(current_parts[document])
            assert body == old_body
            original_source = dict(old_metadata["source_metadata"])
            current_source = dict(metadata["source_metadata"])
            assert current_source.pop("published_at") == date
            assert current_source == original_source
    finally:
        fixture.tearDown()


def test_owner_approved_current_body_is_not_resubmitted_for_migration():
    """Voxyz-style owner resolution permits metadata review without body replay."""
    from test_rejection_latches import rejected_job, rejection

    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent="content"),))
        with use_metadata(fixture.pipeline.writer.metadata_store):
            base, parts, _ = fixture.pipeline.writer.read_archive_for_review()
            graph = strict_json(base.graph_manifest)
            document = next(identifier for identifier, content in parts.items()
                if reconstruct_parts(content)[0]["source_url"] == test_pipeline.A)
            metadata, old_body = reconstruct_parts(parts[document])
        resource = graph["content"][document]["resource_id"]
        fixture.pipeline.rejections.record(rejected_job(fixture.state), rejection(document, resource))
        fixture.pipeline.rejections.approve_current(fixture.pipeline.writer, document, base.generation_id)
        fixture.reviewer.reject_marker = "Substantive original"
        result = migrate_metadata(fixture.pipeline)
        assert result["state"] == "raw-cleaned"
        assert fixture.pipeline.rejections.report(strict_json(fixture.pipeline.writer.read_current().graph_manifest))["blocked_document_count"] == 0
        with use_metadata(fixture.pipeline.writer.metadata_store):
            current = fixture.pipeline.writer.read_content_for_review(document)
            assert reconstruct_parts(current)[1] == old_body
    finally:
        fixture.tearDown()


def test_signed_parser_runtime_checkpoint_survives_writer_verification(tmp_path):
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        manifest = Path(fixture.tmp.name) / "runtime-manifest.json"
        manifest.write_bytes(b'{"synthetic":"parser-v1"}')
        from link_processing.config import SecuritySettings
        from dataclasses import replace
        fixture.pipeline.settings = replace(fixture.pipeline.settings,
            security=replace(fixture.pipeline.settings.security, runtime_manifest=manifest))
        fixture.pipeline.policy_bindings["parser_runtime_sha256"] = __import__("hashlib").sha256(manifest.read_bytes()).hexdigest()
        fixture.pipeline.ingest((RootInput("migration", test_pipeline.A, intent="content"),))
        with use_metadata(fixture.pipeline.writer.metadata_store):
            base, parts, _ = fixture.pipeline.writer.read_archive_for_review()
            graph = strict_json(base.graph_manifest)
            document = next(identifier for identifier, content in parts.items()
                if reconstruct_parts(content)[0]["source_url"] == test_pipeline.A)
            metadata, _ = reconstruct_parts(parts[document])
        date = "2026-05-12"
        evidence = {"schema_version": 1, "source_url": test_pipeline.A, "source_kind": "article",
            "selected_date": date, "conflict": False, "candidates": [
                {"raw_date": date, "date": date, "field": "head-meta-publication", "ownership": "source"}]}
        capture = Capture(metadata["capture_id"], metadata["resource_id"], test_pipeline.A,
            test_pipeline.A, "", "Fixture", "article", metadata={"published_at": date,
                "publication_evidence": evidence}, complete=True)
        _save_checkpoint(fixture.pipeline, document, metadata, graph, capture,
            SimpleNamespace(final_review_digest="a" * 64))
        assert checkpoint_publication_updates(fixture.pipeline) == {document: date}
        assert migrate_metadata(fixture.pipeline, publication_updates={document: date})["state"] == "raw-cleaned"
    finally:
        fixture.tearDown()


def test_publication_checkpoint_survives_unrelated_generation_change():
    fixture = test_pipeline.PipelineTests()
    fixture.setUp()
    try:
        fixture.pipeline.ingest((RootInput("date", test_pipeline.A, intent="content"),))
        with use_metadata(fixture.pipeline.writer.metadata_store):
            base, parts, _ = fixture.pipeline.writer.read_archive_for_review()
            graph = strict_json(base.graph_manifest)
            document = next(iter(parts))
            metadata, _ = reconstruct_parts(parts[document])
        date = "2026-05-12"
        evidence = {"schema_version": 1, "source_url": metadata["source_url"], "source_kind": "article",
            "selected_date": date, "conflict": False, "candidates": [
                {"raw_date": date, "date": date, "field": "head-meta-publication", "ownership": "source"}]}
        capture = Capture(metadata["capture_id"], metadata["resource_id"], metadata["source_url"],
            metadata["source_url"], "", "Fixture", "article", metadata={"published_at": date,
                "publication_evidence": evidence}, complete=True)
        _save_checkpoint(fixture.pipeline, document, metadata, graph, capture,
            SimpleNamespace(final_review_digest="a" * 64))
        migrate_metadata(fixture.pipeline)
        assert fixture.pipeline.writer.read_current().generation_id != base.generation_id
        assert checkpoint_publication_updates(fixture.pipeline) == {document: date}
        migrate_metadata(fixture.pipeline, publication_updates={document: date})
        with use_metadata(fixture.pipeline.writer.metadata_store):
            updated, _ = reconstruct_parts(fixture.pipeline.writer.read_content_for_review(document))
            assert updated["source_metadata"]["published_at"] == date
    finally:
        fixture.tearDown()
