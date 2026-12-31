"""Exact, owner-directed removal from active selection without deleting history.

This is a terminal archive operation, never a source/model action. The planner
returns only graph data; callers must independently review changed wrappers and
the complete graph, obtain the owner's choice, and then issue a removal permit.
It intentionally supports only leaf direct-reference documents initially.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
import hashlib
from typing import Any

from ..contracts import AuthorizedBundle, AuthenticatedApproval, PipelineError, canonical_json
from ..state import require_digest, require_id
from .authorization import ApprovalAuthority, descriptor_hash
from .relations import validate_graph


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


@dataclass(frozen=True)
class QuarantinePlan:
    graph: dict[str, Any]
    document_id: str
    resource_id: str
    endpoint_id: str
    base_sha256: str
    selection_sha256: str
    affected_document_ids: tuple[str, ...]
    affected_interest: bool
    affected_root_group_ids: tuple[str, ...]

    def preview(self) -> dict[str, Any]:
        """Bounded identities only; never document bodies, titles or URLs."""
        return {"document_id": self.document_id, "resource_id": self.resource_id,
                "endpoint_id": self.endpoint_id,
                "base_generation": self.graph["base_generation"],
                "base_sha256": self.base_sha256,
                "selection_sha256": self.selection_sha256,
                "affected_document_ids": list(self.affected_document_ids),
                "affected_interest": self.affected_interest,
                "affected_root_group_ids": list(self.affected_root_group_ids),
                "historical_files_preserved": True,
                "attachments_remain_historical": True}


def plan_quarantine(base: dict[str, Any], document_id: str, *, generation_id: str) -> QuarantinePlan:
    base = validate_graph(canonical_json(base))
    document_id, generation_id = require_id(document_id), require_id(generation_id)
    if generation_id == base["generation_id"]:
        raise PipelineError("quarantine-generation-reuse")
    if document_id not in base["content"]:
        raise PipelineError("unknown-current-document")
    targets = [(identifier, endpoint) for identifier, endpoint in base["endpoints"].items()
               if endpoint["kind"] == "content" and endpoint["document_id"] == document_id]
    if len(targets) != 1:
        raise PipelineError("ambiguous-content-representation")
    target_id, target = targets[0]
    if target["reference_depth"] != 1 or target["references"] or not target["parents"]:
        raise PipelineError("quarantine-requires-leaf-reference")
    groups = set(target["root_groups"])
    for group_id, group in base["root_groups"].items():
        members = [member for member in group["members"] if member["endpoint_id"] == target_id]
        if members and (group_id not in groups or any(member["relation"] != "direct-reference" for member in members)):
            raise PipelineError("quarantine-requires-leaf-reference")
        if group_id in groups and not members:
            raise PipelineError("quarantine-inventory-mismatch")
    graph = deepcopy(base)
    graph.update(generation_id=generation_id, base_generation=base["generation_id"])
    del graph["content"][document_id]
    del graph["endpoints"][target_id]
    for parent_id in target["parents"]:
        parent = graph["endpoints"][parent_id]
        parent["references"] = [other for other in parent["references"] if other != target_id]
        if target["resource_id"] not in parent["pending_references"]:
            parent["pending_references"].append(target["resource_id"])
    for group_id in groups:
        for member in graph["root_groups"][group_id]["members"]:
            if member["endpoint_id"] == target_id:
                member.update(endpoint_id=None, outcome="rejected")
    affected = [endpoint for identifier, endpoint in graph["endpoints"].items()
                if endpoint != base["endpoints"][identifier] or groups.intersection(endpoint["root_groups"])]
    validate_graph(canonical_json(graph))
    return QuarantinePlan(graph, document_id, target["resource_id"], target_id, _sha(base),
                          _sha(base["content"][document_id]),
                          tuple(sorted(endpoint["document_id"] for endpoint in affected if endpoint["kind"] == "content")),
                          any(endpoint["kind"] == "interest" for endpoint in affected), tuple(sorted(groups)))


def validate_quarantine_change(base: dict[str, Any], graph: dict[str, Any], commit_id: str,
                               document_id: str) -> QuarantinePlan:
    """Only exact graph subtraction plus faithful survivor wrapper revisions."""
    commit_id = require_id(commit_id)
    graph = validate_graph(canonical_json(graph))
    if graph["base_generation"] != base["generation_id"]:
        raise PipelineError("stale-generation")
    plan = plan_quarantine(base, document_id, generation_id=graph["generation_id"])
    if set(graph["content"]) != set(plan.graph["content"]):
        raise PipelineError("quarantine-unrelated-selection-loss")
    for field in ("endpoints", "root_groups"):
        if graph[field] != plan.graph[field]:
            raise PipelineError("quarantine-unrelated-graph-change")
    for document, selected in graph["content"].items():
        old = base["content"][document]
        if selected["body_sha256"] != old["body_sha256"] or selected["resource_id"] != old["resource_id"]:
            raise PipelineError("quarantine-content-change")
        if document in plan.affected_document_ids or selected != old:
            if selected["commit_id"] != commit_id or selected["revision_id"] == old["revision_id"]:
                raise PipelineError("stale-current-metadata")
    old_interest, selected_interest = base["interest"], graph["interest"]
    if old_interest is None:
        if selected_interest is not None:
            raise PipelineError("quarantine-unrelated-interest-change")
    else:
        if selected_interest is None or selected_interest["entry_ids"] != old_interest["entry_ids"]:
            raise PipelineError("quarantine-unrelated-interest-change")
        if plan.affected_interest or selected_interest != old_interest:
            if selected_interest["commit_id"] != commit_id or selected_interest["revision_id"] == old_interest["revision_id"]:
                raise PipelineError("stale-interest-metadata")
    return plan


@dataclass(frozen=True)
class QuarantinePermit:
    schema_version: int
    document_id: str
    resource_id: str
    endpoint_id: str
    base_generation: str
    base_sha256: str
    selection_sha256: str
    bundle_sha256: str
    signature: str


def verify_quarantine_permit(authority: ApprovalAuthority, permit: QuarantinePermit,
                              *, bundle_sha256: str, graph: dict[str, Any],
                              base: dict[str, Any] | None = None) -> None:
    if not isinstance(permit, QuarantinePermit) or type(permit.schema_version) is not int or permit.schema_version != 1:
        raise PipelineError("invalid-quarantine-permit")
    for field in ("document_id", "resource_id", "endpoint_id", "base_generation"):
        require_id(getattr(permit, field))
    for field in ("base_sha256", "selection_sha256", "bundle_sha256"):
        require_digest(getattr(permit, field))
    payload = {key: value for key, value in asdict(permit).items() if key != "signature"}
    if (permit.bundle_sha256 != bundle_sha256 or graph["base_generation"] != permit.base_generation
            or not authority.authenticated("active-quarantine-permit-v1", canonical_json(payload), permit.signature)):
        raise PipelineError("inauthentic-quarantine-permit")
    if permit.document_id in graph["content"] or permit.endpoint_id in graph["endpoints"]:
        raise PipelineError("quarantine-target-still-active")
    if base is not None:
        if _sha(base) != permit.base_sha256:
            raise PipelineError("stale-quarantine-permit")
        plan = validate_quarantine_change(base, graph, graph_bundle_commit(graph, base), permit.document_id)
        if (plan.selection_sha256 != permit.selection_sha256 or plan.resource_id != permit.resource_id
                or plan.endpoint_id != permit.endpoint_id):
            raise PipelineError("quarantine-target-mismatch")


def graph_bundle_commit(graph: dict[str, Any], base: dict[str, Any]) -> str:
    """Derive one new commit from survivors; a leaf removal changes a parent."""
    commits = {record["commit_id"] for document, record in graph["content"].items()
               if record != base["content"][document]}
    if graph["interest"] != base["interest"] and graph["interest"] is not None:
        commits.add(graph["interest"]["commit_id"])
    if len(commits) != 1:
        raise PipelineError("quarantine-commit-mismatch")
    return next(iter(commits))


def authorize_quarantine(authority: ApprovalAuthority, bundle: AuthorizedBundle,
                          approval: AuthenticatedApproval, base: dict[str, Any],
                          document_id: str) -> QuarantinePermit:
    """Terminal-only: caller has explicit owner choice and completed all reviews.

    The ordinary authentic full-bundle approval remains mandatory. This permit
    solely authorizes the exact otherwise-forbidden removal transition.
    """
    authority.verify(bundle, approval)
    from ..contracts import strict_json
    graph = strict_json(bundle.graph_manifest)
    plan = validate_quarantine_change(base, graph, bundle.bundle_id, document_id)
    payload = {"schema_version": 1, "document_id": plan.document_id, "resource_id": plan.resource_id,
               "endpoint_id": plan.endpoint_id, "base_generation": base["generation_id"],
               "base_sha256": plan.base_sha256, "selection_sha256": plan.selection_sha256,
               "bundle_sha256": descriptor_hash(bundle)}
    return QuarantinePermit(**payload, signature=authority.sign("active-quarantine-permit-v1", canonical_json(payload)))
