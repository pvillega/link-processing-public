"""Exact owner-requested duplicate consolidation, independent of safety flags."""
from copy import deepcopy
from dataclasses import asdict, dataclass

from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..state import require_id, require_digest
from .authorization import descriptor_hash, filename
from .fidelity import reconstruct_parts
from .notes import render_notes
from .provenance import metadata_relations
from .relations import validate_graph
from .render import parse_document


def equivalent_bodies(writer, removed, retained, original):
    """Compare complete bodies, normalizing authenticated attachment paths only."""
    from ..operations.inventory import url_identity
    from .manual_review import ManualReviewQueue
    values = [reconstruct_parts(original[document]) for document in (removed, retained)]
    queue = ManualReviewQueue(writer.state, writer.authority, writer.documents.path.parent)
    for metadata, _ in values:
        for field in ("source_url", "resolved_url"):
            if metadata.get(field):
                queue.assert_source_allowed(metadata[field])
    if (any("note_entries" in meta for meta, _ in values)
            or url_identity(values[0][0]["source_url"]) != url_identity(values[1][0]["source_url"])):
        raise PipelineError("duplicate-source-identity-mismatch")
    normalized = []
    attachments = []
    for document, (metadata, body) in zip((removed, retained), values):
        descriptors = []
        # Both exact path and content hash are independently authenticated.
        for ref in writer._attachment_refs(document, metadata):
            writer._verify_attachment_ref(document, ref)
            body = body.replace(ref["path"].encode(), ("archive-attachment-sha256:" + ref["sha256"]).encode())
            descriptors.append({key: value for key, value in ref.items() if key != "path"})
        normalized.append(body)
        attachments.append(sorted(descriptors, key=canonical_json))
    if normalized[0] != normalized[1] or attachments[0] != attachments[1]:
        raise PipelineError("duplicate-body-coverage-mismatch")
    return sha256_bytes(canonical_json({"body": sha256_bytes(normalized[0]), "attachments": attachments[0]}))


def merge_graph(base, removed, retained, *, generation_id):
    validate_graph(canonical_json(base))
    for identifier in (removed, retained, generation_id):
        require_id(identifier)
    if removed == retained or generation_id == base["generation_id"]:
        raise PipelineError("invalid-duplicate-target")
    identifiers = {endpoint.get("document_id"): identifier for identifier, endpoint in base["endpoints"].items() if endpoint["kind"] == "content"}
    if removed not in identifiers or retained not in identifiers:
        raise PipelineError("unknown-current-document")
    old_id, keep_id = identifiers[removed], identifiers[retained]
    if base["endpoints"][old_id]["pending_references"]:
        raise PipelineError("duplicate-merge-pending-references")
    graph = deepcopy(base)
    graph.update(generation_id=generation_id, base_generation=base["generation_id"])
    old, keep = graph["endpoints"][old_id], graph["endpoints"][keep_id]
    for field in ("parents", "references", "pending_references", "root_groups", "observation_ids"):
        keep[field] = list(dict.fromkeys(keep.get(field, []) + old.get(field, [])))
    keep["reference_depth"] = min(keep["reference_depth"], old["reference_depth"])
    del graph["endpoints"][old_id]
    del graph["content"][removed]
    for identifier, endpoint in graph["endpoints"].items():
        for field in ("parents", "references"):
            endpoint[field] = list(dict.fromkeys(keep_id if other == old_id else other for other in endpoint[field]))
            endpoint[field] = [other for other in endpoint[field] if other != identifier]
    for group in graph["root_groups"].values():
        for member in group["members"]:
            if member["endpoint_id"] == old_id:
                # The original root_resource_id and safe_url remain unchanged;
                # the signed permit/history retains the exact original member.
                member.update(endpoint_id=keep_id, resource_id=keep["resource_id"])
    validate_graph(canonical_json(graph))
    return graph


def revised_metadata(metadata, document, graph, base, removed, retained, source_urls):
    expected = deepcopy(metadata[document])
    selected = graph["content"][document]
    expected.update(revision_id=selected["revision_id"], generation_id=graph["generation_id"])
    identifier = next(key for key, endpoint in graph["endpoints"].items() if endpoint.get("document_id") == document)
    expected.update(metadata_relations(graph, identifier))
    for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
        if field in expected:
            expected[field] = [source_urls[other] for other in graph["endpoints"][identifier][relation]]
    if document == retained:
        observations = expected.setdefault("observations", [])
        known = {observation["observation_id"] for observation in observations}
        observations.extend(deepcopy(observation) for observation in metadata[removed].get("observations", []) if observation["observation_id"] not in known)
    if "note_entries" in expected:
        for entry in expected["note_entries"]:
            source = retained if entry.get("source_id") == removed else entry.get("source_id")
            if source in graph["content"]:
                selection = graph["content"][source]
                entry.update(source_id=source, source_path="../" + selection["commit_id"] + "/" + selection["files"][0]["name"])
    return expected


@dataclass(frozen=True)
class DuplicateMergePermit:
    schema_version: int
    base_generation: str
    base_sha256: str
    removed_document: str
    retained_document: str
    coverage_sha256: str
    bundle_sha256: str
    signature: str


