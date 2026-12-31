"""Exact owner-requested manual comparison pointers; source captures stay intact."""
from copy import deepcopy
from dataclasses import asdict, dataclass

from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..state import require_id, require_digest
from .authorization import descriptor_hash
from .fidelity import reconstruct_parts
from .render import parse_document, _render_encoded

REASONS = {"content": "unresolved-content-comparison", "interest": "pointer-only-evidence"}


def validate_followups(records):
    from ..collect.url_policy import canonical_url
    if not isinstance(records, list):
        raise PipelineError("invalid-review-followups")
    seen = set()
    for item in records:
        if (not isinstance(item, dict) or set(item) != {"kind", "identifier", "source_url", "reason"}
                or item["kind"] not in REASONS or item["reason"] != REASONS[item["kind"]]):
            raise PipelineError("invalid-review-followups")
        require_id(item["identifier"])
        if canonical_url(item["source_url"]) != item["source_url"] or item["source_url"] in seen:
            raise PipelineError("invalid-review-followups")
        seen.add(item["source_url"])
    return records


def followup_markdown(records, entries):
    """Fixed text only; existing normal pointers link to their original entry."""
    validate_followups(records)
    if not records:
        return ""
    known = {entry["source_url"]: entry["entry_id"] for entry in entries}
    chunks = ["# Manual comparison follow-ups\n\n"]
    for kind, heading in (("content", "Unresolved content comparisons"), ("interest", "Pointer-only comparisons")):
        selected = [item for item in records if item["kind"] == kind]
        if not selected:
            continue
        chunks.append("## " + heading + "\n\n")
        for item in selected:
            if item["source_url"] in known:
                identifier = known[item["source_url"]]
                chunks.append("- [Existing saved link " + identifier + "](#" + identifier + ")\n")
            else:
                chunks.append("- <" + item["source_url"] + ">\n")
        chunks.append("\n")
    return "".join(chunks)


def select_followups(writer, base, document_ids, pointer_ids):
    from ..collect.url_policy import canonical_url
    from .manual_review import ManualReviewQueue
    from .rejections import RejectionLedger
    RejectionLedger(writer.state, writer.authority).assert_update_allowed(base)
    if base["interest"] is None:
        raise PipelineError("review-followups-require-interest-list")
    old_meta, _ = parse_document(writer._snapshot(base["interest"]))
    entries = {entry["entry_id"]: entry for entry in old_meta["entries"]}
    queue = ManualReviewQueue(writer.state, writer.authority, writer.documents.path.parent)
    result = []
    for kind, identifiers in (("content", document_ids), ("interest", pointer_ids)):
        for identifier in sorted(set(identifiers)):
            require_id(identifier)
            if kind == "content":
                if identifier not in base["content"]:
                    raise PipelineError("unknown-current-document")
                metadata, _ = reconstruct_parts(writer._read_content(base["content"][identifier]))
            else:
                if identifier not in entries:
                    raise PipelineError("unknown-current-interest-entry")
                metadata = entries[identifier]
            url = canonical_url(metadata["source_url"])
            if kind == "content":
                queue.assert_source_allowed(url)
            result.append({"kind": kind, "identifier": identifier, "source_url": url, "reason": REASONS[kind]})
    if not result:
        raise PipelineError("empty-review-followups-selection")
    return result


