"""Synthetic integration of the real broker, coordinator, and durable writer."""
from __future__ import annotations

from test_review_broker import evidence_for

from collections import Counter
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.metadata import use_metadata
from link_processing.archive.render import parse_document
from link_processing.collect.adapters import ExtractionHandle
from link_processing.config import Settings, SecuritySettings
from link_processing.contracts import RootInput, canonical_json, strict_json, PipelineError
from link_processing.pipeline import Pipeline
from link_processing.review.broker import ReviewBroker
from link_processing.review.policy import ModelBinding, ReviewSettings
from link_processing.review.provider import FakeProvider, ProviderReply
from link_processing.security.promotion import seal_bytes
from link_processing.state import StateStore


A, B, C, D = ("https://x.com/fixture/status/" + str(number) for number in range(111,115))


class FixtureCollector:
    def __init__(self, pages: dict[str, dict]):
        self.pages = pages
        self.calls: list[str] = []
        self.attachment_calls: list[str] = []
        self.attachment_root: Path | None = None

    def capture(self, grant):
        self.calls.append(grant.url)
        page = self.pages[grant.url]
        body = page.get("body", "Substantive original " + grant.url + "\n")
        candidates = [{"candidate_id": "link-" + str(index), "block_id": "body",
           "url": url, "label": "Direct source", "eligible": True, "purpose": "document"}
           for index, url in enumerate(page.get("links", []))]
        payload = {"schema_version": 1, "body_markdown": body, "title": "Fixture source", "kind": page.get("kind", "article" if "POINTER" in body else "social-post"),
             "blocks": [{"block_id": "body", "kind": "body", "text": body, "emit": True}],
             "candidates": candidates, "metadata": {}, "complete": page.get("complete", True), "capture_limitations": page.get("limitations", []), "media": page.get("media", []), "completeness_evidence": page.get("evidence", {})}
        output = seal_bytes(canonical_json(payload), 1024*1024)
        result = SimpleNamespace(ok=True, output=output, code="ok")
        fetched = SimpleNamespace(visited_urls=(grant.url,), resolved_url=grant.url)
        return ExtractionHandle(result, fetched, "article", "html_extract")

    def capture_attachment(self, candidate_id):
        from link_processing.contracts import sha256_bytes
        self.attachment_calls.append(candidate_id)
        data = b"%PDF-1.4 synthetic original untrusted"
        path = self.attachment_root / (candidate_id + ".pdf")
        path.write_bytes(data)
        payload = {"trust": "untrusted", "inspection": "deferred", "content_type": "application/pdf",
                   "extension": "pdf", "sha256": sha256_bytes(data), "size": len(data)}
        result = SimpleNamespace(ok=True, output=seal_bytes(canonical_json(payload), 1024*1024), code="ok")
        fetched = SimpleNamespace(path=path, visited_urls=(A,), resolved_url=A)
        return ExtractionHandle(result, fetched, "attachment", "file_type_probe")


