from __future__ import annotations

from pathlib import Path
import os
import tempfile
import unittest

from link_processing.state import StateStore, StateError


class StateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root/"project"
        self.project.mkdir()
        self.state = StateStore(self.root/"private", project_root=self.project)

    def tearDown(self) -> None:
        self.state.close()
        self.tmp.cleanup()

    def test_route_representations_coexist_and_every_note_is_ordered(self) -> None:
        resource = self.state.resource("https://example.com/item")
        pointer = self.state.representation(resource, "interest")
        body = self.state.representation(resource, "content")
        self.assertNotEqual(pointer, body)
        jobs = [self.state.allocate_job() for _ in range(3)]
        for job, intent, note, representation in zip(jobs, ["interest", "content", "interest"],
                 [b"first", b"second", b"third"], [pointer, body, pointer]):
            self.state.observe(job, resource, intent=intent, note=note, representation_id=representation)
        self.assertEqual([row["note"] for row in self.state.observations(resource)], [b"first", b"second", b"third"])
        self.assertEqual(self.state.representation(resource, "interest"), pointer)

    def test_duplicate_root_keeps_zero_depth_independent_per_job(self) -> None:
        resource = self.state.resource("https://example.com/item")
        job1, job2 = self.state.allocate_job(), self.state.allocate_job()
        group1 = self.state.grant_root(job1, resource)
        self.assertEqual(self.state.grant_root(job1, resource), group1)
        group2 = self.state.grant_root(job2, resource)
        self.assertNotEqual(group1, group2)
        self.assertEqual(self.state.root_grants(job1)[0]["depth"], 0)
        self.state.mark_root_references_evaluated(job1, resource)
        self.assertEqual(self.state.root_grants(job2)[0]["references_evaluated"], 0)

    def test_skipping_state_cannot_jump_to_authorized(self) -> None:
        job = self.state.allocate_job()
        with self.assertRaisesRegex(StateError, "invalid-transition"):
            self.state.advance(job, "bundle-authorized")
        self.state.advance(job, "preflight-ok")
        self.state.advance(job, "operational-failed", reason="fixture-error")
        self.assertEqual(self.state.resume_job(job), "preflight-ok")

    def test_identity_alias_requires_explicit_verified_operation(self) -> None:
        resource = self.state.resource("https://example.com/a")
        self.state.add_verified_alias(resource, "https://example.com/b")
        self.assertEqual(self.state.resource("https://example.com/b"), resource)
        other = self.state.resource("https://example.com/c")
        with self.assertRaisesRegex(StateError, "identity-conflict"):
            self.state.add_verified_alias(other, "https://example.com/a")

    def test_state_private_outside_project_and_nofollow(self) -> None:
        with self.assertRaisesRegex(StateError, "private-state-in-project"):
            StateStore(self.project/"private", project_root=self.project)
        outside = self.root/"outside"
        outside.mkdir(mode=0o700)
        link = self.root/"link"
        link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            StateStore(link)

    def test_note_observation_id_cannot_overwrite(self) -> None:
        job = self.state.allocate_job()
        resource = self.state.resource("https://example.com/a")
        obs = self.state.observe(job, resource, intent="interest", note=b"verbatim")
        self.state.observe(job, resource, intent="interest", note=b"verbatim", observation_id=obs)
        with self.assertRaisesRegex(StateError, "observation-id-conflict"):
            self.state.observe(job, resource, intent="interest", note=b"replacement", observation_id=obs)
        self.assertEqual(len(self.state.observations(resource)), 1)


if __name__ == "__main__":
    unittest.main()


def test_diagnostic_ledger_filters_arbitrary_strings_and_persists_redirect_decisions(tmp_path):
    from link_processing.state import StateStore
    with StateStore(tmp_path/'private') as state:
        job=state.allocate_job(); resource=state.resource('https://example.org/link')
        state.record_diagnostic(job,resource,'provider-incomplete',{'reason':'upstream-error','message':'SECRET','elapsed_ms':100,'retryable':True})
        records=state.diagnostic_records(job)
        assert records[0]['diagnostic']=={'reason':'upstream-error','elapsed_ms':100,'retryable':True}
        identifier=state.record_redirect(job,resource,'https://example.org/link',{'source_url':'https://example.org/link','target_url':'https://other.example.org/article','validation':'public-dns-validated','target_observed':False})
        assert not state.approved_redirects('https://example.org/link')
        assert state.redirect_records(job)[0]['decision']=='pending'
        state.decide_redirect(identifier,'approved')
        assert state.approved_redirects('https://example.org/link')==(('https://example.org/link','https://other.example.org/article'),)
        assert not state.approved_redirects('https://example.org/another-root')


def test_job_progress_is_scoped_deduplicated_and_contains_no_source_payload(tmp_path):
    import json
    import pytest
    with StateStore(tmp_path/'private') as state:
        job, unrelated = state.allocate_job(), state.allocate_job()
        root = state.resource('https://example.org/SOURCE_SENTINEL')
        reference = state.resource('https://example.org/reference')
        state.grant_root(job, root)
        state.grant_root(unrelated, reference)
        assert state.job_progress(job) == {'roots': 1, 'roots_represented': 0,
            'roots_references_evaluated': 0, 'staged_objects': 0}
        representation = state.representation(root, 'content')
        for _ in range(2):
            state.observe(job, root, intent='content', note=b'SOURCE_SENTINEL', representation_id=representation)
        state.observe(job, reference, intent='content', note=b'SOURCE_SENTINEL',
                      representation_id=state.representation(reference, 'content'))
        state.mark_root_references_evaluated(job, root)
        progress = state.job_progress(job)
        assert progress == {'roots': 1, 'roots_represented': 1,
            'roots_references_evaluated': 1, 'staged_objects': 0}
        assert 'SOURCE_SENTINEL' not in json.dumps(progress)
        assert state.job_progress(unrelated)['roots_represented'] == 0
        with pytest.raises(StateError, match='unknown-job'):
            state.job_progress('0' * 32)
