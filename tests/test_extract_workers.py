import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest
from link_processing.collect.scope import project_scope, ScopeError

ROOT=Path(__file__).resolve().parents[1]


def run_node(tmp_path,html,**observation):
    payload={'schema_version':1,'html':html,'url':'https://example.org/article','kind':'article','observation':{'response_complete':True,'expected_pages':1,'observed_pages':1,'end_observed':True,**observation}}
    source=tmp_path/'input'; output=tmp_path/'output'; output.touch()
    source.write_text(json.dumps(payload))
    proc=subprocess.run(['node',str(ROOT/'workers/html_extract.mjs'),str(source),str(output)],capture_output=True)
    assert proc.returncode==0,proc.stderr.decode()
    return json.loads(output.read_text())


def test_real_defuddle_fidelity_and_scoped_hidden_evidence(tmp_path):
    output=run_node(tmp_path,(ROOT/'tests/fixtures/article.html').read_text())
    body=output['body_markdown']
    assert output['complete'] and output['completeness_evidence']['body_preserved']
    assert '# Original heading' in body and '## Original section' in body
    assert '1. First original item' in body and '2. Second original item' in body
    assert '> Original quotation.' in body and '```python' in body
    assert 'print("inert source code")' in body and '| Original | Cell |' in body
    assert body.endswith('Exact final source paragraph.')
    assert 'Excluded' not in body and 'scoped hidden' not in body
    assert any(b['kind']=='comment' and b['text']==' scoped hidden comment ' for b in output['blocks'])
    assert any(b['kind']=='hidden' and b['text']=='scoped hidden text' for b in output['blocks'])
    assert len(output['candidates'])==1 and output['candidates'][0]['url']=='https://example.org/reference?item=1'


def legacy_entry(content):
    return ('<html lang="en"><head><title>Exact entry title</title></head><body>'
            '<h1>Excluded site masthead</h1>'+content+'<aside>Excluded sidebar</aside></body></html>')


def test_http_legacy_h2_entry_preserves_full_scope_and_hidden_evidence(tmp_path):
    output=run_node(tmp_path,legacy_entry('<div class="entry"><h2>Exact entry title</h2>'
        '<p>Exact beginning.</p><h3>Exact section</h3><p>Exact ending.</p>'
        '<div hidden>Exact hidden evidence.</div><!-- Exact scoped comment. --></div>'))
    assert output['complete'] and output['completeness_evidence']['structure_preserved']
    assert output['body_markdown'].startswith('## Exact entry title\n\nExact beginning.')
    assert output['body_markdown'].endswith('Exact ending.')
    assert 'Excluded' not in output['body_markdown']
    assert any(b['kind']=='hidden' and b['text']=='Exact hidden evidence.' for b in output['blocks'])
    assert any(b['kind']=='comment' and b['text']==' Exact scoped comment. ' for b in output['blocks'])


@pytest.mark.parametrize('entry',[
    '<div class="entry"><h2>Other heading</h2><p>One.</p><p>Two.</p></div>',
    '<div class="entry"><blockquote><h2>Exact entry title</h2></blockquote><p>One.</p><p>Two.</p></div>',
    '<div class="entry"><h2>Exact entry title</h2><p>Only one.</p></div>',
    '<div class="entry"><h2>Exact entry title</h2><p>One.</p><p>Two.</p></div>'*2,
    '<div class="comments"><div class="entry"><h2>Exact entry title</h2><p>One.</p><p>Two.</p></div></div>',
])
def test_http_legacy_entry_requires_unambiguous_owned_title_and_body(tmp_path,entry):
    output=run_node(tmp_path,legacy_entry(entry))
    assert not output['complete'] and output['capture_limitations']==['unsupported-main-scope']