def authorize_merge(authority, bundle, approval, base, removed, retained, coverage):
    authority.verify(bundle, approval)
    payload = {"schema_version": 1, "base_generation": base["generation_id"], "base_sha256": sha256_bytes(canonical_json(base)),
               "removed_document": removed, "retained_document": retained, "coverage_sha256": coverage, "bundle_sha256": descriptor_hash(bundle)}
    return DuplicateMergePermit(**payload, signature=authority.sign("duplicate-merge-permit-v1", canonical_json(payload)))


def verify_merge(authority, permit, *, bundle_sha256, graph, base=None):
    if not isinstance(permit, DuplicateMergePermit) or type(permit.schema_version) is not int or permit.schema_version != 1:
        raise PipelineError("invalid-duplicate-merge-permit")
    for field in ("base_generation", "removed_document", "retained_document"):
        require_id(getattr(permit, field))
    for field in ("base_sha256", "coverage_sha256", "bundle_sha256"):
        require_digest(getattr(permit, field))
    payload = {key: value for key, value in asdict(permit).items() if key != "signature"}
    if (bundle_sha256 != permit.bundle_sha256 or graph["base_generation"] != permit.base_generation
            or not authority.authenticated("duplicate-merge-permit-v1", canonical_json(payload), permit.signature)):
        raise PipelineError("inauthentic-duplicate-merge-permit")
    if base is not None:
        if sha256_bytes(canonical_json(base)) != permit.base_sha256:
            raise PipelineError("stale-duplicate-merge-permit")
        expected = merge_graph(base, permit.removed_document, permit.retained_document, generation_id=graph["generation_id"])
        if (graph["endpoints"] != expected["endpoints"] or graph["root_groups"] != expected["root_groups"]
                or set(graph["content"]) != set(expected["content"])
                or (graph["interest"] or {}).get("entry_ids") != (expected["interest"] or {}).get("entry_ids")):
            raise PipelineError("invalid-duplicate-merge-graph")


def check_merge(writer, bundle, graph, base, file_bytes, permit):
    """Writer independently repeats coverage and exact provenance checks."""
    verify_merge(writer.authority, permit, bundle_sha256=descriptor_hash(bundle), graph=graph, base=base)
    from .rejections import RejectionLedger
    RejectionLedger(writer.state, writer.authority).assert_update_allowed(base)
    if any(file.role != "markdown" for file in bundle.files):
        raise PipelineError("duplicate-attachment-change")
    original = {document: writer._read_content(selection) for document, selection in base["content"].items()}
    coverage = equivalent_bodies(writer, permit.removed_document, permit.retained_document, original)
    if coverage != permit.coverage_sha256:
        raise PipelineError("duplicate-coverage-proof-mismatch")
    metadata = {document: reconstruct_parts(parts)[0] for document, parts in original.items()}
    old_entries = {entry["entry_id"]: entry for entry in parse_document(writer._snapshot(base["interest"]))[0]["entries"]} if base["interest"] else {}
    source_urls = {identifier: metadata[endpoint["document_id"]].get("source_url") if endpoint["kind"] == "content" else old_entries[endpoint["entry_id"]]["source_url"] for identifier, endpoint in base["endpoints"].items()}
    for document, selected in graph["content"].items():
        previous = base["content"][document]
        if (selected["commit_id"] != bundle.bundle_id or selected["revision_id"] == previous["revision_id"]
                or selected["resource_id"] != previous["resource_id"]):
            raise PipelineError("duplicate-selection-change")
        bindings = writer._load_commit_envelope(previous["commit_id"])["descriptor"]["policy_bindings"]
        if bindings.get("transform") != bundle.policy_bindings.get("transform"):
            raise PipelineError("incompatible-duplicate-policy")
        files = sorted((file for file in bundle.files if file.document_id == document), key=lambda file: file.part)
        parts = tuple(file_bytes[(file.role, file.document_id, file.capture_id, filename(file))] for file in files)
        expected = revised_metadata(metadata, document, graph, base, permit.removed_document, permit.retained_document, source_urls)
        if len(parts) != len(original[document]) or reconstruct_parts(parts)[0] != expected:
            raise PipelineError("duplicate-provenance-change")
        if "note_entries" in expected:
            if (len(parts) != 1 or reconstruct_parts(parts)[1] != render_notes(expected["note_entries"]).encode()
                    or reconstruct_parts(original[document])[1] != render_notes(metadata[document]["note_entries"]).encode()):
                raise PipelineError("duplicate-note-change")
        elif any(writer._body_suffix(old) != writer._body_suffix(new) for old, new in zip(original[document], parts)):
            raise PipelineError("duplicate-body-change")
        if selected["body_sha256"] != sha256_bytes(reconstruct_parts(parts)[1]):
            raise PipelineError("duplicate-body-hash-change")
    new_entries = {entry["entry_id"]: entry for entry in parse_document(bundle.interest_snapshot)[0]["entries"]} if bundle.interest_snapshot else {}
    for identifier, entry in old_entries.items():
        expected = deepcopy(entry)
        expected.update(metadata_relations(graph, identifier))
        for relation, field in (("parents", "parent_urls"), ("references", "reference_urls")):
            if field in expected:
                expected[field] = [source_urls[other] for other in graph["endpoints"][identifier][relation]]
        if new_entries.get(identifier) != expected:
            raise PipelineError("duplicate-interest-change")
    if set(new_entries) != set(old_entries):
        raise PipelineError("duplicate-interest-change")
