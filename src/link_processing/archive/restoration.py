"""Compose explicitly owner-approved historical selections with the active graph.

This is a data-only restoration, not a recapture or a new content approval. The
writer repeats the composition and proves exact body and provenance preservation.
"""
from copy import deepcopy

from ..contracts import PipelineError, canonical_json
from ..state import require_id
from .fidelity import reconstruct_parts
from .metadata import metadata_context
from .relations import validate_graph
from .rejections import RejectionLedger


@metadata_context
def restoration_base(writer, base, restored_from):
    if not isinstance(restored_from, dict) or len(restored_from) > 10000:
        raise PipelineError("invalid-restoration-sources")
    graph = deepcopy(base)
    if not restored_from:
        return graph
    ledger = RejectionLedger(writer.state, writer.authority)
    histories = []
    restored_endpoints = set()
    for document, commit_id in sorted(restored_from.items()):
        require_id(document)
        require_id(commit_id)
        if document in base["content"]:
            raise PipelineError("restoration-document-already-active")
        historical = writer._load_commit_envelope(commit_id)["manifest"]
        selection = historical["content"].get(document)
        if selection is None or selection["commit_id"] != commit_id:
            raise PipelineError("unknown-restoration-selection")
        parts = writer._read_content(selection)
        writer._check_metadata(historical, document, parts)
        metadata, _ = reconstruct_parts(parts)
        if not ledger.owner_approved(metadata, selection["body_sha256"]):
            raise PipelineError("restoration-requires-exact-owner-approval")
        endpoint_id, endpoint = next((key, value) for key, value in historical["endpoints"].items()
            if value["kind"] == "content" and value["document_id"] == document)
        if endpoint_id in graph["endpoints"]:
            raise PipelineError("restoration-endpoint-conflict")
        graph["content"][document] = deepcopy(selection)
        graph["endpoints"][endpoint_id] = deepcopy(endpoint)
        restored_endpoints.add(endpoint_id)
        histories.append((endpoint_id, historical))

    # Restore only historical edges touching the approved restored documents.
    # Current edges and observations keep their independent provenance.
    included = set(graph["endpoints"])
    for endpoint_id in restored_endpoints:
        endpoint = graph["endpoints"][endpoint_id]
        endpoint["parents"] = [other for other in endpoint["parents"] if other in included]
        endpoint["references"] = [other for other in endpoint["references"] if other in included]
    for endpoint_id, historical in histories:
        endpoint = graph["endpoints"][endpoint_id]
        for relation, reverse in (("parents", "references"), ("references", "parents")):
            for other in endpoint[relation]:
                peer = graph["endpoints"][other]
                historical_peer = historical["endpoints"][other]
                if (peer["kind"], peer["resource_id"]) != (historical_peer["kind"], historical_peer["resource_id"]):
                    raise PipelineError("restoration-endpoint-conflict")
                if endpoint_id not in peer[reverse]:
                    order = historical_peer[reverse]
                    following = order[order.index(endpoint_id) + 1:]
                    successor = next((item for item in following if item in peer[reverse]), None)
                    peer[reverse].insert(peer[reverse].index(successor) if successor else len(peer[reverse]), endpoint_id)
        for group in endpoint["root_groups"]:
            old_group = historical["root_groups"][group]
            current = graph["root_groups"].get(group)
            if current is None:
                current = deepcopy(old_group)
                for member in current["members"]:
                    target = member["endpoint_id"]
                    if target is not None and target not in included:
                        member.update(endpoint_id=None, outcome="pending")
                graph["root_groups"][group] = current
            elif current["root_resource_id"] != old_group["root_resource_id"]:
                raise PipelineError("restoration-root-conflict")
            # Historical membership authorizes this representation only.
            for old_member in old_group["members"]:
                if old_member["endpoint_id"] != endpoint_id:
                    continue
                matches = [member for member in current["members"]
                    if member["resource_id"] == old_member["resource_id"]
                    and member["relation"] == old_member["relation"]]
                if matches:
                    for member in matches:
                        member.update(deepcopy(old_member))
                else:
                    current["members"].append(deepcopy(old_member))
            for member in current["members"]:
                target = member["endpoint_id"]
                if target is not None and group not in graph["endpoints"][target]["root_groups"]:
                    graph["endpoints"][target]["root_groups"].append(group)
    for endpoint in graph["endpoints"].values():
        active_references = {graph["endpoints"][other]["resource_id"] for other in endpoint["references"]}
        endpoint["pending_references"] = [resource for resource in endpoint["pending_references"]
            if resource not in active_references]
    return validate_graph(canonical_json(graph))
