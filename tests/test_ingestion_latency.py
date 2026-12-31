"""Synthetic scheduling and receipt authority tests; no live source data."""
from dataclasses import replace
from unittest.mock import patch
import test_pipeline as fixtures
from test_pipeline import A, B, C, D
from link_processing.contracts import PipelineError, RootInput, canonical_json, strict_json


class LatencyTests(fixtures.PipelineTests):
    def test_explicit_roots_capture_before_any_inference(self):
        self.collector.pages = {A: {}, B: {}}
        original = self.reviewer.complete
        def review(request):
            self.assertEqual(self.collector.calls, [A, B])
            return original(request)
        self.provider.callback = review
        # FakeProvider retains the supplied handler under its handler field.
        self.broker.screen = self._assert_captured_then_screen(self.broker.screen)
        self.pipeline.ingest((RootInput("root-a", A), RootInput("root-b", B)))

    def _assert_captured_then_screen(self, original):
        def screen(*args, **kwargs):
            self.assertEqual(self.collector.calls, [A, B])
            return original(*args, **kwargs)
        return screen

    def test_capture_wave_is_byte_bounded(self):
        self.pipeline.settings = replace(self.settings, limits=replace(self.settings.limits, max_capture_bytes=1))
        report = self.pipeline.ingest((RootInput("root-a", A), RootInput("root-b", B)))
        self.assertEqual(report.state, "incomplete")
        self.assertEqual({item["outcome"] for item in report.outcomes}, {"capture-byte-limit"})
        self.assertFalse(self.provider.requests)

    def _parent_with_failed_child(self):
        self.collector.pages = {A: {"links": [B]}, B: {"complete": False}}
        self.pipeline.ingest((RootInput("root-a", A),))
        graph = self.graph()
        parent = next(key for key, value in graph["endpoints"].items() if value["resource_id"] == self.state.resource(A))
        self.collector.pages[B] = {"links": [D]}
        self.collector.calls.clear()
        return parent

    def test_pending_child_repair_never_captures_parent_or_grandchild(self):
        parent = self._parent_with_failed_child()
        before = self.documents()[A][0]
        screen = self.broker.screen
        seen = []
        def observe(capsule, **kwargs):
            seen.append(capsule.resource_id)
            return screen(capsule, **kwargs)
        self.broker.screen = observe
        report = self.pipeline.repair_references(parent)
        self.assertEqual(report.state, "raw-cleaned")
        self.assertEqual(self.collector.calls, [B])
        self.assertNotIn(self.state.resource(A), seen)
        after = self.documents()[A][0]
        self.assertEqual(before["captured_at"], after["captured_at"])
        self.assertEqual(before["capture_id"], after["capture_id"])
        self.assertEqual(self.graph()["endpoints"][parent]["pending_references"], [])

    def test_one_target_among_many_candidates_authenticates_parent_publication_once(self):
        children = ["https://example.org/source/" + str(index) for index in range(20)]
        self.collector.pages = {A: {"links": children}, children[0]: {}}
        self.pipeline.ingest((RootInput("many-candidates", A),), defer_references=True)
        parent = self.state.representation(self.state.resource(A), "content")
        self.collector.calls.clear()
        writer = self.pipeline.writer
        with patch.object(writer, "authenticated_receipt", wraps=writer.authenticated_receipt) as receipt, \
                patch.object(writer, "authenticated_parent_provenance", wraps=writer.authenticated_parent_provenance) as proof:
            report = self.pipeline.repair_references(parent,
                target_resource_ids=(self.state.resource(children[0]),))
        self.assertEqual(report.state, "raw-cleaned")
        self.assertEqual(self.collector.calls, [children[0]])
        self.assertEqual(receipt.call_count, 1)
        self.assertEqual(proof.call_count, 1)

    def test_explicit_content_intent_repairs_mixed_child_without_new_root_grant(self):
        parent = self._parent_with_failed_child()
        self.collector.pages[B] = {"kind": "article", "body": "Complete mixed page.\n", "links": [D]}
        def ambiguous(_):
            raise PipelineError("needs-route")
        self.broker.classify = ambiguous
        pending = self.pipeline.repair_references(parent)
        self.assertIn("needs-route", {item["outcome"] for item in pending.outcomes})
        self.collector.calls.clear()
        report = self.pipeline.repair_references(parent, target_resource_ids=(self.state.resource(B),), intent="content")
        self.assertEqual(report.state, "raw-cleaned")
        self.assertEqual(self.collector.calls, [B])
        self.assertEqual(self.documents()[B][0]["reference_depth"], 1)
        self.assertNotIn(D, self.documents())
        self.assertEqual(self.graph()["endpoints"][parent]["pending_references"], [])
        self.assertEqual(self.state.root_grants(report.job_id), ())
        request = self.state.connection.execute(
            "SELECT payload FROM reference_repair_requests WHERE job_id=?", (report.job_id,)).fetchone()
        self.assertEqual(strict_json(bytes(request[0]))["intent"], "content")

    def test_invalid_repair_intent_never_captures(self):
        parent = self._parent_with_failed_child()
        with self.assertRaisesRegex(PipelineError, "invalid-repair-intent"):
            self.pipeline.repair_references(parent, intent="unknown")
        self.assertEqual(self.collector.calls, [])

    def test_forged_receipt_cannot_grant_navigation(self):
        parent = self._parent_with_failed_child()
        self.state.connection.execute("UPDATE eligible_candidate_receipts SET signature='forged'")
        with self.assertRaisesRegex(PipelineError, "inauthentic-candidate-receipt"):
            self.pipeline.repair_references(parent)
        self.assertEqual(self.collector.calls, [])

    def test_legacy_parent_requires_fresh_capture(self):
        parent = self._parent_with_failed_child()
        self.state.connection.execute("DELETE FROM eligible_candidate_receipts")
        with self.assertRaisesRegex(PipelineError, "candidate-receipt-unavailable"):
            self.pipeline.repair_references(parent)
        self.assertEqual(self.collector.calls, [])

    def test_wrong_target_cannot_be_promoted_to_primary(self):
        parent = self._parent_with_failed_child()
        with self.assertRaisesRegex(PipelineError, "candidate-receipt-unavailable"):
            self.pipeline.repair_references(parent, target_resource_ids=(self.state.resource(C),))
        self.assertEqual(self.collector.calls, [])

    def test_active_reference_repair_reuses_parent_selection(self):
        self.pipeline.ingest((RootInput("root-a", A),))
        parent = next(key for key, value in self.graph()["endpoints"].items() if value["resource_id"] == self.state.resource(A))
        old = self.graph()["content"][parent]
        self.collector.calls.clear()
        self.pipeline.repair_references(parent, target_resource_ids=(self.state.resource(B),))
        self.assertEqual(self.collector.calls, [B])
        self.assertEqual(self.graph()["content"][parent], old)

    def test_changed_policy_receipt_not_usable(self):
        parent = self._parent_with_failed_child()
        self.pipeline.policy_bindings = dict(self.pipeline.policy_bindings, renderer="new-renderer")
        with self.assertRaisesRegex(PipelineError, "candidate-parent-policy-mismatch"):
            self.pipeline.repair_references(parent)
        self.assertEqual(self.collector.calls, [])

    def test_owner_deferred_primary_publishes_and_later_repairs_without_parent(self):
        report = self.pipeline.ingest((RootInput("root-a", A),), defer_references=True)
        self.assertEqual(report.state, "raw-cleaned")
        self.assertEqual(self.collector.calls, [A])
        self.assertEqual(set(self.documents()), {A})
        self.assertEqual(sum(item["outcome"] == "reference-deferred" for item in report.outcomes), 2)
        parent = next(iter(self.graph()["content"]))
        self.assertEqual(set(self.graph()["endpoints"][parent]["pending_references"]), {self.state.resource(B), self.state.resource(C)})
        self.collector.calls.clear()
        self.pipeline.repair_references(parent)
        self.assertEqual(self.collector.calls, [B, C])
        self.assertNotIn(D, self.collector.calls)
        self.assertEqual(set(self.documents()), {A, B, C})

    def test_deferring_preserves_previously_active_reference_edges(self):
        self.pipeline.ingest((RootInput("initial", A),))
        parent = next(key for key, value in self.graph()["endpoints"].items() if value["resource_id"] == self.state.resource(A))
        previous = self.graph()["endpoints"][parent]["references"]
        self.collector.calls.clear()
        self.pipeline.ingest((RootInput("repeat", A),), defer_references=True)
        self.assertEqual(self.collector.calls, [A])
        self.assertEqual(self.graph()["endpoints"][parent]["references"], previous)
        self.assertEqual(self.graph()["endpoints"][parent]["pending_references"], [])

    def test_defer_mode_validation_before_source_access(self):
        for value, retry in ((1, False), (True, True)):
            with self.assertRaisesRegex(PipelineError, "invalid-defer-mode"):
                self.pipeline.ingest((RootInput("root-a", A),), defer_references=value, retry_pending_references=retry)
        self.assertEqual(self.collector.calls, [])
