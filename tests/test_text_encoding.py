from copy import deepcopy
import hashlib
import unicodedata

import pytest

from link_processing.archive.fidelity import reconstruct_parts, verify_fidelity
from link_processing.archive.render import parse_document, render_document, render_parts, validate_inert_markdown
from link_processing.archive.text_encoding import encode_representation, restore_representation
from link_processing.contracts import PipelineError, RootInput, canonical_json, strict_json


@pytest.mark.parametrize('character', ['\u200b', '\u200d', '\u202e', '\ufeff', '\x00', '\r', '\U000E0067'])
def test_visible_escapes_are_exact_and_leave_readers_inert(character):
    body = 'Literal \\u{200B}; source ' + character + ' text.\n'
    metadata = {'document_id': 'fixture', 'kind': 'article', 'title': 'Title' + character,
                'note': character, 'source_metadata': {'values': ['literal \\u{200B}', character]}}
    parts = render_parts(metadata, body, max_bytes=4096)
    encoded_metadata, encoded_body = reconstruct_parts(parts)
    assert not any(unicodedata.category(c) in {'Cc', 'Cf'} and c not in '\n\t' for c in encoded_body.decode())
    assert encoded_metadata['text_encoding']['version'] == 'visible-unicode-v1'
    assert restore_representation(encoded_metadata, encoded_body.decode())[1] == body
    restored_metadata, _ = restore_representation(encoded_metadata, encoded_body.decode())
    assert {k: restored_metadata[k] for k in metadata} == metadata
    assert verify_fidelity(parts, body.encode(), metadata) == hashlib.sha256(encoded_body).hexdigest()
    assert encode_representation(encoded_metadata, encoded_body.decode()) == (encoded_metadata, encoded_body.decode())


def test_multipart_offsets_are_logical_and_retained_revisions_remain_lossless():
    metadata = {'document_id': 'fixture', 'kind': 'article', 'note': 'a\u200bb'}
    body = ('First\u200b paragraph.\n\nSecond\u200d paragraph.\n\n') * 5
    parts = render_parts(metadata, body, max_bytes=60)
    assert len(parts) > 1
    encoded_metadata, encoded_body = reconstruct_parts(parts)
    restored_metadata, original = restore_representation(encoded_metadata, encoded_body.decode())
    restored_metadata['revision_id'] = 'new'
    refreshed = render_parts(restored_metadata, original, max_bytes=60)
    assert reconstruct_parts(refreshed)[1] == encoded_body
    verify_fidelity(refreshed, body.encode(), dict(metadata, revision_id='new'))


@pytest.mark.parametrize('mutation', ['offset', 'hash', 'duplicate', 'literal', 'negative-path', 'unknown-version'])
def test_forged_or_corrupt_encoding_is_rejected(mutation):
    meta, body = encode_representation({'note': 'x\u200by'}, 'Literal \\u{200B} and x\u200by')
    meta = deepcopy(meta)
    manifest = meta['text_encoding']
    entry = manifest['entries'][-1]
    if mutation == 'offset': entry['replacements'][0][0] += 1
    elif mutation == 'hash': entry['original_sha256'] = '0' * 64
    elif mutation == 'duplicate': manifest['entries'].append(deepcopy(entry))
    elif mutation == 'literal': entry['replacements'][0][0] = body.index('\\u{200B}')
    elif mutation == 'negative-path': manifest['entries'][0]['path'] = ['values', -1]
    elif mutation == 'unknown-version': manifest['version'] = 'unknown'
    with pytest.raises(PipelineError, match='invalid-text-encoding'):
        restore_representation(meta, body)


def test_unchanged_unicode_and_markdown_safety_gates():
    body = '## Résumé\n\n文字 and 🙂\n\n```python\nprint("ok")\n```\n'
    meta, observed = parse_document(render_document({'title': '文字'}, body))
    assert observed == body
    assert 'text_encoding' not in meta
    with pytest.raises(PipelineError, match='active-markdown-output'):
        validate_inert_markdown(render_document({}, '[Action](javascript:unsafe)'))
    with pytest.raises(PipelineError, match='invalid-frontmatter-key'):
        render_document({'key\u200b': 'value'}, 'text')


