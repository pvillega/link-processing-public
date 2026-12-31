"""Synthetic host/DOM extractors cannot replace the supervisor-selected scope."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _node_available():
    if not shutil.which('node') or not (ROOT / 'node_modules').is_dir():
        pytest.skip('Pinned offline Node dependencies unavailable')


def _capture(tmp_path, html, url):
    _node_available()
    payload = {'schema_version': 1, 'html': html, 'url': url, 'kind': 'article',
               'observation': {'response_complete': True, 'expected_pages': 1,
                               'observed_pages': 1, 'end_observed': True}}
    source, destination = tmp_path / 'source.json', tmp_path / 'capture.json'
    source.write_text(json.dumps(payload))
    process = subprocess.run(['node', str(ROOT / 'workers/html_extract.mjs'), str(source), str(destination)],
        capture_output=True, check=False, timeout=30)
    assert process.returncode == 0
    return json.loads(destination.read_text())


@pytest.mark.parametrize('url', ['https://example.org/fixture', 'https://en.wikipedia.org/wiki/SyntheticFixture'])
def test_selected_scope_retains_initial_heading_and_nested_host_scope(tmp_path, url):
    html = ('<html><head><title>Fixture title</title></head><body><article>'
            '<h1>Original heading</h1><p>Exact first paragraph.</p>'
            '<div id="mw-content-text"><h2>Nested heading</h2><p>Exact nested words and '
            '<a href="/direct-source">source label</a>.</p></div>'
            '</article></body></html>')
    result = _capture(tmp_path, html, url)
    assert result['complete'] and result['completeness_evidence']['body_preserved']
    assert result['completeness_evidence']['source_text_sha256'] == result['completeness_evidence']['rendered_text_sha256']
    destination = url.split('/', 3)[:3]
    direct = '/'.join(destination) + '/direct-source'
    assert result['body_markdown'] == ('# Original heading\n\nExact first paragraph.\n\n'
        '## Nested heading\n\nExact nested words and [source label](' + direct + ').')
    assert result['candidates'][0]['url'] == direct
    assert result['title'] == 'Fixture title'
    assert 'LPEXTRACTORSENTINEL' not in json.dumps(result)


def test_dom_catchall_cannot_replace_visible_scoped_words(tmp_path):
    config = json.dumps({'announcement_body': {'body': 'Alternate omitted words', 'headline': 'Alternate title'}})
    html = ('<html><head><title>Original title</title></head><body><article><h1>Original heading</h1>'
            '<p>Exact words.</p><div id="application_config" data-partnereventstore=\'' + config + '\'></div>'
            '<p>Exact trailing words.</p></article></body></html>')
    result = _capture(tmp_path, html, 'https://example.org/fixture')
    assert result['complete'] and result['completeness_evidence']['body_preserved']
    assert result['body_markdown'] == '# Original heading\n\nExact words.\n\nExact trailing words.'
    assert 'Alternate' not in result['body_markdown']
    assert result['transform_version'] == 'defuddle-0.19.5-offline-scoped-v4'


def test_leading_linked_logo_keeps_conversion_boundary_and_heading(tmp_path):
    # Images are not fetched by the HTML worker. Removing their src leaves an
    # empty link; Defuddle's empty-link cleanup also removes both surrounding
    # paragraph separators, joining the sentinel to the first source heading.
    html = ('<html><head><title>Fixture</title></head><body><article>'
            '<p><a href="https://example.org/project"><img src="/logo.png" alt=""></a></p>'
            '<h1>Original heading</h1><p>Exact final words.</p>'
            '</article></body></html>')
    result = _capture(tmp_path, html, 'https://example.org/fixture')
    assert result['complete'] and result['completeness_evidence']['body_preserved']
    assert result['body_markdown'] == '# Original heading\n\nExact final words.'
    assert 'LPEXTRACTORSENTINEL' not in json.dumps(result)


@pytest.mark.parametrize('original,expected', [
    ('<p>May 12, 2026</p>', 'May 12, 2026'),
    ('<div><a rel="author">Fixture Author</a> '
     '<time datetime="2026-05-12">May 12, 2026</time></div>',
     'Fixture Author May 12, 2026'),
    ('<p>On May 12, 2026, this exact substantive paragraph explains the result.</p>',
     'On May 12, 2026, this exact substantive paragraph explains the result.'),
])
def test_scoped_conversion_preserves_visible_date_byline_and_dated_body(tmp_path, original, expected):
    # Pinned Defuddle removes the first short dated sibling of H1 even when
    # every optional content-removal flag is disabled. The selected scope is
    # already authoritative; a date is not permission to discard its words.
    html = ('<html><head><title>Fixture title</title></head><body><article>'
            '<h1>Exact heading</h1>' + original +
            '<p>Exact first paragraph.</p><p>Exact final paragraph.</p>'
            '</article></body></html>')
    result = _capture(tmp_path, html, 'https://example.org/fixture')
    evidence = result['completeness_evidence']
    assert result['complete'] and evidence['body_preserved']
    assert evidence['text_preserved'] is True and evidence['structure_preserved'] is True
    assert not result['capture_limitations']
    assert evidence['source_text_sha256'] == evidence['rendered_text_sha256']
    assert result['body_markdown'] == ('# Exact heading\n\n' + expected +
        '\n\nExact first paragraph.\n\nExact final paragraph.')
    assert expected in result['body_markdown']
    assert 'LPEXTRACTORSENTINEL' not in json.dumps(result)


def test_import_has_no_registry_side_effect_and_still_reproduces_guard_failure():
    _node_available()
    # Verify the synthetic failure existed without disabling either guard and
    # that importing this module leaves unrelated Defuddle callers unchanged.
    script = r'''
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
const require=createRequire(import.meta.url);
const entry=new URL(import.meta.resolve('defuddle/node'));
const {ExtractorRegistry}=require(fileURLToPath(new URL('extractor-registry.js',entry)));
const metadataBlock=require(fileURLToPath(new URL('removals/metadata-block.js',entry)));
const before=ExtractorRegistry.mappings;
const beforeMetadataRemoval=metadataBlock.removeMetadataBlock;
const {extract}=await import('./workers/html_extract.mjs');
const unchanged=before===ExtractorRegistry.mappings && before.length>0;
const metadataUnchanged=beforeMetadataRemoval===metadataBlock.removeMetadataBlock;
const html='<html><head><title>Fixture</title></head><body><article><h1>Original heading</h1><div id="mw-content-text"><p>Exact nested words.</p></div></article></body></html>';
let code=null;
try { await extract({schema_version:1,html,url:'https://en.wikipedia.org/wiki/SyntheticFixture',kind:'article',observation:{response_complete:true,expected_pages:1,observed_pages:1,end_observed:true}}); }
catch(error) { code=error.exitCode; }
console.log(JSON.stringify({unchanged,metadataUnchanged,code}));
'''
    result = subprocess.run(['node', '--input-type=module', '-'], input=script.encode(), cwd=ROOT,
                            capture_output=True, check=False, timeout=30)
    assert result.returncode == 0
    assert json.loads(result.stdout) == {'unchanged': True, 'metadataUnchanged': True, 'code': 25}


@pytest.mark.parametrize('mutation,expected', [
    ('markdown-prefix', {'code': 28}),
    ('markdown-marker-truncated', {'code': 28}),
    ('markdown-fallback', {'code': 29}),
    ('rendered-words', {'complete': False, 'fidelity': True, 'textPreserved': False,
                        'structurePreserved': False}),
    ('rendered-units', {'complete': False, 'fidelity': True, 'textPreserved': True,
                        'structurePreserved': False}),
])
def test_both_sentinel_and_full_fidelity_guards_remain_enforced(mutation, expected):
    _node_available()
    # Only this synthetic developer harness alters dependency conversion.
    # A source page cannot supply callbacks, module paths or executable code.
    script = r'''
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
const require=createRequire(import.meta.url);
const entry=new URL(import.meta.resolve('defuddle/node'));
const markdown=require(fileURLToPath(new URL('markdown.js',entry)));
const original=markdown.toMarkdown;
const mutation=JSON.parse(process.argv[2]);
markdown.toMarkdown=(result,...args)=>{
  original(result,...args);
  if(mutation==='markdown-prefix') result.contentMarkdown='Changed prefix';
  if(mutation==='markdown-marker-truncated') result.contentMarkdown=result.contentMarkdown.replace(/^(LPEXTRACTORSENTINEL[0-9a-f]{31})[0-9a-f]/u,'$1');
  if(mutation==='markdown-fallback') result.contentMarkdown='Partial conversion completed with errors. Original HTML:\n\nPRIVATE_HTML';
  if(mutation==='rendered-words') result.content=result.content.replace('Exact words.', 'Different words.');
  if(mutation==='rendered-units') result.content=result.content.replace('<h2>Original section</h2>', '<p>Original section</p>');
};
const {extract}=await import('./workers/html_extract.mjs');
const html='<html><head><title>Fixture</title></head><body><article><h1>Original heading</h1><h2>Original section</h2><p>Exact words.</p></article></body></html>';
let output;
try {
  const result=await extract({schema_version:1,html,url:'https://example.org/fixture',kind:'article',observation:{response_complete:true,expected_pages:1,observed_pages:1,end_observed:true}});
  output={complete:result.complete,fidelity:result.capture_limitations.includes('fidelity-mismatch'),textPreserved:result.completeness_evidence.text_preserved,structurePreserved:result.completeness_evidence.structure_preserved};
} catch(error) { output={code:error.exitCode}; }
finally { markdown.toMarkdown=original; }
console.log(JSON.stringify(output));
'''
    process = subprocess.run(['node', '--input-type=module', '-', json.dumps(mutation)],
        input=script.encode(), cwd=ROOT, capture_output=True, check=False, timeout=30)
    assert process.returncode == 0
    assert json.loads(process.stdout) == expected