def updated_snapshot(writer, base, selected, *, revision_id, generation_id):
    from .interests import prepare_snapshot
    old_meta, old_body = parse_document(writer._snapshot(base["interest"]))
    prior = validate_followups(old_meta.get("manual_followups", []))
    records = deepcopy(prior)
    known = {item["source_url"] for item in records}
    for item in selected:
        if item["source_url"] not in known:
            records.append(deepcopy(item))
            known.add(item["source_url"])
    # Require the original list to be canonical before extending it. Its normal
    # entries and previous follow-up rows are byte-for-byte preserved.
    old_proposal = prepare_snapshot(tuple(old_meta["entries"]), revision_id=old_meta["revision_id"],
        base_revision=None, generation_id=old_meta["generation_id"], max_bytes=64 * 1024 * 1024,
        manual_followups=prior)
    if parse_document(old_proposal.snapshot)[1] != old_body:
        raise PipelineError("noncanonical-review-followups-list")
    proposal = prepare_snapshot(tuple(old_meta["entries"]), revision_id=revision_id,
        base_revision=base["interest"]["revision_id"], generation_id=generation_id,
        max_bytes=64 * 1024 * 1024, manual_followups=records)
    metadata = deepcopy(old_meta)
    metadata.update(revision_id=revision_id, generation_id=generation_id, manual_followups=records)
    return _render_encoded(metadata, parse_document(proposal.snapshot)[1]), records


@dataclass(frozen=True)
class ReviewFollowupsPermit:
    schema_version: int
    base_generation: str
    base_sha256: str
    document_ids: list
    pointer_ids: list
    bundle_sha256: str
    signature: str


def authorize_followups(authority, bundle, approval, base, document_ids, pointer_ids):
    authority.verify(bundle, approval)
    payload = {"schema_version": 1, "base_generation": base["generation_id"], "base_sha256": sha256_bytes(canonical_json(base)),
        "document_ids": sorted(set(document_ids)), "pointer_ids": sorted(set(pointer_ids)), "bundle_sha256": descriptor_hash(bundle)}
    return ReviewFollowupsPermit(**payload, signature=authority.sign("review-followups-permit-v1", canonical_json(payload)))


def verify_followups(authority, permit, *, bundle_sha256, graph, base=None):
    if not isinstance(permit, ReviewFollowupsPermit) or type(permit.schema_version) is not int or permit.schema_version != 1:
        raise PipelineError("invalid-review-followups-permit")
    require_id(permit.base_generation)
    require_digest(permit.base_sha256)
    require_digest(permit.bundle_sha256)
    for identifiers in (permit.document_ids, permit.pointer_ids):
        if not isinstance(identifiers, list) or identifiers != sorted(set(identifiers)):
            raise PipelineError("invalid-review-followups-permit")
        for identifier in identifiers:
            require_id(identifier)
    if not permit.document_ids and not permit.pointer_ids:
        raise PipelineError("invalid-review-followups-permit")
    payload = {key: value for key, value in asdict(permit).items() if key != "signature"}
    if (bundle_sha256 != permit.bundle_sha256 or graph["base_generation"] != permit.base_generation
            or not authority.authenticated("review-followups-permit-v1", canonical_json(payload), permit.signature)):
        raise PipelineError("inauthentic-review-followups-permit")
    if base is not None:
        if sha256_bytes(canonical_json(base)) != permit.base_sha256:
            raise PipelineError("stale-review-followups-permit")
        expected = deepcopy(base)
        expected.update(generation_id=graph["generation_id"], base_generation=base["generation_id"], interest=graph["interest"])
        if graph != expected or graph["interest"]["entry_ids"] != base["interest"]["entry_ids"]:
            raise PipelineError("invalid-review-followups-graph")


def check_followups(writer, bundle, graph, base, permit):
    verify_followups(writer.authority, permit, bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
    if bundle.files or bundle.interest_snapshot is None:
        raise PipelineError("review-followups-source-change")
    interest = graph["interest"]
    if interest["commit_id"] != bundle.bundle_id or interest["revision_id"] == base["interest"]["revision_id"]:
        raise PipelineError("review-followups-selection-change")
    selected = select_followups(writer, base, permit.document_ids, permit.pointer_ids)
    expected, _ = updated_snapshot(writer, base, selected, revision_id=interest["revision_id"], generation_id=graph["generation_id"])
    if bundle.interest_snapshot != expected:
        raise PipelineError("review-followups-list-change")
