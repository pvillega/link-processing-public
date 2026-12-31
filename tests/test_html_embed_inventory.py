"""Owned embed discovery preserves content independently of download budgets."""
import json
from pathlib import Path
import subprocess

import pytest

from link_processing.collect.adapters import IsolatedDispatcher


ROOT = Path(__file__).resolve().parents[1]


class SyntheticHTMLRunner:
    def run(self, kind, input_path, output_dir):
        assert kind == 'html_extract'
        output = output_dir / 'result.json'
        process = subprocess.run(['node', str(ROOT / 'workers/html_extract.mjs'),
                                  str(input_path), str(output)], capture_output=True, timeout=10)
        return process, json.loads(output.read_text()) if output.exists() else None


@pytest.mark.parametrize('scheme', ['http', 'https'])
@pytest.mark.parametrize('image_count', [32, 33, 80])
def test_embed_inventory_does_not_spend_the_download_budget(tmp_path, scheme, image_count):
    html = '<article><h1>Synthetic source</h1><p>Exact fixture body.</p>' + ''.join(
        f'<img src="https://example.org/{index}.png" alt="Synthetic image">'
        for index in range(image_count)) + '</article>'
    dispatcher = IsolatedDispatcher(SyntheticHTMLRunner(), tmp_path / 'quarantine')
    process, output = dispatcher.html(html, f'{scheme}://example.org/factories', 'article',
                                     response_complete=True, expected_pages=1,
                                     observed_pages=1, end_observed=True)
    assert process.returncode == 0
    assert output['complete']
    assert len(output['metadata']['embedded_objects']) == image_count
    assert output['body_markdown'] == '# Synthetic source\n\nExact fixture body.'


@pytest.mark.parametrize('image_count', [1, 32, 40])
def test_repeated_images_consume_one_acquisition_each_and_keep_source_evidence(tmp_path, image_count):
    images = ''.join(
        f'<img src="{source}" alt="Synthetic caption {index} copy {copy}" '
        f'title="Synthetic title {index} copy {copy}">'
        for index in range(image_count)
        for copy, source in enumerate((f'/{index}.png', f'https://example.org/{index}.png')))
    # Discovery preserves all unique assets and every occurrence's evidence,
    # including when the later download budget would be exceeded.
    if image_count == 1:
        images += ''.join(f'<img src="/0.png" alt="Extra caption {index}">' for index in range(33))
    html = '<article><h1>Synthetic source</h1><p>Exact fixture body.</p>' + images + '</article>'
    dispatcher = IsolatedDispatcher(SyntheticHTMLRunner(), tmp_path / 'quarantine')
    process, output = dispatcher.html(html, 'https://example.org/factories', 'article',
                                     response_complete=True, expected_pages=1,
                                     observed_pages=1, end_observed=True)
    assert process.returncode == 0
    assert output['complete'] and output['body_markdown'] == '# Synthetic source\n\nExact fixture body.'
    assert output['metadata']['embedded_objects'] == [
        {'kind': 'image', 'url': f'https://example.org/{index}.png',
         'caption': f'Synthetic caption {index} copy 0'} for index in range(image_count)]
    evidence = [block['text'] for block in output['blocks'] if block['kind'] == 'attribute']
    for index in range(image_count):
        for copy in range(2):
            assert f'alt: Synthetic caption {index} copy {copy}' in evidence
            assert f'title: Synthetic title {index} copy {copy}' in evidence
    if image_count == 1:
        assert all(f'alt: Extra caption {index}' in evidence for index in range(33))


def test_image_registry_dedup_does_not_remove_other_kinds_with_same_url(tmp_path):
    html = ('<article><h1>Synthetic source</h1><p>Exact fixture body.</p>'
            '<img src="/shared.pdf" alt="First image caption">'
            '<img src="https://example.org/shared.pdf" alt="Second image caption">'
            '<object data="/shared.pdf" type="application/pdf"></object></article>')
    dispatcher = IsolatedDispatcher(SyntheticHTMLRunner(), tmp_path / 'quarantine')
    process, output = dispatcher.html(html, 'https://example.org/factories', 'article',
                                     response_complete=True, expected_pages=1,
                                     observed_pages=1, end_observed=True)
    assert process.returncode == 0 and output['complete']
    assert output['metadata']['embedded_objects'] == [
        {'kind': 'image', 'url': 'https://example.org/shared.pdf', 'caption': 'First image caption'},
        {'kind': 'document', 'url': 'https://example.org/shared.pdf'}]
