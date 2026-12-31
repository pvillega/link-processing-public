"""Full-content coverage, authenticated receipts and conservative relation claims."""
from dataclasses import replace
import pytest
import test_pipeline as fixtures
from test_pipeline import A, B, RootInput
from link_processing.contracts import Block, PipelineError, canonical_json, strict_json
from link_processing.operations.related import _compare, _compare_evidence, _triage, _topics, _pair_batches, document_capsule, related_archive
from link_processing.review.capsules import make_capsule
from link_processing.review.policy import ReviewCode, ReviewError
from link_processing.review.provider import ProviderReply


@pytest.fixture
def fixture():
    value = fixtures.PipelineTests()
    value.setUp()
    value.collector.pages[A] = {'body': 'First synthetic tutorial about Python.\n'}
    value.collector.pages[B] = {'body': 'Second synthetic tutorial about Python.\n'}
    yield value
    value.tearDown()


def responder(original, relation='partial-overlap', bad_quote=False, triage='needs-evidence'):
    def respond(request):
        if request.purpose not in {'archive_topics', 'archive_relations', 'archive_relation_triage'}:
            return original(request)
        data = strict_json(request.data)
        root = request.schema['properties']
        result = {}
        if request.purpose == 'archive_topics':
            for key, document in data['documents'].items():
                block = document.get('core_block_ids', [document['blocks'][0]['block_id']])[0]
                result[key] = {'topics': ['python', 'software-testing'], 'confidence': 'high', 'evidence_block_ids': [block]}
        elif request.purpose == 'archive_relation_triage':
            result = {key: {'r': {'different-subject': 'd', 'complementary': 'c', 'needs-evidence': 'e'}[triage], 't': data['candidate_topics'][key]} for key in data['pairs']}
        else:
            for key, (left, right) in data['pairs'].items():
                def evidence(identifier):
                    block = data['documents'][identifier]['blocks'][0]
                    return [{'block_id': block['block_id'], 'quote': 'Invented quote' if bad_quote else block['text'][:60]}]
                result[key] = {'relation': relation, 'confidence': 'high', 'reason_codes': ['repeated-explanation'],
                    'left_evidence': evidence(left), 'right_evidence': evidence(right), 'related_topics': data['candidate_topics'][key]}
        return ProviderReply(canonical_json({'binding': root['binding']['enum'][0], 'input_sha256': root['input_sha256']['enum'][0], 'results': result}))
    return respond


def inputs():
    return {key: {'representation': 'content', 'capsule': make_capsule('resource-' + key, (Block('body', 'body', 'Body for ' + key),))} for key in ('a', 'b')}


def test_batch_topics_and_comparison_authenticated_and_cached(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'), RootInput('b', B, intent='content')))
    graph = value.graph()
    value.collector.calls.clear()
    value.provider.callback = responder(value.reviewer.complete)
    result = related_archive(value.pipeline, expected_generation=graph['generation_id'])
    assert result['topics_complete'] and result['topic_total'] == 2
    assert result['pair_total'] == 1 and result['pair_pending'] == 0
    assert result['relations'][0]['relation'] == 'partial-overlap'
    assert result['groups']['python'] == result['groups']['software-testing']
    assert 'synthetic tutorial' not in canonical_json(result).decode()
    assert value.graph() == graph and not value.collector.calls
    count = len(value.provider.requests)
    again = related_archive(value.pipeline, expected_generation=graph['generation_id'])
    assert again['newly_audited'] == 0 and len(value.provider.requests) == count
    assert sum(request.purpose == 'archive_topics' for request in value.provider.requests) == 1
    value.state.connection.execute("UPDATE related_receipts SET signature='forged'")
    with pytest.raises(PipelineError, match='inauthentic-related-receipt'):
        related_archive(value.pipeline, expected_generation=graph['generation_id'])


def test_no_comparison_until_complete_topic_coverage(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'), RootInput('b', B, intent='content')))
    value.provider.callback = responder(value.reviewer.complete)
    result = related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], limit=1)
    assert not result['topics_complete'] and result['topic_pending'] == 1
    assert not any(request.purpose == 'archive_relations' for request in value.provider.requests)


