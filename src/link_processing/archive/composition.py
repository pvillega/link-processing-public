"""Exact active-selection detachment for failed items in an otherwise valid batch.

Detachment preserves immutable historical files. A signed permit authorizes only
the named removals; surviving and newly captured items still use the ordinary
writer validation and full-bundle approval.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field
import hashlib
from typing import Any

from link_processing.contracts import AuthorizedBundle, AuthenticatedApproval, PipelineError, canonical_json, strict_json
from link_processing.state import require_digest, require_id
from .authorization import ApprovalAuthority, descriptor_hash
from .relations import validate_graph, validate_graph_change


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


@dataclass(frozen=True)
class DetachmentPlan:
    graph: dict[str, Any]
    endpoint_ids: tuple[str, ...]
    document_ids: tuple[str, ...]
    selection_sha256: tuple[str, ...]
    base_sha256: str
    affected_endpoint_ids: tuple[str, ...]


def detach_endpoints(base: dict[str, Any], endpoint_ids: tuple[str, ...] | list[str],
                     *, generation_id: str) -> DetachmentPlan:
    """Return a deterministic graph minus exactly the named content endpoints."""
    base = validate_graph(canonical_json(base))
    generation_id = require_id(generation_id)
    if generation_id == base["generation_id"]:
        raise PipelineError("detachment-generation-reuse")
    if not isinstance(endpoint_ids, (tuple, list)) or not endpoint_ids or len(set(endpoint_ids)) != len(endpoint_ids):
        raise PipelineError("invalid-detachment-targets")
    targets = tuple(sorted(require_id(identifier) for identifier in endpoint_ids))
    documents = []
    digests = []
    for identifier in targets:
        endpoint = base["endpoints"].get(identifier)
        if endpoint is None or endpoint["kind"] != "content":
            raise PipelineError("invalid-detachment-target")
        document = endpoint["document_id"]
        if document not in base["content"]:
            raise PipelineError("invalid-detachment-target")
        documents.append(document)
        digests.append(_sha(base["content"][document]))
    if len(set(documents)) != len(documents):
        raise PipelineError("ambiguous-content-representation")
    graph = deepcopy(base)
    graph.update(generation_id=generation_id, base_generation=base["generation_id"])
    removed = set(targets)
    for identifier, endpoint in graph["endpoints"].items():
        if identifier in removed:
            continue
        old_references = endpoint["references"]
        endpoint["references"] = [other for other in old_references if other not in removed]
        endpoint["parents"] = [other for other in endpoint["parents"] if other not in removed]
        for other in old_references:
            if other in removed:
                resource = base["endpoints"][other]["resource_id"]
                if resource not in endpoint["pending_references"]:
                    endpoint["pending_references"].append(resource)
    for identifier, document in zip(targets, documents):
        del graph["endpoints"][identifier]
        del graph["content"][document]
    for group in graph["root_groups"].values():
        for member in group["members"]:
            if member["endpoint_id"] in removed:
                member.update(endpoint_id=None, outcome="rejected")
    validate_graph(canonical_json(graph))
    affected = tuple(sorted(identifier for identifier in graph["endpoints"]
                            if graph["endpoints"][identifier] != base["endpoints"][identifier]
                            or any(graph["root_groups"].get(group) != base["root_groups"].get(group)
                                   for group in graph["endpoints"][identifier]["root_groups"])))
    return DetachmentPlan(graph, targets, tuple(documents), tuple(digests), _sha(base), affected)


@dataclass(frozen=True)
class BatchQuarantinePermit:
    schema_version: int
    endpoint_ids: tuple[str, ...]
    document_ids: tuple[str, ...]
    selection_sha256: tuple[str, ...]
    queue_record_ids: tuple[str, ...]
    base_generation: str
    base_sha256: str
    bundle_sha256: str
    signature: str


@dataclass(frozen=True)
class MetadataMigrationPermit:
    """Authorizes a complete metadata-only revision of the current selection."""
    schema_version: int
    base_generation: str
    base_sha256: str
    document_ids: tuple[str, ...]
    removed_endpoint_ids: tuple[str, ...]
    queue_record_ids: tuple[str, ...]
    publication_updates: dict[str, str]
    bundle_sha256: str
    signature: str
    restored_from: dict[str, str] = field(default_factory=dict)


def authorize_metadata_migration(authority: ApprovalAuthority, bundle: AuthorizedBundle,
                                 approval: AuthenticatedApproval, base: dict[str, Any],
                                 publication_updates: dict[str, str],
                                 removed_endpoint_ids: tuple[str, ...] = (),
                                 queue_record_ids: tuple[str, ...] = (),
                                 restored_from: dict[str, str] | None = None,
                                 restored_base: dict[str, Any] | None = None) -> MetadataMigrationPermit:
    authority.verify(bundle, approval)
    graph = validate_graph(bundle.graph_manifest)
    base = validate_graph(canonical_json(base))
    actual_base = base
    restored_from = dict(restored_from or {})
    if restored_from:
        if restored_base is None or set(restored_base["content"]) != set(base["content"]) | set(restored_from):
            raise PipelineError("invalid-restoration-sources")
        base = validate_graph(canonical_json(restored_base))
    if graph["base_generation"] != base["generation_id"]:
        raise PipelineError("invalid-metadata-migration-graph")
    if removed_endpoint_ids:
        plan = validate_batch_detachment(base, graph, bundle.bundle_id, removed_endpoint_ids)
        if graph["endpoints"] != plan.graph["endpoints"] or graph["root_groups"] != plan.graph["root_groups"]:
            raise PipelineError("invalid-metadata-migration-graph")
        if len(queue_record_ids) != len(plan.endpoint_ids):
            raise PipelineError("detachment-queue-proof-mismatch")
    else:
        if queue_record_ids or graph["endpoints"] != base["endpoints"] or graph["root_groups"] != base["root_groups"]:
            raise PipelineError("invalid-metadata-migration-graph")
    if set(graph["content"]) != (set(base["content"]) - {base["endpoints"][endpoint]["document_id"] for endpoint in removed_endpoint_ids}):
        raise PipelineError("invalid-metadata-migration-graph")
    if not isinstance(publication_updates, dict) or not set(publication_updates) <= set(graph["content"]):
        raise PipelineError("invalid-publication-updates")
    payload = {"schema_version": 2, "base_generation": actual_base["generation_id"],
               "base_sha256": _sha(actual_base), "document_ids": tuple(sorted(actual_base["content"])),
               "removed_endpoint_ids": tuple(sorted(removed_endpoint_ids)),
               "queue_record_ids": tuple(queue_record_ids),
               "publication_updates": publication_updates, "bundle_sha256": descriptor_hash(bundle),
               "restored_from": restored_from}
    return MetadataMigrationPermit(**payload,
        signature=authority.sign("metadata-migration-permit-v1", canonical_json(payload)))


def verify_metadata_migration(authority: ApprovalAuthority, permit: MetadataMigrationPermit,
                              *, bundle_sha256: str, graph: dict[str, Any],
                              base: dict[str, Any] | None = None) -> None:
    if not isinstance(permit, MetadataMigrationPermit) or type(permit.schema_version) is not int or permit.schema_version not in {1, 2}:
        raise PipelineError("invalid-metadata-migration-permit")
    if not isinstance(permit.restored_from, dict) or (permit.schema_version == 1 and permit.restored_from):
        raise PipelineError("invalid-metadata-migration-permit")
    for document, commit in permit.restored_from.items():
        require_id(document)
        require_id(commit)
    require_id(permit.base_generation)
    for digest in (permit.base_sha256, permit.bundle_sha256):
        require_digest(digest)
    if (not isinstance(permit.document_ids, (list, tuple))
            or list(permit.document_ids) != sorted(set(permit.document_ids))
            or not isinstance(permit.publication_updates, dict)):
        raise PipelineError("invalid-metadata-migration-permit")
    for identifier in permit.document_ids:
        require_id(identifier)
    if (not isinstance(permit.removed_endpoint_ids, (list, tuple)) or not isinstance(permit.queue_record_ids, (list, tuple))
            or len(permit.removed_endpoint_ids) != len(permit.queue_record_ids)):
        raise PipelineError("invalid-metadata-migration-permit")
    for identifier in permit.removed_endpoint_ids:
        require_id(identifier)
    for identifier in permit.queue_record_ids:
        require_digest(identifier)
    for identifier, value in permit.publication_updates.items():
        require_id(identifier)
        if not isinstance(value, str):
            raise PipelineError("invalid-publication-updates")
    payload = {key: value for key, value in asdict(permit).items() if key != "signature"}
    if permit.schema_version == 1:
        payload.pop("restored_from")
    if (bundle_sha256 != permit.bundle_sha256 or graph["base_generation"] != permit.base_generation
            or not authority.authenticated("metadata-migration-permit-v1", canonical_json(payload), permit.signature)):
        raise PipelineError("inauthentic-metadata-migration-permit")
    if base is not None:
        if _sha(base) != permit.base_sha256 or tuple(sorted(base["content"])) != tuple(permit.document_ids):
            raise PipelineError("stale-metadata-migration-permit")


def validate_batch_detachment(base: dict[str, Any], graph: dict[str, Any], commit_id: str,
                              endpoint_ids: tuple[str, ...]) -> DetachmentPlan:
    graph = validate_graph(canonical_json(graph))
    if graph["base_generation"] != base["generation_id"]:
        raise PipelineError("stale-generation")
    plan = detach_endpoints(base, endpoint_ids, generation_id=graph["generation_id"])
    if any(identifier in graph["endpoints"] for identifier in plan.endpoint_ids) or any(
            document in graph["content"] for document in plan.document_ids):
        raise PipelineError("detachment-target-still-active")
    # Normal additions and revisions are checked against the exact graph after
    # detachment. Thus the permit cannot authorize any other selection loss.
    baseline = deepcopy(plan.graph)
    baseline["generation_id"] = base["generation_id"]
    validate_graph_change(baseline, graph, require_id(commit_id))
    for group_id, group in plan.graph["root_groups"].items():
        current = graph["root_groups"].get(group_id)
        if current is None:
            raise PipelineError("detachment-root-group-loss")
        for member in group["members"]:
            if member["endpoint_id"] is None and member["outcome"] == "rejected" and member not in current["members"]:
                raise PipelineError("detachment-member-change")
    return plan


def authorize_batch_quarantine(authority: ApprovalAuthority, bundle: AuthorizedBundle,
                               approval: AuthenticatedApproval, base: dict[str, Any],
                               endpoint_ids: tuple[str, ...], queue_record_ids: tuple[str, ...]) -> BatchQuarantinePermit:
    authority.verify(bundle, approval)
    graph = strict_json(bundle.graph_manifest)
    plan = validate_batch_detachment(base, graph, bundle.bundle_id, endpoint_ids)
    if len(queue_record_ids) != len(plan.endpoint_ids):
        raise PipelineError("detachment-queue-proof-mismatch")
    queue_record_ids = tuple(require_id(identifier) for identifier in queue_record_ids)
    payload = {"schema_version": 1, "endpoint_ids": plan.endpoint_ids,
               "document_ids": plan.document_ids, "selection_sha256": plan.selection_sha256,
               "queue_record_ids": queue_record_ids, "base_generation": base["generation_id"],
               "base_sha256": plan.base_sha256, "bundle_sha256": descriptor_hash(bundle)}
    return BatchQuarantinePermit(**payload, signature=authority.sign("batch-quarantine-permit-v1", canonical_json(payload)))


def verify_batch_quarantine(authority: ApprovalAuthority, permit: BatchQuarantinePermit,
                            *, bundle_sha256: str, graph: dict[str, Any],
                            base: dict[str, Any] | None = None,
                            commit_id: str | None = None) -> DetachmentPlan | None:
    if not isinstance(permit, BatchQuarantinePermit) or type(permit.schema_version) is not int or permit.schema_version != 1:
        raise PipelineError("invalid-batch-quarantine-permit")
    for field in ("base_generation",):
        require_id(getattr(permit, field))
    for field in ("base_sha256", "bundle_sha256"):
        require_digest(getattr(permit, field))
    lists = (permit.endpoint_ids, permit.document_ids, permit.selection_sha256, permit.queue_record_ids)
    if (not all(isinstance(items, (tuple, list)) for items in lists)
            or not permit.endpoint_ids or list(sorted(permit.endpoint_ids)) != list(permit.endpoint_ids)
            or any(len(items) != len(permit.endpoint_ids) for items in lists)):
        raise PipelineError("invalid-batch-quarantine-permit")
    for identifier in (*permit.endpoint_ids, *permit.document_ids, *permit.queue_record_ids):
        require_id(identifier)
    for digest in permit.selection_sha256:
        require_digest(digest)
    payload = {key: value for key, value in asdict(permit).items() if key != "signature"}
    if (bundle_sha256 != permit.bundle_sha256 or graph["base_generation"] != permit.base_generation
            or not authority.authenticated("batch-quarantine-permit-v1", canonical_json(payload), permit.signature)):
        raise PipelineError("inauthentic-batch-quarantine-permit")
    if base is None:
        return None
    if _sha(base) != permit.base_sha256:
        raise PipelineError("stale-batch-quarantine-permit")
    plan = validate_batch_detachment(base, graph, require_id(commit_id), tuple(permit.endpoint_ids))
    if plan.document_ids != tuple(permit.document_ids) or plan.selection_sha256 != tuple(permit.selection_sha256):
        raise PipelineError("batch-quarantine-target-mismatch")
    return plan
