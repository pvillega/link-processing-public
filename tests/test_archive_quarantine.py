from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import pytest

from link_processing.archive.metadata import use_metadata
from link_processing.archive import ApprovalAuthority, ArchiveWriter, ObjectStore
from link_processing.archive.authorization import filename
from link_processing.archive.fidelity import reconstruct_parts
from link_processing.archive.quarantine import (
    authorize_quarantine, plan_quarantine, validate_quarantine_change,
)
from link_processing.archive.render import render_parts
from link_processing.contracts import AuthorizedFile, PipelineError, canonical_json, strict_json
from link_processing.state import StateStore, new_id
from test_archive_writer import POLICY, add_content, approve, attach_original, bundle_for, empty_graph


@pytest.fixture
def archive(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with StateStore(tmp_path / "private", project_root=project) as state:
        store = ObjectStore(state)
        authority = ApprovalAuthority(state, test_mode=True)
        writer = ArchiveWriter(state, project / "documents", project / "media",
                               authority=authority, object_store=store)
        metadata_scope = use_metadata(writer.metadata_store)
        metadata_scope.__enter__()
        try:
            yield project, state, store, authority, writer
        finally:
            metadata_scope.__exit__(None, None, None)
            writer.close()
            store.close()


def initial(archive, *, target_attachment=False):
    project, state, store, authority, writer = archive
    graph, commit, group = empty_graph(), new_id(), new_id()
    ids = {name: new_id() for name in ("parent", "target", "peer", "unrelated")}
    resources = {name: new_id() for name in ids}
    graph["root_groups"][group] = {"root_resource_id": resources["parent"], "members": [
        {"resource_id": resources[name], "endpoint_id": ids[name], "outcome": "active",
         "relation": "root" if name == "parent" else "direct-reference"}
        for name in ("parent", "target", "peer")]}
    for name, identifier in ids.items():
        graph["endpoints"][identifier] = {"kind": "content", "resource_id": resources[name],
            "document_id": identifier, "reference_depth": 1 if name in {"target", "peer"} else 0,
            "parents": [ids["parent"]] if name in {"target", "peer"} else [],
            "references": [ids["target"], ids["peer"]] if name == "parent" else [],
            "pending_references": [], "root_groups": [group] if name != "unrelated" else []}
    files = []
    for name, identifier in ids.items():
        endpoint = deepcopy(graph["endpoints"][identifier])
        _, _, added = add_content(graph, store, commit, document=identifier, endpoint=identifier,
            resource=resources[name], body=f"Preserved {name} fixture.\n", depth=endpoint["reference_depth"],
            parents=endpoint["parents"], references=endpoint["references"], groups=endpoint["root_groups"])
        files.extend(added)
    if target_attachment:
        obj = store.put(b"%PDF-1.4 untrusted historical fixture", role="attachment", policy_bindings=POLICY)
        original = AuthorizedFile("attachment", obj.path, obj.sha256, obj.size,
                                  ids["target"], new_id(), "original", attachment_index=1, extension="pdf")
        files = list(attach_original(graph, store, tuple(files), original))
    bundle = bundle_for(graph, commit, tuple(files))
    writer.commit(bundle, approve(authority, bundle))
    return graph, ids, group


def proposal(archive, base, ids):
    _, _, store, authority, writer = archive
    plan = plan_quarantine(base, ids["target"], generation_id=new_id())
    graph, commit, files = plan.graph, new_id(), []
    for document in plan.affected_document_ids:
        endpoint = deepcopy(graph["endpoints"][document])
        _, body = reconstruct_parts(writer.read_content_for_review(document))
        _, _, added = add_content(graph, store, commit, document=document, endpoint=document,
            resource=endpoint["resource_id"], body=body.decode(), depth=endpoint["reference_depth"],
            parents=endpoint["parents"], references=endpoint["references"], pending=endpoint["pending_references"],
            groups=endpoint["root_groups"])
        files.extend(added)
    bundle = bundle_for(graph, commit, tuple(files))
    approval = approve(authority, bundle)
    permit = authorize_quarantine(authority, bundle, approval, base, ids["target"])
    return plan, bundle, approval, permit


def test_planner_propagates_inventory_changes_without_mutating_base(archive):
    base, ids, group = initial(archive)
    original = canonical_json(base)
    plan = plan_quarantine(base, ids["target"], generation_id=new_id())
    assert canonical_json(base) == original
    assert plan.affected_document_ids == tuple(sorted((ids["parent"], ids["peer"])))
    assert plan.affected_root_group_ids == (group,)
    assert ids["target"] not in plan.graph["content"]
    assert ids["target"] not in plan.graph["endpoints"]
    assert plan.resource_id in plan.graph["endpoints"][ids["parent"]]["pending_references"]
    member = plan.graph["root_groups"][group]["members"][1]
    assert member["endpoint_id"] is None and member["outcome"] == "rejected"
    assert "Fixture" not in repr(plan.preview()) and "example.com" not in repr(plan.preview())


def test_commit_requires_exact_authentic_removal_permit_and_preserves_history(archive):
    project, state, store, authority, writer = archive
    base, ids, group = initial(archive)
    selection = base["content"][ids["target"]]
    historic = {file["name"]: (project / "documents" / selection["commit_id"] / file["name"]).read_bytes()
                for file in selection["files"]}
    plan, bundle, approval, permit = proposal(archive, base, ids)
    with pytest.raises(PipelineError, match="current-selection-loss"):
        writer.commit(bundle, approval)
    with pytest.raises(PipelineError, match="inauthentic-quarantine-permit"):
        writer.commit(bundle, approval, quarantine_permit=replace(permit, signature="0" * 64))
    receipt = writer.commit(bundle, approval, quarantine_permit=permit)
    current = strict_json(writer.read_current().graph_manifest)
    assert ids["target"] not in current["content"]
    assert ids["target"] not in receipt.document_ids
    assert current["content"][ids["unrelated"]] == base["content"][ids["unrelated"]]
    for name, data in historic.items():
        assert (project / "documents" / selection["commit_id"] / name).read_bytes() == data
    writer.recover()
    assert writer.authenticated_receipt(receipt.commit_id) == receipt
    envelope = strict_json(bytes(state.connection.execute("SELECT envelope FROM generations WHERE id=?", (current["generation_id"],)).fetchone()[0]))
    assert envelope["quarantine_permit"]["document_id"] == ids["target"]


def test_quarantine_keeps_original_target_attachments_historical(archive):
    project, _, _, _, writer = archive
    base, ids, _ = initial(archive, target_attachment=True)
    metadata, _ = reconstruct_parts(writer.read_content_for_review(ids["target"]))
    attachment = metadata["attachments"][0]
    path = project / "documents" / base["content"][ids["target"]]["commit_id"] / attachment["path"]
    original = path.read_bytes()
    plan, bundle, approval, permit = proposal(archive, base, ids)
    writer.commit(bundle, approval, quarantine_permit=permit)
    assert path.read_bytes() == original
    assert writer.read_current().generation_id == plan.graph["generation_id"]


@pytest.mark.parametrize("mutation,reason", [
    ("other-selection-loss", "quarantine-unrelated-selection-loss"),
    ("other-group-change", "quarantine-unrelated-graph-change"),
    ("body-change", "quarantine-content-change"),
    ("stale-peer", "stale-current-metadata"),
    ("new-endpoint", "quarantine-unrelated-graph-change"),
])
def test_transition_refuses_unrelated_or_stale_changes(archive, mutation, reason):
    base, ids, group = initial(archive)
    plan, bundle, _, _ = proposal(archive, base, ids)
    graph = deepcopy(plan.graph)
    if mutation == "other-selection-loss":
        del graph["content"][ids["unrelated"]]
        del graph["endpoints"][ids["unrelated"]]
    elif mutation == "other-group-change":
        graph["root_groups"][group]["members"][0]["outcome"] = "pending"
    elif mutation == "body-change":
        graph["content"][ids["parent"]]["body_sha256"] = "1" * 64
    elif mutation == "stale-peer":
        graph["content"][ids["peer"]] = base["content"][ids["peer"]]
    else:
        other = new_id()
        graph["endpoints"][other] = deepcopy(graph["endpoints"][ids["unrelated"]])
    with pytest.raises(PipelineError, match=reason):
        validate_quarantine_change(base, graph, bundle.bundle_id, ids["target"])


def test_root_or_nested_reference_cannot_be_quarantined(archive):
    base, ids, group = initial(archive)
    with pytest.raises(PipelineError, match="quarantine-requires-leaf-reference"):
        plan_quarantine(base, ids["parent"], generation_id=new_id())
    altered = deepcopy(base)
    altered["root_groups"][group]["members"][1]["relation"] = "same-root-member"
    with pytest.raises(PipelineError, match="quarantine-requires-leaf-reference"):
        plan_quarantine(altered, ids["target"], generation_id=new_id())


def test_quarantine_does_not_allow_new_metadata_or_attachments(archive):
    _, _, store, authority, writer = archive
    base, ids, _ = initial(archive)
    plan, bundle, approval, permit = proposal(archive, base, ids)
    first = bundle.files[0]
    metadata, body = reconstruct_parts(tuple(store.read(file.object_handle, file.sha256, file.size)
        for file in bundle.files if file.document_id == first.document_id))
    metadata["title"] = "Changed substantive metadata"
    parts = render_parts(metadata, body.decode(), max_bytes=1024)
    replacement_files = []
    graph = deepcopy(plan.graph)
    graph["content"][first.document_id]["files"] = []
    for index, part in enumerate(parts, 1):
        obj = store.put(part, role="markdown", policy_bindings=POLICY)
        file = replace(first, object_handle=obj.path, sha256=obj.sha256, size=obj.size, part=index)
        replacement_files.append(file)
        graph["content"][first.document_id]["files"].append({"name": filename(file), "sha256": file.sha256})
    changed = replace(bundle, files=tuple(file for file in bundle.files if file.document_id != first.document_id) + tuple(replacement_files), graph_manifest=canonical_json(graph))
    changed_approval = approve(authority, changed)
    changed_permit = authorize_quarantine(authority, changed, changed_approval, base, ids["target"])
    with pytest.raises(PipelineError, match="quarantine-source-metadata-change"):
        writer.commit(changed, changed_approval, quarantine_permit=changed_permit)
    with pytest.raises(PipelineError, match="inauthentic-quarantine-permit"):
        writer.commit(changed, changed_approval, quarantine_permit=permit)


@pytest.mark.parametrize("event", ["intent-durable", "markdown-staged", "bundle-manifest-staged",
    "bundle-promoted", "generation-staged", "activation-staged", "generation-activated",
    "activation-recorded", "bookkeeping-committed"])
def test_quarantine_crash_recovery_never_loses_history(archive, event):
    project, _, _, _, writer = archive
    base, ids, _ = initial(archive)
    plan, bundle, approval, permit = proposal(archive, base, ids)
    historic = base["content"][ids["target"]]
    class Crash(BaseException):
        pass
    writer._fault = lambda current: (_ for _ in ()).throw(Crash()) if current == event else None
    with pytest.raises(Crash):
        writer.commit(bundle, approval, quarantine_permit=permit)
    writer._fault = lambda _: None
    writer.recover()
    current = strict_json(writer.read_current().graph_manifest)
    activated = event in {"generation-activated", "activation-recorded", "bookkeeping-committed"}
    assert (ids["target"] not in current["content"]) == activated
    for file in historic["files"]:
        assert (project / "documents" / historic["commit_id"] / file["name"]).is_file()