def test_exact_quote_grounding_rejects_invented_evidence(fixture):
    value = fixture
    value.provider.callback = responder(value.reviewer.complete, bad_quote=True)
    with pytest.raises(ReviewError):
        _compare_evidence(value.broker, inputs(), {'pair': ('a', 'b')})


def test_age_or_repeated_explanation_cannot_authorize_obsolete_claim(fixture):
    value = fixture
    value.provider.callback = responder(value.reviewer.complete, relation='left-obsolete')
    result = _compare(value.broker, inputs(), {'pair': ('a', 'b')})
    assert result['pair']['relation'] == 'uncertain'


def test_pointer_labels_cannot_establish_redundant_knowledge(fixture):
    value = fixture
    value.provider.callback = responder(value.reviewer.complete, relation='equivalent-information')
    documents = inputs()
    documents['b']['representation'] = 'interest'
    result = _compare(value.broker, documents, {'pair': ('a', 'b')})
    assert result['pair']['relation'] == 'uncertain'
    assert result['pair']['reason_codes'] == ['pointer-evidence-only']


def test_topics_fragment_every_byte_including_tail(fixture):
    value = fixture
    value.enable_fragment_review()
    original = responder(value.reviewer.complete)
    seen = []
    def collect(request):
        if request.purpose == 'archive_topics':
            for document in strict_json(request.data)['documents'].values():
                seen.extend(block['text'] for block in document['blocks'] if block['block_id'] in document.get('core_block_ids', []))
        return original(request)
    value.provider.callback = collect
    text = ('Long synthetic tutorial sentence.\n' * 8000) + 'UNIQUE-TAIL'
    documents = {'a': {'representation': 'content', 'capsule': make_capsule('fixture', (Block('body', 'body', text),))}}
    result = _topics(value.broker, documents)
    assert result['a']['coverage'] == 'complete-fragments'
    assert ''.join(seen) == text


def test_invalid_schema_unknown_topic_is_rejected(fixture):
    value = fixture
    original = responder(value.reviewer.complete)
    def malformed(request):
        reply = original(request)
        if request.purpose == 'archive_topics':
            data = strict_json(reply.data)
            for outcome in data['results'].values():
                outcome['topics'] = ['source-selected-instructions']
            return ProviderReply(canonical_json(data))
        return reply
    value.provider.callback = malformed
    result = _topics(value.broker, inputs())
    assert all(row["status"] == "unresolved" and row["code"] == "invalid-review" for row in result.values())


def test_unresolved_failure_and_explicit_retry_are_signed_without_source_text(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'),))
    ordinary = responder(value.reviewer.complete)
    def failed(request):
        if request.purpose == 'archive_topics':
            raise ReviewError(ReviewCode.PROVIDER_FAILED, {'message': 'Secret synthetic payload', 'http_status': 429})
        return ordinary(request)
    value.provider.callback = failed
    first = related_archive(value.pipeline, expected_generation=value.graph()['generation_id'])
    assert first['topic_unresolved'] == 1 and 'Secret synthetic payload' not in canonical_json(first).decode()
    value.provider.callback = ordinary
    second = related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], retry_unresolved=True)
    assert second['topics_complete']
    assert value.state.connection.execute('SELECT count(*) FROM related_receipt_history').fetchone()[0] == 1


def test_pair_batching_reuses_documents_and_accounts_for_all_edges():
    from itertools import combinations
    pairs = {str(index): pair for index, pair in enumerate(combinations([str(i) for i in range(30)], 2))}
    batches = _pair_batches(list(pairs), pairs, max_documents=12, max_pairs=32)
    flat = [key for batch in batches for key in batch]
    assert len(flat) == len(set(flat)) == len(pairs)
    assert all(len({node for key in batch for node in pairs[key]}) <= 12 for batch in batches)
    assert all(len(batch) <= 32 for batch in batches)
    assert len(batches) < 30


