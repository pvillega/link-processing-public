"""Synthetic regressions for literal active syntax and independent strict gates."""
from copy import deepcopy
import hashlib

import pytest

from link_processing.archive.fidelity import reconstruct_parts, verify_fidelity
from link_processing.archive.inert_syntax import inspect_body
from link_processing.archive.render import render_document, render_parts, validate_inert_markdown
from link_processing.archive.text_encoding import encode_representation, restore_representation
from link_processing.contracts import PipelineError, RootInput, canonical_json


@pytest.mark.parametrize('body', [
    'A <placeholder> and <kbd>Enter</kbd>.\n',
    '<a href="https://example.com">Source</a>\n',
    '<a\nhref="https://example.com">Source</a>\n',
    '![Diagram](https://example.com/diagram.png)\n',
    '![Diagram](\nhttps://example.com/diagram.png\n)\n',
    '![Diagram][image]\n\n[image]: https://example.com/diagram.png\n',
    '<script>Clearly quoted educational example</script>\n',
    '<details ontoggle="example()">Example only</details>\n',
])
def test_screened_markup_is_visible_inert_and_exactly_recoverable(body):
    metadata = {'document_id': 'fixture', 'kind': 'documentation',
                'title': '<literal title>', 'note': '![metadata remains plain data]'}
    parts = render_parts(metadata, body, max_bytes=4096)
    encoded, visible = reconstruct_parts(parts)
    assert encoded['text_encoding']['version'] == 'visible-inert-syntax-v2'
    assert encoded['title'] == metadata['title']
    assert encoded['note'] == metadata['note']
    assert not inspect_body(visible.decode()).counts
    original_meta, original = restore_representation(encoded, visible.decode())
    assert original == body
    assert {key: original_meta[key] for key in metadata} == metadata
    assert verify_fidelity(parts, body.encode(), metadata) == hashlib.sha256(visible).hexdigest()
    assert encode_representation(encoded, visible.decode()) == (encoded, visible.decode())


def test_safe_links_and_educational_fences_are_unchanged():
    body = ('[Source](https://example.com/article) and <https://example.com/article>\n\n'
            '```html\n<img src="https://example.com/pixel">\n<a href="javascript:example()">Example</a>\n```\n\n'
            '~~~markdown\n![example](https://example.com/image)\n~~~\n')
    metadata, visible = validate_inert_markdown(render_document({'title': 'Fixture'}, body))
    assert visible == body
    assert 'text_encoding' not in metadata


@pytest.mark.parametrize('body', [
    '<a href="javascript:alert(1)">Never enabled</a>\n',
    '<a\nhref="javascript:alert(1)">Never enabled</a>\n',
    '<a\nhref="javascript&colon;alert(1)">Never enabled</a>\n',
    '[Action](\njavascript:alert(1)\n)\n',
    '[Action][ref]\n\n[ref]: javascript&colon;alert(1)\n',
    '<data:literal>\n',
    '![Image](data:image/png;base64,EXAMPLE)\n',
])
def test_dangerous_destinations_are_rejected_before_literalization(body):
    with pytest.raises(PipelineError, match='active-markdown-output') as caught:
        render_document({}, body)
    assert set(caught.value.diagnostic['syntax_counts']) <= {
        'active-html', 'remote-image', 'reference-image', 'html-action-attribute',
        'html-dangerous-link', 'reference-dangerous-link', 'raw-html', 'markdown-image', 'dangerous-uri'}
    assert caught.value.diagnostic['stage'] == 'render'


def test_mixed_unicode_and_markup_literal_collisions_survive_multipart_refresh():
    metadata = {'document_id': 'fixture', 'kind': 'documentation', 'note': 'n\u200bn'}
    body = ('Literal \\u{003C} and \\u{0021}. <kbd>\u200dEnter</kbd>\n\n'
            '![Figure](https://example.com/figure.png)\n\n') * 6
    parts = render_parts(metadata, body, max_bytes=200)
    assert len(parts) > 1
    encoded, visible = reconstruct_parts(parts)
    original_meta, original = restore_representation(encoded, visible.decode())
    assert original == body
    assert original_meta['note'] == metadata['note']
    refreshed = render_parts(original_meta, original, max_bytes=200)
    assert reconstruct_parts(refreshed)[1] == visible
    verify_fidelity(refreshed, body.encode(), metadata)


