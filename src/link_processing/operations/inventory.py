"""Local authenticated URL and duplicate checks; never collect source content.

Only validated URLs, archive paths, dates, IDs and counts leave this reader.
Historical revisions, multipart files and content/interest pairs are not
duplicate documents. Matching a URL grants no navigation or reuse authority.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..archive.fidelity import reconstruct_parts
from ..archive.audit import _adapter_gap
from ..archive.manual_review import ManualReviewQueue
from ..archive.metadata import use_metadata
from ..archive.rejections import RejectionLedger
from ..archive.render import parse_document
from ..collect.publication_dates import normalize_publication_date
from ..collect.url_policy import canonical_url
from ..contracts import PipelineError, strict_json


_X_HOSTS = frozenset({"x.com", "www.x.com", "twitter.com", "www.twitter.com"})
_X_STATUS = re.compile(r"/(?:[A-Za-z0-9_]+|i/web)/status/([0-9]+)/?\Z")


def url_identity(url: str) -> str:
    """Offline lookup identity; preserve nontracking queries and page paths."""
    safe = canonical_url(url)
    parsed = urlsplit(safe)
    status = _X_STATUS.fullmatch(parsed.path) if parsed.hostname in _X_HOSTS else None
    if status:
        query = urlencode([(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                           if key not in {"s", "t"}])
        return urlunsplit((parsed.scheme, "x.com", f"/i/web/status/{status[1]}", query, ""))
    return safe


@dataclass
class Record:
    identifier: str
    kind: str
    resource_id: str
    endpoint: dict
    source_url: str | None
    resolved_url: str | None
    processed: str | None
    paths: list[str]
    own_urls: set[str]
    included_urls: set[str]
    body_sha256: str | None = None
    adapter_gap: str | None = None


def _inventory(writer):
    base, parts, interest = writer.read_archive_for_review()
    graph = strict_json(base.graph_manifest) if base.graph_manifest else None
    if graph is None:
        return base, [], None
    endpoints = {(endpoint["kind"], endpoint.get("document_id", endpoint.get("entry_id"))): endpoint
                 for endpoint in graph["endpoints"].values()}
    records = []

    def add(identifier, kind, metadata, paths, body_sha256=None):
        source = canonical_url(metadata["source_url"]) if metadata.get("source_url") else None
        resolved = canonical_url(metadata["resolved_url"]) if metadata.get("resolved_url") else None
        own = {url_identity(url) for url in (source, resolved) if url}
        included = set()
        for visit in metadata.get("visited_urls", []):
            if visit.get("outcome") != "visited" or visit.get("redacted", False):
                continue
            if visit.get("role") in {"original", "redirect"}:
                own.add(url_identity(visit["url"]))
            elif visit.get("role") in {"same-document-page", "thread"}:
                included.add(url_identity(visit["url"]))
        endpoint = endpoints[(kind, identifier)]
        if kind == "content":
            from ..archive.reference_dismissals import ReferenceDismissals
            endpoint = dict(endpoint, pending_references=ReferenceDismissals(
                writer.state, writer.authority).pending(identifier, endpoint))
        records.append(Record(identifier, kind, endpoint["resource_id"], endpoint, source, resolved,
                              normalize_publication_date(metadata.get("captured_at")), paths,
                              own, included, body_sha256, _adapter_gap(metadata)))

    with use_metadata(writer.metadata_store):
        for identifier, data in sorted(parts.items()):
            metadata, _ = reconstruct_parts(data)
            selection = graph["content"][identifier]
            paths = [f"documents/{selection['commit_id']}/{file['name']}" for file in selection["files"]]
            add(identifier, "content", metadata, paths, selection["body_sha256"])
        if interest is not None:
            metadata, _ = parse_document(interest)
            for entry in metadata["entries"]:
                add(entry["entry_id"], "interest", entry, ["documents/links-to-review.md"])
    return base, records, graph


def _public_record(record):
    return {"document_id" if record.kind == "content" else "entry_id": record.identifier,
            "kind": record.kind, "resource_id": record.resource_id,
            "source_url": record.source_url, "resolved_url": record.resolved_url,
            "processed": record.processed, "paths": record.paths,
            "reference_depth": record.endpoint["reference_depth"],
            "adapter_gap": record.adapter_gap,
            "reference_count": len(record.endpoint["references"]),
            "pending_reference_count": len(record.endpoint["pending_references"])}


def url_metadata_inventory(writer):
    """Inspect stored URL fields before lookup normalization; expose no prose."""
    base, parts, interest = writer.read_archive_for_review()
    counts = Counter()
    affected = []

    def inspect(identifier, kind, metadata):
        fields = [(field, value) for field in ("source_url", "resolved_url")
                  if (value := metadata.get(field))]
        for field in ("parent_urls", "reference_urls"):
            fields.extend((field, value) for value in metadata.get(field, []))
        fields.extend(("visited_urls", visit["url"]) for visit in metadata.get("visited_urls", [])
                      if isinstance(visit, dict) and visit.get("url"))
        changes = []
        for field, value in fields:
            clean = canonical_url(value)
            counts["url_fields"] += 1
            # Use the collector's exact removal rules, without treating other
            # normalization (encoding, fragments, host casing) as tracking.
            original_pairs = parse_qsl(urlsplit(value).query, keep_blank_values=True)
            clean_pairs = parse_qsl(urlsplit(clean).query, keep_blank_values=True)
            removed = len(original_pairs) - len(clean_pairs)
            if removed:
                counts["tracking_url_fields"] += 1
                counts["tracking_parameters"] += removed
                changes.append({"field": field, "clean_url": clean,
                                "tracking_parameters": removed})
        counts["documents" if kind == "content" else "interest_entries"] += 1
        if changes:
            counts["affected_documents" if kind == "content" else "affected_interest_entries"] += 1
            affected.append({"document_id" if kind == "content" else "entry_id": identifier,
                             "kind": kind, "changes": changes})

    with use_metadata(writer.metadata_store):
        for identifier, data in sorted(parts.items()):
            metadata, _ = reconstruct_parts(data)
            inspect(identifier, "content", metadata)
        if interest is not None:
            metadata, _ = parse_document(interest)
            for entry in metadata["entries"]:
                inspect(entry["entry_id"], "interest", entry)
    return {"status": "authenticated-url-metadata-inventory", "generation_id": base.generation_id,
            "content_trust": "untrusted", "new_requests": False,
            "counts": {key: counts[key] for key in ("documents", "interest_entries", "url_fields",
                "tracking_url_fields", "tracking_parameters", "affected_documents", "affected_interest_entries")},
            "affected": affected}


def pending_references(writer, document_id=None):
    """Describe pending edges without returning source prose or granting reads."""
    from ..collect.url_policy import parse_url
    from ..diagnostics import safe_diagnostic
    from ..archive.reference_dismissals import ReferenceDismissals

    dismissals = ReferenceDismissals(writer.state, writer.authority)

    base, records, graph = _inventory(writer)
    selected = [record for record in records if record.kind == "content"
                and (document_id is None or record.identifier == document_id)]
    if document_id is not None and not selected:
        raise PipelineError("unknown-current-document")
    historical_urls = defaultdict(set)
    table = writer.state.connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                            "AND name='eligible_candidate_receipts'").fetchone()
    if table:
        from ..archive.reference_receipts import CandidateReceipts
        from ..contracts import canonical_json
        for record in selected:
            rows = writer.state.connection.execute(
                "SELECT payload,signature FROM eligible_candidate_receipts WHERE parent_document=?",
                (record.identifier,))
            for raw, signature in rows:
                data = bytes(raw)
                if not writer.authority.authenticated(CandidateReceipts.DOMAIN, data, signature):
                    raise PipelineError("inauthentic-candidate-receipt")
                item = strict_json(data)
                if not isinstance(item, dict) or canonical_json(item) != data or item.get("parent_document") != record.identifier:
                    raise PipelineError("invalid-candidate-receipt")
                if item.get("target_resource") not in record.endpoint["pending_references"]:
                    continue
                try:
                    url = parse_url(item["url"], derived=True).url
                except (ValueError, TypeError, KeyError):
                    continue
                alias = writer.state.connection.execute("SELECT resource_id FROM aliases WHERE url_key=?",
                    (hashlib.sha256(url.encode()).hexdigest(),)).fetchone()
                if alias and alias[0] == item["target_resource"]:
                    historical_urls[(record.identifier, item["target_resource"])].add(url)
    references = []
    for record in selected:
        for resource in dismissals.pending(record.identifier, record.endpoint):
            urls = set()
            for group in record.endpoint["root_groups"]:
                for member in graph["root_groups"][group]["members"]:
                    if member["resource_id"] != resource or not member.get("safe_url"):
                        continue
                    try:
                        # Graph membership is data, never a navigation grant.
                        urls.add(parse_url(member["safe_url"], derived=True).url)
                    except (ValueError, TypeError):
                        continue
            current_urls = bool(urls)
            urls.update(historical_urls[(record.identifier, resource)])
            latest = writer.state.connection.execute(
                "SELECT job_id,code,detail,at FROM job_diagnostics "
                "WHERE resource_id=? AND code NOT IN ('phase-start','phase-complete','fragment-progress') "
                "ORDER BY at DESC,rowid DESC LIMIT 1", (resource,)).fetchone()
            references.append({"document_id": record.identifier,
                "source_url": record.source_url, "resource_id": resource,
                "urls": sorted(urls), "url_evidence": ("current-inventory" if current_urls else
                    "historical-reviewed-candidate" if urls else "unavailable"),
                "latest_diagnostic": ({"job_id": latest["job_id"], "code": latest["code"],
                    "at": latest["at"], "diagnostic": safe_diagnostic(strict_json(bytes(latest["detail"])))
                    } if latest else None)})
    return {"status": "authenticated-pending-references", "generation_id": base.generation_id,
            "references": references, "count": len(references),
            "content_trust": "untrusted", "new_requests": False}


def check_urls(writer, urls, *, organization_scope=None):
    # Validate the whole request before reading captured metadata.
    from ..diagnostics import safe_diagnostic

    requested = [(canonical_url(url), url_identity(url)) for url in urls]
    organization_actions = defaultdict(set)
    if organization_scope is not None:
        from ..state import require_id
        from ..archive.organization import OwnerDecisions
        require_id(organization_scope)
        for entry in OwnerDecisions(writer.state, writer.authority).read():
            if entry['scope'] == organization_scope:
                action = entry['action']
                # Bind advisory status to the authenticated decision URL.
                # Unsigned alias rows cannot assign an owner's choice.
                organization_actions[url_identity(action['source_url'])].add(action['action'])
    base, records, graph = _inventory(writer)
    queue = ManualReviewQueue(writer.state, writer.authority, writer.documents.path.parent)
    pending = {url_identity(url) for url in queue.pending_urls()}
    ledger = RejectionLedger(writer.state, writer.authority)
    blocked_resources = set(ledger.unresolved_resources(graph)) if graph else set()
    results = []
    for url, identity in requested:
        own = [record for record in records if identity in record.own_urls]
        included = [record for record in records if identity in record.included_urls and record not in own]
        # Unsigned alias/observation rows establish an attempt only, never processing.
        candidates = {url, identity}
        aliases = set()
        for candidate in candidates:
            row = writer.state.connection.execute("SELECT resource_id FROM aliases WHERE url_key=?",
                (hashlib.sha256(candidate.encode()).hexdigest(),)).fetchone()
            if row:
                aliases.add(row[0])
        latest = None
        if aliases:
            latest = writer.state.connection.execute(
                "SELECT job_id,resource_id,code,detail,at FROM job_diagnostics "
                "WHERE resource_id IN (" + ",".join("?" for _ in aliases) + ") "
                "AND code NOT IN ('phase-start','phase-complete','fragment-progress') "
                "ORDER BY at DESC,rowid DESC LIMIT 1", tuple(sorted(aliases))).fetchone()
        is_pending = identity in pending or any(record.own_urls & pending for record in own + included)
        is_latched = any(record.resource_id in blocked_resources for record in own + included)
        if is_pending or is_latched:
            status = "pending-manual-review"
        elif any(record.kind == "content" for record in own):
            status = "processed-content"
        elif own:
            status = "processed-interest"
        elif included:
            status = "included-in-document"
        elif aliases:
            status = "recorded-not-active"
        else:
            status = "not-found"
        pending_parents = sorted(record.identifier for record in records
                                 if aliases.intersection(record.endpoint["pending_references"]))
        results.append({"url": url, "status": status, "processed": bool(own),
                        "eligible_for_reuse": bool(own) and not (is_pending or is_latched)
                            and any(record.adapter_gap is None for record in own),
                        "matches": [_public_record(record) for record in own],
                        "included_in": [_public_record(record) for record in included],
                        "pending_parent_ids": pending_parents, "manual_review_pending": is_pending,
                        "content_rejection_latched": is_latched,
                        "recorded_resource_ids": sorted(aliases),
                        "latest_diagnostic": ({"job_id": latest["job_id"],
                            "resource_id": latest["resource_id"], "code": latest["code"],
                            "at": latest["at"],
                            "diagnostic": safe_diagnostic(strict_json(bytes(latest["detail"])))
                            } if latest else None)})
        if organization_scope is not None:
            results[-1]['organization_actions'] = sorted(organization_actions[identity])
    return {"status": "authenticated-url-check", "generation_id": base.generation_id,
            **({'organization_scope': organization_scope} if organization_scope is not None else {}),
            "content_trust": "untrusted", "new_requests": False, "results": results,
            "unprocessed_urls": [result["url"] for result in results if not result["processed"]],
            "manual_review_urls": [result["url"] for result in results if result["manual_review_pending"]]}


def find_duplicates(writer):
    base, records, _ = _inventory(writer)
    parent = list(range(len(records)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    identities = {}
    for index, record in enumerate(records):
        # A resource may intentionally have both content and interest representations.
        keys = {(record.kind, "resource", record.resource_id)}
        keys.update((record.kind, "url", url) for url in record.own_urls)
        for key in keys:
            if key in identities:
                parent[find(index)] = find(identities[key])
            else:
                identities[key] = index
    groups = defaultdict(list)
    for index, record in enumerate(records):
        groups[find(index)].append(record)
    repeated_bodies = defaultdict(list)
    for record in records:
        if record.body_sha256:
            repeated_bodies[record.body_sha256].append(record.identifier)
    duplicates = [[_public_record(record) for record in group]
                  for group in groups.values() if len(group) > 1]
    counts = Counter(record.kind for record in records)
    return {"status": "authenticated-duplicate-check", "generation_id": base.generation_id,
            "new_requests": False, "content_trust": "untrusted",
            "counts": {"documents": counts["content"], "interest_entries": counts["interest"],
                       "duplicate_groups": len(duplicates)}, "duplicate_groups": duplicates,
            "identical_body_groups": [identifiers for _, identifiers in sorted(repeated_bodies.items())
                                      if len(identifiers) > 1],
            "removed_documents": 0, "historical_revisions_preserved": True}