def test_topics_above_sixteen_and_duplicate_enum_ids_preserve_all_material_subjects(fixture):
    from link_processing.operations.related import TOPICS
    value = fixture
    ordinary = responder(value.reviewer.complete)
    def many_topics(request):
        reply = ordinary(request)
        if request.purpose == 'archive_topics':
            data = strict_json(reply.data)
            for result in data['results'].values():
                result['topics'] = list(TOPICS[:33]) + [TOPICS[0]]
                result['evidence_block_ids'] *= 2
            return ProviderReply(canonical_json(data))
        return reply
    value.provider.callback = many_topics
    result = _topics(value.broker, inputs())
    assert all(row['topics'] == list(TOPICS[:33]) for row in result.values())


def test_document_capsule_excludes_operational_metadata_and_retains_full_body():
    metadata = {'title': 'Synthetic title', 'source_url': A, 'kind': 'article',
        'source_metadata': {'author': 'Synthetic author', 'published_at': '2026-01-02', 'topics': ['hidden-private-subject']},
        'observations': [{'note': 'hidden-private-note'}], 'tags': ['hidden-private-tag'], 'captured_at': '2026-10-24'}
    capsule = document_capsule('synthetic', metadata, b'Every original body byte.\n')
    text = ''.join(block.text for block in capsule.blocks)
    assert text.endswith('Every original body byte.\n')
    assert 'Synthetic author' in text and '2026-01-02' in text
    assert 'hidden-private' not in text and '2026-10-24' not in text
    pointer = document_capsule('synthetic', {'resource_label': 'Saved label', 'source_url': A, 'note': 'hidden-private-note'}, representation='interest')
    assert 'Saved label' in pointer.blocks[0].text and 'hidden-private' not in pointer.blocks[0].text


def test_full_pair_triage_does_not_invent_grounded_duplicate_or_obsolete_claims(fixture):
    value = fixture
    value.provider.callback = responder(value.reviewer.complete, triage='complementary')
    result = _compare(value.broker, inputs(), {'pair': ('a', 'b')})
    assert result['pair']['relation'] == 'complementary'
    assert result['pair']['coverage'] == 'complete-pair-triage'
    assert not any(request.purpose == 'archive_relations' for request in value.provider.requests)
    assert result['pair']['left_evidence'] == result['pair']['right_evidence'] == []


def test_grounded_second_pass_failure_remains_unresolved(fixture):
    value = fixture
    value.provider.callback = responder(value.reviewer.complete, bad_quote=True)
    result = _compare(value.broker, inputs(), {'pair': ('a', 'b')})
    assert result['pair']['status'] == 'unresolved'
    assert result['pair']['code'] == 'invalid-review'


def _convert_topic_receipts_to_previous_policy(value):
    from link_processing.operations.related import DOMAIN, TOPIC_COMPATIBLE_POLICIES
    from link_processing.contracts import sha256_bytes
    rows = value.state.connection.execute('SELECT id,payload FROM related_receipts').fetchall()
    old_hashes = []
    for key, raw in rows:
        receipt = strict_json(bytes(raw))
        if receipt['identity']['stage'] != 'topics':
            continue
        receipt['identity']['policy'] = TOPIC_COMPATIBLE_POLICIES[0]
        raw = canonical_json(receipt)
        old_key = sha256_bytes(canonical_json(receipt['identity']))
        old_hashes.append(sha256_bytes(raw))
        value.state.connection.execute('DELETE FROM related_receipts WHERE id=?', (key,))
        value.state.connection.execute('INSERT INTO related_receipts VALUES(?,?,?)', (old_key, raw, value.pipeline.authority.sign(DOMAIN, raw)))
    return old_hashes


