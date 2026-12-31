"""Installed supervisor: bounded data flow, one-hop grants, terminal publication.

Source strings stay inside this program and the tool-free inference boundary.
CLI results contain operational IDs, paths and enum outcomes only, except an
explicit preview which returns exact reviewed output without publishing it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
import shutil
import time

from .archive import ApprovalAuthority, ArchiveWriter, ObjectStore, filename
from .archive.fidelity import reconstruct_parts, verify_fidelity
from .archive.interests import prepare_snapshot
from .archive.provenance import metadata_relations
from .archive.relations import validate_graph
from .archive.rejections import RejectionLedger
from .archive.reference_receipts import CandidateReceipts
from .archive.quarantine import plan_quarantine, authorize_quarantine
from .archive.composition import detach_endpoints, authorize_batch_quarantine
from .archive.manual_review import ManualReviewQueue
from .archive.metadata import metadata_context
from .archive.notes import NOTES_RESOURCE, collect_notes, render_notes, append_note
from .collect.publication_dates import normalize_publication_date
from .archive.render import parse_document, render_document, render_parts, validate_inert_markdown
from .archive.text_encoding import restore_representation
from .collect.adapters import ExtractionHandle
from .collect.egress import ReadGrant
from .collect.url_policy import canonical_url, parse_url
from .config import Settings
from .contracts import (AuthorizedBundle, AuthorizedFile, Block, Capture,
                        LinkCandidate, PipelineError, RootInput, canonical_json,
                        sha256_bytes, strict_json)
from .review.broker import ReviewBroker
from .review.capsules import from_capture, make_capsule, redact
from .review.policy import POLICY_VERSION, TRANSFORM_VERSION
from .state import StateStore, new_id
from .diagnostics import capture_evidence_diagnostic, error_diagnostic


@dataclass(frozen=True)
class IngestReport:
    job_id: str
    state: str
    paths: tuple[str, ...]
    outcomes: tuple[dict, ...]
    document_count: int = 0
    interest_count: int = 0


@dataclass(frozen=True)
class PreviewReport:
    job_id: str
    state: str
    paths: tuple[str, ...]
    outcomes: tuple[dict, ...]
    documents: tuple[dict, ...]
    attachments: tuple[dict, ...]
    document_count: int = 0
    interest_count: int = 0


def bounded_code(error: Exception) -> str:
    code = str(getattr(error, "code", "operational-failed"))
    return PipelineError(code).code


def decode_worker(result, *, maximum: int) -> dict:
    if not result.ok or result.output is None:
        raise PipelineError(str(result.code), getattr(result, "diagnostic", None))
    try:
        value = strict_json(result.output.read(), max_bytes=maximum)
    finally:
        result.output.close()
    if not isinstance(value, dict):
        raise PipelineError("invalid-worker-output")
    return value


def capture_from_handle(handle: ExtractionHandle, resource: str, source: str,
                        *, maximum: int) -> tuple[Capture, bytes | None, str | None]:
    value = decode_worker(handle.worker_result, maximum=maximum)
    fetched = handle.fetch_result
    handle_visits = getattr(handle, "visited_urls", ())
    handle_roles = getattr(handle, "visit_roles", ())
    if handle_roles and (len(handle_roles) != len(handle_visits) or any(role not in {"original", "redirect", "same-document-page", "thread", "quote", "transcript", "attachment"} for role in handle_roles)):
        raise PipelineError("invalid-visit-role")
    redirect_targets = {destination for _, destination in getattr(fetched, "redirect_edges", ())}
    if fetched is None:
        redirect_targets.update(handle_visits[1:])
    visit_urls = () if handle.adapter == "manual-file" else handle_visits or (fetched.visited_urls if fetched else (source,))
    visits = tuple({"event_id": new_id(), "resource_id": resource,
                    "role": handle_roles[i] if handle_roles else "original" if i == 0 else "redirect" if url in redirect_targets else "same-document-page", "outcome": "visited",
                    "url": url, "redacted": False}
                   for i, url in enumerate(visit_urls))
    resolved = fetched.resolved_url if fetched else getattr(handle, "resolved_url", None) or source
    if handle.adapter == "attachment":
        if fetched is None or value.get("trust") != "untrusted" or value.get("inspection") != "deferred":
            raise PipelineError("invalid-attachment-wrapper")
        data = fetched.path.read_bytes()
        if sha256_bytes(data) != value.get("sha256") or len(data) != value.get("size"):
            raise PipelineError("attachment-fidelity-mismatch")
        wrapper = {k: value[k] for k in ("content_type", "extension", "sha256", "size", "trust", "inspection")}
        if "extracted_document" in value:
            wrapper["extracted_document"] = value["extracted_document"]
        if "extracted_image" in value:
            wrapper["extracted_image"] = value["extracted_image"]
        if "extraction_limitation" in value:
            wrapper["extraction_limitation"] = value["extraction_limitation"]
        body = ""
        limitations = []
        extraction = wrapper.get("extracted_document")
        if extraction:
            from .collect.scope import _caption_fence
            for page_number, page_text in enumerate(extraction["pages"], 1):
                body += f"\nDocument page {page_number}\n\n" + _caption_fence(page_text) + "\n"
            limitations.append(extraction["limitation"])
            if any(not page.strip() for page in extraction["pages"]):
                limitations.append("document-pages-without-text")
        elif wrapper.get("extraction_limitation"):
            limitations.append(wrapper["extraction_limitation"])
        image=wrapper.get("extracted_image")
        if image:
            from .collect.scope import _caption_fence
            body += "\nImage text (OCR)\n\n" + _caption_fence(image["text"]) + "\n"
            limitations.append(image["limitation"])
            if not image["text"].strip():limitations.append("image-text-unavailable")
            if wrapper["content_type"]=="image/gif":limitations.append("image-first-frame-only")
        return Capture(new_id(), resource, source, resolved, body, "Source document", "attachment",
                       metadata={"attachment": wrapper}, complete=True,
                       capture_limitations=tuple(limitations), visited_urls=visits), data, value["extension"]
    required = ("body_markdown", "title", "kind", "blocks", "candidates", "metadata", "complete", "capture_limitations")
    if any(k not in value for k in required) or type(value["complete"]) is not bool:
        raise PipelineError("invalid-capture-shape")
    if any(not isinstance(value[k], str) for k in ("body_markdown", "title", "kind")):
        raise PipelineError("invalid-capture-shape")
    blocks = []
    known = {"paragraph", "heading", "code", "quote", "caption", "metadata", "url", "comment", "hidden", "note", "label", "body", "markup"}
    for b in value["blocks"]:
        if not isinstance(b, dict) or not isinstance(b.get("text"), str) or type(b.get("emit", False)) is not bool:
            raise PipelineError("invalid-capture-block")
        kind = b["kind"] if b["kind"] in known else "metadata"
        blocks.append(Block(b["block_id"], kind, b["text"], b.get("source_item_id"), b.get("emit", False)))
    # The extractor emits one exact body block. Route/fidelity review must not
    # inspect an unrelated sample while an unseen body is later discarded.
    body_blocks = [block for block in blocks if block.emit and block.kind == "body"]
    if not body_blocks and not value["body_markdown"] and value["complete"] is False:
        detail = capture_evidence_diagnostic(value["capture_limitations"], value.get("completeness_evidence", {}))
        if "transcript-unavailable" in detail.get("capture_limitations", []):
            # An adapter with no transcript deliberately emits no body. Keep
            # that bounded availability failure, without accepting an unseen
            # nonempty body or treating this as a completed capture.
            raise PipelineError("incomplete-capture", detail)
    if len(body_blocks) != 1 or body_blocks[0].text != value["body_markdown"]:
        raise PipelineError("capture-body-mapping-mismatch")
    candidates = []
    for c in value["candidates"]:
        if c.get("url") is None or c.get("eligible") is not True:
            continue
        try:
            url = canonical_url(c["url"])
        except Exception:
            continue
        candidates.append(LinkCandidate(c["candidate_id"], url, c["block_id"], c.get("label", ""), True, c.get("purpose", "document"), c.get("context", "")))
    metadata = dict(value["metadata"], completeness_evidence=value.get("completeness_evidence", {}))
    return Capture(new_id(), resource, source, resolved, value["body_markdown"], value["title"], value["kind"],
                   tuple(blocks), tuple(candidates), metadata, tuple(value.get("media", [])), value["complete"],
                   tuple(value["capture_limitations"]), visits), None, None


def _clear_resolved_pending_references(graph: dict, root_group_order: dict[str, int]) -> None:
    """Repair old pending flags backed by authenticated active reference edges.

    Historical root-group observations remain intact. Run before this job's
    collection so fresh capture or aggregate failures can add pending flags again.
    This changes bookkeeping only and never grants a new traversal.
    """
    for endpoint in graph["endpoints"].values():
        resolved = {graph["endpoints"][other]["resource_id"]
                    for other in endpoint["references"]}
        observations = {}
        unknown_order = set()
        for group_id in endpoint["root_groups"]:
            group = graph["root_groups"][group_id]
            if group["root_resource_id"] != endpoint["resource_id"]:
                continue
            order = root_group_order.get(group_id)
            for member in group["members"]:
                if member["relation"] != "direct-reference":
                    continue
                resource = member["resource_id"]
                if order is None:
                    unknown_order.add(resource)
                elif resource not in observations or order > observations[resource][0]:
                    observations[resource] = (order, member)
        confirmed = {resource for resource, (_, member) in observations.items()
                     if member["outcome"] == "active" and member["endpoint_id"] in endpoint["references"]}
        cleared = (resolved & confirmed) - unknown_order
        endpoint["pending_references"] = [resource for resource in endpoint["pending_references"]
                                          if resource not in cleared]


class Pipeline:
    def __init__(self, settings: Settings, state: StateStore, broker: ReviewBroker,
                 collector, *, preflight: Callable[[], None], test_mode: bool = False,
                 quarantine_dir: Path | None = None):
        if not test_mode and (broker.provider.test_only or not broker.settings.production):
            raise PipelineError("test-provider-forbidden")
        self.settings, self.state, self.broker = settings, state, broker
        self.collector, self.preflight, self.test_mode = collector, preflight, test_mode
        self.quarantine_dir = quarantine_dir
        if quarantine_dir is not None and (quarantine_dir.parent != state._path / "quarantine" or quarantine_dir.is_symlink()):
            raise PipelineError("invalid-job-quarantine")
        self.policy_bindings = dict(settings.bindings, review=POLICY_VERSION, transform=TRANSFORM_VERSION,
             reviewer=broker.binding_hash("capable"), classifier=broker.binding_hash("economical"), renderer="native-flat-yaml-markdown-v4-private-metadata",
             reference_policy=settings.reference_policy.digest)
        if settings.security.runtime_manifest is not None:
            self.policy_bindings["parser_runtime_sha256"] = sha256_bytes(settings.security.runtime_manifest.read_bytes())
        self.objects = ObjectStore(state)
        self.authority = ApprovalAuthority(state, test_mode=test_mode)
        self.rejections = RejectionLedger(state, self.authority)
        self.candidate_receipts = CandidateReceipts(state, self.authority, settings.reference_policy)
        self.writer = ArchiveWriter(state, settings.project_root / "documents", settings.project_root / "media",
                                    authority=self.authority, object_store=self.objects, test_mode=test_mode)

    def close(self) -> None:
        self.writer.close()
        self.objects.close()

    @metadata_context
    def quarantine_document(self, document_id: str, *, job_id: str | None = None,
                            expected_generation: str | None = None) -> dict:
        """Owner-selected removal; no source recollection or rejected-body retry."""
        self.preflight()
        job = job_id or self.state.allocate_job()
        if self.state.job_state(job) != "allocated":
            raise PipelineError("invalid-job-handoff")
        objects = []
        previous_progress = self.broker.progress_callback
        self.broker.progress_callback = lambda resource, detail: self.state.record_diagnostic(job, resource, "fragment-progress", detail)
        with self.state.job_lock(job):
            try:
                self.state.advance(job, "preflight-ok")
                self.state.advance(job, "input-normalized")
                base = self.writer.read_base()
                if not base.graph_manifest:
                    raise PipelineError("quarantine-requires-current-generation")
                if expected_generation is None and not self.test_mode:
                    raise PipelineError("quarantine-preview-binding-required")
                if expected_generation is not None and expected_generation != base.generation_id:
                    raise PipelineError("stale-quarantine-preview")
                base_graph = strict_json(base.graph_manifest)
                self.rejections.import_legacy_current(self.writer)
                plan = plan_quarantine(base_graph, document_id, generation_id=new_id())
                graph = plan.graph
                self.rejections.assert_update_allowed(graph)
                bundle_id = new_id()
                self.state.advance(job, "collecting")
                # Reconstruct only survivors for inference. The authenticated
                # reader still verifies historical target hashes internally.
                records = {}
                for doc in graph["content"]:
                    metadata, body = reconstruct_parts(self.writer.read_content_for_review(doc))
                    records[doc] = restore_representation(metadata, body.decode("utf-8"))
                interest_records = {}
                snapshot_bytes = self.writer.read_interest_for_review()
                if snapshot_bytes:
                    metadata, body = parse_document(snapshot_bytes)
                    metadata, _ = restore_representation(metadata, body)
                    interest_records = {entry["entry_id"]: entry for entry in metadata["entries"]}
                for stage in ("captured", "parsed", "route-pending", "route-resolved", "review-pending", "reviewed", "rendered-logical"):
                    self.state.advance(job, stage)
                files, review_digests = [], []
                snapshot = aggregate_digest = None
                if interest_records and (plan.affected_interest or not self.writer.selection_policy_matches(base_graph["interest"], self.policy_bindings)):
                    for entry_id, entry in interest_records.items():
                        entry.update(metadata_relations(graph, entry_id))
                        for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                            entry[field] = [records[other][0].get("source_url") if other in records else interest_records[other]["source_url"] for other in graph["endpoints"][entry_id][relation]]
                    proposal = prepare_snapshot(tuple(interest_records.values()), revision_id=new_id(), base_revision=base.interest_revision,
                                                generation_id=graph["generation_id"], max_bytes=self.settings.security.max_output_bytes,
                                                manual_followups=parse_document(snapshot_bytes)[0].get("manual_followups", []))
                    validate_inert_markdown(proposal.snapshot)
                    decision = self.broker.final_review(make_capsule("links-to-review", (Block("whole-interest-list", "markup", proposal.snapshot.decode()),)), representation="interest-list")
                    review_digests.append(decision.review_digest)
                    snapshot, aggregate_digest = proposal.snapshot, proposal.sha256
                    graph["interest"] = {"revision_id": proposal.revision_id, "commit_id": bundle_id, "snapshot_sha256": proposal.sha256, "entry_ids": list(proposal.entry_ids)}
                for doc, (metadata, body) in records.items():
                    if doc not in plan.affected_document_ids and self.writer.selection_policy_matches(base_graph["content"][doc], self.policy_bindings):
                        continue
                    metadata = dict(metadata, revision_id=new_id(), generation_id=graph["generation_id"])
                    metadata.update(metadata_relations(graph, doc))
                    for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                        metadata[field] = [records[other][0].get("source_url") if other in records else interest_records[other]["source_url"] for other in graph["endpoints"][doc][relation]]
                    parts = render_parts(metadata, body, max_bytes=self.settings.limits.part_bytes)
                    if len(parts) > self.settings.limits.max_parts:
                        raise PipelineError("part-limit")
                    digest = verify_fidelity(parts, body.encode(), metadata)
                    for part in parts:
                        validate_inert_markdown(part)
                    final = make_capsule(metadata["resource_id"], tuple(Block(f"final-part-{i}", "markup", part.decode()) for i, part in enumerate(parts)))
                    try:
                        decision = self.broker.review_document(final, representation="retained-document")
                    except Exception as error:
                        raise PipelineError(bounded_code(error), dict(error_diagnostic(error), reviewed_document_id=doc)) from None
                    review_digests.append(decision.review_digest)
                    selected_files = []
                    for i, part in enumerate(parts, 1):
                        obj = self.objects.put(part, role="markdown", policy_bindings=self.policy_bindings, job_id=job)
                        objects.append(obj)
                        file = AuthorizedFile("markdown", obj.path, obj.sha256, obj.size, doc, metadata["capture_id"], metadata["kind"], part=i)
                        files.append(file)
                        selected_files.append({"name": filename(file), "sha256": obj.sha256})
                    graph["content"][doc] = {"commit_id": bundle_id, "revision_id": metadata["revision_id"], "resource_id": metadata["resource_id"], "files": selected_files, "body_sha256": digest}
                validate_graph(canonical_json(graph))
                self.rejections.assert_update_allowed(graph)
                decision = self.broker.final_review(make_capsule("graph-generation", (Block("whole-graph", "metadata", canonical_json(graph).decode()),)), representation="relationship-graph")
                review_digests.append(decision.review_digest)
                bundle = AuthorizedBundle(bundle_id, base.generation_id, self.policy_bindings, tuple(files), canonical_json(graph), snapshot, base.interest_revision, aggregate_digest)
                self.state.advance(job, "final-semantic-review")
                self.state.advance(job, "output-constructed")
                approval = self.authority.authorize(bundle, final_review_digest=sha256_bytes(canonical_json(review_digests)), full_list_review_digest=aggregate_digest, test_only=self.test_mode)
                permit = authorize_quarantine(self.authority, bundle, approval, base_graph, document_id)
                for stage in ("bundle-authorized", "ready", "committing"):
                    self.state.advance(job, stage)
                receipt = self.writer.commit(bundle, approval, quarantine_permit=permit)
                self.state.advance(job, "committed")
                self.state.advance(job, "raw-cleaned")
                return {"job_id": job, "state": "raw-cleaned", "generation_id": receipt.generation_id, **plan.preview()}
            except KeyboardInterrupt:
                self.state.advance(job, "cancelled", reason="cancelled")
                raise
            except Exception as error:
                self.rejections.record(job, error)
                code = bounded_code(error)
                self.state.advance(job, "review-rejected" if code == "review-rejected" else "operational-failed", reason=code)
                self.state.record_diagnostic(job, None, code, error_diagnostic(error))
                raise PipelineError(code, error_diagnostic(error)) from None
            finally:
                self.broker.progress_callback = previous_progress
                self.objects.discard(tuple(objects))

    def repair_references(self, parent_document_id: str, *, target_resource_ids: tuple[str, ...] = (),
                          intent: str = "auto", job_id: str | None = None) -> IngestReport:
        """Repair historical approved direct candidates without reading the parent."""
        if intent not in {"auto", "content"}:
            raise PipelineError("invalid-repair-intent")
        return self.ingest((), job_id=job_id, _repair=(parent_document_id, target_resource_ids, intent))

    def migrate_archive(self, *, publication_updates: dict[str, str] | None = None,
                        job_id: str | None = None) -> IngestReport:
        """Activate exact-body native metadata using independently reviewed wrappers."""
        from .operations.metadata_migration import migrate_metadata
        result = migrate_metadata(self, publication_updates=publication_updates, job_id=job_id)
        return IngestReport(result["job_id"], result["state"], tuple(result["paths"]),
                            tuple(result["outcomes"]), result["document_count"], result["interest_count"])

    @metadata_context
    def ingest(self, roots: tuple[RootInput, ...], *, notes: tuple[str, ...] = (), job_id: str | None = None,
               preview: bool = False, organization_scope: str | None = None, retry_pending_references: bool = False, defer_references: bool = False,
               _repair: tuple[str, tuple[str, ...], str] | None = None,
               _migrate: bool = False, _publication_updates: dict[str, str] | None = None) -> IngestReport | PreviewReport:
        self.preflight()  # Every invocation, before even source/bookmark access.
        if type(defer_references) is not bool or (defer_references and (_repair or retry_pending_references)):
            raise PipelineError("invalid-defer-mode")
        if _repair and (roots or notes or preview or retry_pending_references):
            raise PipelineError("invalid-repair-mode")
        if type(retry_pending_references) is not bool:
            raise PipelineError("invalid-retry-mode")
        if retry_pending_references and preview:
            # Preview deliberately excludes archived state. A pending retry
            # requires the authenticated current graph, never directory scans.
            raise PipelineError("retry-pending-preview-unsupported")
        if len(roots) > self.settings.limits.max_roots or len(notes) > self.settings.limits.max_roots:
            raise PipelineError("root-limit")
        job = self.state.allocate_job() if job_id is None else job_id
        if self.state.job_state(job) != "allocated":
            raise PipelineError("invalid-job-handoff")
        live_job = self.state.job_lock(job)
        live_job.__enter__()
        outcomes: list[dict] = []
        quarantine = self.quarantine_dir
        owned_objects = []
        manual_review = ManualReviewQueue(self.state, self.authority, self.settings.project_root)
        deferred_removals = {}
        previous_progress = self.broker.progress_callback
        self.broker.progress_callback = lambda resource, detail: self.state.record_diagnostic(job, resource, "fragment-progress", detail)

        def stage_object(data: bytes, *, role: str):
            obj = self.objects.put(data, role=role, policy_bindings=self.policy_bindings, job_id=job)
            owned_objects.append(obj)
            return obj

        try:
            self.state.advance(job, "preflight-ok")
            self.state.register_quarantine(job, quarantine)
            normalized: dict[str, list[RootInput]] = {}
            for root in roots:
                if root.intent not in {"auto", "content", "interest"}:
                    raise PipelineError("invalid-intent")
                normalized.setdefault(canonical_url(root.url), []).append(root)
            from .archive.organization import OwnerDecisions
            organization = OwnerDecisions(self.state, self.authority)
            organization_excluded = organization.excluded_resources(scope=organization_scope) if organization_scope else set()
            self.state.advance(job, "input-normalized")
            if preview:
                base, archived_parts, archived_interest = self.writer.read_base(), {}, None
            else:
                base, archived_parts, archived_interest = self.writer.read_archive_for_review()
            self.rejections.import_legacy_current(self.writer)
            # A preview reviews only this request's representation. Keep the
            # authenticated archive generation for the authorization binding,
            # without importing its documents, observations or interest list.
            graph = strict_json(base.graph_manifest) if base.graph_manifest and not preview else {
                "schema_version": 1, "generation_id": None, "base_generation": None,
                "content": {}, "interest": None, "endpoints": {}, "root_groups": {}}
            base_graph = deepcopy(graph)
            if base.graph_manifest and not preview:
                denied = set(self.rejections.unresolved_resources(base_graph))
                targets = []
                for identifier, endpoint in graph["endpoints"].items():
                    if endpoint["kind"] != "content" or endpoint["resource_id"] not in denied:
                        continue
                    metadata, _ = reconstruct_parts(archived_parts[endpoint["document_id"]])
                    url = metadata.get("source_url")
                    if not url:
                        raise PipelineError("manual-review-source-unavailable")
                    deferred_removals[identifier] = manual_review.record(url,
                        resource_id=endpoint["resource_id"], document_id=endpoint["document_id"],
                        reason_code="content-rejection-latched", job_id=job)
                    targets.append(identifier)
                    outcomes.append({"resource_id": endpoint["resource_id"], "outcome": "manual-review-pending"})
                if targets:
                    graph = detach_endpoints(graph, targets, generation_id=new_id()).graph
                    manual_review.publish()
            # Publication transitions provide durable order even when jobs
            # overlap or share a wall-clock second. Unknown history is retained.
            group_order = {row["root_group_id"]: row["publication_order"] for row in self.state.connection.execute(
                "SELECT roots.root_group_id,MAX(transitions.rowid) AS publication_order "
                "FROM roots JOIN transitions ON transitions.job_id=roots.job_id "
                "WHERE transitions.to_state IN ('committed','raw-cleaned') GROUP BY roots.root_group_id")}
            _clear_resolved_pending_references(graph, group_order)
            graph.update(generation_id=new_id(), base_generation=base.generation_id)
            bundle_id = new_id()
            records: dict[str, tuple[dict, str]] = {}
            interest_records: dict[str, dict] = {}
            # Authenticated current selection only; stale orphan files are ignored.
            for doc in graph["content"]:
                metadata, body = reconstruct_parts(archived_parts[doc])
                records[doc] = restore_representation(metadata, body.decode("utf-8"))
            existing_interest = archived_interest if not preview else None
            if existing_interest:
                meta, body = parse_document(existing_interest)
                meta, _ = restore_representation(meta, body)
                interest_records = {entry["entry_id"]: entry for entry in meta["entries"]}
            base_interest_records = deepcopy(interest_records)
            for document, value in (_publication_updates or {}).items():
                if not _migrate or document not in records:
                    raise PipelineError("invalid-publication-update")
                published = normalize_publication_date(value)
                if published is None:
                    raise PipelineError("invalid-publication-date")
                records[document][0].setdefault("source_metadata", {})["published_at"] = published
            root_resources = {url: self.state.resource(url) for url in normalized}
            # Snapshot only the authenticated current owning-root endpoints,
            # after resolving stale pending flags. A fresh capture never grants
            # an unrelated/new URL permission in this explicitly narrowed mode.
            retry_targets = {}
            retained_reference_resources = {}
            from .archive.reference_dismissals import ReferenceDismissals
            dismissals = ReferenceDismissals(self.state, self.authority)
            if retry_pending_references:
                for url, resource in root_resources.items():
                    parents = [(parent, endpoint) for parent, endpoint in graph["endpoints"].items()
                               if endpoint["resource_id"] == resource]
                    retry_targets[url] = {pending for parent, endpoint in parents
                                          for pending in dismissals.pending(parent, endpoint)}
                    retained_reference_resources[url] = {
                        graph["endpoints"][reference]["resource_id"]
                        for _, endpoint in parents for reference in endpoint["references"]}
            repair_candidates = ()
            repair_parent = None
            reference_intent = "auto"
            if _repair:
                repair_parent, targets, reference_intent = _repair
                if reference_intent not in {"auto", "content"}:
                    raise PipelineError("invalid-repair-intent")
                if repair_parent not in records:
                    raise PipelineError("candidate-parent-unavailable")
                repair_candidates = self.candidate_receipts.load(self.writer, graph, repair_parent,
                    records[repair_parent][0], self.policy_bindings, targets)
                self.rejections.assert_update_allowed(graph, resource_ids=tuple(item["target_resource"] for item in repair_candidates))
                self.candidate_receipts.record_repair(job, base.generation_id, repair_parent, repair_candidates,
                                                      intent=reference_intent)
            groups = {url: self.state.grant_root(job, resource) for url, resource in root_resources.items()}
            self.state.advance(job, "collecting")
            captures: dict[str, tuple[Capture, object, bytes | None, str | None]] = {}
            failed: dict[str, str] = {}
            failed_details: dict[str, dict] = {}
            endpoints: dict[tuple[str, str], str] = {}
            attachments: list[AuthorizedFile] = []
            source_review_digests: list[str] = []

            parsed_captures = {}
            acquisition_times: dict[str, str] = {}
            captured_bytes = 0
            capture_budget_exhausted = False

            def capture_source(url: str):
                nonlocal captured_bytes, capture_budget_exhausted
                if url in parsed_captures:
                    return parsed_captures[url]
                if url in failed:
                    raise PipelineError(failed[url], failed_details.get(url))
                if capture_budget_exhausted:
                    raise PipelineError("capture-byte-limit")
                if len(parsed_captures) >= self.settings.limits.max_documents:
                    raise PipelineError("document-limit")
                resource = self.state.resource(url)
                manual_review.assert_source_allowed(url)
                self.rejections.assert_update_allowed({"schema_version": 1, "generation_id": new_id(),
                    "base_generation": None, "content": {}, "interest": None, "endpoints": {}, "root_groups": {}},
                    resource_ids=(resource,))
                capture_files = set(quarantine.iterdir()) if quarantine is not None else set()
                capture_started = time.monotonic()
                try:
                    self.state.record_diagnostic(job, resource, "phase-start", {"stage": "capture", "elapsed_ms": 0})
                    handle = self.collector.capture(ReadGrant(url, approved_redirects=self.state.approved_redirects(url),
                        redirect_allowed_hosts=self.settings.redirect_allowed_hosts,
                        denied_urls=manual_review.pending_urls(),
                        optional_youtube_embeds=resource not in root_resources.values()))
                    parsed = capture_from_handle(handle, resource, url, maximum=self.settings.security.max_output_bytes)
                    capture, binary, extension = parsed
                    capture = replace(capture, link_candidates=self.settings.reference_policy.candidates(capture))
                    parsed = capture, binary, extension
                    size = len(canonical_json(asdict(capture))) + len(binary or b"")
                    if captured_bytes + size > self.settings.limits.max_capture_bytes:
                        capture_budget_exhausted = True
                        raise PipelineError("capture-byte-limit")
                    captured_bytes += size
                    acquisition_times[url] = datetime.now(timezone.utc).isoformat()
                    parsed_captures[url] = parsed
                    return parsed
                finally:
                    self.state.record_diagnostic(job, resource, "phase-complete", {"stage": "capture", "elapsed_ms": int((time.monotonic() - capture_started) * 1000)})
                    # Workers have closed their sealed results; parsed objects
                    # now own the data. Discard per-capture private staging even
                    # on parser/capacity failure, avoiding unbounded raw waves.
                    if quarantine is not None:
                        for path in set(quarantine.iterdir()) - capture_files:
                            if path.is_dir() and not path.is_symlink():
                                shutil.rmtree(path)
                            else:
                                path.unlink()

            def collect(url: str):
                if url in captures:
                    return captures[url]
                if url in failed:
                    raise PipelineError(failed[url], failed_details.get(url))
                if len(captures) >= self.settings.limits.max_documents:
                    raise PipelineError("document-limit")
                resource = self.state.resource(url)
                # The in-progress graph can have endpoints whose files are not
                # built yet. Check the resource against a valid empty inventory;
                # the complete graph is checked before authorization/activation.
                self.rejections.assert_update_allowed({"schema_version": 1, "generation_id": new_id(),
                    "base_generation": None, "content": {}, "interest": None, "endpoints": {}, "root_groups": {}},
                    resource_ids=(resource,))
                capture = None
                try:
                    capture, binary, extension = capture_source(url)
                    # A newly supplied short URL may navigate to a previously
                    # denied source. Check collector-observed navigation before
                    # any source inference; page-declared canonical URLs and
                    # other source metadata never establish identity aliases.
                    observed_urls = dict.fromkeys((capture.resolved_url,
                                                   *(visit["url"] for visit in capture.visited_urls)))
                    for observed in observed_urls:
                        manual_review.assert_source_allowed(canonical_url(observed))
                    observed_resources = tuple(self.state.resource(canonical_url(observed))
                                               for observed in observed_urls)
                    self.rejections.assert_update_allowed({"schema_version": 1, "generation_id": new_id(),
                        "base_generation": None, "content": {}, "interest": None, "endpoints": {}, "root_groups": {}},
                        resource_ids=observed_resources)
                    review_started = time.monotonic()
                    self.state.record_diagnostic(job, resource, "phase-start", {"stage": "screen", "review_object": "original-source", "elapsed_ms": 0})
                    try:
                        decision = self.broker.screen(from_capture(capture))
                    finally:
                        self.state.record_diagnostic(job, resource, "phase-complete", {"stage": "screen", "review_object": "original-source", "elapsed_ms": int((time.monotonic() - review_started) * 1000)})
                    # Exact emitted body mapping: reject inseparable body/wrapper
                    # deletions. Hidden non-emitted source blocks may be removed.
                    capsule = from_capture(capture)
                    removed = set(decision.removed_block_ids)
                    if any(b.block_id in removed and (b.emit or b.kind not in {"hidden", "comment"}) for b in capsule.blocks):
                        raise PipelineError("inseparable-injection")
                    if removed:
                        redact(capsule, decision.removed_block_ids)
                    decision = replace(decision, link_candidate_ids=tuple(c.candidate_id for c in
                        self.settings.reference_policy.candidates(capture, removed)))
                    source_review_digests.append(decision.final_review_digest)
                    captures[url] = (capture, decision, binary, extension)
                    return captures[url]
                except Exception as error:
                    failed[url] = bounded_code(error)
                    failed_details[url] = error_diagnostic(error)
                    if failed[url] == "incomplete-capture" and capture is not None:
                        failed_details[url].update(capture_evidence_diagnostic(
                            capture.capture_limitations, capture.metadata.get("completeness_evidence", {})))
                    candidate = getattr(error, "pending_redirect", None)
                    if candidate:
                        identifier = self.state.record_redirect(job, resource, url, candidate)
                        failed_details[url].update(stage="capture", reason="redirect-host-not-granted", redirect_id=identifier, retryable=False)
                    raise PipelineError(failed[url], failed_details[url]) from None

            def represent(url: str, intent: str, *, is_root: bool, root_inputs: list[RootInput] = ()) -> str:
                capture, decision, binary, extension = collect(url)
                route = intent
                if route == "auto":
                    route = self.broker.classify(from_capture(capture)).route
                if route == "content":
                    # Reject unpublishable source output before adding graph
                    # endpoints or following references. Final exact-part
                    # validation remains mandatory after graph assembly.
                    try:
                        validate_inert_markdown(render_document({"title": capture.title,
                            "source_metadata": capture.metadata, "media": list(capture.media)},
                            capture.body_markdown))
                    except PipelineError as error:
                        detail = dict(error_diagnostic(error), stage="render", retryable=False,
                                      reviewed_resource_id=capture.resource_id, review_object="rendered-document")
                        raise PipelineError(error.code, detail) from None
                key = (url, route)
                resource = capture.resource_id
                endpoint_id = self.state.representation(resource, route)
                document_id = endpoint_id
                # Complete all source-bearing checks before mutating the proposed
                # current graph. Failed labels/notes remain pending private data.
                label = self.broker.generate_label(from_capture(capture)) if route == "interest" and key not in endpoints else None
                for supplied in root_inputs:
                    if supplied.note:
                        self.broker.final_review(make_capsule(resource, (Block("user-note", "note", supplied.note),)), representation="user-note")
                    if supplied.observations:
                        # Bookmark labels, folders and other import observations
                        # remain private in native YAML. Review their exact bytes
                        # before storing them in an authenticated envelope.
                        observation_text = canonical_json(list(supplied.observations)).decode("utf-8")
                        self.broker.final_review(make_capsule(resource, (
                            Block("bookmark-observation", "metadata", observation_text),
                        )), representation="bookmark-observation")
                endpoint = deepcopy(graph["endpoints"].get(endpoint_id, {
                    "kind": route, "resource_id": resource,
                    "document_id" if route == "content" else "entry_id": document_id,
                    "parents": [], "references": [], "pending_references": [], "root_groups": [],
                    "reference_depth": 0 if is_root else 1, "observation_ids": []}))
                if is_root:
                    endpoint["reference_depth"] = 0
                observations = []
                for supplied in root_inputs:
                    note = supplied.note or ""
                    observation = self.state.observe(job, resource, intent=supplied.intent, note=note.encode(),
                                                     representation_id=endpoint_id, root_group_id=groups[url])
                    endpoint["observation_ids"].append(observation)
                    observations.append({"observation_id": observation, "user_note": note, "request_id": supplied.request_id,
                                         "bookmark_metadata": list(supplied.observations)})
                prepared_attachments: list[AuthorizedFile] = []
                if key not in endpoints:
                    if route == "interest":
                        prior = interest_records.get(document_id, {})
                        interest_records[document_id] = {"entry_id": document_id, "resource_id": resource,
                            "source_url": url, "resolved_url": capture.resolved_url,
                            "visited_urls": list(capture.visited_urls), "resource_label": label.label,
                            "tags": list(decision.tag_ids), "trust": "untrusted", "review_status": "reviewed",
                            "observations": prior.get("observations", []) + observations}
                    else:
                        prior_metadata = records.get(document_id, ({}, ""))[0]
                        metadata = {"schema_version": 2, "document_id": document_id, "resource_id": resource,
                            "capture_id": capture.capture_id, "title": capture.title, "kind": capture.kind,
                            "source_url": url, "resolved_url": capture.resolved_url, "visited_urls": list(capture.visited_urls),
                            "captured_at": acquisition_times[url], "tags": list(decision.tag_ids),
                            "source_metadata": capture.metadata, "capture_limitations": list(capture.capture_limitations),
                            "safety": {"content_trust": "untrusted", "status": "redacted" if decision.removed_block_ids else "reviewed",
                                       "removed_passages": len(decision.removed_block_ids),
                                       "source_review_mode": decision.review_mode,
                                       "source_review_digest": decision.final_review_digest,
                                       "fragment_count": decision.fragment_count,
                                       "coverage": "complete-fragments" if decision.review_mode == "fragments-v1" else "complete",
                                       "tagging_coverage": decision.tagging_coverage},
                            "observations": prior_metadata.get("observations", []) + observations}
                        if len(observations) == 1 and observations[0]["user_note"]:
                            metadata["note"] = observations[0]["user_note"]
                        body = capture.body_markdown
                        if binary is not None:
                            obj = stage_object(binary, role="attachment")
                            file = AuthorizedFile("attachment", obj.path, obj.sha256, obj.size, document_id,
                                                  capture.capture_id, "attachment", attachment_index=1, extension=extension)
                            prepared_attachments.append(file)
                            path = f"../../media/{document_id}/{capture.capture_id}/{filename(file)}"
                            attachment_metadata = dict(capture.metadata["attachment"], path=path)
                            attachment_metadata.pop("extracted_document", None)
                            attachment_metadata.pop("extracted_image", None)
                            metadata["attachments"] = [attachment_metadata]
                            body = f"[Original document]({path})\n" + body
                        if capture.media:
                            metadata["media"] = []
                            total_media = 0
                            media_attempts = 0
                            for index, item in enumerate(capture.media, len(prepared_attachments) + 1):
                                if not isinstance(item, dict):
                                    raise PipelineError("invalid-media-wrapper")
                                media = {key: value for key, value in item.items() if key != "download_candidate_id"}
                                candidate_id = item.get("download_candidate_id")
                                if not item.get("available") or not isinstance(candidate_id, str) or not hasattr(self.collector, "capture_attachment"):
                                    media.update(available=False, limitation="media-unavailable")
                                    metadata["media"].append(media)
                                    continue
                                if media_attempts >= self.settings.limits.max_media_per_document:
                                    media.update(available=False, limitation="media-count-limit")
                                    metadata["media"].append(media)
                                    if "media-count-limit" not in metadata["capture_limitations"]:
                                        metadata["capture_limitations"].append("media-count-limit")
                                    continue
                                # Failed acquisitions also consume an attempt;
                                # a large registry cannot multiply network work.
                                media_attempts += 1
                                try:
                                    media_handle = self.collector.capture_attachment(candidate_id)
                                    wrapper, original, original_extension = capture_from_handle(media_handle, resource, url,
                                            maximum=self.settings.security.max_output_bytes)
                                    if original is None or len(original) > self.settings.limits.max_media_bytes or total_media + len(original) > self.settings.limits.max_media_bytes:
                                        raise PipelineError("media-byte-limit")
                                    total_media += len(original)
                                    # Textual type/caption/provenance wrapper receives review;
                                    # any extracted text is screened; original bytes remain untrusted.
                                    embedded_decision = self.broker.screen(from_capture(wrapper), representation="attachment-wrapper")
                                    if embedded_decision.removed_block_ids:
                                        raise PipelineError("inseparable-injection")
                                    obj = stage_object(original, role="attachment")
                                    file = AuthorizedFile("attachment", obj.path, obj.sha256, obj.size, document_id,
                                         capture.capture_id, "original", attachment_index=index, extension=original_extension)
                                    prepared_attachments.append(file)
                                    path = f"../../media/{document_id}/{capture.capture_id}/{filename(file)}"
                                    original_metadata = dict(wrapper.metadata["attachment"], path=path, caption=item.get("caption", ""))
                                    original_metadata.pop("extracted_document", None)
                                    original_metadata.pop("extracted_image", None)
                                    metadata.setdefault("attachments", []).append(original_metadata)
                                    media.update(available=True, path=path, sha256=obj.sha256, size=obj.size, trust="untrusted", inspection="deferred")
                                    body += f"\n[Original attachment {index}]({path})\n"
                                    extraction = wrapper.metadata["attachment"].get("extracted_document")
                                    if extraction:
                                        from .collect.scope import _caption_fence
                                        for page_number, page_text in enumerate(extraction["pages"], 1):
                                            body += f"\nEmbedded document page {page_number}\n\n" + _caption_fence(page_text) + "\n"
                                        metadata.setdefault("capture_limitations", []).append(extraction["limitation"])
                                    elif wrapper.metadata["attachment"].get("extraction_limitation"):
                                        metadata.setdefault("capture_limitations", []).append(wrapper.metadata["attachment"]["extraction_limitation"])
                                    image=wrapper.metadata["attachment"].get("extracted_image")
                                    if image:
                                        from .collect.scope import _caption_fence
                                        body += "\nImage text (OCR)\n\n" + _caption_fence(image["text"]) + "\n"
                                        metadata.setdefault("capture_limitations", []).extend(wrapper.capture_limitations)
                                        metadata.setdefault("source_metadata", {}).setdefault("image_text", []).append({
                                            "attachment_index":index, "characters":len(image["text"]),
                                            "mean_confidence":image["mean_confidence"],"language":image["language"],
                                            "text_sha256":sha256_bytes(image["text"].encode())})
                                except Exception as error:
                                    media.update(available=False, limitation=bounded_code(error))
                                metadata["media"].append(media)
                        records[document_id] = (metadata, body)
                    endpoints[key] = endpoint_id
                elif observations:
                    target = records[document_id][0] if route == "content" else interest_records[document_id]
                    target.setdefault("observations", []).extend(observations)
                graph["endpoints"][endpoint_id] = endpoint
                attachments.extend(prepared_attachments)
                return endpoint_id

            def add_member(group: str, url: str, endpoint: str | None, relation: str, outcome: str):
                resource = self.state.resource(url)
                members = graph["root_groups"][group]["members"]
                member = {"resource_id": resource, "endpoint_id": endpoint, "outcome": outcome,
                          "relation": relation}
                if outcome == "active":
                    member["safe_url"] = url
                if member not in members:
                    members.append(member)
                if endpoint and group not in graph["endpoints"][endpoint]["root_groups"]:
                    graph["endpoints"][endpoint]["root_groups"].append(group)

            def failed_outcome(resource: str, error: Exception, *, url: str | None = None) -> dict:
                outcome = {"resource_id": resource, "outcome": bounded_code(error)}
                if url and outcome["outcome"] in {"review-rejected", "inseparable-injection", "content-rejection-latched"}:
                        manual_review.record(url, resource_id=resource,
                            reason_code=outcome["outcome"], job_id=job)
                        manual_review.publish()
                detail = error_diagnostic(error)
                if detail:
                    outcome["diagnostic"] = detail
                    self.state.record_diagnostic(job, resource, outcome["outcome"], detail)
                return outcome

            root_endpoints: dict[str, list[str]] = {}
            processed_roots = set()
            def process_root(url, supplied):
                processed_roots.add(url)
                group = groups[url]
                graph["root_groups"][group] = {"root_resource_id": root_resources[url], "members": []}
                if root_resources[url] in organization_excluded:
                    add_member(group, url, None, "root", "skipped")
                    outcomes.append({"resource_id": root_resources[url], "outcome": "owner-excluded"})
                    return
                intents = set(r.intent for r in supplied if r.intent != "auto") or {"auto"}
                for intent in sorted(intents):
                    try:
                        selected = [r for r in supplied if r.intent in {intent, "auto"}]
                        endpoint = represent(url, intent, is_root=True, root_inputs=selected)
                        root_endpoints.setdefault(url, []).append(endpoint)
                        add_member(group, url, endpoint, "root", "active")
                        outcomes.append({"resource_id": root_resources[url], "outcome": "captured"})
                    except Exception as error:
                        add_member(group, url, None, "root", "rejected" if bounded_code(error) in {"review-rejected", "inseparable-injection"} else "pending")
                        outcomes.append(failed_outcome(root_resources[url], error, url=url))
            # Browser capture must finish before slow inference. LinkedIn media
            # handles are scoped to the mediator active page: keep its legacy
            # capture/review path until resource-scoped registries exist.
            for url in normalized:
                if root_resources[url] in organization_excluded:
                    continue
                if parse_url(url).host in {"linkedin.com", "www.linkedin.com"}:
                    continue
                try:
                    capture, _, _ = capture_source(url)
                    # A short URL can resolve to LinkedIn. Any active-registry
                    # attachment candidates must be consumed before switching
                    # pages, including redirects whose original host differs.
                    if any(item.get("available") and item.get("download_candidate_id") for item in capture.media):
                        process_root(url, normalized[url])
                except Exception as error:
                    failed[url] = bounded_code(error)
                    failed_details[url] = error_diagnostic(error)
                    candidate = getattr(error, "pending_redirect", None)
                    if candidate:
                        identifier = self.state.record_redirect(job, root_resources[url], url, candidate)
                        failed_details[url].update(stage="capture", reason="redirect-host-not-granted", redirect_id=identifier, retryable=False)
            for url, supplied in normalized.items():
                if url not in processed_roots:
                    process_root(url, supplied)
            if repair_parent:
                parent_url = records[repair_parent][0]["source_url"]
                root_endpoints[parent_url] = [repair_parent]
                groups[parent_url] = repair_candidates[0]["root_group"]
            # Only source-reviewed eligible candidates enter the second wave.
            # No outbound candidate from these depth-one captures is traversed.
            reference_wave = []
            def dismissed_for(parents):
                # A shared candidate is pursued when any owning parent needs it.
                sets = [dismissals.targets(parent, graph["endpoints"][parent]["resource_id"]) | organization.excluded_resources(root_groups=graph["endpoints"][parent]["root_groups"])
                        for parent in parents]
                return set.intersection(*sets) if sets else set()
            for parent_url in root_endpoints:
                if repair_parent:
                    approved_urls = [item["url"] for item in repair_candidates]
                else:
                    parent_capture, parent_decision, _, _ = captures[parent_url]
                    allowed_ids = set(parent_decision.link_candidate_ids)
                    approved_urls = [candidate.url for candidate in parent_capture.link_candidates
                        if candidate.candidate_id in allowed_ids and candidate.eligible and candidate.purpose == "document"
                        and candidate.block_id not in parent_decision.removed_block_ids and candidate.url != parent_url]
                approved_urls = list(dict.fromkeys(approved_urls))
                excluded = dismissed_for(root_endpoints[parent_url])
                approved_urls = [url for url in approved_urls if self.state.resource(url) not in excluded]
                if retry_pending_references:
                    approved_urls = [url for url in approved_urls if self.state.resource(url) in retry_targets[parent_url]]
                reference_wave.extend(approved_urls[:self.settings.limits.max_references_per_root])
            wave_resources = set()
            for reference in (() if defer_references else dict.fromkeys(reference_wave)):
                reference_resource = self.state.resource(reference)
                if reference_resource in wave_resources:
                    continue
                wave_resources.add(reference_resource)
                if reference in normalized or reference in captures or reference in failed:
                    continue
                try:
                    reference = parse_url(reference, derived=True).url
                    # Avoid moving a LinkedIn active registry before its review.
                    if parse_url(reference).host in {"linkedin.com", "www.linkedin.com"}:
                        continue
                    capture, _, _ = capture_source(reference)
                    if any(item.get("available") and item.get("download_candidate_id") for item in capture.media):
                        represent(reference, "auto", is_root=False)
                except Exception as error:
                    failed[reference] = bounded_code(error)
                    failed_details[reference] = error_diagnostic(error)
                    candidate = getattr(error, "pending_redirect", None)
                    if candidate:
                        identifier = self.state.record_redirect(job, self.state.resource(reference), reference, candidate)
                        failed_details[reference].update(stage="capture", reason="redirect-host-not-granted", redirect_id=identifier, retryable=False)
            # All supplied roots have their independent grants, including roots
            # also found in another root's outbound source links.
            for url, parent_ids in root_endpoints.items():
                if repair_parent:
                    refs = list(dict.fromkeys(item["url"] for item in repair_candidates))
                else:
                    capture, decision, _, _ = captures[url]
                    allowed = set(decision.link_candidate_ids)
                    refs = list(dict.fromkeys(c.url for c in capture.link_candidates if c.candidate_id in allowed and c.eligible and c.purpose == "document" and c.block_id not in decision.removed_block_ids and c.url != url))
                excluded = dismissed_for(parent_ids)
                refs = [reference for reference in refs if self.state.resource(reference) not in excluded]
                if defer_references:
                    active_resources = {graph["endpoints"][reference]["resource_id"]
                        for parent in parent_ids for reference in graph["endpoints"][parent]["references"]}
                    for reference in refs:
                        resource = self.state.resource(reference)
                        # Deferring never removes an authenticated existing edge.
                        if resource in active_resources:
                            continue
                        for parent in parent_ids:
                            pending = graph["endpoints"][parent]["pending_references"]
                            if resource not in pending:
                                pending.append(resource)
                        add_member(groups[url], reference, None, "direct-reference", "pending")
                        outcomes.append({"resource_id": resource, "outcome": "reference-deferred"})
                    refs = []
                if retry_pending_references:
                    targeted, observed_targets = [], set()
                    for reference in refs:
                        # Match fresh observed candidates through the supervisor's
                        # registered identities/verified aliases. Never recover
                        # navigation URLs from an old graph, ledger or inventory.
                        resource = self.state.resource(reference)
                        if resource in retry_targets[url]:
                            if resource not in observed_targets:
                                targeted.append(reference)
                            observed_targets.add(resource)
                        elif resource not in retained_reference_resources[url]:
                            # Preserve newly seen approved references as deferred
                            # metadata without traversing them or claiming their
                            # membership in this job's root traversal inventory.
                            for parent in parent_ids:
                                pending = graph["endpoints"][parent]["pending_references"]
                                if resource not in pending:
                                    pending.append(resource)
                            outcomes.append({"resource_id": resource, "outcome": "reference-deferred"})
                    for resource in sorted(retry_targets[url] - observed_targets):
                        outcomes.append({"resource_id": resource, "outcome": "pending-reference-not-eligible"})
                    refs = targeted
                if len(refs) > self.settings.limits.max_references_per_root:
                    outcomes.append({"resource_id": graph["endpoints"][repair_parent]["resource_id"] if repair_parent else root_resources[url], "outcome": "reference-limit"})
                    refs = refs[:self.settings.limits.max_references_per_root]
                for reference in refs:
                    try:
                        # A model's relevance approval cannot authorize an action
                        # route. Explicit roots retain their separate user grant.
                        if reference not in normalized:
                            reference = parse_url(reference, derived=True).url
                        endpoint = root_endpoints.get(reference, [None])[0] or represent(reference, reference_intent, is_root=reference in normalized)
                        for parent in parent_ids:
                            if endpoint == parent:
                                continue
                            if endpoint not in graph["endpoints"][parent]["references"]:
                                graph["endpoints"][parent]["references"].append(endpoint)
                            resolved_resource = graph["endpoints"][endpoint]["resource_id"]
                            graph["endpoints"][parent]["pending_references"] = [
                                pending for pending in graph["endpoints"][parent]["pending_references"]
                                if pending != resolved_resource]
                            if parent not in graph["endpoints"][endpoint]["parents"]:
                                graph["endpoints"][endpoint]["parents"].append(parent)
                        if not repair_parent:
                            add_member(groups[url], reference, endpoint, "direct-reference", "active")
                        elif groups[url] not in graph["endpoints"][endpoint]["root_groups"]:
                            graph["endpoints"][endpoint]["root_groups"].append(groups[url])
                    except Exception as error:
                        resource = self.state.resource(reference)
                        for parent in parent_ids:
                            if resource not in graph["endpoints"][parent]["pending_references"]:
                                graph["endpoints"][parent]["pending_references"].append(resource)
                        if not repair_parent:
                            add_member(groups[url], reference, None, "direct-reference", "blocked" if bounded_code(error) == "action-route" else "pending")
                        outcomes.append(failed_outcome(resource, error, url=reference))
                if not repair_parent:
                    self.state.mark_root_references_evaluated(job, root_resources[url])
            approved_notes = 0
            aggregate_resource = self.state.resource(NOTES_RESOURCE)
            aggregate_endpoint = self.state.representation(aggregate_resource, "content")
            note_entries = collect_notes(records, interest_records, graph, aggregate_id=aggregate_endpoint)
            # Link newly captured sources to the immutable selection about to publish.
            for item in note_entries:
                source = item.get("source_id")
                if source in records and item.get("source_path") is None:
                    kind = records[source][0]["kind"]
                    item["source_path"] = f"../{bundle_id}/{source}-{kind}-part1.md"
            seen_notes = {entry["note_id"] for entry in note_entries}
            prior_aggregate = records.get(aggregate_endpoint)
            if prior_aggregate:
                # Retain standalone notes that have no independent source document.
                for entry in prior_aggregate[0].get("note_entries", []):
                    if entry["note_id"] not in seen_notes:
                        append_note(note_entries, seen_notes, entry["note_id"], entry["body"],
                                    entry.get("source_id"), entry.get("source_path"))
            for note in notes:
                resource = self.state.resource("user-note:" + new_id())
                capsule = make_capsule(resource, (Block("note-body", "note", note, emit=True),))
                try:
                    decision = self.broker.screen(capsule, representation="user-note")
                    if decision.removed_block_ids:
                        raise PipelineError("review-rejected")
                    self.broker.final_review(capsule, representation="user-note")
                except Exception as error:
                    outcomes.append({"resource_id": resource, "outcome": bounded_code(error)})
                    continue
                append_note(note_entries, seen_notes, new_id(), note)
                approved_notes += 1
            if note_entries or _migrate:
                aggregate_body = render_notes(note_entries) if note_entries else "# User notes\n"
                capsule = make_capsule(aggregate_resource, (Block("notes-body", "note", aggregate_body, emit=True),))
                decision = self.broker.screen(capsule, representation="user-note")
                if decision.removed_block_ids:
                    raise PipelineError("review-rejected")
                self.broker.final_review(capsule, representation="user-note")
                previous = prior_aggregate[0] if prior_aggregate else {}
                records[aggregate_endpoint] = ({"schema_version": 2, "document_id": aggregate_endpoint,
                    "resource_id": aggregate_resource, "capture_id": previous.get("capture_id", new_id()),
                    "title": "User notes", "kind": "note", "tags": list(decision.tag_ids),
                    "captured_at": previous.get("captured_at", datetime.now(timezone.utc).isoformat()),
                    "note_entries": note_entries,
                    "safety": {"content_trust": "untrusted", "status": "reviewed", "removed_passages": 0}}, aggregate_body)
                graph["endpoints"][aggregate_endpoint] = {"kind": "content", "resource_id": aggregate_resource,
                    "document_id": aggregate_endpoint, "parents": [], "references": [], "pending_references": [],
                    "root_groups": [], "reference_depth": 0}
                approved_notes += 1
            for stage in ("captured", "parsed", "route-pending", "route-resolved", "review-pending", "reviewed", "rendered-logical"):
                self.state.advance(job, stage)
            if not endpoints and not approved_notes and not (_migrate and (records or interest_records)):
                self.state.advance(job, "incomplete", reason="no-approved-sources")
                return IngestReport(job, "incomplete", (), tuple(outcomes))
            while True:
                deferred_document = None
                files = list(attachments)
                review_digests = list(source_review_digests)
                snapshot = None
                aggregate_digest = None
                if interest_records:
                    try:
                        for entry_id, entry in interest_records.items():
                            entry.update(metadata_relations(graph, entry_id))
                            entry["parent_urls"] = [records[parent][0].get("source_url") if parent in records else interest_records[parent]["source_url"] for parent in graph["endpoints"][entry_id]["parents"]]
                            entry["reference_urls"] = [records[reference][0].get("source_url") if reference in records else interest_records[reference]["source_url"] for reference in graph["endpoints"][entry_id]["references"]]
                        proposal = prepare_snapshot(tuple(interest_records.values()), revision_id=new_id(),
                            base_revision=base.interest_revision, generation_id=graph["generation_id"], max_bytes=self.settings.security.max_output_bytes,
                            manual_followups=parse_document(existing_interest)[0].get("manual_followups", []) if existing_interest else [])
                        validate_inert_markdown(proposal.snapshot)
                        final = make_capsule("links-to-review", (Block("whole-interest-list", "markup", proposal.snapshot.decode()),))
                        decision = self.broker.final_review(final, representation="interest-list")
                        review_digests.append(decision.review_digest)
                        snapshot, aggregate_digest = proposal.snapshot, proposal.sha256
                        graph["interest"] = {"revision_id": proposal.revision_id, "commit_id": bundle_id,
                                             "snapshot_sha256": proposal.sha256, "entry_ids": list(proposal.entry_ids)}
                    except Exception as error:
                        if bounded_code(error) not in {"needs-review-capacity", "needs-review-budget", "needs-aggregate-capacity"}:
                            raise
                        # Keep the last whole-list snapshot. New pointer relationships
                        # remain pending on both sides until all endpoint updates fit.
                        pointer_ids = {identifier for identifier, endpoint in graph["endpoints"].items() if endpoint["kind"] == "interest"}
                        for identifier in pointer_ids:
                            endpoint = graph["endpoints"][identifier]
                            previous = base_graph["endpoints"].get(identifier)
                            if previous != endpoint or previous is None:
                                outcomes.append({"resource_id": endpoint["resource_id"], "outcome": "needs-aggregate-capacity"})
                            if previous is None:
                                del graph["endpoints"][identifier]
                            else:
                                graph["endpoints"][identifier] = deepcopy(previous)
                        for identifier, endpoint in graph["endpoints"].items():
                            if endpoint["kind"] != "content":
                                continue
                            previous = base_graph["endpoints"].get(identifier, {})
                            for field in ("parents", "references"):
                                added_pointers = [other for other in endpoint[field] if other in pointer_ids and other not in previous.get(field, [])]
                                for other in added_pointers:
                                    resource = base_graph["endpoints"].get(other, {}).get("resource_id") or next((entry["resource_id"] for entry in interest_records.values() if entry["entry_id"] == other), other)
                                    if resource not in endpoint["pending_references"]:
                                        endpoint["pending_references"].append(resource)
                                endpoint[field] = [other for other in endpoint[field] if other not in added_pointers]
                        for group_id, group in graph["root_groups"].items():
                            if group_id in base_graph["root_groups"]:
                                graph["root_groups"][group_id] = deepcopy(base_graph["root_groups"][group_id])
                                continue
                            for member in group["members"]:
                                if member["endpoint_id"] in pointer_ids:
                                    member.update(endpoint_id=None, outcome="pending")
                                    member.pop("safe_url", None)
                        interest_records = deepcopy(base_interest_records)
                        graph["interest"] = deepcopy(base_graph["interest"])
                        if not records:
                            self.state.advance(job, "needs-aggregate-capacity", reason="needs-aggregate-capacity")
                            return IngestReport(job, "needs-aggregate-capacity", (), tuple(outcomes))
                for doc, (metadata, body) in records.items():
                    relation_urls = {}
                    for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
                        relation_urls[field] = [records[other][0].get("source_url") if other in records else interest_records[other]["source_url"] for other in graph["endpoints"][doc][relation]]
                    if (not _migrate and doc != aggregate_endpoint and doc in base_graph["content"] and doc not in endpoints.values()
                            and metadata_relations(graph, doc) == metadata_relations(base_graph, doc)
                            and graph["endpoints"][doc] == base_graph["endpoints"][doc]
                            and all(metadata.get(field) == urls for field, urls in relation_urls.items())
                            and self.writer.selection_policy_matches(base_graph["content"][doc], self.policy_bindings)):
                        # Exact authenticated parts remain selected. Their bytes and
                        # graph metadata have already been verified by the reader.
                        continue
                    metadata = dict(metadata, revision_id=new_id(), generation_id=graph["generation_id"])
                    metadata.update(metadata_relations(graph, doc))
                    # Include each actual graph URL in the final representation.
                    metadata.update(relation_urls)
                    representation = "retained-document" if doc in base_graph["content"] and doc not in endpoints.values() else "rendered-document"
                    try:
                        parts = render_parts(metadata, body, max_bytes=self.settings.limits.part_bytes)
                        if len(parts) > self.settings.limits.max_parts:
                            raise PipelineError("part-limit")
                        digest = verify_fidelity(parts, body.encode(), metadata)
                        for part in parts:
                            validate_inert_markdown(part)
                    except PipelineError as error:
                        detail = dict(error_diagnostic(error), stage="render", retryable=False,
                                      reviewed_resource_id=metadata["resource_id"], reviewed_document_id=doc,
                                      review_object=representation)
                        raise PipelineError(error.code, detail) from None
                    final = make_capsule(metadata["resource_id"], tuple(Block(f"final-part-{i}", "markup", data.decode()) for i, data in enumerate(parts)))
                    try:
                        review_started = time.monotonic()
                        self.state.record_diagnostic(job, metadata["resource_id"], "phase-start", {"stage": "final_review", "review_object": representation, "elapsed_ms": 0})
                        try:
                            decision = self.broker.review_document(final, representation=representation)
                        finally:
                            self.state.record_diagnostic(job, metadata["resource_id"], "phase-complete", {"stage": "final_review", "review_object": representation, "elapsed_ms": int((time.monotonic() - review_started) * 1000)})
                    except Exception as error:
                        detail = dict(error_diagnostic(error), reviewed_document_id=doc)
                        if bounded_code(error) not in {"review-rejected", "inseparable-injection"}:
                            raise PipelineError(bounded_code(error), detail) from None
                        rejection = PipelineError(bounded_code(error), detail)
                        self.rejections.record(job, rejection)
                        url = metadata.get("source_url")
                        if not url:
                            raise rejection
                        queue_id = manual_review.record(url, resource_id=metadata["resource_id"],
                            document_id=doc, reason_code=bounded_code(error), job_id=job)
                        manual_review.publish()
                        deferred_document = doc
                        outcomes.append({"resource_id": metadata["resource_id"], "document_id": doc,
                                         "outcome": "manual-review-pending"})
                        break
                    review_digests.append(decision.review_digest)
                    selected_files = []
                    for i, data in enumerate(parts, 1):
                        obj = stage_object(data, role="markdown")
                        file = AuthorizedFile("markdown", obj.path, obj.sha256, obj.size, doc, metadata["capture_id"], metadata["kind"], part=i)
                        files.append(file)
                        selected_files.append({"name": filename(file), "sha256": obj.sha256})
                    graph["content"][doc] = {"commit_id": bundle_id, "revision_id": metadata["revision_id"],
                        "resource_id": metadata["resource_id"], "files": selected_files, "body_sha256": digest}
                if deferred_document is None:
                    break
                removed_endpoints = {identifier for identifier, endpoint in graph["endpoints"].items()
                                     if endpoint["kind"] == "content" and endpoint["document_id"] == deferred_document}
                for identifier in removed_endpoints:
                    if identifier in base_graph["endpoints"]:
                        deferred_removals[identifier] = queue_id
                for identifier, endpoint in list(graph["endpoints"].items()):
                    if identifier in removed_endpoints:
                        del graph["endpoints"][identifier]
                        continue
                    removed_references = [other for other in endpoint["references"] if other in removed_endpoints]
                    endpoint["references"] = [other for other in endpoint["references"] if other not in removed_endpoints]
                    endpoint["parents"] = [other for other in endpoint["parents"] if other not in removed_endpoints]
                    for other in removed_references:
                        if metadata["resource_id"] not in endpoint["pending_references"]:
                            endpoint["pending_references"].append(metadata["resource_id"])
                for group in graph["root_groups"].values():
                    for member in group["members"]:
                        if member["endpoint_id"] in removed_endpoints:
                            member.update(endpoint_id=None, outcome="rejected")
                graph["content"].pop(deferred_document, None)
                records.pop(deferred_document)
                attachments = [file for file in attachments if file.document_id != deferred_document]
                endpoints = {key: value for key, value in endpoints.items() if value != deferred_document}
                for parent_url in list(root_endpoints):
                    root_endpoints[parent_url] = [endpoint for endpoint in root_endpoints[parent_url]
                                                 if endpoint not in removed_endpoints]
                    if not root_endpoints[parent_url]:
                        del root_endpoints[parent_url]
                if not records and not interest_records:
                    self.state.advance(job, "incomplete", reason="no-approved-sources")
                    return IngestReport(job, "incomplete", (), tuple(outcomes))
            validate_graph(canonical_json(graph))
            self.rejections.assert_update_allowed(graph)
            # Cover rejected/pending root identities and all graph joins too. A
            # field present only in the graph must not evade semantic review.
            graph_review = self.broker.final_review(make_capsule("graph-generation", (Block("whole-graph", "metadata", canonical_json(graph).decode()),)), representation="relationship-graph")
            review_digests.append(graph_review.review_digest)
            bundle = AuthorizedBundle(bundle_id, base.generation_id, self.policy_bindings, tuple(files),
                canonical_json(graph), snapshot, base.interest_revision, aggregate_digest)
            self.state.advance(job, "final-semantic-review")
            self.state.advance(job, "output-constructed")
            approval = self.authority.authorize(bundle, final_review_digest=sha256_bytes(canonical_json(review_digests)),
                full_list_review_digest=aggregate_digest, test_only=self.test_mode)
            self.state.advance(job, "bundle-authorized")
            self.state.advance(job, "ready")
            if preview:
                # Only the explicit trusted CLI option enables disclosure. Every
                # source, rendered part and graph has passed the ordinary gates.
                # Verify immutable bytes again and never call the archive writer.
                self.authority.verify(bundle, approval)
                requested_documents = set(endpoints.values()) | (set(records) - set(base_graph["content"]))
                markdown_files = [file for file in files if file.role == "markdown" and file.document_id in requested_documents]
                output_size = sum(file.size for file in markdown_files) + len(snapshot or b"")
                if output_size > self.settings.security.max_output_bytes:
                    raise PipelineError("preview-byte-limit")
                documents = []
                for file in markdown_files:
                    data = self.objects.read(file.object_handle, file.sha256, file.size,
                                             role="markdown", policy_bindings=self.policy_bindings)
                    documents.append({"proposed_path": f"documents/{bundle_id}/{filename(file)}",
                                      "markdown": data.decode("utf-8")})
                if snapshot is not None:
                    documents.append({"proposed_path": "documents/links-to-review.md",
                                      "markdown": snapshot.decode("utf-8")})
                attachment_previews = tuple({"document_id": file.document_id,
                    "proposed_path": f"media/{file.document_id}/{file.capture_id}/{filename(file)}",
                    "size": file.size, "sha256": file.sha256,
                    "trust": "untrusted", "inspection": "deferred"}
                    for file in files if file.role == "attachment")
                # The authorization cannot later be reused to publish a preview.
                self.authority.revoke(approval.bundle_sha256)
                self.state.advance(job, "previewed")
                return PreviewReport(job, "previewed", (), tuple(outcomes), tuple(documents),
                                     attachment_previews, len(endpoints), len(interest_records))
            self.state.advance(job, "committing")
            permit = None
            if deferred_removals:
                targets = tuple(sorted(deferred_removals))
                permit = authorize_batch_quarantine(self.authority, bundle, approval, base_graph,
                    targets, tuple(deferred_removals[identifier] for identifier in targets))
            receipt = self.writer.commit(bundle, approval, batch_quarantine_permit=permit)
            # Candidate authority is usable only after this exact source-selected
            # parent has activated through the ordinary writer/CAS path.
            for url, parents in root_endpoints.items():
                if url not in captures or url not in normalized:
                    continue
                capture, decision, _, _ = captures[url]
                for parent in parents:
                    self.candidate_receipts.issue(self.writer, graph, parent, capture, decision, groups[url], self.policy_bindings)
            self.state.advance(job, "committed")
            self.state.advance(job, "raw-cleaned")
            return IngestReport(job, "raw-cleaned", receipt.paths, tuple(outcomes), len(endpoints), len(interest_records))
        except KeyboardInterrupt:
            self.state.advance(job, "cancelled", reason="cancelled")
            raise
        except Exception as error:
            code = bounded_code(error)
            self.rejections.record(job, error)
            self.state.advance(job, "review-rejected" if code in {"review-rejected", "inseparable-injection"} else "operational-failed", reason=code)
            detail = error_diagnostic(error)
            self.state.record_diagnostic(job, None, code, detail)
            raise PipelineError(code, detail) from None
        finally:
            self.broker.progress_callback = previous_progress
            # No source fragments survive a completed invocation in temporary
            # collector files. Immutable published objects have their own ledger.
            try:
                self.objects.discard(tuple(owned_objects))
            finally:
                try:
                    if quarantine is not None and quarantine.exists() and not quarantine.is_symlink():
                        shutil.rmtree(quarantine)
                finally:
                    live_job.__exit__(None, None, None)
