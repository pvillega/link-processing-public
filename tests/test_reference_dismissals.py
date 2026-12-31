import pytest

from link_processing.archive.audit import audit_current
from link_processing.archive.reference_dismissals import ReferenceDismissals
from link_processing.contracts import PipelineError
from link_processing.operations.inventory import pending_references, check_urls
from link_processing.state import new_id
from test_archive_audit import archive
from test_archive_writer import add_content, approve, bundle_for, empty_graph


def pending_archive(archive):
    writer, store, authority = archive
    graph, commit = empty_graph(), new_id()
    target = writer.state.resource("https://example.org/reference")
    parent, endpoint, files = add_content(graph, store, commit, pending=[target])
    other, other_endpoint, other_files = add_content(graph, store, commit, pending=[target])
    bundle = bundle_for(graph, commit, files + other_files)
    writer.commit(bundle, approve(authority, bundle))
    return writer, graph, parent, other, target


def endpoint_for(graph, document):
    return next(entry for entry in graph["endpoints"].values()
                if entry["kind"] == "content" and entry["document_id"] == document)


def test_dismissal_removes_only_requested_parent_work_and_preserves_archive(archive):
    writer, graph, parent, other, target = pending_archive(archive)
    decisions = ReferenceDismissals(writer.state, writer.authority)
    before = writer.read_current()
    decisions.dismiss(writer, parent, [target])
    assert decisions.pending(parent, endpoint_for(graph, parent)) == []
    assert decisions.pending(other, endpoint_for(graph, other)) == [target]
    assert pending_references(writer, parent)["count"] == 0
    assert pending_references(writer)["count"] == 1
    assert audit_current(writer)["counts"]["pending_references"] == 1
    assert check_urls(writer, ["https://example.org/reference"])["results"][0]["pending_parent_ids"] == [other]
    assert writer.read_current().graph_manifest == before.graph_manifest
    assert decisions.dismiss(writer, parent, [target])["count"] == 1


def test_rejects_unknown_or_nonpending_targets_atomically(archive):
    writer, _, parent, _, target = pending_archive(archive)
    decisions = ReferenceDismissals(writer.state, writer.authority)
    with pytest.raises(PipelineError, match="reference-not-pending"):
        decisions.dismiss(writer, parent, [target, new_id()])
    assert decisions.targets(parent, new_id()) == set()
    assert pending_references(writer, parent)["count"] == 1


def test_forged_dismissal_fails_closed(archive):
    writer, graph, parent, _, target = pending_archive(archive)
    decisions = ReferenceDismissals(writer.state, writer.authority)
    decisions.dismiss(writer, parent, [target])
    writer.state.connection.execute("UPDATE reference_dismissals SET signature='forged'")
    with pytest.raises(PipelineError, match="inauthentic-reference-dismissal"):
        decisions.pending(parent, endpoint_for(graph, parent))