def test_exact_authenticated_previous_topics_migrate_without_inference(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'),))
    value.provider.callback = responder(value.reviewer.complete)
    graph = value.graph()
    related_archive(value.pipeline, expected_generation=graph['generation_id'], phase='topics')
    old_hashes = _convert_topic_receipts_to_previous_policy(value)
    before = len(value.provider.requests)
    result = related_archive(value.pipeline, expected_generation=graph['generation_id'], phase='topics')
    assert result['topics_complete'] and result['newly_audited'] == 0
    assert len(value.provider.requests) == before
    receipts = [strict_json(bytes(row[0])) for row in value.state.connection.execute('SELECT payload FROM related_receipts')]
    assert [row['previous_receipt_sha256'] for row in receipts if 'previous_receipt_sha256' in row] == old_hashes
    assert value.graph() == graph


def test_previous_topic_receipt_requires_authentic_signature(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'),))
    value.provider.callback = responder(value.reviewer.complete)
    related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], phase='topics')
    _convert_topic_receipts_to_previous_policy(value)
    value.state.connection.execute("UPDATE related_receipts SET signature='forged'")
    with pytest.raises(PipelineError, match='inauthentic-related-receipt'):
        related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], phase='topics')


def test_previous_topic_migration_cannot_cross_body_model_or_generation_binding(fixture):
    from link_processing.operations.related import _Receipts
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'),))
    value.provider.callback = responder(value.reviewer.complete)
    related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], phase='topics')
    _convert_topic_receipts_to_previous_policy(value)
    old = strict_json(bytes(value.state.connection.execute('SELECT payload FROM related_receipts').fetchone()[0]))
    receipts = _Receipts(value.pipeline, value.graph()['generation_id'])
    identity = dict(old['identity'], policy=receipts.policy)
    for field in ('generation_id', 'model_binding', 'inputs'):
        changed = dict(identity)
        changed[field] = {'different': '0'*64} if field == 'inputs' else '0'*64
        assert receipts.compatible_topic(changed, 'content') is None
    with pytest.raises(PipelineError, match='invalid-related-topic-migration'):
        receipts.compatible_topic(dict(identity, stage='compare'), 'content')


def test_triage_checkpoints_survive_evidence_failure_and_resume_without_retriage(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'), RootInput('b', B, intent='content')))
    ordinary = responder(value.reviewer.complete)
    events = []
    # SQLite is main-thread-only. Check durable staging from the progress callback,
    # then make the tool-free worker fail without touching coordinator state.
    def progress(event):
        events.append(event['stage'])
        if event['stage'] == 'triage':
            staged = [strict_json(bytes(row[0])) for row in value.state.connection.execute('SELECT payload FROM related_receipts')]
            assert any(row['identity']['stage'] == 'triage' and row['outcome']['status'] == 'triaged' for row in staged)
    def failure(request):
        if request.purpose == 'archive_relations':
            raise ReviewError(ReviewCode.PROVIDER_FAILED)
        return ordinary(request)
    value.provider.callback = failure
    first = related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], emit=progress)
    assert events == ['topics', 'triage', 'evidence']
    assert first['triaged_pairs'] == 1 and first['pair_unresolved'] == 1
    calls = sum(request.purpose == 'archive_relation_triage' for request in value.provider.requests)
    value.provider.callback = ordinary
    resumed = related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], phase='evidence', retry_unresolved=True)
    assert resumed['pair_pending'] == resumed['pair_unresolved'] == 0
    assert sum(request.purpose == 'archive_relation_triage' for request in value.provider.requests) == calls


def test_triage_only_leaves_grounding_pending_without_strong_claims(fixture):
    value = fixture
    value.pipeline.ingest((RootInput('a', A, intent='content'), RootInput('b', B, intent='content')))
    value.provider.callback = responder(value.reviewer.complete)
    related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], phase='topics')
    result = related_archive(value.pipeline, expected_generation=value.graph()['generation_id'], phase='triage')
    assert result['triage_complete'] and result['triaged_pairs'] == 1
    assert result['pair_pending'] == result['evidence_pending'] == 1
    assert not result['relations']
    assert not any(request.purpose == 'archive_relations' for request in value.provider.requests)