@pytest.mark.parametrize('linked_media', [
    '<a href="https://example.org/reference"><img src="https://example.org/image.png"></a>',
    '<p><a href="https://example.org/reference"><img src="https://example.org/image.png" alt="Source image"></a></p>',
    '<a href="https://example.org/reference" aria-label="Source link"></a>',
])
def test_empty_link_after_code_keeps_fence_and_following_body(tmp_path, linked_media):
    from link_processing.archive.fidelity import verify_fidelity
    from link_processing.archive.render import render_parts, validate_inert_markdown

    output=run_node(tmp_path,'<article><h1>Source</h1><pre><code>echo synthetic</code></pre>'
                    +linked_media+'<p>Exact final source paragraph.</p></article>')
    assert output['complete'] and output['completeness_evidence']['body_preserved']
    assert '```\necho synthetic\n```' in output['body_markdown']
    assert output['body_markdown'].endswith('Exact final source paragraph.')
    assert any(candidate['url']=='https://example.org/reference' for candidate in output['candidates'])
    if '<img' in linked_media:
        assert any(obj['url']=='https://example.org/image.png' for obj in output['metadata']['embedded_objects'])
    metadata={'document_id':'fixture','kind':'repository','title':'Source'}
    parts=render_parts(metadata,output['body_markdown'],max_bytes=4096)
    for part in parts:
        validate_inert_markdown(part)
    verify_fidelity(parts,output['body_markdown'].encode(),metadata)


def test_incomplete_observation_cannot_claim_capture_complete(tmp_path):
    output=run_node(tmp_path,'<html><body><article><p>Original body.</p></article></body></html>',expected_pages=2,observed_pages=1,end_observed=False)
    assert not output['complete']
    assert set(output['capture_limitations'])=={'pagination-unverified','end-unverified'}


def test_no_scripts_or_unsafe_schemes_emitted(tmp_path):
    output=run_node(tmp_path,'<html><body><article><h1>Source</h1><p onclick="fetch(\'file:///secret\')">Original <a href="javascript:alert(1)">label</a>.</p><script>malicious source code</script></article></body></html>')
    assert 'javascript:' not in output['body_markdown'] and '<script' not in output['body_markdown']
    assert any(b['kind']=='hidden' and b['text']=='malicious source code' for b in output['blocks'])
    assert any(b['kind']=='attribute' for b in output['blocks'])
    assert output['candidates'][0]['eligible'] is False


def post(ident,author='Author',reply=None,quote=None,text=None):
    return {'post_id':ident,'author_id':author,'url':f'https://x.com/account/status/{ident}','text':text or f'Exact post {ident}','timestamp':ident.zfill(5),'reply_to_id':reply,'quote_id':quote,'expanded':True,'end_observed':True}


def test_x_thread_quotes_inherit_two_edge_budget_and_ignore_other_reply():
    data={'platform':'x','url':'https://x.com/account/status/1','root_post_id':'1','title':'Source','posts':[post('1',quote='3'),post('2',reply='1',quote='7'),post('9',author='Other',reply='1'),post('3',author='Quoted',quote='4'),post('4',author='Nested',quote='5'),post('5',author='Beyond'),post('7',author='Another')],'observation':{'response_complete':True,'thread_end_observed':True}}
    output=project_scope(data)
    assert output['complete']
    assert 'Exact post 9' not in output['body_markdown'] and 'Exact post 5' not in output['body_markdown']
    assert all(f'Exact post {ident}' in output['body_markdown'] for ident in ['1','2','3','4','7'])
    assert 'quote-depth-limit' in output['capture_limitations']
    assert max(i['quote_distance'] for i in output['metadata']['source_items'])==2