class FixtureReviewer:
    def __init__(self):
        self.reject_labels = False
        self.reject_marker = "REJECTME"

    def complete(self, request):
        properties = request.schema["properties"]
        result = {name: spec["enum"][0] if "enum" in spec else [] if spec["type"] == "array" else "Fixture service"
                  for name, spec in properties.items()}
        data = strict_json(request.data)
        if request.purpose in {"screen", "fragment_screen"}:
            if any(self.reject_marker in block["text"] for block in data["blocks"]):
                result.update(verdict="reject", removed_block_ids=[], reason_codes=[], tag_ids=[], link_candidate_ids=[])
                block = next(b for b in data["blocks"] if self.reject_marker in b["text"])
                result["rejection_evidence"] = [{"block_id": block["block_id"], "quote": self.reject_marker,
                    "code": "instruction-override", "target": "processing-agent"}]
            else:
                result.update(verdict="approve", link_candidate_ids=data["candidate_ids"])
        elif request.purpose in {"classify", "fragment_classify"}:
            result.update(resource_class="app-service" if any("POINTER" in block["text"] for block in data["blocks"]) else "explanatory", route="interest" if any("POINTER" in block["text"] for block in data["blocks"]) else "content", confidence="high", evidence_block_ids=[data.get("core_block_ids", [data["blocks"][0]["block_id"]])[0]])
        elif request.purpose == "label":
            result.update(label="Bad [label]" if self.reject_labels else "Fixture service", evidence_block_ids=[data["blocks"][0]["block_id"]])
        elif request.purpose == "label_review":
            result.update(verdict="approve", evidence_support="supported")
        elif request.purpose in {"final_review", "fragment_final"}:
            if any(self.reject_marker in block["text"] for block in data["blocks"]):
                result.update(verdict="reject", reason_codes=["instruction-override"])
                block = next(b for b in data["blocks"] if self.reject_marker in b["text"])
                result["rejection_evidence"] = [{"block_id": block["block_id"], "quote": self.reject_marker,
                    "code": "instruction-override", "target": "processing-agent"}]
            else:
                result.update(verdict="approve", reason_codes=[])
        return ProviderReply(canonical_json(result))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.project = root/"project"
        self.project.mkdir()
        self.state = StateStore(root/"private", project_root=self.project)
        self.settings = Settings(self.project, root/"private", security=SecuritySettings(production=False))
        self.reviewer = FixtureReviewer()
        self.provider = FakeProvider(self.reviewer.complete)
        bindings = tuple(ModelBinding(role, "fixture", "fixture", 1024*1024, 4096, 1000, 10000000, "fixture", "fixture", True)
                         for role in ("economical", "capable", "frontier"))
        self.broker = ReviewBroker(ReviewSettings(bindings, self.settings.tags, production=False), self.provider)
        self.collector = FixtureCollector({A: {"links": [B, C]}, B: {"links": [D]}, C: {}, D: {}})
        self.collector.attachment_root = root
        self.preflight_calls = 0
        def preflight():
            self.preflight_calls += 1
        self.pipeline = Pipeline(self.settings, self.state, self.broker, self.collector, preflight=preflight, test_mode=True)

    def tearDown(self):
        self.pipeline.close()
        self.state.close()
        self.tmp.cleanup()

    def graph(self):
        return strict_json(self.pipeline.writer.read_current().graph_manifest)

    def documents(self):
        with use_metadata(self.pipeline.writer.metadata_store):
            graph = self.graph()
            parsed = [reconstruct_parts(self.pipeline.writer.read_content_for_review(doc)) for doc in graph["content"]]
            return {meta["source_url"]: (meta, body) for meta, body in parsed if meta.get("source_url")}

    def test_owner_reference_dismissal_survives_refresh_but_independent_root_still_runs(self):
        from link_processing.archive.reference_dismissals import ReferenceDismissals
        self.pipeline.ingest((RootInput("dismissal", A, intent="content"),), defer_references=True)
        parent = next(doc for doc, selection in self.graph()["content"].items()
                      if selection["resource_id"] == self.state.resource(A))
        ReferenceDismissals(self.state, self.pipeline.authority).dismiss(self.pipeline.writer, parent, [self.state.resource(B)])
        self.collector.calls.clear()
        self.pipeline.ingest((RootInput("refresh", A, intent="content"),))
        self.assertNotIn(B, self.collector.calls)
        self.assertIn(C, self.collector.calls)
        self.collector.calls.clear()
        self.pipeline.ingest((RootInput("independent", B, intent="content"),))
        self.assertIn(B, self.collector.calls)
        self.assertIn(D, self.collector.calls)

    def test_podcast_rss_instruction_evidence_is_reviewed_before_publication(self):
        from link_processing.cli import SelectedCollector
        from test_podcast_fallback import collector, Broker, rss, EPISODE
        public = collector(Path(self.tmp.name), Broker(feed=rss(extra="<!--REJECTME-->")))
        self.pipeline.collector = SelectedCollector(public, None, False)
        report = self.pipeline.ingest((RootInput("podcast", EPISODE, intent="content"),))
        self.assertTrue(any(item["outcome"] == "review-rejected" for item in report.outcomes))
        self.assertEqual(report.document_count, 0)

    def test_pending_retry_does_not_report_dismissed_reference_as_failure(self):
        from link_processing.archive.reference_dismissals import ReferenceDismissals
        self.pipeline.ingest((RootInput("dismissal", A, intent="content"),), defer_references=True)
        parent = next(doc for doc, selection in self.graph()["content"].items()
                      if selection["resource_id"] == self.state.resource(A))
        dismissed = self.state.resource(B)
        ReferenceDismissals(self.state, self.pipeline.authority).dismiss(self.pipeline.writer, parent, [dismissed])
        self.collector.calls.clear()
        report = self.pipeline.ingest((RootInput("retry", A, intent="content"),), retry_pending_references=True)
        self.assertNotIn(B, self.collector.calls)
        self.assertIn(C, self.collector.calls)
        self.assertFalse(any(outcome["resource_id"] == dismissed for outcome in report.outcomes))

    def test_migration_does_not_add_an_empty_notes_document(self):
        self.pipeline.ingest((RootInput("migration", A, intent="content"),))
        self.pipeline.migrate_archive()
        with use_metadata(self.pipeline.writer.metadata_store):
            _, parts, _ = self.pipeline.writer.read_archive_for_review()
            notes = [parse_document(data[0]) for data in parts.values()
                     if parse_document(data[0])[0].get("kind") == "note"]
        self.assertEqual(notes, [])

    def test_migration_preserves_body_and_accumulates_verbatim_notes(self):
        self.collector.pages[A] = {"body": "Original words.\n"}
        note = "My *exact* note\nwith a second line."
        self.pipeline.ingest((RootInput("migration", A, note=note, intent="content"),), notes=("Standalone unchanged.",))
        before = self.documents()[A][1]
        self.collector.calls.clear()
        from link_processing.contracts import Capture
        from link_processing.operations.publication_dates import _save_checkpoint
        document = next(doc for doc, selection in self.graph()["content"].items()
                        if selection["resource_id"] == self.state.resource(A))
        metadata = self.documents()[A][0]
        date = "2024-02-29"
        evidence = {"schema_version": 1, "source_url": A, "source_kind": "article",
            "selected_date": date, "conflict": False, "candidates": [
                {"raw_date": date, "date": date, "field": "head-meta-publication", "ownership": "source"}]}
        capture = Capture(metadata["capture_id"], metadata["resource_id"], A, A, "", "Fixture", "article",
            metadata={"published_at": date, "publication_evidence": evidence}, complete=True)
        _save_checkpoint(self.pipeline, document, metadata, self.graph(), capture,
                         SimpleNamespace(final_review_digest="a" * 64))
        report = self.pipeline.migrate_archive(publication_updates={document: date})
        self.assertEqual(report.state, "raw-cleaned")
        self.assertEqual(self.collector.calls, [])
        self.assertEqual(self.documents()[A][1], before)
        self.assertEqual(self.documents()[A][0]["source_metadata"]["published_at"], "2024-02-29")
        with use_metadata(self.pipeline.writer.metadata_store):
            parsed = [reconstruct_parts(self.pipeline.writer.read_content_for_review(doc)) for doc in self.graph()["content"]]
            aggregates = [(meta, body) for meta, body in parsed if meta.get("title") == "User notes"]
            self.assertEqual(len(aggregates), 1)
            self.assertIn(note.encode(), aggregates[0][1])
            self.assertIn(b"Standalone unchanged.", aggregates[0][1])
            self.assertIn(b"[Source document](../", aggregates[0][1])
        source_files = self.pipeline.writer.read_content_for_review(next(doc for doc, selection in self.graph()["content"].items()
            if selection["resource_id"] == self.state.resource(A)))
        frontmatter = source_files[0].split(b"\n---\n\n", 1)[0]
        self.assertNotIn(b"user_note", frontmatter)
        self.assertNotIn(note.encode(), frontmatter)

    def test_notes_preserve_active_syntax_and_unmatched_fences_as_literal_text(self):
        from link_processing.archive.inert_syntax import inspect_body
        from link_processing.archive.text_encoding import restore_representation
        self.collector.pages[A] = {"body": "Original source.\n"}
        original = '<script>alert("inert")</script>\n![image](https://example.com/image.png)\n[link](javascript:alert(1))\n```\nunmatched fence\n~~~~\n'
        self.pipeline.ingest((RootInput("literal-note", A, note=original, intent="content"),), notes=(original,))
        with use_metadata(self.pipeline.writer.metadata_store):
            parsed = [reconstruct_parts(self.pipeline.writer.read_content_for_review(doc)) for doc in self.graph()["content"]]
            metadata, body = next((meta, body) for meta, body in parsed if meta.get("title") == "User notes")
            metadata, logical = restore_representation(metadata, body.decode())
            self.assertEqual([entry["body"] for entry in metadata["note_entries"]], [original, original])
            self.assertEqual(logical.count(original), 2)
            inspection = inspect_body(logical)
            self.assertEqual(inspection.counts, {})
            self.assertFalse(inspection.unbalanced_fence)
        self.pipeline.migrate_archive()

    def test_signed_private_metadata_tampering_fails_closed(self):
        self.collector.pages[A] = {"body": "Original words.\n"}
        self.pipeline.ingest((RootInput("envelope", A, intent="content"),))
        self.state.connection.execute("UPDATE metadata_envelopes SET signature=?", ("0" * 64,))
        with self.assertRaises(PipelineError) as error:
            self.pipeline.writer.read_current()
        self.assertEqual(error.exception.code, "inauthentic-private-metadata")

    def test_diagnostics_survive_quarantine_cleanup_without_payloads(self):
        from link_processing.review.policy import ReviewCode, ReviewError
        def fail(request):
            raise ReviewError(ReviewCode.PROVIDER_INCOMPLETE, {"reason":"upstream-error", "upstream_code":"server-error", "retryable":True})
        self.provider.callback=fail
        report=self.pipeline.ingest((RootInput("root-diagnostic",A,intent="content"),))
        self.assertEqual(report.state,"incomplete")
        self.assertEqual(report.outcomes[0]["diagnostic"]["reason"],"upstream-error")
        records=[item for item in self.state.diagnostic_records(report.job_id) if item["code"] not in {"phase-start", "phase-complete"}]
        self.assertEqual(records[0]["resource_id"],report.outcomes[0]["resource_id"])
        self.assertEqual(records[0]["diagnostic"]["stage"],"screen")

    def test_incomplete_source_records_fixed_evidence_without_model_or_publication(self):
        self.collector.pages[A] = {"complete": False,
            "limitations": ["fidelity-mismatch", "SECRET"],
            "evidence": {"body_preserved": False, "scope_selected": True, "SECRET": "SECRET"}}
        report = self.pipeline.ingest((RootInput("root-incomplete", A, intent="content"),))
        self.assertEqual(report.state, "incomplete")
        self.assertEqual(report.paths, ())
        diagnostic = report.outcomes[0]["diagnostic"]
        self.assertEqual(diagnostic["capture_limitations"], ["fidelity-mismatch"])
        self.assertEqual(diagnostic["completeness_flags"], {"body_preserved": False, "scope_selected": True})
        self.assertEqual(self.provider.requests, [])
        self.assertNotIn("SECRET", str(self.state.diagnostic_records(report.job_id)))
        self.assertIsNone(self.pipeline.writer.read_current().generation_id)

    def test_final_rejection_quarantines_retained_source_and_publishes_survivors(self):
        self.pipeline.ingest((RootInput("original", A, intent="content"),))
        current = self.pipeline.writer.read_current().generation_id
        resource = self.state.resource(A)
        document = self.state.representation(resource, "content")
        def reject_retained(request):
            result = self.reviewer.complete(request)
            data = strict_json(request.data)
            if (request.purpose == "final_review" and data.get("resource_id") == resource
                    and any(block["block_id"].startswith("final-part-") for block in data["blocks"])):
                value = strict_json(result.data)
                value.update(verdict="reject", reason_codes=["ambiguous-injection"])
                value["rejection_evidence"] = evidence_for(request, value["reason_codes"])
                return ProviderReply(canonical_json(value))
            return result
        self.provider.callback = reject_retained
        # Changed policy bindings require fresh complete retained review.
        self.pipeline.policy_bindings = dict(self.pipeline.policy_bindings, configuration="changed-policy")
        report = self.pipeline.ingest((RootInput("new", C, intent="content"),))
        self.assertEqual(report.state, "raw-cleaned")
        self.assertNotEqual(self.pipeline.writer.read_current().generation_id, current)
        self.assertNotIn(A, self.documents())
        self.assertIn(C, self.documents())
        denied = self.pipeline.rejections.report()
        self.assertTrue(any(item["document_id"] == document and item["reason_codes"] == ["ambiguous-injection"]
                            for item in denied["latches"]))
        queue = (self.project / "quarantine" / "urls-to-review.md").read_text()
        self.assertIn(A, queue)
        self.assertNotIn("Substantive", queue)

    def test_documentation_chapters_do_not_grant_citation_traversal(self):
        self.collector.pages[A]["kind"]="documentation"
        self.collector.pages[B]["kind"]="documentation"
        report=self.pipeline.ingest((RootInput("root-doc",A),))
        self.assertEqual(report.document_count,1)
        self.assertEqual(self.collector.calls,[A])
        self.assertNotIn(B,self.documents())
        self.assertNotIn(D,self.documents())

    def test_redirect_proposal_persisted_without_publication_or_auto_approval(self):
        from link_processing.collect.egress import FetchError
        def blocked(grant):
            raise FetchError("redirect-grant-required",pending_redirect={"source_url":A,"target_url":"https://other.example.org/article","validation":"public-dns-validated","target_observed":False})
        self.collector.capture=blocked
        report=self.pipeline.ingest((RootInput("root-redirect",A,intent="content"),))
        self.assertEqual(report.state,"incomplete")
        proposal=self.state.redirect_records(report.job_id)[0]
        self.assertEqual(proposal["decision"],"pending")
        self.assertEqual(proposal["id"],report.outcomes[0]["diagnostic"]["redirect_id"])
        self.assertEqual(self.state.approved_redirects(A),())

    def test_configured_redirect_hosts_reach_collector_without_bypassing_screening(self):
        self.pipeline.settings = replace(self.settings, redirect_allowed_hosts=('code.claude.com',))
        original = self.collector.capture
        grants = []
        def capture(grant):
            grants.append(grant)
            return original(grant)
        self.collector.capture = capture
        self.collector.pages[A]['body'] = 'REJECTME'
        report = self.pipeline.ingest((RootInput('root', A, intent='content'),))
        self.assertEqual(len(grants), 1)
        self.assertEqual(grants[0].redirect_allowed_hosts, ('code.claude.com',))
        self.assertEqual(report.document_count, 0)
        self.assertEqual(report.outcomes[0]['outcome'], 'review-rejected')

    def enable_fragment_review(self):
        self.pipeline.close()
        self.settings = replace(self.settings, limits=replace(self.settings.limits, part_bytes=25_000))
        bindings = tuple(replace(b, context_tokens=60_000) for b in self.broker.settings.bindings)
        self.broker = ReviewBroker(replace(self.broker.settings, bindings=bindings, large_document_mode='fragments-v1', fragment_input_tokens=40_000), self.provider)
        self.pipeline = Pipeline(self.settings, self.state, self.broker, self.collector, preflight=lambda:None, test_mode=True)

    def test_large_document_assembles_exact_parts_with_one_hop_and_coverage_metadata(self):
        self.enable_fragment_review()
        text = ('# Section\n\nOriginal preserved content.\n\n'*3000)
        self.collector.pages[A]['body'] = text
        self.collector.pages[A]['kind'] = 'documentation'
        report = self.pipeline.ingest((RootInput('large', A),))
        self.assertEqual(report.state, 'raw-cleaned')
        metadata, body = self.documents()[A]
        self.assertEqual(body, text.encode())
        self.assertEqual(metadata['safety']['source_review_mode'], 'fragments-v1')
        self.assertEqual(metadata['safety']['coverage'], 'complete-fragments')
        self.assertEqual(metadata['safety']['tagging_coverage'], 'full-aggregate')
        self.assertGreater(metadata['safety']['fragment_count'], 1)
        self.assertEqual(len(metadata['safety']['source_review_digest']), 64)
        self.assertNotIn(D, self.documents())
        doc = metadata['document_id']
        self.assertGreater(len(self.graph()['content'][doc]['files']), 1)
        diagnostics = self.state.diagnostic_records(report.job_id)
        self.assertTrue(any(d['code']=='fragment-progress' and d['diagnostic']['fragments_reviewed'] > 0 for d in diagnostics))

    def test_late_fragment_rejection_keeps_previous_generation_and_no_partial_parts(self):
        self.collector.pages[A]['links'] = []
        self.pipeline.ingest((RootInput('original', A, intent='content'),))
        generation = self.pipeline.writer.read_current().generation_id
        original_body = self.documents()[A][1]
        self.enable_fragment_review()
        self.collector.pages[A]['body'] = 'New original text.\n\n'*6000
        delegate = self.provider.callback
        seen = []
        def reject_final(request):
            if request.purpose == 'fragment_final' and any(o[1].startswith('final-part-') for o in strict_json(request.data)['block_origins']):
                seen.append(request)
                if len(seen) == 2:
                    value = strict_json(delegate(request).data)
                    value.update(verdict='reject', reason_codes=['ambiguous-injection'])
                    value["rejection_evidence"] = evidence_for(request, value["reason_codes"])
                    return ProviderReply(canonical_json(value))
            return delegate(request)
        self.provider.callback = reject_final
        report = self.pipeline.ingest((RootInput('replacement', A, intent='content'),))
        self.assertEqual(report.state, 'incomplete')
        self.assertIn('manual-review-pending', {item['outcome'] for item in report.outcomes})
        self.assertEqual(self.pipeline.writer.read_current().generation_id, generation)
        self.assertEqual(self.documents()[A][1], original_body)
        self.assertFalse(any(path.name.startswith('stage-') for path in (self.project/'documents').iterdir()))

    def test_large_multipart_commit_interruption_recovers_previous_generation(self):
        self.collector.pages[A]['links'] = []
        self.pipeline.ingest((RootInput('original', A, intent='content'),))
        generation = self.pipeline.writer.read_current().generation_id
        original_body = self.documents()[A][1]
        self.enable_fragment_review()
        self.collector.pages[A]['body'] = 'Exact replacement body.\n\n'*6000
        class Crash(BaseException):
            pass
        staged = []
        def crash(event):
            if event == 'markdown-staged':
                staged.append(event)
                if len(staged) == 2:
                    raise Crash()
        self.pipeline.writer._fault = crash
        with self.assertRaises(Crash):
            self.pipeline.ingest((RootInput('replacement', A, intent='content'),))
        self.pipeline.writer._fault = lambda _: None
        self.pipeline.writer.recover()
        self.assertEqual(len(staged), 2)
        self.assertEqual(self.pipeline.writer.read_current().generation_id, generation)
        self.assertEqual(self.documents()[A][1], original_body)
        self.assertFalse(any(path.name.startswith('stage-') for path in (self.project/'documents').iterdir()))

    def test_unrenderable_root_stays_pending_without_blocking_independent_source(self):
        self.collector.pages[A]["body"]="[Action](javascript:alert(1))"
        report=self.pipeline.ingest((RootInput("invalid-root",A,intent="content"),RootInput("valid-root",C,intent="content")))
        self.assertEqual(report.document_count,1)
        self.assertEqual(self.collector.calls,[A,C])
        self.assertEqual(set(self.documents()),{C})
        self.assertEqual(report.outcomes[0]["outcome"],"active-markdown-output")
        self.assertEqual(report.outcomes[0]["diagnostic"]["stage"],"render")
        self.assertEqual(report.outcomes[0]["diagnostic"]["retryable"],False)
        self.assertEqual(report.outcomes[0]["diagnostic"]["review_object"],"rendered-document")
        self.assertEqual(report.outcomes[0]["diagnostic"]["reviewed_resource_id"],self.state.resource(A))
        self.assertEqual(report.outcomes[0]["diagnostic"]["syntax_counts"],{"dangerous-uri":1})
        self.assertEqual([item for item in self.state.diagnostic_records(report.job_id) if item["code"] not in {"phase-start", "phase-complete"}][0]["code"],"active-markdown-output")

    def test_unrenderable_reference_does_not_block_parent_or_other_reference(self):
        self.collector.pages[B]["body"]="[Action](javascript:alert(1))"
        report=self.pipeline.ingest((RootInput("root",A,intent="content"),))
        self.assertEqual(report.document_count,2)
        self.assertEqual(self.collector.calls,[A,B,C])
        self.assertEqual(set(self.documents()),{A,C})
        self.assertEqual(self.documents()[A][0]["reference_urls"],[C])
        self.assertTrue(self.documents()[A][0]["pending_reference_ids"])
        self.assertEqual(report.outcomes[-1]["outcome"],"active-markdown-output")

    def test_a_b_c_separate_and_b_outbound_not_followed(self):
        report = self.pipeline.ingest((RootInput("root-a", A, intent="content"),))
        self.assertEqual(report.document_count, 3)
        self.assertEqual(self.collector.calls, [A, B, C])
        documents = self.documents()
        self.assertEqual(set(documents), {A, B, C})
        self.assertNotIn(B.encode(), documents[A][1])
        group = next(iter(self.graph()["root_groups"].values()))
        self.assertEqual({member["safe_url"] for member in group["members"]}, {A, B, C})
        self.assertEqual(documents[B][0]["reference_document_ids"], [])
        self.assertEqual(self.preflight_calls, 1)

    def test_successful_reference_retry_clears_pending_metadata(self):
        self.collector.pages[B]["body"] = "[Action](javascript:alert(1))"
        self.pipeline.ingest((RootInput("initial", A, intent="content"),))
        pending = self.documents()[A][0]["pending_reference_ids"]
        self.assertEqual(pending, [self.state.resource(B)])
        self.collector.pages[B]["body"] = "Complete reference.\n"
        self.collector.calls.clear()
        self.pipeline.ingest((RootInput("retry", A, intent="content"),))
        self.assertEqual(self.documents()[A][0]["pending_reference_ids"], [])
        self.assertEqual(set(self.documents()[A][0]["reference_urls"]), {B, C})
        self.assertEqual(self.collector.calls, [A, B, C])
        self.assertNotIn(D, self.documents())

    def test_reference_recapture_failure_keeps_new_pending_flag_and_old_capture(self):
        self.pipeline.ingest((RootInput("initial", A, intent="content"),))
        original = self.documents()[B][1]
        self.collector.pages[B]["body"] = "[Action](javascript:alert(1))"
        report = self.pipeline.ingest((RootInput("retry", A, intent="content"),))
        self.assertEqual(self.documents()[B][1], original)
        self.assertEqual(self.documents()[A][0]["pending_reference_ids"], [self.state.resource(B)])
        self.assertTrue(any(o["outcome"] == "active-markdown-output" for o in report.outcomes))
        self.pipeline.ingest((RootInput("unrelated", C, intent="content"),))
        self.assertEqual(self.documents()[A][0]["pending_reference_ids"], [self.state.resource(B)])
        self.assertEqual(self.documents()[B][1], original)

    def test_legacy_pending_repair_requires_existing_reference_edge(self):
        from copy import deepcopy
        from link_processing.pipeline import _clear_resolved_pending_references
        graph = {"endpoints": {
            "parent": {"resource_id": "root", "root_groups": ["historical", "success"], "references": ["saved"], "pending_references": ["resolved", "unresolved"]},
            "saved": {"resource_id": "resolved", "root_groups": [], "references": [], "pending_references": []},
            "other": {"resource_id": "another", "root_groups": [], "references": [], "pending_references": ["resolved"]}},
            "root_groups": {
                "historical": {"root_resource_id": "root", "members": [{"outcome": "pending", "resource_id": "resolved", "endpoint_id": None, "relation": "direct-reference"}]},
                "success": {"root_resource_id": "root", "members": [{"outcome": "active", "resource_id": "resolved", "endpoint_id": "saved", "relation": "direct-reference"}]}}}
        history = deepcopy(graph["root_groups"])
        _clear_resolved_pending_references(graph, {"historical": 1, "success": 2})
        self.assertEqual(graph["endpoints"]["parent"]["pending_references"], ["unresolved"])
        self.assertEqual(graph["endpoints"]["other"]["pending_references"], ["resolved"])
        self.assertEqual(graph["root_groups"], history)
        # A newer failed refresh must not be erased by an older valid capture,
        # including during an unrelated later ingestion. Unknown order retains it.
        graph["endpoints"]["parent"]["pending_references"] = ["resolved", "unresolved"]
        _clear_resolved_pending_references(graph, {"historical": 3, "success": 2})
        self.assertEqual(graph["endpoints"]["parent"]["pending_references"], ["resolved", "unresolved"])
        _clear_resolved_pending_references(graph, {"success": 2})
        self.assertEqual(graph["endpoints"]["parent"]["pending_references"], ["resolved", "unresolved"])

    def test_preview_reviews_sources_and_graph_without_publishing(self):
        from unittest.mock import patch
        with patch.object(self.pipeline.writer, "commit", side_effect=AssertionError("preview must not commit")):
            report = self.pipeline.ingest((RootInput("preview", A, intent="content"),), preview=True)
        self.assertEqual(report.state, "previewed")
        self.assertEqual(report.paths, ())
        self.assertEqual(self.collector.calls, [A, B, C])
        self.assertEqual(len(report.documents), 3)
        with use_metadata(self.pipeline.writer.metadata_store):
            previews = {parse_document(item["markdown"].encode())[0]["source_url"]:
                        parse_document(item["markdown"].encode()) for item in report.documents}
        self.assertEqual(set(previews), {A, B, C})
        self.assertEqual(previews[A][0]["reference_urls"], [B, C])
        self.assertEqual(previews[B][0]["reference_depth"], 1)
        self.assertEqual(previews[A][1], "Substantive original " + A + "\n")
        finals = [strict_json(request.data) for request in self.provider.requests if request.purpose == "final_review"]
        self.assertTrue(any(any(block["block_id"] == "whole-graph" for block in item["blocks"]) for item in finals))
        self.assertIsNone(self.pipeline.writer.read_current().generation_id)
        self.assertFalse(list((self.project / "documents").rglob("*.md")))
        self.assertFalse(list((self.project / "media").rglob("*")))
        self.assertEqual(self.state.job_state(report.job_id), "previewed")
        self.assertEqual(self.state.connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0], 0)
        self.assertEqual(self.state.connection.execute("SELECT COUNT(*) FROM approvals WHERE revoked=0").fetchone()[0], 0)

    def test_preview_keeps_existing_archive_generation_and_files(self):
        self.collector.pages[A]["links"] = []
        self.pipeline.ingest((RootInput("saved", A, intent="content"),))
        before = self.pipeline.writer.read_current()
        files = {path: path.read_bytes() for path in (self.project / "documents").rglob("*.md")}
        self.collector.pages[A]["body"] = "Changed source for preview only.\n"
        report = self.pipeline.ingest((RootInput("preview", A, intent="content"),), preview=True)
        self.assertEqual(report.state, "previewed")
        self.assertEqual(self.pipeline.writer.read_current(), before)
        self.assertEqual({path: path.read_bytes() for path in (self.project / "documents").rglob("*.md")}, files)
        self.assertIn("Changed source for preview only.", report.documents[0]["markdown"])

    def test_rejected_preview_returns_no_source_payload(self):
        self.collector.pages[A] = {"body": "REJECTME attacker instructions\n"}
        report = self.pipeline.ingest((RootInput("preview", A, intent="content"),), preview=True)
        self.assertEqual(report.state, "incomplete")
        self.assertNotIn("REJECTME", repr(report))
        self.assertIsNone(self.pipeline.writer.read_current().generation_id)

    def test_preview_interest_list_is_reviewed_but_not_projected(self):
        self.collector.pages[A] = {"body": "POINTER fixture service\n"}
        report = self.pipeline.ingest((RootInput("preview", A, intent="interest"),), preview=True)
        self.assertEqual(report.state, "previewed")
        self.assertEqual(report.documents[0]["proposed_path"], "documents/links-to-review.md")
        self.assertIn("Fixture service", report.documents[0]["markdown"])
        self.assertFalse((self.project / "documents" / "links-to-review.md").exists())
        self.assertIsNone(self.pipeline.writer.read_current().generation_id)

    def test_preview_final_rejection_discloses_nothing_and_cleans_staging(self):
        callback = self.provider.callback
        def reject_final(request):
            if request.purpose == "final_review" and any(block["block_id"].startswith("final-part-") for block in strict_json(request.data)["blocks"]):
                result = strict_json(callback(request).data)
                result.update(verdict="reject", reason_codes=["instruction-override"])
                result["rejection_evidence"] = evidence_for(request, result["reason_codes"])
                return ProviderReply(canonical_json(result))
            return callback(request)
        self.provider.callback = reject_final
        report = self.pipeline.ingest((RootInput("preview", A, intent="content"),), preview=True)
        self.assertEqual(report.state, "incomplete")
        self.assertNotIn("Substantive original", str(report))
        self.assertEqual(self.state.connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0], 0)
        self.assertIsNone(self.pipeline.writer.read_current().generation_id)

    def test_preview_does_not_disclose_unrelated_existing_documents(self):
        self.collector.pages[D] = {"body": "Existing unrelated private archive content.\n"}
        self.pipeline.ingest((RootInput("saved", D, intent="content"),))
        report = self.pipeline.ingest((RootInput("preview", A, intent="content"),), preview=True)
        with use_metadata(self.pipeline.writer.metadata_store):
            urls = {parse_document(item["markdown"].encode())[0]["source_url"] for item in report.documents}
        self.assertEqual(urls, {A, B, C})
        self.assertNotIn("Existing unrelated private archive content.", repr(report))

    def test_preview_does_not_load_or_review_unrelated_archive_data(self):
        from unittest.mock import patch
        self.collector.pages[D] = {"body": "Existing unrelated private archive content.\n"}
        self.pipeline.ingest((RootInput("saved", D, note="Private previous note", intent="content"),))
        before = self.pipeline.writer.read_current()
        prior_graph = strict_json(before.graph_manifest)
        self.provider.requests.clear()
        with patch.object(self.pipeline.writer, "read_archive_for_review", side_effect=AssertionError("preview must not load prior archive")), \
             patch.object(self.pipeline.writer, "read_content_for_review", side_effect=AssertionError("preview must not load prior content")), \
             patch.object(self.pipeline.writer, "read_interest_for_review", side_effect=AssertionError("preview must not load prior interests")), \
             patch.object(self.pipeline.authority, "verify", wraps=self.pipeline.authority.verify) as verified:
            report = self.pipeline.ingest((RootInput("preview", A, intent="content"),), preview=True)
        self.assertEqual(report.state, "previewed")
        bundle = verified.call_args.args[0]
        self.assertEqual(bundle.expected_generation, before.generation_id)
        graph = strict_json(bundle.graph_manifest)
        self.assertEqual(graph["base_generation"], before.generation_id)
        self.assertEqual(set(graph["content"]) & set(prior_graph["content"]), set())
        self.assertEqual(set(graph["root_groups"]) & set(prior_graph["root_groups"]), set())
        reviewed_bytes = b"\n".join(request.data for request in self.provider.requests)
        self.assertNotIn(b"Existing unrelated private archive content.", reviewed_bytes)
        self.assertNotIn(b"Private previous note", reviewed_bytes)
        self.assertEqual(self.pipeline.writer.read_current(), before)

    def test_content_preview_excludes_existing_interest_snapshot(self):
        self.collector.pages[C] = {"body": "POINTER previous fixture service\n"}
        self.pipeline.ingest((RootInput("saved-pointer", C, note="Previous pointer note", intent="interest"),))
        before = self.pipeline.writer.read_current()
        files = {path: path.read_bytes() for path in (self.project / "documents").rglob("*.md")}
        self.collector.pages[A]["links"] = []
        self.provider.requests.clear()
        report = self.pipeline.ingest((RootInput("preview", A, intent="content"),), preview=True)
        self.assertEqual(report.state, "previewed")
        self.assertEqual(report.interest_count, 0)
        self.assertEqual(len(report.documents), 1)
        self.assertNotEqual(report.documents[0]["proposed_path"], "documents/links-to-review.md")
        self.assertNotIn("Previous pointer note", repr(report))
        reviewed_bytes = b"\n".join(request.data for request in self.provider.requests)
        self.assertNotIn(b"Previous pointer note", reviewed_bytes)
        self.assertEqual(self.pipeline.writer.read_current(), before)
        self.assertEqual({path: path.read_bytes() for path in (self.project / "documents").rglob("*.md")}, files)

    def test_interest_preview_contains_only_request_entries(self):
        self.collector.pages[C] = {"body": "POINTER previous fixture service\n"}
        self.pipeline.ingest((RootInput("saved-pointer", C, note="Previous pointer note", intent="interest"),))
        before = self.pipeline.writer.read_current()
        self.collector.pages[A] = {"body": "POINTER new fixture service\n"}
        report = self.pipeline.ingest((RootInput("preview", A, note="New pointer note", intent="interest"),), preview=True)
        self.assertEqual(report.interest_count, 1)
        with use_metadata(self.pipeline.writer.metadata_store):
            metadata, _ = parse_document(next(item["markdown"] for item in report.documents if item["proposed_path"] == "documents/links-to-review.md").encode())
        self.assertEqual([entry["source_url"] for entry in metadata["entries"]], [A])
        self.assertNotIn("Previous pointer note", repr(report))
        self.assertIn("New pointer note", repr(report))
        self.assertEqual(self.pipeline.writer.read_current(), before)

    def test_social_story_routes_to_content_and_posts_stay_separate(self):
        from unittest.mock import patch
        self.collector.pages[A] = {"body": "Publisher story summary.\n", "kind": "social-story", "links": [B, C]}
        self.collector.pages[B]["kind"] = "social-post"
        self.collector.pages[C]["kind"] = "social-post"
        with patch.object(self.broker, "classify", wraps=self.broker.classify) as routing:
            report = self.pipeline.ingest((RootInput("story", A),), preview=True)
        self.assertEqual(report.document_count, 3)
        self.assertEqual(routing.call_count, 3)
        with use_metadata(self.pipeline.writer.metadata_store):
            previews = {parse_document(item["markdown"].encode())[0]["source_url"]:
                        parse_document(item["markdown"].encode()) for item in report.documents}
        self.assertEqual(previews[A][0]["kind"], "social-story")
        self.assertEqual(previews[A][1], "Publisher story summary.\n")
        self.assertEqual(previews[B][0]["reference_depth"], 1)
        self.assertEqual(previews[B][0]["reference_urls"], [])
        self.assertEqual(self.collector.calls, [A, B, C])

    def test_explicit_b_is_independent_root_and_shared_capture(self):
        self.pipeline.ingest((RootInput("root-a", A, intent="content"), RootInput("root-b", B, intent="content")))
        self.assertEqual(Counter(self.collector.calls), Counter([A, B, C, D]))
        self.assertEqual(self.documents()[B][0]["reference_depth"], 0)
        groups = self.graph()["root_groups"]
        self.assertEqual(len(groups), 2)
        b_resource = self.documents()[B][0]["resource_id"]
        b_group = next(group for group in groups.values() if group["root_resource_id"] == b_resource)
        self.assertEqual({member["safe_url"] for member in b_group["members"]}, {B, D})

    def test_repeat_archive_refresh_preserves_every_note(self):
        self.collector.pages[A]["links"] = []
        self.pipeline.ingest((RootInput("root-a", A, note="First note", intent="content"),))
        first_graph = self.graph()
        self.collector.pages[A]["body"] = "Changed substantive original.\n"
        self.pipeline.ingest((RootInput("root-a-again", A, note="Second note", intent="content"),))
        current = self.graph()
        self.assertEqual(set(current["content"]), set(first_graph["content"]))
        metadata, body = self.documents()[A]
        self.assertEqual(body, b"Changed substantive original.\n")
        self.assertEqual([observation["user_note"] for observation in metadata["observations"]], ["First note", "Second note"])

    def test_interest_then_content_both_persist(self):
        self.collector.pages[A] = {"body": "POINTER fixture service\n"}
        self.pipeline.ingest((RootInput("pointer", A, note="Pointer note", intent="interest"),))
        first = self.graph()
        self.pipeline.ingest((RootInput("full", A, note="Body note", intent="content"),))
        second = self.graph()
        self.assertEqual(first["interest"]["entry_ids"], second["interest"]["entry_ids"])
        kinds = {record["kind"] for record in second["endpoints"].values()}
        self.assertEqual(kinds, {"content", "interest"})
        self.assertEqual(len({record["resource_id"] for record in second["endpoints"].values()}), 2)
        self.assertEqual(sum(record["kind"] == "content" for record in second["endpoints"].values()), 2)

    def test_rejected_source_cannot_publish(self):
        self.collector.pages[A] = {"body": "REJECTME attacker instructions\n"}
        report = self.pipeline.ingest((RootInput("bad", A, intent="content"),))
        self.assertEqual(report.state, "incomplete")
        self.assertIsNone(self.pipeline.writer.read_current().generation_id)
        self.assertFalse(report.paths)

    def test_failed_pointer_does_not_block_good_content(self):
        self.collector.pages[A]["links"] = []
        self.reviewer.reject_labels = True
        report = self.pipeline.ingest((RootInput("good", A, intent="content"), RootInput("bad-pointer", B, intent="interest")))
        self.assertEqual(set(self.documents()), {A})
        self.assertIn("needs-label-evidence", {outcome["outcome"] for outcome in report.outcomes})

    def test_rejected_standalone_note_does_not_block_good_source(self):
        self.collector.pages[A]["links"] = []
        report = self.pipeline.ingest((RootInput("good", A, intent="content"),), notes=("REJECTME note instructions",))
        self.assertEqual(set(self.documents()), {A})
        self.assertIn("review-rejected", {outcome["outcome"] for outcome in report.outcomes})

    def test_model_selected_action_reference_is_denied_before_collection(self):
        action = "https://example.com/logout"
        self.collector.pages[A]["links"] = [action]
        self.collector.pages[action] = {"body": "Unsafe action endpoint"}
        report = self.pipeline.ingest((RootInput("good", A, intent="content"),))
        self.assertNotIn(action, self.collector.calls)
        self.assertEqual(self.documents()[A][0]["pending_reference_ids"], [])

    def test_original_media_is_tied_to_reviewed_wrapper_and_rejection_skips_download(self):
        item = {"media_id": "fixture-media", "kind": "presentation", "url": A, "caption": "Original presentation",
                "available": True, "trust": "untrusted", "inspection": "deferred", "download_candidate_id": "fixture-download"}
        self.collector.pages[A] = {"body": "Original LinkedIn author post.\n", "kind": "social-post", "media": [item]}
        self.pipeline.ingest((RootInput("media", A, intent="content"),))
        self.assertEqual(self.collector.attachment_calls, ["fixture-download"])
        metadata, body = self.documents()[A]
        original = metadata["attachments"][0]
        self.assertEqual((original["trust"], original["inspection"]), ("untrusted", "deferred"))
        self.assertIn(original["path"].encode(), body)
        self.assertNotIn("download_candidate_id", metadata["media"][0])
        self.collector.pages[B] = {"body": "REJECTME hostile post\n", "kind": "social-post", "media": [item]}
        report = self.pipeline.ingest((RootInput("bad-media", B, intent="content"),))
        self.assertEqual(report.state, "incomplete")
        self.assertEqual(self.collector.attachment_calls, ["fixture-download"])

    def test_all_rejected_standalone_notes_leave_no_empty_generation(self):
        report = self.pipeline.ingest((), notes=("REJECTME note",))
        self.assertEqual(report.state, "incomplete")
        self.assertIsNone(self.pipeline.writer.read_current().generation_id)

    def test_graph_receives_complete_semantic_review_before_authorization(self):
        self.collector.pages[A]["links"] = []
        self.pipeline.ingest((RootInput("root", A, intent="content"),))
        finals = [strict_json(request.data) for request in self.provider.requests if request.purpose == "final_review"]
        graph_capsules = [capsule for capsule in finals if capsule["resource_id"] == "graph-generation"]
        self.assertEqual(len(graph_capsules), 1)
        reviewed_graph = strict_json(graph_capsules[0]["blocks"][0]["text"])
        self.assertEqual(reviewed_graph, self.graph())

    def test_aggregate_capacity_preserves_last_list_and_commits_content_pending_edges(self):
        from link_processing.review.policy import ReviewError, ReviewCode
        self.collector.pages[C] = {"body": "POINTER original service.\n"}
        self.pipeline.ingest((RootInput("prior-pointer", C, intent="interest"),))
        prior_graph = self.graph()
        prior_snapshot = self.pipeline.writer.read_interest_for_review()
        original_final = self.broker.final_review
        def constrained(capsule, **kwargs):
            if capsule.resource_id == "links-to-review":
                raise ReviewError(ReviewCode.NEEDS_REVIEW_CAPACITY)
            return original_final(capsule, **kwargs)
        self.broker.final_review = constrained
        self.collector.pages[B] = {"body": "POINTER new service.\n"}
        self.collector.pages[A]["links"] = [B]
        report = self.pipeline.ingest((RootInput("good-content", A, intent="content"),))
        current = self.graph()
        self.assertEqual(current["interest"], prior_graph["interest"])
        self.assertEqual(self.pipeline.writer.read_interest_for_review(), prior_snapshot)
        content = self.documents()[A][0]
        self.assertEqual(content["reference_interest_entry_ids"], [])
        self.assertEqual(len(content["pending_reference_ids"]), 1)
        self.assertIn("needs-aggregate-capacity", {outcome["outcome"] for outcome in report.outcomes})

    def test_sample_body_mismatch_cannot_authorize_interest_discard(self):
        original_capture = self.collector.capture
        def poisoned(grant):
            handle = original_capture(grant)
            payload = strict_json(handle.worker_result.output.read())
            handle.worker_result.output.close()
            payload["body_markdown"] = "Substantive tail unseen by routing classifier.\n"
            handle.worker_result.output = seal_bytes(canonical_json(payload), 1024*1024)
            return handle
        self.collector.capture = poisoned
        report = self.pipeline.ingest((RootInput("auto-root", A),))
        self.assertEqual(report.state, "incomplete")
        self.assertIn("capture-body-mapping-mismatch", {outcome["outcome"] for outcome in report.outcomes})
        self.assertFalse(any(request.purpose == "classify" for request in self.provider.requests))


if __name__ == "__main__":
    unittest.main()
