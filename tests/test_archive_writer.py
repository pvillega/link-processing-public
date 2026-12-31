from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import hashlib
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest

from link_processing.archive.metadata import use_metadata
from link_processing.archive import ApprovalAuthority, ArchiveWriter, ObjectStore, ProducerCompletion, filename
from link_processing.archive.fidelity import reconstruct_parts, verify_fidelity
from link_processing.archive.interests import prepare_snapshot
from link_processing.archive.provenance import metadata_relations
from link_processing.archive.render import render_parts, parse_document
from link_processing.contracts import AuthorizedBundle, AuthorizedFile, AuthenticatedApproval, PipelineError, canonical_json, strict_json
from link_processing.state import StateStore, new_id

POLICY = {"review": "fixture-v1", "transform": "fixture-v1"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def empty_graph(base: str | None = None) -> dict:
    return {"schema_version": 1, "generation_id": new_id(), "base_generation": base,
            "content": {}, "interest": None, "endpoints": {}, "root_groups": {}}


def add_content(graph: dict, store: ObjectStore, commit_id: str, *, body: str = "Exact body.\n",
                document: str | None = None, endpoint: str | None = None, resource: str | None = None,
                depth: int = 0, parents: list[str] | None = None, references: list[str] | None = None,
                pending: list[str] | None = None, groups: list[str] | None = None) -> tuple[str, str, tuple[AuthorizedFile, ...]]:
    document, endpoint, resource = document or new_id(), endpoint or new_id(), resource or new_id()
    graph["endpoints"][endpoint] = {"kind": "content", "resource_id": resource, "document_id": document,
         "reference_depth": depth, "parents": parents or [], "references": references or [],
         "pending_references": pending or [], "root_groups": groups or []}
    revision = new_id()
    graph["content"][document] = {"commit_id": commit_id, "revision_id": revision, "resource_id": resource,
                                    "body_sha256": digest(body.encode()), "files": []}
    metadata = {"schema_version": 2, "document_id": document, "title": "Fixture",
                "kind": "article", "captured_at": "2026-10-12T00:00:00Z", "tags": [],
                "revision_id": revision, "source_url": "https://example.com/fixture",
                "resolved_url": "https://example.com/fixture", "visited_urls": [],
                "safety": {"status": "reviewed", "content_trust": "untrusted", "removed_passages": 0},
                **metadata_relations(graph, endpoint)}
    parts = render_parts(metadata, body, max_bytes=1024)
    capture = new_id()
    files = []
    for number, part in enumerate(parts, 1):
        obj = store.put(part, role="markdown", policy_bindings=POLICY)
        file = AuthorizedFile("markdown", obj.path, obj.sha256, obj.size, document, capture, "article", part=number)
        files.append(file)
        graph["content"][document]["files"].append({"name": filename(file), "sha256": obj.sha256})
    return document, endpoint, tuple(files)


def bundle_for(graph: dict, commit: str, files: tuple[AuthorizedFile, ...], *, base_revision: str | None = None,
               snapshot: bytes | None = None) -> AuthorizedBundle:
    return AuthorizedBundle(commit, graph["base_generation"], dict(POLICY), files, canonical_json(graph),
                            snapshot, base_revision, digest(snapshot) if snapshot is not None else None)


def attach_original(graph: dict, store: ObjectStore, files: tuple[AuthorizedFile, ...], original: AuthorizedFile) -> tuple[AuthorizedFile, ...]:
    markdown = [file for file in files if file.role == "markdown" and file.document_id == original.document_id]
    metadata, body = reconstruct_parts(tuple(store.read(file.object_handle, file.sha256, file.size) for file in markdown))
    path = f"../../media/{original.document_id}/{original.capture_id}/{filename(original)}"
    metadata["attachments"] = [{"path": path, "sha256": original.sha256, "size": original.size,
                                  "trust": "untrusted", "inspection": "deferred", "content_type": "application/pdf"}]
    rendered = render_parts(metadata, body.decode() + f"\n[Original]({path})\n", max_bytes=1024)
    replacement = []
    graph["content"][original.document_id]["files"] = []
    for index, data in enumerate(rendered, 1):
        obj = store.put(data, role="markdown", policy_bindings=POLICY)
        file = replace(markdown[0], object_handle=obj.path, sha256=obj.sha256, size=obj.size, part=index)
        replacement.append(file)
        graph["content"][original.document_id]["files"].append({"name": filename(file), "sha256": file.sha256})
    graph["content"][original.document_id]["body_sha256"] = digest(reconstruct_parts(tuple(rendered))[1])
    return tuple(file for file in files if file.document_id != original.document_id or file.role != "markdown") + tuple(replacement) + (original,)


def approve(authority: ApprovalAuthority, bundle: AuthorizedBundle) -> AuthenticatedApproval:
    return authority.authorize(bundle, final_review_digest=digest(b"fixture complete logical capsule"),
       full_list_review_digest=digest(bundle.interest_snapshot) if bundle.interest_snapshot is not None else None, test_only=True)


def add_interest(graph: dict, commit: str, *, entry: str | None = None, endpoint: str | None = None,
                 resource: str | None = None, notes: list[dict] | None = None,
                 parents: list[str] | None = None, groups: list[str] | None = None,
                 base_revision: str | None = None) -> bytes:
    entry, endpoint, resource = entry or new_id(), endpoint or new_id(), resource or new_id()
    observations = notes or []
    graph["endpoints"][endpoint] = {"kind": "interest", "resource_id": resource, "entry_id": entry,
                "reference_depth": 0, "parents": parents or [], "references": [], "pending_references": [],
                "root_groups": groups or [], "observation_ids": [item["observation_id"] for item in observations]}
    old_entries = []
    # Fixture callers pass merged entries explicitly when more than one entry is needed.
    record = {"entry_id": entry, "resource_id": resource, "resource_label": "Example service",
              "source_url": "https://example.com/service", "observations": observations,
              **metadata_relations(graph, endpoint)}
    revision = new_id()
    snapshot = prepare_snapshot((record,), revision_id=revision, base_revision=base_revision,
             generation_id=graph["generation_id"], max_bytes=64*1024).snapshot
    graph["interest"] = {"revision_id": revision, "commit_id": commit, "snapshot_sha256": digest(snapshot), "entry_ids": [entry]}
    return snapshot


def process_writer(private: str, project: str, barrier: object, queue: object) -> None:
    with StateStore(private, project_root=project) as state:
        store = ObjectStore(state)
        authority = ApprovalAuthority(state, test_mode=True)
        writer = ArchiveWriter(state, Path(project)/"documents", Path(project)/"media", authority=authority, object_store=store)
        metadata_scope = use_metadata(writer.metadata_store)
        metadata_scope.__enter__()
        base = writer.read_base()
        graph = strict_json(base.graph_manifest) if base.graph_manifest else empty_graph()
        graph["generation_id"] = new_id()
        graph["base_generation"] = base.generation_id
        commit = new_id()
        _, _, files = add_content(graph, store, commit)
        bundle = bundle_for(graph, commit, files, base_revision=base.interest_revision)
        auth = approve(authority, bundle)
        barrier.wait(timeout=20)
        try:
            writer.commit(bundle, auth)
            queue.put("committed")
        except PipelineError as exc:
            queue.put(exc.code)
        finally:
            metadata_scope.__exit__(None, None, None)
            writer.close()
            store.close()


class ArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.private = self.root / "private"
        self.state = StateStore(self.private, project_root=self.project)
        self.store = ObjectStore(self.state)
        self.authority = ApprovalAuthority(self.state, test_mode=True)
        self.writer = ArchiveWriter(self.state, self.project/"documents", self.project/"media",
                                    authority=self.authority, object_store=self.store)
        self.metadata_scope = use_metadata(self.writer.metadata_store)
        self.metadata_scope.__enter__()

    def tearDown(self) -> None:
        self.metadata_scope.__exit__(None, None, None)
        self.writer.close()
        self.store.close()
        self.state.close()
        self.tmp.cleanup()

    def content_bundle(self, *, attachment: bool = False) -> tuple[AuthorizedBundle, dict]:
        graph = empty_graph()
        commit = new_id()
        document, _, files = add_content(graph, self.store, commit)
        if attachment:
            data = b"%PDF-1.4 fixture original untrusted"
            obj = self.store.put(data, role="attachment", policy_bindings=POLICY)
            file = AuthorizedFile("attachment", obj.path, obj.sha256, obj.size, document, new_id(), "original", attachment_index=1, extension="pdf")
            files = attach_original(graph, self.store, files, file)
        return bundle_for(graph, commit, files), graph

    def test_commit_and_authenticated_reader(self) -> None:
        bundle, graph = self.content_bundle()
        receipt = self.writer.commit(bundle, approve(self.authority, bundle))
        self.assertEqual(self.writer.read_current().generation_id, graph["generation_id"])
        self.assertEqual(self.writer.authenticated_receipt(receipt.commit_id), receipt)
        self.assertNotIn("Fixture", repr(receipt))
        self.assertNotIn("example.com", repr(receipt))

    def test_forged_frontmatter_and_unregistered_handle_do_not_authorize(self) -> None:
        bundle, _ = self.content_bundle()
        forged = AuthenticatedApproval(digest(b"legacy reviewed frontmatter"), digest(b"fake"), "0"*64, True)
        with self.assertRaisesRegex(PipelineError, "invalid-approval"):
            self.writer.commit(bundle, forged)
        authorized = approve(self.authority, bundle)
        source = self.root/"unregistered.md"
        source.write_bytes(bundle.files[0].object_handle.read_bytes())
        alternate = replace(bundle, files=(replace(bundle.files[0], object_handle=source),))
        with self.assertRaises(PipelineError):
            self.writer.commit(alternate, authorized)

    def test_whole_list_approval_is_mandatory(self) -> None:
        graph, commit = empty_graph(), new_id()
        snapshot = add_interest(graph, commit)
        bundle = bundle_for(graph, commit, (), snapshot=snapshot)
        with self.assertRaisesRegex(PipelineError, "whole-list-review-required"):
            self.authority.authorize(bundle, final_review_digest=digest(b"entry window"), test_only=True)
        self.writer.commit(bundle, approve(self.authority, bundle))
        self.assertEqual((self.project/"documents"/"links-to-review.md").read_bytes(), snapshot)

    def test_crash_at_every_mutation_recovers_idempotently(self) -> None:
        events = ("intent-durable", "markdown-staged", "interest-staged", "bundle-manifest-staged",
                  "attachment-staged", "media-promoted", "bundle-promoted", "generation-staged", "activation-staged",
                  "generation-activated", "activation-recorded", "projection-staged", "projection-replaced", "bookkeeping-committed")
        class Crash(BaseException):
            pass
        for target in events:
            with self.subTest(target=target), tempfile.TemporaryDirectory(dir=self.root) as case:
                project, private = Path(case)/"project", Path(case)/"private"
                project.mkdir()
                with StateStore(private, project_root=project) as state:
                    store = ObjectStore(state)
                    authority = ApprovalAuthority(state, test_mode=True)
                    writer = ArchiveWriter(state, project/"documents", project/"media", authority=authority, object_store=store,
                                           fault=lambda event: (_ for _ in ()).throw(Crash()) if event == target else None)
                    with use_metadata(writer.metadata_store):
                        graph, commit = empty_graph(), new_id()
                        document, _, files = add_content(graph, store, commit)
                        obj = store.put(b"%PDF fixture", role="attachment", policy_bindings=POLICY)
                        original = AuthorizedFile("attachment", obj.path, obj.sha256, obj.size, document, new_id(), "original", attachment_index=1, extension="pdf")
                        files = attach_original(graph, store, files, original)
                        snapshot = add_interest(graph, commit)
                        bundle = bundle_for(graph, commit, files, snapshot=snapshot)
                        with self.assertRaises(Crash):
                            writer.commit(bundle, approve(authority, bundle))
                        writer.close()
                        recovered = ArchiveWriter(state, project/"documents", project/"media", authority=authority, object_store=store)
                        recovered.recover()
                        recovered.recover()
                        active = recovered.read_current()
                        activated = events.index(target) >= events.index("generation-activated")
                        self.assertEqual(active.generation_id, graph["generation_id"] if activated else None)
                        if activated:
                            self.assertEqual((project/"documents"/"links-to-review.md").read_bytes(), snapshot)
                        else:
                            self.assertFalse((project/"documents"/commit).exists())
                            self.assertFalse(any(path.name.startswith("stage-") for path in (project/"documents").iterdir()))
                    recovered.close()
                    store.close()

    def test_surviving_error_reconciles_before_next_base_read(self) -> None:
        bundle, graph = self.content_bundle()
        fired = False
        def fail_once(event: str) -> None:
            nonlocal fired
            if event == "generation-activated" and not fired:
                fired = True
                raise PipelineError("fixture-crash")
        self.writer._fault = fail_once
        with self.assertRaisesRegex(PipelineError, "fixture-crash"):
            self.writer.commit(bundle, approve(self.authority, bundle))
        self.assertEqual(self.writer.read_base().generation_id, graph["generation_id"])
        self.writer.authenticated_receipt(bundle.bundle_id)

    def test_simultaneous_writers_cas_one_winner(self) -> None:
        context = multiprocessing.get_context("fork")
        barrier, queue = context.Barrier(2), context.Queue()
        children = [context.Process(target=process_writer, args=(str(self.private), str(self.project), barrier, queue)) for _ in range(2)]
        for child in children:
            child.start()
        for child in children:
            child.join(30)
            self.assertEqual(child.exitcode, 0)
        results = sorted(queue.get(timeout=5) for _ in children)
        self.assertEqual(results, ["committed", "stale-generation"])
        graph = strict_json(self.writer.read_current().graph_manifest)
        self.assertEqual(len(graph["content"]), 1)

    def test_changed_root_depth_rewrites_metadata_without_body_change(self) -> None:
        graph, commit = empty_graph(), new_id()
        document, endpoint, files = add_content(graph, self.store, commit, depth=1)
        first = bundle_for(graph, commit, files)
        self.writer.commit(first, approve(self.authority, first))
        new = deepcopy(graph)
        new["generation_id"], new["base_generation"] = new_id(), graph["generation_id"]
        new["endpoints"][endpoint]["reference_depth"] = 0
        bad = bundle_for(new, new_id(), ())
        with self.assertRaisesRegex(PipelineError, "stale-current-metadata"):
            self.writer.commit(bad, approve(self.authority, bad))
        commit2 = new_id()
        resource = graph["endpoints"][endpoint]["resource_id"]
        _, _, files2 = add_content(new, self.store, commit2, document=document, endpoint=endpoint, resource=resource, depth=0)
        second = bundle_for(new, commit2, files2)
        self.writer.commit(second, approve(self.authority, second))
        self.assertEqual(new["content"][document]["body_sha256"], graph["content"][document]["body_sha256"])
        old, _ = parse_document((self.project/"documents"/commit/filename(files[0])).read_bytes())
        current, _ = parse_document((self.project/"documents"/commit2/filename(files2[0])).read_bytes())
        self.assertEqual((old["reference_depth"], current["reference_depth"]), (1, 0))

    def test_duplicate_interest_notes_survive_and_loss_rejected(self) -> None:
        graph, commit = empty_graph(), new_id()
        entry, endpoint, resource = new_id(), new_id(), new_id()
        notes = [{"observation_id": new_id(), "user_note": "First verbatim note"}]
        snapshot = add_interest(graph, commit, entry=entry, endpoint=endpoint, resource=resource, notes=notes)
        first = bundle_for(graph, commit, (), snapshot=snapshot)
        self.writer.commit(first, approve(self.authority, first))
        new = deepcopy(graph)
        new["generation_id"], new["base_generation"] = new_id(), graph["generation_id"]
        revision = graph["interest"]["revision_id"]
        commit2 = new_id()
        notes2 = notes + [{"observation_id": new_id(), "user_note": "Second verbatim note"}]
        snapshot2 = add_interest(new, commit2, entry=entry, endpoint=endpoint, resource=resource, notes=notes2, base_revision=revision)
        second = bundle_for(new, commit2, (), base_revision=revision, snapshot=snapshot2)
        self.writer.commit(second, approve(self.authority, second))
        metadata, _ = parse_document(self.writer.read_interest_for_review())
        self.assertEqual(metadata["entries"][0]["observations"], notes2)
        bad_graph = deepcopy(new)
        bad_graph["generation_id"], bad_graph["base_generation"] = new_id(), new["generation_id"]
        commit3 = new_id()
        bad_snapshot = add_interest(bad_graph, commit3, entry=entry, endpoint=endpoint, resource=resource, notes=notes2[1:])
        bad = bundle_for(bad_graph, commit3, (), base_revision=new["interest"]["revision_id"], snapshot=bad_snapshot)
        with self.assertRaisesRegex(PipelineError, "observation-loss"):
            self.writer.commit(bad, approve(self.authority, bad))

    def test_pending_edge_activates_both_reciprocal_revisions_together(self) -> None:
        graph, commit = empty_graph(), new_id()
        b_endpoint = new_id()
        document, a_endpoint, files = add_content(graph, self.store, commit, pending=[b_endpoint])
        first = bundle_for(graph, commit, files)
        self.writer.commit(first, approve(self.authority, first))
        next_graph = deepcopy(graph)
        next_graph["generation_id"], next_graph["base_generation"] = new_id(), graph["generation_id"]
        commit2 = new_id()
        next_graph["endpoints"][a_endpoint]["pending_references"] = []
        next_graph["endpoints"][a_endpoint]["references"] = [b_endpoint]
        snapshot = add_interest(next_graph, commit2, endpoint=b_endpoint, parents=[a_endpoint])
        bad = bundle_for(next_graph, commit2, (), snapshot=snapshot)
        with self.assertRaisesRegex(PipelineError, "stale-current-metadata"):
            self.writer.commit(bad, approve(self.authority, bad))
        resource = graph["endpoints"][a_endpoint]["resource_id"]
        _, _, next_files = add_content(next_graph, self.store, commit2, document=document, endpoint=a_endpoint,
                                       resource=resource, references=[b_endpoint])
        second = bundle_for(next_graph, commit2, next_files, snapshot=snapshot)
        self.writer.commit(second, approve(self.authority, second))
        active = strict_json(self.writer.read_current().graph_manifest)
        self.assertEqual(active["endpoints"][a_endpoint]["references"], [b_endpoint])
        self.assertEqual(active["endpoints"][b_endpoint]["parents"], [a_endpoint])

    def test_symlink_destinations_reject_without_following(self) -> None:
        external = self.root/"outside"
        external.mkdir()
        bundle, _ = self.content_bundle()
        self.writer.documents.close()
        (self.project/"documents").rmdir()
        (self.project/"documents").symlink_to(external, target_is_directory=True)
        # Retain a harmless fd so fixture teardown can still close this object.
        self.writer.documents.fd = os.open(external, os.O_RDONLY | os.O_DIRECTORY)
        with self.assertRaisesRegex(PipelineError, "unsafe-directory"):
            self.writer.commit(bundle, approve(self.authority, bundle))
        self.assertEqual(list(external.iterdir()), [])

    def test_producer_with_retained_writable_grant_cannot_promote(self) -> None:
        source = self.root/"producer.md"
        source.write_bytes(b"fixture")
        with self.assertRaisesRegex(PipelineError, "producer-still-writable"):
            self.store.promote(source, ProducerCompletion(True, False, True, True), role="capture", policy_bindings=POLICY)
        obj = self.store.promote(source, ProducerCompletion(True, True, True, True), role="capture", policy_bindings=POLICY)
        source.write_bytes(b"changed original producer file")
        self.assertEqual(self.store.read(obj.path, obj.sha256, obj.size), b"fixture")

    def test_reused_original_requires_authentic_receipt_and_unchanged_hash(self) -> None:
        first, graph = self.content_bundle(attachment=True)
        self.writer.commit(first, approve(self.authority, first))
        document = next(iter(graph["content"]))
        parts = self.writer.read_content_for_review(document)
        metadata, body = reconstruct_parts(parts)
        current = deepcopy(graph)
        current["generation_id"], current["base_generation"] = new_id(), graph["generation_id"]
        commit = new_id()
        metadata["revision_id"] = new_id()
        rendered = render_parts(metadata, body.decode(), max_bytes=1024)
        files = []
        for number, data in enumerate(rendered, 1):
            obj = self.store.put(data, role="markdown", policy_bindings=POLICY)
            files.append(replace(first.files[0], object_handle=obj.path, sha256=obj.sha256, size=obj.size, part=number))
        current["content"][document].update(commit_id=commit, revision_id=metadata["revision_id"], files=[{"name": filename(file), "sha256": file.sha256} for file in files])
        second = bundle_for(current, commit, tuple(files))
        self.writer.commit(second, approve(self.authority, second))
        original = next(file for file in first.files if file.role == "attachment")
        media_path = self.project/"media"/document/original.capture_id/filename(original)
        os.chmod(media_path, 0o600)
        media_path.write_bytes(b"changed malicious original")
        with self.assertRaisesRegex(PipelineError, "object-digest-mismatch"):
            self.writer.read_current()

    def test_parts_preserve_multibyte_body_and_escape_yaml_poison(self) -> None:
        body = "Καλημέρα\n\n" + "A paragraph\n\n" + "```python\nprint('fixture')\n```\n"
        metadata = {"document_id": "fixture", "kind": "article", "title": "bad\n---\nextra: !tag"}
        parts = render_parts(metadata, body, max_bytes=45)
        self.assertEqual(verify_fidelity(parts, body.encode(), metadata), digest(body.encode()))
        _, reconstructed = reconstruct_parts(parts)
        self.assertEqual(reconstructed.decode(), body)


if __name__ == "__main__":
    unittest.main()