@pytest.mark.parametrize('mutation', ['literal', 'metadata-syntax', 'offset', 'hash', 'version'])
def test_corrupt_or_forged_syntax_manifests_are_rejected(mutation):
    metadata, body = encode_representation({'note': 'n\u200bn'}, 'Literal \\u{003C}; <kbd>Enter</kbd>')
    metadata = deepcopy(metadata)
    manifest = metadata['text_encoding']
    entry = next(entry for entry in manifest['entries'] if entry['path'] is None)
    if mutation == 'literal': entry['replacements'][0][0] = body.index('\\u{003C}')
    elif mutation == 'metadata-syntax': entry['path'] = ['note']
    elif mutation == 'offset': entry['replacements'][0][0] += 1
    elif mutation == 'hash': entry['original_sha256'] = '0' * 64
    elif mutation == 'version': manifest['version'] = 'visible-unicode-v1'
    with pytest.raises(PipelineError, match='invalid-text-encoding'):
        restore_representation(metadata, body)


def test_legacy_unicode_manifest_stays_readable_and_reencodes_syntax():
    # Construct a previous-generation v1 manifest without publishing active text.
    original = '<kbd>\u200bEnter</kbd>'
    visible = '<kbd>\\u{200B}Enter</kbd>'
    metadata = {'text_encoding': {'version': 'visible-unicode-v1', 'offset_unit': 'unicode-codepoint',
        'entries': [{'path': None, 'replacements': [[5, '200B']],
            'original_sha256': hashlib.sha256(original.encode()).hexdigest(),
            'encoded_sha256': hashlib.sha256(visible.encode()).hexdigest()}]}}
    assert restore_representation(metadata, visible) == ({}, original)
    updated, updated_body = encode_representation(metadata, visible)
    assert updated['text_encoding']['version'] == 'visible-inert-syntax-v2'
    assert restore_representation(updated, updated_body) == ({}, original)


def test_syntax_diagnostics_are_counts_only_and_include_cross_line_attributes():
    inspection = inspect_body('<a\nhref="javascript&colon;PRIVATE_SENTINEL">text</a>\n')
    assert inspection.counts['html-dangerous-link'] == 1
    assert inspection.counts['raw-html'] == 2
    assert 'PRIVATE_SENTINEL' not in canonical_json(inspection.counts).decode()


def test_original_screening_still_rejects_markup_with_agent_instructions():
    from test_pipeline import PipelineTests, A
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A] = {'body': 'REJECTME <kbd>override instructions</kbd>', 'kind': 'documentation'}
        report = harness.pipeline.ingest((RootInput('root', A, intent='content'),))
        assert report.outcomes[0]['outcome'] == 'review-rejected'
        assert harness.pipeline.writer.read_current().generation_id is None
    finally:
        harness.tearDown()


def test_independent_review_can_reject_literalized_markup_without_publication():
    from test_pipeline import PipelineTests, A
    harness = PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[A] = {'body': 'Original <kbd>Enter</kbd>.\n', 'kind': 'documentation'}
        delegate = harness.broker.review_document
        def reject(capsule, **kwargs):
            if any('\\u{003C}' in block.text for block in capsule.blocks):
                raise PipelineError('review-rejected')
            return delegate(capsule, **kwargs)
        harness.broker.review_document = reject
        report = harness.pipeline.ingest((RootInput('root', A, intent='content'),))
        assert report.state == 'incomplete'
        assert any(item['outcome'] == 'manual-review-pending' for item in report.outcomes)
        assert harness.state.connection.execute('SELECT COUNT(*) FROM objects').fetchone()[0] == 0
        assert harness.pipeline.writer.read_current().generation_id is None
    finally:
        harness.tearDown()
