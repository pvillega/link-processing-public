"""Deterministic full-body priority selects work, never semantic conclusions."""
from itertools import combinations
from link_processing.contracts import canonical_json,sha256_bytes
from link_processing.operations.related import document_capsule
from link_processing.operations.related_candidates import select_candidates,source_fields,version_family,candidate_policy


def document(identifier, body, topics=('python',), url=None):
    return {'representation':'content','topics':list(topics),'capsule':document_capsule(identifier,
        {'title':'Synthetic','source_url':url or 'https://example.com/'+identifier,'kind':'article'},body.encode())}


def broad(documents):
    return {sha256_bytes(canonical_json(pair))[:32]:pair for pair in combinations(sorted(documents),2)}


def test_complete_body_including_tail_used_without_source_metadata():
    body=('Full synthetic source body.\n'*10000)+'TAIL SUBJECT EVIDENCE'
    value=document('a',body)
    text,url=source_fields(value)
    assert text==body and url=='https://example.com/a'
    assert len(value['capsule'].blocks)>1


def test_nearest_union_is_deterministic_and_every_item_gets_eligible_neighbors():
    documents={key:document(key,body) for key,body in {
        'a':'Python testing unit fixture assertions', 'b':'Python testing fixture integration assertions',
        'c':'Python asyncio event loop futures', 'd':'Python asynchronous futures event loop'}.items()}
    selected=select_candidates(documents,broad(documents),neighbors=1,small_group_size=1)
    pairs=set(selected.values())
    assert ('a','b') in pairs and ('c','d') in pairs
    assert {node for pair in pairs for node in pair}==set(documents)
    reversed_documents=dict(reversed(list(documents.items())))
    assert selected==select_candidates(reversed_documents,broad(reversed_documents),neighbors=1,small_group_size=1)


def test_all_small_group_pairs_are_kept_even_when_not_nearest():
    documents={str(i):document(str(i),'Subject material '+str(i),topics=('small-subject',)) for i in range(4)}
    assert select_candidates(documents,broad(documents),neighbors=1,small_group_size=4)==broad(documents)


def test_explicit_version_families_and_same_source_can_cross_topic_groups():
    documents={'a':document('a','Version one',topics=(),url='https://example.com/docs/v1/api'),
        'b':document('b','Version two',topics=(),url='https://example.com/docs/v2/api')}
    selected=select_candidates(documents,{})
    assert list(selected.values())==[('a','b')]
    assert version_family('https://example.com/1.2.3/api')==version_family('https://example.com/2.1.0/api')
    assert version_family('https://x.com/person/status/123456')!=version_family('https://x.com/person/status/987654')
    assert version_family('https://example.com/posts/2024/article')!=version_family('https://example.com/posts/2026/article')
    documents['b']=document('b','Same source',topics=(),url='https://example.com/docs/v1/api')
    assert list(select_candidates(documents,{}).values())==[('a','b')]


def test_pointer_contributes_saved_label_only_and_policy_binds_configuration():
    value={'representation':'interest','topics':['python'],'capsule':document_capsule('a',
        {'resource_label':'Saved label', 'source_url':'https://example.com','note':'Excluded private text'},representation='interest')}
    assert source_fields(value)==('Saved label','https://example.com')
    assert candidate_policy(neighbors=5)!=candidate_policy(neighbors=10)
