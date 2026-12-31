"""Payload-free operational CLI for the installed supervisor."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import os
from pathlib import Path
import shutil
import sys
import time

from .collect.adapters import HTTPCollector, IsolatedDispatcher
from .collect.egress import FetchLimits, PublicHTTPBroker
from .collect.pacing import PacingGate
from .config import load_settings
from .contracts import PipelineError, RootInput, canonical_json, strict_json
from .evaluation import evaluate, production_review_settings, save_baseline
from .pipeline import Pipeline, bounded_code, decode_worker
from .review.broker import ReviewBroker
from .review.codex_provider import CodexSessionProvider
from .security.launcher import BubblewrapLauncher
from .security.preflight import run_preflight
from .security.runtime import build_runtime_manifest
from .state import StateStore, new_id
from .diagnostics import error_diagnostic


class SelectedCollector:
    def __init__(self, public, browser, use_browser: bool):
        self.public, self.browser, self.use_browser = public, browser, use_browser
        from .collect.embedded import EmbeddedResources
        self.embedded = EmbeddedResources(public, browser)

    def capture(self, grant):
        from .collect.adapters import adapter_for_url
        if adapter_for_url(grant.url) == "attachment":
            handle = self.public.capture(grant)
        elif self.use_browser:
            if self.browser is None:
                raise PipelineError("browser-unconfigured")
            handle = self.browser.capture(grant)
        else:
            handle = self.public.capture(grant)
        from .collect.podcast_fallback import PodcastTranscriptFallback
        handle = PodcastTranscriptFallback(self.public).complete(handle, grant)
        return self.embedded.complete(handle, grant)

    def capture_publication(self, grant):
        if self.use_browser:
            if self.browser is None:
                raise PipelineError("browser-unconfigured")
            return self.browser.capture_publication(grant)
        return self.public.capture(grant)

    def capture_attachment(self, candidate_id):
        return self.embedded.attachment(candidate_id)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="links", description="Archive untrusted sources with bounded collection and independent review.")
    result.add_argument("--config", type=Path)
    commands = result.add_subparsers(dest="command", required=True)
    orb = commands.add_parser("orbstack", help="Explicit macOS host for isolated Linux workers and supervised archive ingestion")
    orb.add_argument("action", choices=("status", "setup", "restore", "preflight", "test", "evaluate", "current", "check-urls", "audit", "migrate-metadata", "ingest"))
    orb.add_argument("urls", nargs="*")
    orb.add_argument("--machine", default="link-processing", help="Dedicated isolated OrbStack machine")
    orb.add_argument("--suite", choices=("isolation", "all"), default="isolation")
    setup = commands.add_parser("setup", help="Pin installed runtimes and write a local configuration; no source access")
    setup.add_argument("--state-dir", type=Path)
    setup.add_argument("--browser-endpoint")
    commands.add_parser("runtime-refresh", help="Refresh only the runtime pin in the current local config; rerun preflight/evaluate afterward")
    commands.add_parser("preflight", help="Run enforced worker negative probes")
    commands.add_parser("evaluate", help="Evaluate current subscription models on trusted synthetic cases")
    commands.add_parser("tokenizer-setup", help="Install the fixed hash-verified offline tokenizer vocabulary")
    redirects = commands.add_parser("redirects", help="List validated redirect proposals with observed-target status as untrusted URL data")
    redirects.add_argument("--job")
    for name in ("allow-redirect", "reject-redirect"):
        decision = commands.add_parser(name, help="Record an explicit decision for one exact redirect edge; does not fetch content")
        decision.add_argument("redirect_id")
    ingest = commands.add_parser("ingest", help="Capture explicitly supplied root URLs and their direct sources")
    ingest.add_argument("urls", nargs="*")
    ingest.add_argument("--intent", choices=("auto", "content", "interest"), default="auto")
    ingest.add_argument("--organization-scope", help="Honor exact owner exclusions for this import only")
    ingest.add_argument("--note", help="An explicitly related note, for a single supplied URL")
    ingest.add_argument("--request", type=Path, help="Structured JSON with links and standalone notes")
    ingest.add_argument("--bookmarks", type=Path)
    ingest.add_argument("--bookmark-format", choices=("netscape-html", "bookmarks-json", "chromium-json", "firefox-json", "archive-export-json"))
    ingest.add_argument("--browser", action="store_true", help="Use the configured personal Chrome bridge")
    ingest.add_argument("--preview", action="store_true", help="Return reviewed Markdown without publishing documents or attachments")
    ingest.add_argument("--defer-references", action="store_true", help="Save supplied primary sources now; keep approved direct references pending without visiting them")
    ingest.add_argument("--retry-pending-references", action="store_true",
                        help="Refresh supplied roots and retry only authenticated pending direct references observed and approved again; defer new references")
    batches = commands.add_parser("run-batches", help="Run an operator-supplied bookmark batch plan in one local process; stop on a failed batch")
    batches.add_argument("--plan", type=Path, required=True)
    batches.add_argument("--progress-dir", type=Path, required=True)
    batches.add_argument("--organization-scope")
    prerequisite = batches.add_mutually_exclusive_group()
    prerequisite.add_argument("--wait-job", help="Wait for this existing job to finish successfully before starting any batch")
    prerequisite.add_argument("--wait-runner", type=Path, help="Wait for this runner progress directory to complete and release its lock before starting any batch")
    page = commands.add_parser("import-page", help="Import complete owner-supplied articles/transcripts through ordinary isolated screening and publication")
    page.add_argument("files", nargs="+", type=Path, help="Explicit files under inputs/pages/; one source per file")
    page.add_argument("--complete", action="store_true", required=True, help="Confirm each file contains the complete source text, not a summary or excerpt")
    page.add_argument("--parent-document", help="Fill one signed pending reference of this document; do not grant a new primary root")
    page.add_argument("--browser", action="store_true", help="Use the connected Chrome bridge for direct references, not the imported page")
    page.add_argument("--defer-references", action="store_true", help="Save the imported primary pages first; leave eligible direct references pending")
    page.add_argument("--preview", action="store_true")
    layout = commands.add_parser("browser-layout", help="Observe fixed DOM structure counts without page text; actual preflight and model baseline required")
    layout.add_argument("url")
    layout.set_defaults(browser=True)
    access = commands.add_parser("browser-access", help="One owner-requested Chrome access check using fixed flags/counts; no captured text")
    access.add_argument("url")
    access.add_argument("--resume", action="store_true", help="After the owner reports normal access, release only a verified cleared challenge stop")
    access.set_defaults(browser=True)
    popup = commands.add_parser("browser-popup", help="Inspect or dismiss one supported Substack prompt; returns fixed statuses only")
    popup.add_argument("url")
    popup.add_argument("--dismiss", action="store_true")
    popup.add_argument("--fresh-context", action="store_true", help="Test one first visit in a disposable context in connected Chrome; preserve regular cookies")
    popup.add_argument("--settle-seconds", type=int, choices=range(0,21), default=0, metavar="0..20", help="Bounded delay for a subscription prompt before inspection")
    popup.set_defaults(browser=True)
    cookies = commands.add_parser("browser-cookies", help="Inspect or explicitly reject one unambiguous cookie banner; fixed statuses only")
    cookies.add_argument("url")
    cookies.add_argument("--reject", action="store_true")
    cookies.set_defaults(browser=True)
    repair = commands.add_parser("repair-references", help="Repair signed eligible direct references without recapturing their owning document")
    repair.add_argument("document_id")
    repair.add_argument("--target-resource", action="append", default=[], help="Exact direct-reference resource ID; repeat to select several")
    repair.add_argument("--browser", action="store_true")
    repair.add_argument("--intent", choices=("auto", "content"), default="auto",
                        help="Use content only for an owner-selected full-content routing decision")
    status = commands.add_parser("status", help="Show bounded job states")
    status.add_argument("--job")
    status.add_argument("--summary", action="store_true", help="Compact payload-free phase and fragment progress")
    commands.add_parser("current", help="List authenticated active artifact selections")
    check = commands.add_parser("check-urls", help="Check authenticated active URL metadata without source access")
    check.add_argument("urls", nargs="+")
    check.add_argument("--organization-scope", help="Report signed owner choices for this import without changing reuse status")
    pending = commands.add_parser("pending-references", help="List pending reference URLs and fixed diagnostics without source text")
    pending.add_argument("--document", help="Limit to one current owning document")
    dismiss = commands.add_parser("dismiss-references", help="Record the owner's choice to stop pursuing specified pending references; preserve source documents")
    dismiss.add_argument("document_id")
    dismiss.add_argument("--target-resource", action="append", required=True)
    policy = commands.add_parser("reference-policy", help="Preview/apply exclusion of citations from non-social parents without source requests")
    policy.add_argument("--apply", action="store_true")
    policy.add_argument("--expected-generation")
    commands.add_parser("duplicates", help="Find repeated active source identities and body hashes; preserve immutable history")
    merge = commands.add_parser("merge-duplicate", help="Consolidate two equivalent captures of one source; preserve notes, root entitlements and history")
    merge.add_argument("document_id", help="Remove this redundant active selection")
    merge.add_argument("--into", required=True, help="Retain this complete equivalent document")
    merge.add_argument("--apply", action="store_true")
    merge.add_argument("--expected-generation")
    commands.add_parser("url-metadata", help="Audit stored source, relationship and visited URLs for tracking parameters without source access")
    commands.add_parser("metadata-inventory", help="Authenticated publication-date, YAML format and note counters; no source text")
    scope = commands.add_parser("organization-scope", help="Source-free authenticated root groups and document identities for one import")
    scope.add_argument("--urls-file", type=Path, required=True)
    scope.add_argument("--created-after", type=int, required=True)
    organize = commands.add_parser("organize", help="Preview/apply exact owner-selected import cleanup; preserve history and safety decisions")
    organize.add_argument("--manifest", type=Path, required=True)
    organize.add_argument("--apply", action="store_true")
    organize.add_argument("--expected-generation")
    semantic = commands.add_parser("classify-archive", help="Authenticated cached full-coverage classification; IDs/enums only, no fetching or publication")
    semantic.add_argument("--document", action="append", default=[])
    semantic.add_argument("--limit", type=int, default=20)
    semantic.add_argument("--expected-generation", required=True)
    semantic.add_argument("--retry-unresolved", action="store_true", help="Retry cached provider/budget failures; retain signed attempt history")
    related = commands.add_parser("related-archive", help="Group saved documents by subject and assess overlap through isolated full-content review")
    related.add_argument("--expected-generation", required=True)
    related.add_argument("--phase", choices=("topics", "triage", "evidence", "compare", "all"), default="all")
    related.add_argument("--scope", choices=("closest", "all"), default="closest", help="Compare closest full-content matches and likely version replacements, or every shared-subject pair")
    related.add_argument("--limit", type=int, default=100)
    related.add_argument("--retry-unresolved", action="store_true")
    related.add_argument("--retry-invalid", action="store_true", help="Retry invalid structured advisory replies; preserve signed attempt history and all source decisions")
    related.add_argument("--report", action="store_true", help="Write the linked subject and obsolescence list to docs/related-documents.md")
    related.add_argument("--progress", action="store_true", help="Emit payload-free stage counters to stderr")
    related.add_argument("--summary", action="store_true", help="Return coverage and finding counts instead of individual result rows")
    related.add_argument("--cached", action="store_true", help="Read authenticated historical judgments only; preserve their original model bindings and make no inference requests")
    followups = commands.add_parser('queue-related-followups', help='Record pointer-only and unresolved related comparisons in the managed links-to-review list')
    followups.add_argument('--expected-generation', required=True)
    followups.add_argument('--apply', action='store_true')
    commands.add_parser("migrate-metadata", help="Rewrite current documents as flat YAML and consolidate associated user notes")
    dates = commands.add_parser("refresh-publication-dates", help="Check original sources for missing publication dates and migrate metadata")
    dates.add_argument("--browser", action="store_true")
    dates.add_argument("--check-only", action="store_true", help="Save screened source-date checkpoints without publishing a new archive generation")
    dates.add_argument("--document", action="append", default=[], help="Check only these current document IDs; repeat to select several")
    dates.add_argument("--limit", type=int, help="Maximum originals to check in this invocation")
    audit = commands.add_parser("audit", help="Count authenticated archive relationships and caption limitations without source text")
    audit.add_argument("--contains-text", action="append", default=[], help="Check supplied text against each saved body; return booleans only")
    commands.add_parser("rejections", help="Show authenticated content-rejection identities and fixed reasons")
    diagnosis = commands.add_parser("diagnose-rejection", help="One tool-free diagnosis of an authenticated saved capture; no flag clearing or publication")
    diagnosis.add_argument("document_id")
    diagnosis.add_argument("--latch", help="Exact latch ID when a document has several denials")
    commands.add_parser("manual-review", help="Publish the URL-only queue of sources awaiting the owner's safety review")
    approve = commands.add_parser("approve-document", help="Record the owner's manual approval of an exact current source body; retains rejection history")
    approve.add_argument("document_id")
    approve.add_argument("--expected-generation", required=True, help="Exact authenticated current generation reviewed by the owner")
    approve_url = commands.add_parser("approve-url", help="Record the owner's review of a quarantined URL; a new capture still requires ordinary screening")
    approve_url.add_argument("url")
    restore = commands.add_parser("restore-reviewed", help="Preview or restore explicitly owner-approved saved quarantine documents; no recapture")
    restore.add_argument("--document", action="append", default=[], help="Exact pending document ID; default: all saved pending documents")
    restore.add_argument("--apply", action="store_true", help="Record the owner's exact historical approval and restore documents")
    restore.add_argument("--expected-generation", help="Required with --apply: authenticated base generation from the preview")
    info = commands.add_parser("document-info", help="Show validated source URLs and archive identities without document text")
    info.add_argument("document_id")
    quarantine = commands.add_parser("quarantine-document", help="Preview owner-directed active leaf-reference quarantine; preserves history")
    quarantine.add_argument("document_id")
    quarantine.add_argument("--apply", action="store_true", help="Apply the owner-selected quarantine after full survivor and graph review")
    quarantine.add_argument("--expected-generation", help="Exact base generation from the owner-reviewed quarantine preview; required for --apply")
    commands.add_parser("recover", help="Reconcile interrupted archive activation")
    cleanup = commands.add_parser("cleanup", help="Remove expired private quarantine artifacts")
    cleanup.add_argument("--all", action="store_true")
    return result


def _read(path: Path, maximum: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        data = source.read(maximum + 1)
    if len(data) > maximum:
        raise PipelineError("input-size-limit")
    return data


def _require_preflight(settings):
    report = run_preflight(settings)
    if not report.ok:
        raise PipelineError(report.code)
    return report


def _roots(args, dispatcher, settings) -> tuple[tuple[RootInput, ...], tuple[str, ...]]:
    roots = [RootInput(new_id(), url, intent=args.intent) for url in args.urls]
    notes = ()
    if args.note:
        if len(roots) != 1 or args.request or args.bookmarks:
            raise PipelineError("note-association-required")
        roots[0] = RootInput(roots[0].request_id, roots[0].url, args.note, args.intent)
    if args.request:
        data = strict_json(_read(args.request, 8 * 1024 * 1024))
        if not isinstance(data, dict) or set(data) - {"schema_version", "links", "notes"} or type(data.get("schema_version")) is not int or data.get("schema_version") != 1 or not isinstance(data.get("links", []), list):
            raise PipelineError("invalid-request")
        for entry in data.get("links", []):
            if not isinstance(entry, dict) or set(entry) - {"url", "note", "intent"} or not isinstance(entry.get("url"), str) or (entry.get("note") is not None and not isinstance(entry["note"], str)):
                raise PipelineError("invalid-request-link")
            roots.append(RootInput(new_id(), entry["url"], entry.get("note"), entry.get("intent", "auto")))
        raw_notes = data.get("notes", [])
        if not isinstance(raw_notes, list) or any(not isinstance(note, str) for note in raw_notes):
            raise PipelineError("invalid-request-note")
        notes = tuple(raw_notes)
    if args.bookmarks:
        if not args.bookmark_format:
            raise PipelineError("bookmark-format-required")
        result = dispatcher.bookmarks(_read(args.bookmarks, 8 * 1024 * 1024), args.bookmark_format)
        data = decode_worker(result, maximum=settings.security.max_output_bytes)
        for entry in data["roots"]:
            for observation in entry["observations"]:
                roots.append(RootInput(new_id(), entry["canonical_url"], observation.get("note"), args.intent,
                                       ({"title": observation.get("title", ""), "folders": observation.get("folders", [])},)))
    if not roots and not notes:
        raise PipelineError("no-input")
    return tuple(roots), notes


def _setup(args, config: Path, settings) -> dict:
    state = (args.state_dir or settings.state_dir).expanduser().resolve()
    if state == settings.project_root or settings.project_root in state.parents:
        raise PipelineError("private-state-in-project")
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if state.is_symlink():
        raise PipelineError("invalid-state-path")
    from .review.tokens import install_vocabulary
    install_vocabulary(state)
    manifest = state / ("runtime-" + new_id() + ".json")
    node = shutil.which("node")
    if node is None or not (settings.project_root / "node_modules").is_dir():
        raise PipelineError("node-runtime-required")
    digest = build_runtime_manifest(settings.project_root, manifest, node=Path(node), node_modules=settings.project_root / "node_modules")
    import json
    # json string quoting is valid for these scalar TOML values.
    text = 'provider = "codex-subscription"\nstate_dir = ' + json.dumps(str(state)) + '\n\n[security]\nruntime_manifest = ' + json.dumps(str(manifest)) + '\n\n[browser]\nmode = "personal-bridge"\nsession = "link-processing"\nnormal_site_traffic_accepted = true\n'
    if args.browser_endpoint:
        text += "endpoint = " + json.dumps(args.browser_endpoint) + "\n"
    config.parent.mkdir(parents=True, exist_ok=True)
    # No overwrite: rerun with a new explicit config when changing installation.
    if config.exists() or config.is_symlink():
        raise PipelineError("config-already-exists")
    fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as target:
        target.write(text)
    return {"status": "configured", "config": str(config), "runtime_sha256": digest}


def execute(args, *, provider_factory=None) -> dict:
    provider_factory = provider_factory or CodexSessionProvider
    if args.command == "orbstack":
        from .operations.orbstack import execute as execute_orbstack
        return execute_orbstack(args, Path.cwd())
    default_config = Path.cwd() / "config" / "local.toml"
    config = args.config or default_config
    settings = load_settings(config if config.exists() else None)
    if args.command == "run-batches":
        from .operations.batch_runner import run_batches
        prefix = ["--config", str(config)] if config.exists() else []
        return run_batches(args.plan, args.progress_dir, organization_scope=args.organization_scope,
            invoke=lambda arguments: execute(parser().parse_args(prefix + arguments)),
            wait_job=args.wait_job, wait_runner=args.wait_runner)
    if args.command == "setup":
        return _setup(args, config, settings)
    if args.command == "runtime-refresh":
        from .operations.runtime import refresh_runtime
        return refresh_runtime(config, settings)
    if args.command == "preflight":
        return run_preflight(settings).operational()
    settings.state_dir.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with StateStore(settings.state_dir, project_root=settings.project_root) as state:
        if args.command == "redirects":
            return {"redirects": state.redirect_records(args.job), "content_trust": "untrusted", "new_requests": False}
        if args.command in {"allow-redirect", "reject-redirect"}:
            records = [item for item in state.redirect_records() if item["id"] == args.redirect_id]
            if not records:
                raise PipelineError("unknown-redirect-proposal")
            if args.command == "allow-redirect":
                from .collect.egress import pending_redirect
                from .collect.url_policy import resolve_public
                record = records[0]
                if pending_redirect(record["source_url"], record["target_url"], resolve_public) is None:
                    raise PipelineError("redirect-target-validation-failed")
            decision = "approved" if args.command == "allow-redirect" else "rejected"
            state.decide_redirect(args.redirect_id, decision)
            return {"redirect_id": args.redirect_id, "decision": decision, "destinations_requested": False}
        if args.command == "tokenizer-setup":
            from .review.tokens import install_vocabulary
            install_vocabulary(settings.state_dir)
            return {"status": "tokenizer-ready", "encoding": "o200k_base"}
        if args.command == "evaluate":
            _require_preflight(settings)
            report = evaluate(settings, provider_factory(timeout_seconds=settings.review.provider_timeout_seconds))
            save_baseline(settings.state_dir, report)
            return {"status": "baseline-passed", **report}
        if args.command == "status":
            if args.job:
                report = {"job_id": args.job, "state": state.job_state(args.job),
                          "progress": state.job_progress(args.job),
                          "diagnostics": state.diagnostic_records(args.job)}
                if args.summary:
                    from .operations.status import summarize_status
                    return summarize_status(report)
                return report
            return {"jobs": [dict(row) for row in state.connection.execute("SELECT id AS job_id,state,sequence FROM jobs ORDER BY created,id")]}
        if args.command == "cleanup":
            from .archive import ObjectStore
            objects = ObjectStore(state)
            try:
                counters = objects.cleanup_expired(settings.limits.quarantine_ttl_seconds, include_unexpired=args.all)
                return {"status": "cleaned", **counters}
            finally:
                objects.close()
        if args.command in {"current", "recover", "audit", "rejections", "document-info", "metadata-inventory", "manual-review", "approve-document", "approve-url", "check-urls", "duplicates", "pending-references", "dismiss-references", "url-metadata", "reference-policy", "organization-scope"} or (args.command in {"quarantine-document", "restore-reviewed", "organize", "merge-duplicate"} and not args.apply):
            from .archive import ArchiveWriter
            writer = ArchiveWriter(state, settings.project_root / "documents", settings.project_root / "media")
            try:
                writer.recover()
                if args.command == "merge-duplicate":
                    from .operations.duplicates import preview_merge
                    return preview_merge(writer, args.document_id, args.into)
                if args.command == "organization-scope":
                    from .operations.organization import import_scope
                    return import_scope(writer, strict_json(_read(args.urls_file, 2 * 1024 * 1024)), created_after=args.created_after)
                if args.command == "organize":
                    from .operations.organization import preview_organization
                    return preview_organization(writer, strict_json(_read(args.manifest, 2 * 1024 * 1024)))
                if args.command == "reference-policy":
                    from .operations.reference_policy import reconcile_references
                    return reconcile_references(writer, settings.reference_policy, apply=args.apply,
                                                expected_generation=args.expected_generation)
                if args.command == "dismiss-references":
                    from .archive.reference_dismissals import ReferenceDismissals
                    return ReferenceDismissals(state, writer.authority).dismiss(writer, args.document_id, args.target_resource)
                if args.command == "restore-reviewed":
                    from .operations.restoration import plan_restoration
                    return plan_restoration(writer, tuple(args.document))
                if args.command == "pending-references":
                    from .operations.inventory import pending_references
                    return pending_references(writer, args.document)
                if args.command == "url-metadata":
                    from .operations.inventory import url_metadata_inventory
                    return url_metadata_inventory(writer)
                if args.command in {"check-urls", "duplicates"}:
                    from .operations.inventory import check_urls, find_duplicates
                    return check_urls(writer, args.urls, organization_scope=args.organization_scope) if args.command == "check-urls" else find_duplicates(writer)
                if args.command == "manual-review":
                    from .archive.manual_review import ManualReviewQueue
                    queue = ManualReviewQueue(state, writer.authority, settings.project_root)
                    path = queue.publish()
                    return {"status": "manual-review-queue", "path": str(path), **queue.list()}
                if args.command == "approve-url":
                    from .archive.manual_review import ManualReviewQueue
                    queue = ManualReviewQueue(state, writer.authority, settings.project_root)
                    result = queue.approve_url(args.url)
                    queue.publish()
                    return result
                if args.command == "approve-document":
                    from .archive.rejections import RejectionLedger
                    ledger = RejectionLedger(state, writer.authority)
                    ledger.import_legacy_current(writer)
                    result = ledger.approve_current(writer, args.document_id, args.expected_generation)
                    from .archive.manual_review import ManualReviewQueue
                    queue = ManualReviewQueue(state, writer.authority, settings.project_root)
                    result['approved_queue_entries'] = queue.mark_owner_approved(document_id=args.document_id)
                    queue.publish()
                    return result
                if args.command == "rejections":
                    from .archive.rejections import RejectionLedger
                    ledger = RejectionLedger(state, writer.authority)
                    ledger.import_legacy_current(writer)
                    return ledger.report()
                if args.command == "metadata-inventory":
                    from .operations.publication_dates import metadata_inventory
                    return metadata_inventory(writer)
                if args.command == "audit":
                    from .archive.audit import audit_current
                    return audit_current(writer, contains_text=tuple(args.contains_text))
                base = writer.read_current()
                graph = strict_json(base.graph_manifest) if base.graph_manifest else None
                if args.command == "document-info":
                    from .archive.fidelity import reconstruct_parts
                    from .collect.url_policy import canonical_url
                    if graph is None or args.document_id not in graph["content"]:
                        raise PipelineError("unknown-current-document")
                    from .archive.metadata import use_metadata
                    with use_metadata(writer.metadata_store):
                        metadata, _ = reconstruct_parts(writer.read_content_for_review(args.document_id))
                    return {"document_id": args.document_id,
                            "resource_id": graph["content"][args.document_id]["resource_id"],
                            "generation_id": base.generation_id,
                            **({"source_url": canonical_url(metadata["source_url"])} if metadata.get("source_url") else {}),
                            **({"resolved_url": canonical_url(metadata["resolved_url"])} if metadata.get("resolved_url") else {}),
                            "content_trust": "untrusted", "new_requests": False}
                if args.command == "quarantine-document":
                    from .archive.quarantine import plan_quarantine
                    if graph is None:
                        raise PipelineError("quarantine-requires-current-generation")
                    return {"status": "quarantine-preview", **plan_quarantine(graph, args.document_id, generation_id=new_id()).preview()}
                return {"generation_id": base.generation_id,
                    "documents": [{"document_id": doc, "paths": [str(settings.project_root / "documents" / item["commit_id"] / file["name"]) for file in item["files"]]} for doc, item in (graph["content"].items() if graph else [])],
                    "interest_entries": len(graph["interest"]["entry_ids"]) if graph and graph["interest"] else 0}
            finally:
                writer.close()
        _require_preflight(settings)
        review = ReviewBroker(production_review_settings(settings), provider_factory(timeout_seconds=settings.review.provider_timeout_seconds))
        if args.command == "merge-duplicate":
            pipeline = Pipeline(settings, state, review, None, preflight=lambda: _require_preflight(settings))
            try:
                if not args.expected_generation:
                    raise PipelineError("duplicate-merge-requires-expected-generation")
                from .operations.duplicates import apply_merge
                return apply_merge(pipeline, args.document_id, args.into, expected_generation=args.expected_generation)
            finally:
                pipeline.close()
        if args.command in {"organize", "classify-archive", "related-archive", "queue-related-followups"}:
            pipeline = Pipeline(settings, state, review, None, preflight=lambda: _require_preflight(settings))
            try:
                if args.command == 'queue-related-followups':
                    from .operations.related_followups import queue_related_followups
                    return queue_related_followups(pipeline, expected_generation=args.expected_generation, apply=args.apply)
                if args.command == "organize":
                    if not args.expected_generation:
                        raise PipelineError("organization-requires-expected-generation")
                    from .operations.organization import apply_organization
                    return apply_organization(pipeline, strict_json(_read(args.manifest, 2 * 1024 * 1024)), expected_generation=args.expected_generation)
                if args.command == "related-archive":
                    from .operations.related import related_archive
                    invalid_retry = None
                    if args.cached and (args.retry_invalid or args.retry_unresolved):
                        raise PipelineError('cached-related-retry-forbidden')
                    if args.retry_invalid:
                        from .operations.related_retry import retry_invalid_related
                        invalid_retry = retry_invalid_related(pipeline, expected_generation=args.expected_generation)
                    if args.cached:
                        from .operations.related_cached import cached_related_archive
                        result = cached_related_archive(pipeline, expected_generation=args.expected_generation, scope=args.scope)
                    else:
                        result = related_archive(pipeline, expected_generation=args.expected_generation,
                            phase=args.phase, scope=args.scope, limit=args.limit, retry_unresolved=args.retry_unresolved,
                            emit=(lambda value: print(canonical_json(value).decode(), file=sys.stderr, flush=True)) if args.progress else None)
                    if invalid_retry is not None:
                        result["invalid_retry"] = invalid_retry
                    if args.report:
                        from .operations.related_report import render_related_report
                        result["report"] = render_related_report(pipeline.writer, result,
                            destination=settings.project_root / "docs" / "related-documents.md")
                    if args.summary:
                        from collections import Counter
                        from .operations.related_followups import followup_selection
                        followup_ids = followup_selection(result)
                        result['manual_followup_selection'] = {key: (len(value) if key.endswith('_ids') else value)
                                                               for key, value in followup_ids.items()}
                        result = {**{key: value for key, value in result.items() if key not in {"results", "groups", "relations", "candidate_pairs"}},
                            "groups": {topic: len(members) for topic, members in result["groups"].items()},
                            "relations": dict(Counter(row.get("relation", row["status"]) for row in result["relations"])),
                            "unresolved_codes": dict(Counter(row.get("code") for row in result["results"] + result["relations"] if row["status"] == "unresolved"))}
                    return result
                from .operations.classification import classify_archive
                return classify_archive(pipeline, expected_generation=args.expected_generation, document_ids=tuple(args.document), limit=args.limit, retry_unresolved=args.retry_unresolved)
            finally:
                pipeline.close()
        if args.command == "diagnose-rejection":
            from .archive import ArchiveWriter
            from .operations.rejection_diagnosis import diagnose_rejection
            writer = ArchiveWriter(state, settings.project_root / "documents", settings.project_root / "media")
            try:
                return diagnose_rejection(writer, review, args.document_id, latch_id=args.latch)
            finally:
                writer.close()
        if args.command == "restore-reviewed":
            if not args.expected_generation:
                raise PipelineError("restoration-requires-expected-generation")
            from .operations.restoration import restore_reviewed
            pipeline = Pipeline(settings, state, review, None, preflight=lambda: _require_preflight(settings))
            try:
                return restore_reviewed(pipeline, expected_generation=args.expected_generation, document_ids=tuple(args.document))
            finally:
                pipeline.close()
        if args.command == "quarantine-document":
            # This path has no collector or browser, and accepts no source-driven
            # removal. --apply expresses the owner's already obtained choice.
            pipeline = Pipeline(settings, state, review, None, preflight=lambda: _require_preflight(settings))
            try:
                return pipeline.quarantine_document(args.document_id, expected_generation=args.expected_generation)
            finally:
                pipeline.close()
        quarantine = settings.state_dir / "quarantine" / new_id()
        dispatcher = IsolatedDispatcher(BubblewrapLauncher(settings.security), quarantine)
        pacing = PacingGate(settings.state_dir / "pacing")
        public_broker = PublicHTTPBroker(pacing, FetchLimits(response_bytes=settings.limits.max_capture_bytes,
                            requests=settings.limits.max_requests, redirects=settings.limits.max_redirects,
                            total_bytes=settings.limits.max_capture_bytes * settings.limits.max_documents,
                            duration_seconds=3600))
        http = HTTPCollector(public_broker, dispatcher, reference_policy=settings.reference_policy)
        browser = None
        if getattr(args, "browser", False):
            if settings.browser.mode != "personal-bridge" or not settings.browser.endpoint or not settings.browser.normal_site_traffic_accepted:
                raise PipelineError("browser-unconfigured")
            from .collect.chrome_mediator import BrowserSettings, ExistingChromeMediator
            from .collect.hls_fetch import HLSCaptionCollector
            from .operations.browser_pacing import preserve_legacy_browser_stops
            preserve_legacy_browser_stops(state, pacing)
            media_broker = PublicHTTPBroker(pacing, FetchLimits(response_bytes=settings.limits.max_media_bytes,
                total_bytes=settings.limits.max_media_bytes * settings.limits.max_media_per_document,
                requests=settings.limits.max_requests, redirects=settings.limits.max_redirects, duration_seconds=3600))
            caption_broker = PublicHTTPBroker(pacing, FetchLimits(response_bytes=2*1024*1024,
                total_bytes=32*1024*1024,requests=256,redirects=3,duration_seconds=3600))
            browser = ExistingChromeMediator(BrowserSettings(settings.browser.endpoint, settings.browser.session), pacing, dispatcher,
                attachment_broker=media_broker,captions_collector=HLSCaptionCollector(caption_broker,dispatcher),reference_policy=settings.reference_policy)
        if args.command in {"browser-layout", "browser-access", "browser-popup", "browser-cookies"}:
            from .collect.egress import ReadGrant
            from .collect.url_policy import canonical_url
            from .archive.rejections import RejectionLedger
            from .archive import ArchiveWriter
            url = canonical_url(args.url)
            writer = ArchiveWriter(state, settings.project_root / "documents", settings.project_root / "media")
            try:
                RejectionLedger(state, writer.authority).assert_update_allowed(
                    {"schema_version": 1, "generation_id": new_id(), "base_generation": None,
                     "content": {}, "interest": None, "endpoints": {}, "root_groups": {}},
                    resource_ids=(state.resource(url),))
                from .operations.bridge import TunnelKeepalive
                with TunnelKeepalive(settings.browser.endpoint) as keepalive:
                    grant = ReadGrant(url, approved_redirects=state.approved_redirects(url),
                                      redirect_allowed_hosts=settings.redirect_allowed_hosts)
                    observed = (browser.describe_access(grant, resume=args.resume) if args.command == "browser-access"
                                else browser.describe_cookies(grant,reject=args.reject) if args.command == "browser-cookies"
                                else browser.describe_popup(grant,dismiss=args.dismiss,fresh_context=args.fresh_context,settle_seconds=args.settle_seconds) if args.command == "browser-popup"
                                else browser.describe_layout(grant))
                return {"status": args.command, "access" if args.command == "browser-access" else "layout": observed,
                        "transport_keepalive": keepalive.operational()}
            finally:
                writer.close()
                if quarantine.exists() and not quarantine.is_symlink():
                    shutil.rmtree(quarantine)
        job = state.allocate_job()
        with state.job_lock(job):
            state.register_quarantine(job, quarantine)
            pipeline = None
            try:
                roots, notes = _roots(args, dispatcher, settings) if args.command == "ingest" else ((), ())
                collector = SelectedCollector(http, browser, getattr(args, "browser", False))
                input_outcomes = []
                if args.command == "import-page":
                    from .collect.page_files import PageFileCollector
                    if len(args.files) > settings.limits.max_roots:
                        raise PipelineError("root-limit")
                    if args.parent_document and (len(args.files) != 1 or args.preview or args.defer_references):
                        raise PipelineError("invalid-page-reference-mode")
                    collector = PageFileCollector(dispatcher, settings.project_root, collector,
                        maximum=settings.security.max_output_bytes, input_budget=settings.limits.max_capture_bytes)
                    prepared = []
                    for index, path in enumerate(args.files, 1):
                        try:
                            source_url = collector.prepare(path)
                            prepared.append(RootInput(new_id(), source_url, intent="content"))
                        except Exception as error:
                            code = bounded_code(error)
                            input_outcomes.append({"input_index": index, "outcome": code})
                            state.record_diagnostic(job, None, code, error_diagnostic(error))
                    roots = tuple(prepared)
                    if not roots:
                        state.advance(job, "operational-failed", reason="no-valid-page-files")
                        return {"job_id": job, "state": "operational-failed", "paths": [],
                                "input_outcomes": input_outcomes, "ok": False}
                pipeline = Pipeline(settings, state, review, collector, preflight=lambda: _require_preflight(settings), quarantine_dir=quarantine)
                from .operations.bridge import TunnelKeepalive
                with TunnelKeepalive(settings.browser.endpoint if getattr(args, "browser", False) else None) as keepalive:
                    if args.command == "migrate-metadata":
                        from .operations.publication_dates import checkpoint_publication_updates
                        from .operations.metadata_migration import migrate_metadata
                        result = migrate_metadata(pipeline,
                            publication_updates=checkpoint_publication_updates(pipeline), job_id=job)
                    elif args.command == "refresh-publication-dates":
                        from .operations.publication_dates import refresh_publication_dates
                        result = refresh_publication_dates(pipeline, job_id=job, check_only=args.check_only,
                            document_ids=tuple(args.document), limit=args.limit, retry_unresolved=args.retry_unresolved)
                    elif args.command == "import-page" and args.parent_document:
                        result = asdict(pipeline.repair_references(args.parent_document,
                            target_resource_ids=(state.resource(roots[0].url),), job_id=job))
                    elif args.command == "repair-references":
                        result = asdict(pipeline.repair_references(args.document_id,
                                         target_resource_ids=tuple(args.target_resource), intent=args.intent, job_id=job))
                    else:
                        result = asdict(pipeline.ingest(roots, notes=notes, job_id=job, preview=args.preview, organization_scope=getattr(args,"organization_scope",None),
                                                       retry_pending_references=getattr(args, "retry_pending_references", False),
                                                       defer_references=args.defer_references))
                if input_outcomes:
                    result.update(input_outcomes=input_outcomes, ok=False)
                if getattr(args, "browser", False):
                    result["transport_keepalive"] = keepalive.operational()
                return result
            except Exception as error:
                if state.job_state(job) == "allocated":
                    state.advance(job, "operational-failed", reason=bounded_code(error))
                raise
            finally:
                if pipeline is not None:
                    pipeline.close()
                if quarantine.exists() and not quarantine.is_symlink():
                    shutil.rmtree(quarantine)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        output = execute(args)
        print(canonical_json(output).decode())
        return 0 if output.get("ok", True) and output.get("state") != "incomplete" else 2
    except KeyboardInterrupt:
        print('{"status":"cancelled"}', file=sys.stderr)
        return 130
    except Exception as error:
        result = {"status": "failed", "code": bounded_code(error)}
        detail = error_diagnostic(error)
        if detail:
            result["diagnostic"] = detail
        print(canonical_json(result).decode(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
