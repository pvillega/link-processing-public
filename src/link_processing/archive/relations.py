"""Typed graph snapshots; membership never confers traversal entitlement."""
from __future__ import annotations

from typing import Any
from link_processing.contracts import PipelineError, strict_json
from link_processing.state import require_id, require_digest
from .fs import component


def _ids(value: object) -> list[str]:
    if not isinstance(value, list) or len(value) > 100000 or any(not isinstance(item, str) for item in value) or len(set(value)) != len(value):
        raise PipelineError("invalid-graph-ids")
    for item in value:
        require_id(item)
    return value


def validate_graph(data: bytes) -> dict[str, Any]:
    graph = strict_json(data)
    fields = {"schema_version", "generation_id", "base_generation", "content", "interest", "endpoints", "root_groups"}
    if not isinstance(graph, dict) or set(graph) != fields or type(graph["schema_version"]) is not int or graph["schema_version"] != 1:
        raise PipelineError("invalid-graph-manifest")
    require_id(graph["generation_id"])
    if graph["base_generation"] is not None:
        require_id(graph["base_generation"])
    if any(not isinstance(graph[field], dict) for field in ("content", "endpoints", "root_groups")):
        raise PipelineError("invalid-graph-manifest")
    for document, record in graph["content"].items():
        require_id(document)
        if not isinstance(record, dict) or set(record) != {"commit_id", "revision_id", "resource_id", "files", "body_sha256"}:
            raise PipelineError("invalid-content-selection")
        for field in ("commit_id", "revision_id", "resource_id"):
            require_id(record[field])
        require_digest(record["body_sha256"])
        if not isinstance(record["files"], list) or not record["files"]:
            raise PipelineError("missing-selected-parts")
        names = []
        for file in record["files"]:
            if not isinstance(file, dict) or set(file) != {"name", "sha256"}:
                raise PipelineError("invalid-selected-file")
            names.append(component(file["name"]))
            require_digest(file["sha256"])
        if len(names) != len(set(names)):
            raise PipelineError("duplicate-selected-file")
    interest = graph["interest"]
    if interest is not None:
        if not isinstance(interest, dict) or set(interest) != {"revision_id", "commit_id", "snapshot_sha256", "entry_ids"}:
            raise PipelineError("invalid-interest-selection")
        require_id(interest["revision_id"])
        require_id(interest["commit_id"])
        require_digest(interest["snapshot_sha256"])
        _ids(interest["entry_ids"])
    for endpoint, record in graph["endpoints"].items():
        require_id(endpoint)
        required = {"kind", "resource_id", "parents", "references", "pending_references", "root_groups", "reference_depth"}
        if not isinstance(record, dict):
            raise PipelineError("invalid-typed-endpoint")
        typed_key = "document_id" if record.get("kind") == "content" else "entry_id"
        if record.get("kind") not in {"content", "interest"} or not (required | {typed_key}) <= set(record) or set(record) - required - {typed_key, "observation_ids"}:
            raise PipelineError("invalid-typed-endpoint")
        require_id(record["resource_id"])
        require_id(record[typed_key])
        for field in ("parents", "references", "pending_references", "root_groups", "observation_ids"):
            _ids(record.get(field, []))
        if type(record["reference_depth"]) is not int or record["reference_depth"] not in {0, 1}:
            raise PipelineError("invalid-reference-depth")
        if record["kind"] == "content":
            selection = graph["content"].get(record["document_id"])
            if selection is None or selection["resource_id"] != record["resource_id"]:
                raise PipelineError("missing-content-endpoint")
        elif interest is None or record["entry_id"] not in interest["entry_ids"]:
            raise PipelineError("missing-interest-endpoint")
        for parent in record["parents"]:
            if parent not in graph["endpoints"] or endpoint not in graph["endpoints"][parent].get("references", []):
                raise PipelineError("nonreciprocal-graph")
        for reference in record["references"]:
            if reference not in graph["endpoints"] or endpoint not in graph["endpoints"][reference].get("parents", []):
                raise PipelineError("nonreciprocal-graph")
        for group in record["root_groups"]:
            if group not in graph["root_groups"]:
                raise PipelineError("missing-root-group")
    for group, record in graph["root_groups"].items():
        require_id(group)
        if not isinstance(record, dict) or set(record) != {"root_resource_id", "members"}:
            raise PipelineError("invalid-root-group")
        require_id(record["root_resource_id"])
        if not isinstance(record["members"], list):
            raise PipelineError("invalid-root-group")
        for member in record["members"]:
            if not isinstance(member, dict) or not {"resource_id", "endpoint_id", "outcome", "relation"} <= set(member) or set(member) - {"resource_id", "endpoint_id", "outcome", "relation", "safe_url"}:
                raise PipelineError("invalid-root-member")
            require_id(member["resource_id"])
            if member["relation"] not in {"root", "direct-reference", "same-root-member"} or member["outcome"] not in {"active", "pending", "unavailable", "rejected", "blocked", "skipped"}:
                raise PipelineError("invalid-root-member")
            if member["endpoint_id"] is not None:
                require_id(member["endpoint_id"])
                endpoint = graph["endpoints"].get(member["endpoint_id"])
                if endpoint is None or endpoint["resource_id"] != member["resource_id"] or group not in endpoint["root_groups"]:
                    raise PipelineError("root-member-endpoint-mismatch")
    return graph


def validate_graph_change(base: dict[str, Any] | None, new: dict[str, Any], commit_id: str) -> None:
    if base is None:
        if new["base_generation"] is not None:
            raise PipelineError("stale-generation")
        return
    if new["base_generation"] != base["generation_id"]:
        raise PipelineError("stale-generation")
    # A complete current graph is additive. Explicit deletion is a separate task.
    if not set(base["content"]) <= set(new["content"]) or not set(base["endpoints"]) <= set(new["endpoints"]):
        raise PipelineError("current-selection-loss")
    old_interest, interest = base["interest"], new["interest"]
    if old_interest is not None and (interest is None or not set(old_interest["entry_ids"]) <= set(interest["entry_ids"])):
        raise PipelineError("interest-entry-loss")
    for identifier, old in base["endpoints"].items():
        current = new["endpoints"][identifier]
        if old["kind"] != current["kind"] or old["resource_id"] != current["resource_id"]:
            raise PipelineError("endpoint-identity-change")
        if not set(old.get("observation_ids", [])) <= set(current.get("observation_ids", [])):
            raise PipelineError("observation-loss")
        group_changed = any(base["root_groups"].get(group) != new["root_groups"].get(group) for group in set(old["root_groups"]) | set(current["root_groups"]))
        if current != old or group_changed:
            if current["kind"] == "content":
                selected = new["content"][current["document_id"]]
                previous = base["content"][old["document_id"]]
                if selected["commit_id"] != commit_id or selected["revision_id"] == previous["revision_id"]:
                    raise PipelineError("stale-current-metadata")
            elif interest is None or interest["commit_id"] != commit_id or old_interest is None or interest["revision_id"] == old_interest["revision_id"]:
                raise PipelineError("stale-interest-metadata")