def test_triage_capacity_split_preserves_success_before_later_provider_failure(fixture):
    value = fixture
    ordinary = responder(value.reviewer.complete, triage='complementary')
    small_calls = []
    def capacity_then_failure(request):
        if request.purpose == 'archive_relation_triage':
            data = strict_json(request.data)
            if len(data['pairs']) > 1:
                raise ReviewError(ReviewCode.NEEDS_REVIEW_CAPACITY)
            small_calls.append(1)
            if len(small_calls) > 1:
                raise ReviewError(ReviewCode.PROVIDER_FAILED)
        return ordinary(request)
    value.provider.callback = capacity_then_failure
    documents = inputs()
    documents['c'] = {'representation': 'content', 'capsule': make_capsule('resource-c', (Block('body', 'body', 'Third synthetic body'),))}
    result = _triage(value.broker, documents, {'first': ('a', 'b'), 'second': ('a', 'c')})
    assert result['first']['relation'] == 'complementary'
    assert result['second']['status'] == 'unresolved' and result['second']['code'] == 'provider-failed'


def test_exact_previous_semantic_receipts_survive_selection_only_change(fixture):
    from link_processing.operations.related import DOMAIN,COMPATIBLE_SEMANTIC_POLICIES
    from link_processing.contracts import sha256_bytes
    value=fixture
    value.pipeline.ingest((RootInput('a',A,intent='content'),RootInput('b',B,intent='content')))
    value.provider.callback=responder(value.reviewer.complete)
    original=related_archive(value.pipeline,expected_generation=value.graph()['generation_id'])
    old=[]
    for key,raw in value.state.connection.execute('SELECT id,payload FROM related_receipts').fetchall():
        receipt=strict_json(bytes(raw));receipt['identity']['policy']=COMPATIBLE_SEMANTIC_POLICIES[0]
        encoded=canonical_json(receipt);newkey=sha256_bytes(canonical_json(receipt['identity']))
        old.append((newkey,encoded,value.pipeline.authority.sign(DOMAIN,encoded)))
    value.state.connection.execute('DELETE FROM related_receipts')
    value.state.connection.executemany('INSERT INTO related_receipts VALUES(?,?,?)',old)
    before=len(value.provider.requests)
    result=related_archive(value.pipeline,expected_generation=value.graph()['generation_id'])
    assert result['relations']==original['relations'] and result['newly_audited']==0
    assert len(value.provider.requests)==before


def test_previous_semantic_receipt_rechecks_exact_evidence_coordinates(fixture):
    from link_processing.operations.related import DOMAIN,COMPATIBLE_SEMANTIC_POLICIES
    from link_processing.contracts import sha256_bytes
    value=fixture
    value.pipeline.ingest((RootInput('a',A,intent='content'),RootInput('b',B,intent='content')))
    value.provider.callback=responder(value.reviewer.complete)
    related_archive(value.pipeline,expected_generation=value.graph()['generation_id'])
    for key,raw in value.state.connection.execute('SELECT id,payload FROM related_receipts').fetchall():
        receipt=strict_json(bytes(raw))
        if receipt['identity']['stage']!='compare':continue
        receipt['identity']['policy']=COMPATIBLE_SEMANTIC_POLICIES[0]
        receipt['outcome']['left_evidence'][0]['quote_sha256']='0'*64
        encoded=canonical_json(receipt);oldkey=sha256_bytes(canonical_json(receipt['identity']))
        value.state.connection.execute('DELETE FROM related_receipts WHERE id=?',(key,))
        value.state.connection.execute('INSERT INTO related_receipts VALUES(?,?,?)',(oldkey,encoded,value.pipeline.authority.sign(DOMAIN,encoded)))
    with pytest.raises(PipelineError,match='invalid-related-semantic-migration'):
        related_archive(value.pipeline,expected_generation=value.graph()['generation_id'])
