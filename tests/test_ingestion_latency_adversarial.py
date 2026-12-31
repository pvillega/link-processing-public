"""Independent adversarial cases use only synthetic sources/private test state."""
from unittest import TestCase

from test_rejection_latches import fixed_evidence

import test_pipeline as fixtures
from link_processing.contracts import PipelineError, RootInput, strict_json

A, B, C, D = fixtures.A, fixtures.B, fixtures.C, fixtures.D


class AdversarialLatencyTests(TestCase):
    setUp = fixtures.PipelineTests.setUp
    tearDown = fixtures.PipelineTests.tearDown
    graph = fixtures.PipelineTests.graph
    documents = fixtures.PipelineTests.documents

    def pending_parent(self):
        self.collector.pages = {A: {"links": [B]}, B: {"complete": False}}
        self.pipeline.ingest((RootInput("synthetic-parent", A),))
        parent = self.state.representation(self.state.resource(A), "content")
        self.collector.pages[B] = {"links": [D]}
        self.collector.calls.clear()
        self.provider.requests.clear()
        return parent

    def deny(self, url):
        resource = self.state.resource(url)
        document = self.state.representation(resource, "content")
        job = self.state.allocate_job()
        self.pipeline.rejections.record(job, PipelineError("review-rejected", {
            "reason": "reviewer-rejected", "retryable": False,
            "stage": "final_review", "review_object": "rendered-document",
            "reviewed_resource_id": resource, "reviewed_document_id": document,
            "reviewed_object_sha256": "a" * 64,
            "reason_codes": ["instruction-override"],
            "rejection_evidence": fixed_evidence(("instruction-override",)),
        }))

    def test_fresh_parent_capture_cannot_reuse_old_eligible_receipts(self):
        parent = self.pending_parent()
        self.collector.pages[A] = {}
        self.pipeline.ingest((RootInput("fresh-parent", A),))
        self.collector.calls.clear()
        self.provider.requests.clear()
        with self.assertRaisesRegex(PipelineError, "candidate-receipt-unavailable"):
            self.pipeline.repair_references(parent)
        self.assertEqual(self.collector.calls, [])
        self.assertEqual(self.provider.requests, [])

    def test_parent_denial_stops_before_receipt_navigation_or_inference(self):
        parent = self.pending_parent()
        self.deny(A)
        with self.assertRaisesRegex(PipelineError, "candidate-parent-unavailable"):
            self.pipeline.repair_references(parent)
        self.assertEqual(self.collector.calls, [])
        self.assertEqual(self.provider.requests, [])

    def test_target_denial_stops_before_receipt_navigation_or_inference(self):
        parent = self.pending_parent()
        self.deny(B)
        with self.assertRaisesRegex(PipelineError, "content-rejection-latched"):
            self.pipeline.repair_references(parent)
        self.assertEqual(self.collector.calls, [])
        self.assertEqual(self.provider.requests, [])

    def test_new_redirect_host_not_authorized_by_historical_receipt(self):
        parent = self.pending_parent()
        grants = []
        def redirected(grant):
            grants.append(grant)
            grant.validate_target("https://other.example.org/transcript", redirect=True)
            self.fail("unapproved redirect accepted")
        self.collector.capture = redirected
        report = self.pipeline.repair_references(parent)
        self.assertEqual(report.state, "incomplete")
        self.assertEqual(report.outcomes[0]["outcome"], "redirect-grant-required")
        self.assertEqual([grant.url for grant in grants], [B])
        self.assertEqual(self.provider.requests, [])

    def test_cached_parent_proof_does_not_skip_unselected_candidate_signature(self):
        self.pipeline.ingest((RootInput("deferred", A),), defer_references=True)
        parent = self.state.representation(self.state.resource(A), "content")
        rows = self.state.connection.execute(
            "SELECT id FROM eligible_candidate_receipts ORDER BY rowid").fetchall()
        self.assertGreater(len(rows), 1)
        self.state.connection.execute(
            "UPDATE eligible_candidate_receipts SET signature='forged' WHERE id=?", (rows[-1][0],))
        self.collector.calls.clear()
        with self.assertRaisesRegex(PipelineError, "inauthentic-candidate-receipt"):
            self.pipeline.repair_references(parent, target_resource_ids=(self.state.resource(B),))
        self.assertEqual(self.collector.calls, [])

    def test_parent_publication_proof_is_fresh_on_each_repair(self):
        self.pipeline.ingest((RootInput("deferred", A),), defer_references=True)
        parent = self.state.representation(self.state.resource(A), "content")
        row = self.state.connection.execute("SELECT payload FROM eligible_candidate_receipts LIMIT 1").fetchone()
        original_commit = strict_json(bytes(row[0]))["publication_commit"]
        self.pipeline.repair_references(parent, target_resource_ids=(self.state.resource(B),))
        self.state.connection.execute("UPDATE receipts SET signature='forged' WHERE commit_id=?", (original_commit,))
        self.collector.calls.clear()
        with self.assertRaisesRegex(PipelineError, "inauthentic-commit-receipt"):
            self.pipeline.repair_references(parent, target_resource_ids=(self.state.resource(C),))
        self.assertEqual(self.collector.calls, [])

    def test_observed_redirect_denial_checked_before_source_inference(self):
        parent = self.pending_parent()
        self.deny(D)
        original = self.collector.capture
        def redirected(grant):
            handle = original(grant)
            handle.fetch_result.resolved_url = D
            handle.fetch_result.visited_urls = (B, D)
            return handle
        self.collector.capture = redirected
        report = self.pipeline.repair_references(parent)
        self.assertEqual(report.state, "incomplete")
        self.assertEqual(report.outcomes[0]["outcome"], "content-rejection-latched")
        self.assertEqual(self.collector.calls, [B])
        self.assertEqual(self.provider.requests, [])

    def test_repaired_child_does_not_gain_grandchild_receipts(self):
        parent = self.pending_parent()
        report = self.pipeline.repair_references(parent)
        self.assertEqual(report.state, "raw-cleaned")
        self.assertEqual(self.collector.calls, [B])
        child = self.state.representation(self.state.resource(B), "content")
        self.collector.calls.clear()
        self.provider.requests.clear()
        with self.assertRaisesRegex(PipelineError, "candidate-receipt-unavailable"):
            self.pipeline.repair_references(child)
        self.assertEqual(self.collector.calls, [])
        self.assertEqual(self.provider.requests, [])

    def test_failed_parser_private_staging_removed_before_next_root(self):
        quarantine = self.settings.state_dir / "quarantine" / ("b" * 32)
        quarantine.mkdir(parents=True)
        self.pipeline.quarantine_dir = quarantine
        self.collector.pages = {B: {}}
        original = self.collector.capture
        def capture(grant):
            if grant.url == A:
                (quarantine / "synthetic-failed-source").write_bytes(b"synthetic raw bytes")
                raise PipelineError("invalid-extract-output")
            self.assertEqual(list(quarantine.iterdir()), [])
            return original(grant)
        self.collector.capture = capture
        report = self.pipeline.ingest((RootInput("bad-root", A), RootInput("good-root", B)))
        self.assertEqual(report.state, "raw-cleaned")
        self.assertIn(B, self.documents())
        self.assertFalse(quarantine.exists())