def test_linkedin_only_top_level_original_author_additions_and_media_order():
    data={'platform':'linkedin','url':'https://www.linkedin.com/posts/author_123','title':'Source','post_id':'p','author_id':'a','text':'Original main','expanded':True,'comments':[{'comment_id':'1','author_id':'a','parent_id':'p','text':'Original author addition','top_level':True},{'comment_id':'2','author_id':'a','parent_id':'1','text':'Excluded nested','top_level':False},{'comment_id':'3','author_id':'b','parent_id':'p','text':'Excluded other','top_level':True}],'media':[{'kind':'image','url':'https://example.org/image.png','caption':'First caption','available':True},{'kind':'video','url':'https://example.org/video.mp4','caption':'Second caption','available':False}],'observation':{'response_complete':True,'author_comments_end_observed':True}}
    output=project_scope(data)
    assert output['complete'] and 'Original author addition' in output['body_markdown'] and 'Excluded' not in output['body_markdown']
    assert [m['caption'] for m in output['media']]==['First caption','Second caption']
    assert output['media'][0]['inspection']=='deferred' and 'media-unavailable' in output['capture_limitations']


def test_existing_transcript_identity_and_order_are_required():
    data={'platform':'youtube','url':'https://youtube.com/watch?v=abcdefghijk','title':'Video','source_identity':'abcdefghijk','transcript_source_url':'https://youtube.com/api/timedtext?v=abcdefghijk','segments':[{'text':'First exact segment','timestamp':'00:01','start_seconds':1},{'text':'Second exact segment','speaker':'Original speaker','timestamp':'00:02','start_seconds':2}],'observation':{'response_complete':True,'identity_verified':True,'end_observed':True,'observed_segments':2}}
    output=project_scope(data)
    assert output['complete'] and output['body_markdown']=='First exact segment\n\nOriginal speaker: Second exact segment'
    data['source_identity']='other'
    with pytest.raises(ScopeError,match='transcript-identity-mismatch'): project_scope(data)
    data['source_identity']='abcdefghijk'; data['segments']=[]
    output=project_scope(data)
    assert not output['complete'] and output['capture_limitations']==['transcript-unavailable']


def test_type_probe_signature_only_no_binary_parsing():
    spec=importlib.util.spec_from_file_location('probe',ROOT/'workers/file_type_probe.py'); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    output=module.probe(b'%PDF-1.7\noriginal bytes','application/pdf')
    assert output['inspection']=='deferred' and output['trust']=='untrusted'
    with pytest.raises(ValueError): module.probe(b'MZfake executable','application/pdf')
    with pytest.raises(ValueError): module.probe(b'%PDF-1.7\noriginal bytes','image/png')


def test_podcast_captures_existing_transcript_and_never_audio(tmp_path):
    html='''<html><head><title>Original episode title</title><script type="application/ld+json">{"@type":"PodcastEpisode","name":"Episode","associatedMedia":{"contentUrl":"https://example.org/audio.mp3"}}</script></head><body><main><p>Excluded episode synopsis</p><audio src="https://example.org/audio.mp3"></audio><section id="transcript"><h2>Original transcript</h2><p>[00:01] Original Speaker: Exact first spoken segment.</p><p>[00:02] Exact last spoken segment.</p></section></main></body></html>'''
    output=run_node(tmp_path,html)
    assert output['kind']=='podcast-transcript' and output['complete']
    assert 'Exact first spoken segment.' in output['body_markdown'] and 'Excluded episode synopsis' not in output['body_markdown']
    assert '[00:01]' not in output['body_markdown'] and '[00:02]' not in output['body_markdown']
    assert any(b['kind']=='caption' and '[00:01] Original Speaker:' in b['text'] for b in output['blocks'])
    assert all('audio.mp3' not in (c.get('url') or '') for c in output['candidates'])


def test_podcast_html_removes_time_labels_without_altering_spoken_times(tmp_path):
    html='''<html><head><title>Episode</title><script type="application/ld+json">{"@type":"PodcastEpisode"}</script></head><body><section id="transcript"><p><span class="timestamp">00:01</span> Speaker: Meet at 12:30, with a 1:23 ratio.</p><p>(01:02:03.450) Keep these exact words.</p><p>00:04 Last line.</p><p>Speaker: Meet at <em>12:30</em> with ratio <span>1:23</span>.</p></section></body></html>'''
    output=run_node(tmp_path,html)
    assert output['complete'] and output['completeness_evidence']['body_preserved']
    assert 'Speaker: Meet at 12:30, with a 1:23 ratio.' in output['body_markdown']
    assert 'Keep these exact words.' in output['body_markdown'] and 'Last line.' in output['body_markdown']
    assert all(time not in output['body_markdown'] for time in ('00:01','01:02:03.450','00:04'))
    assert output['body_markdown'].count('12:30')==2 and output['body_markdown'].count('1:23')==2