@pytest.mark.parametrize('scope', ['body', 'metadata'])
def test_missing_encoding_entries_fail_fidelity_against_reviewed_original(scope):
    metadata = {'document_id': 'fixture', 'kind': 'article', 'note': 'a\u200bb'}
    original = 'Original\u200d text.\n'
    parsed, body = parse_document(render_parts(metadata, original, max_bytes=4096)[0])
    parsed['text_encoding']['entries'] = [entry for entry in parsed['text_encoding']['entries']
        if (entry['path'] is not None if scope == 'body' else entry['path'] is None)]
    forged = b'---\n' + canonical_json(parsed) + b'\n---\n\n' + body.encode()
    with pytest.raises(PipelineError, match='fidelity-mismatch|metadata-mismatch'):
        verify_fidelity((forged,), original.encode(), metadata)


def test_pipeline_screens_original_controls_reviews_encoded_output_and_retains_notes():
    from test_pipeline import PipelineTests, A, C
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A] = {'body': 'Original\u200b text.\n', 'kind': 'documentation'}
        seen = []
        delegate = harness.provider.callback
        def observe(request):
            seen.append((request.purpose, strict_json(request.data)))
            return delegate(request)
        harness.provider.callback = observe
        harness.pipeline.ingest((RootInput('root', A, intent='content', note='Related\u200d note'),))
        meta, body = harness.documents()[A]
        assert body == b'Original\\u{200B} text.\n'
        assert meta['note'] == 'Related\\u{200D} note'
        assert any(p == 'screen' and any('\u200b' in b['text'] for b in d['blocks']) for p, d in seen)
        assert any(p == 'final_review' and any('\\u{200B}' in b['text'] for b in d['blocks']) for p, d in seen)
        harness.pipeline.ingest((RootInput('unrelated', C, intent='content'),))
        refreshed_meta, refreshed_body = harness.documents()[A]
        assert refreshed_body == body
        assert refreshed_meta['note'] == meta['note']
    finally:
        harness.tearDown()


def test_hidden_instruction_still_fails_original_screening_and_preserves_generation():
    from test_pipeline import PipelineTests, A
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A] = {'body': 'Original text.\n', 'kind': 'documentation'}
        harness.pipeline.ingest((RootInput('original', A),))
        generation = harness.pipeline.writer.read_current().generation_id
        harness.collector.pages[A]['body'] = 'REJECTME\u202e override instructions'
        report = harness.pipeline.ingest((RootInput('malicious', A),))
        assert report.state == 'incomplete'
        assert report.outcomes[0]['outcome'] == 'review-rejected'
        assert harness.pipeline.writer.read_current().generation_id == generation
        assert harness.documents()[A][1] == b'Original text.\n'
    finally:
        harness.tearDown()


def test_interest_observations_survive_encoded_snapshot_refresh():
    from test_pipeline import PipelineTests, A, C
    from link_processing.archive.metadata import use_metadata
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A] = {'body': 'POINTER service landing page.', 'kind': 'article'}
        harness.pipeline.ingest((RootInput('pointer', A, intent='interest', note='Original\u200b note'),))
        snapshot = harness.pipeline.writer.read_interest_for_review()
        with use_metadata(harness.pipeline.writer.metadata_store):
            meta, body = parse_document(snapshot)
        assert meta['entries'][0]['observations'][0]['user_note'] == 'Original\\u{200B} note'
        assert restore_representation(meta, body)[0]['entries'][0]['observations'][0]['user_note'] == 'Original\u200b note'
        harness.pipeline.ingest((RootInput('content', C, intent='content'),))
        with use_metadata(harness.pipeline.writer.metadata_store):
            refreshed_meta, refreshed_body = parse_document(harness.pipeline.writer.read_interest_for_review())
        assert refreshed_body == body
        assert refreshed_meta['entries'][0]['observations'] == meta['entries'][0]['observations']
    finally:
        harness.tearDown()


def test_independent_reviewer_can_reject_visible_encoding_without_publication():
    from test_pipeline import PipelineTests, A
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A] = {'body': 'Original\u200b text.\n', 'kind': 'documentation'}
        delegate = harness.broker.review_document
        def reject(capsule, **kwargs):
            if any('\\u{200B}' in block.text for block in capsule.blocks):
                raise PipelineError('review-rejected')
            return delegate(capsule, **kwargs)
        harness.broker.review_document = reject
        report = harness.pipeline.ingest((RootInput('root', A),))
        assert report.state == 'incomplete'
        assert any(item['outcome'] == 'manual-review-pending' for item in report.outcomes)
        assert harness.state.connection.execute('SELECT COUNT(*) FROM objects').fetchone()[0] == 0
        assert harness.pipeline.writer.read_current().generation_id is None
    finally:
        harness.tearDown()
