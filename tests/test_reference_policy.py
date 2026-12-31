from dataclasses import replace
from types import SimpleNamespace

import pytest

from link_processing.collect.reference_policy import ReferencePolicy
from link_processing.contracts import PipelineError, RootInput
from link_processing.operations.reference_policy import reconcile_references
from link_processing.operations.inventory import pending_references
import test_pipeline as fixtures
from test_pipeline import A, B, C, D
from test_archive_audit import archive
from test_reference_dismissals import pending_archive


@pytest.fixture
def pipeline():
    fixture=fixtures.PipelineTests('runTest')
    fixture.setUp()
    try: yield fixture
    finally: fixture.tearDown()


@pytest.mark.parametrize('url,expected',[
    ('https://x.com/user/status/123?s=20','x'),
    ('https://www.linkedin.com/posts/author_example','linkedin'),
    ('https://old.reddit.com/r/test/comments/abc123/post/','reddit'),
    ('https://bsky.app/profile/example.org/post/123abc','bluesky'),
    ('https://news.ycombinator.com/item?id=123','hacker-news'),
    ('https://lobste.rs/s/123abc/title','lobsters'),
    ('https://www.threads.com/@user/post/123','threads'),
    ('https://x.com/user',None),
    ('https://x.com.evil.org/user/status/123',None),
    ('https://www.linkedin.com/in/author',None),
    ('https://www.youtube.com/watch?v=abcdefghijk',None),
    ('https://author.substack.com/p/story',None),
    ('https://example.org/post',None),
])
def test_exact_platform_and_post_routes(url,expected):
    assert ReferencePolicy().platform(url)==expected


def test_explicit_mastodon_hosts_and_disabled_platform():
    policy=ReferencePolicy(hosts=(),mastodon_hosts=('social.example.org',))
    assert policy.platform('https://social.example.org/@user/123')=='mastodon'
    assert policy.platform(A) is None
    assert policy.platform('https://other.example.org/@user/123') is None


def test_articles_preserve_links_without_creating_reference_work(pipeline):
    pipeline.collector.pages[A]={'kind':'article','body':f'Original [source]({B}).\n','links':[B]}
    pipeline.pipeline.ingest((RootInput('article',A,intent='content'),))
    assert pipeline.collector.calls==[A]
    assert pipeline.documents()[A][1]==f'Original [source]({B}).\n'.encode()
    assert pending_references(pipeline.pipeline.writer)['count']==0


def test_code_selection_ignores_model_relevance_and_keeps_one_hop(pipeline):
    original=pipeline.reviewer.complete
    def no_links(request):
        reply=original(request)
        if request.purpose in {'screen','fragment_screen'}:
            from link_processing.contracts import strict_json,canonical_json
            from link_processing.review.provider import ProviderReply
            value=strict_json(reply.data)
            value['link_candidate_ids']=[]
            return ProviderReply(canonical_json(value))
        return reply
    pipeline.provider.callback=no_links
    # Patch method actually held by FakeProvider below if its attribute differs.
    pipeline.pipeline.ingest((RootInput('social',A,intent='content'),))
    assert set(pipeline.collector.calls)=={A,B,C}
    assert D not in pipeline.collector.calls


def test_candidate_policy_removes_profiles_and_removed_source_blocks():
    candidates=tuple(SimpleNamespace(candidate_id=str(i),eligible=True,purpose='document',block_id=block,url=url)
        for i,(url,block) in enumerate([('https://x.com/user','a'),('https://example.org/post','b'),(B,'removed'),(A,'c')]))
    capture=SimpleNamespace(source_url=A,resolved_url=A,kind='social-post',link_candidates=candidates)
    assert [c.url for c in ReferencePolicy().candidates(capture,{'removed'})]==['https://example.org/post']
    assert ReferencePolicy().candidates(replace_capture(capture,resolved_url='https://example.org/post'))==()


def replace_capture(value,**changes):
    return SimpleNamespace(**(vars(value)|changes))


def test_scope_reconciliation_preserves_archive_and_is_generation_bound(archive):
    writer,_,parent,other,target=pending_archive(archive)
    before=writer.read_current()
    preview=reconcile_references(writer,ReferencePolicy())
    assert preview['excluded_count']==2 and preview['retained_count']==0
    assert pending_references(writer)['count']==2
    with pytest.raises(PipelineError,match='generation-mismatch'):
        reconcile_references(writer,ReferencePolicy(),apply=True,expected_generation='0'*32)
    result=reconcile_references(writer,ReferencePolicy(),apply=True,expected_generation=before.generation_id)
    assert result['excluded_count']==2 and pending_references(writer)['count']==0
    assert writer.read_current().graph_manifest==before.graph_manifest
    assert reconcile_references(writer,ReferencePolicy())['excluded_count']==0