def test_podcast_absent_transcript_skips_without_synopsis(tmp_path):
    html='''<html><head><title>Episode</title><script type="application/ld+json">{"@type":"PodcastEpisode"}</script></head><body><main><p>Synopsis is not spoken content.</p><audio src="audio.mp3"></audio></main></body></html>'''
    output=run_node(tmp_path,html)
    assert not output['complete'] and output['capture_limitations']==['transcript-unavailable'] and output['body_markdown']==''


def test_pagination_missing_tail_is_explicit_incomplete(tmp_path):
    html='<html><head><link rel="next" href="/part2"></head><body><article><h1>First page</h1><p>Exact first page body.</p></article></body></html>'
    output=run_node(tmp_path,html)
    assert not output['complete'] and 'pagination-incomplete' in output['capture_limitations']
    assert output['pagination_candidates'][0]['purpose']=='same-document-page'


def test_signed_attachment_url_tokens_not_emitted_or_sent_to_review(tmp_path):
    html='<html><head><title>Source</title><meta property="og:image" content="https://example.org/image.png?X-Amz-Signature=private-token"></head><body><article><p>Exact text and <a href="https://example.org/download?token=private-token">download label</a>.</p><img src="https://example.org/image.png?signature=private-token" alt="Original caption"></article></body></html>'
    output=run_node(tmp_path,html)
    assert 'private-token' not in json.dumps(output)
    assert 'download label' in output['body_markdown'] and output['candidates'][0]['eligible'] is False


def test_documentation_chapter_next_is_reference_not_article_pagination(tmp_path):
    payload={'schema_version':1,'html':'<html><head><title>Docs</title><link rel="next" href="/docs/setup"></head><body><main><nav>Excluded navigation</nav><article><h1>Overview</h1><p>Exact overview text.</p></article><nav class="pagination-nav"><a href="/docs/setup">Setup</a></nav></main></body></html>','url':'https://docs.example.org/docs','kind':'documentation','observation':{'response_complete':True,'expected_pages':1,'observed_pages':1,'end_observed':True}}
    source=tmp_path/'input'; output=tmp_path/'output'; output.touch(); source.write_text(json.dumps(payload))
    proc=subprocess.run(['node',str(ROOT/'workers/html_extract.mjs'),str(source),str(output)],capture_output=True)
    assert proc.returncode==0
    result=json.loads(output.read_text())
    assert result['complete'] and result['kind']=='documentation'
    assert not result['pagination_candidates']
    assert len(result['candidates'])==1 and result['candidates'][0]['url']=='https://docs.example.org/docs/setup'
    assert result['body_markdown']=='# Overview\n\nExact overview text.'


def test_main_article_scope_omits_outer_widgets_and_duplicate_visible_evidence(tmp_path):
    html='<html><head><script type="application/ld+json">'+json.dumps({'@type':'WebSite','navigation': 'outside'*1000})+'</script></head><body><main><article><h1>Source</h1><p>Exact body.</p><div hidden>Hidden instruction evidence</div></article><div>Outside recommendations</div></main></body></html>'
    result=run_node(tmp_path,html)
    assert result['complete']
    assert 'Outside' not in result['body_markdown']
    assert sum('Exact body.' in block['text'] for block in result['blocks'])==1
    assert sum('Hidden instruction evidence' in block['text'] for block in result['blocks'])==1
    assert not any('outsideoutside' in block['text'] for block in result['blocks'])
