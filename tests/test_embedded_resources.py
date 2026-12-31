from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from link_processing.collect.embedded_documents import extract_document
from link_processing.collect.embedded import EmbeddedResources,read_worker
from link_processing.collect.egress import FetchResult,ReadGrant,FetchError
from link_processing.collect.adapters import ExtractionHandle
from link_processing.collect.scope import project_scope
from link_processing.contracts import canonical_json,RootInput,sha256_bytes
from link_processing.security.errors import SecurityCode
from link_processing.security.launcher import WorkerResult
from link_processing.security.promotion import seal_bytes
from test_extract_workers import run_node
from test_reference_policy import pipeline
from test_pipeline import A

PPTX='application/vnd.openxmlformats-officedocument.presentationml.presentation'


def presentation(*,unsafe=False):
    stream=BytesIO()
    with ZipFile(stream,'w') as archive:
        archive.writestr('[Content_Types].xml','<Types/>')
        archive.writestr('ppt/presentation.xml','<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId r:id="second"/><p:sldId r:id="first"/></p:sldIdLst></p:presentation>')
        archive.writestr('ppt/_rels/presentation.xml.rels','<Relationships><Relationship Id="first" Target="slides/slide1.xml"/><Relationship Id="second" Target="slides/slide2.xml"/></Relationships>')
        for number in (1,2):
            xml=f'<a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:r><a:t>Exact slide {number}.</a:t></a:r><a:br/><a:r><a:t>Exact ending.</a:t></a:r></a:p>'
            if unsafe: xml='<!DOCTYPE x [<!ENTITY attack "source">]>'+xml
            archive.writestr(f'ppt/slides/slide{number}.xml','<slide>'+xml+'</slide>')
    return stream.getvalue()


def test_slide_order_comes_from_relationships_and_preserves_breaks():
    extracted=extract_document(presentation(),PPTX)
    assert extracted['pages']==['Exact slide 2.\nExact ending.','Exact slide 1.\nExact ending.']
    assert extracted['limitation']=='layout-reading-order-unverified'


def test_presentation_entities_and_unsupported_formats_fail_closed():
    with pytest.raises(ValueError,match='unsafe-presentation-xml'):
        extract_document(presentation(unsafe=True),PPTX)
    with pytest.raises(ValueError): extract_document(b'unknown','application/msword')


def test_pdf_text_is_parsed_without_dereferencing_external_actions():
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject,NameObject,DecodedStreamObject
    writer=PdfWriter(); page=writer.add_blank_page(width=600,height=800)
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
    stream=DecodedStreamObject();stream.set_data(b'BT /F1 12 Tf 50 700 Td (Exact PDF words.) Tj ET')
    page[NameObject('/Contents')]=writer._add_object(stream)
    original=BytesIO();writer.write(original)
    result=extract_document(original.getvalue(),'application/pdf')
    assert result['pages']==['Exact PDF words.']


def test_embeds_are_scoped_to_main_content_and_separate_from_citations(tmp_path):
    output=run_node(tmp_path,'''<html><body><article><h1>Source</h1><p>Exact source.</p>
    <a href="https://example.org/citation.pdf">Citation</a>
    <object type="application/pdf" data="https://example.org/owned.pdf"></object>
    <video><track kind="subtitles" src="https://example.org/owned.vtt"></video>
    <iframe src="https://www.youtube.com/embed/abcdefghijk"></iframe>
    <aside><object data="https://example.org/excluded.pdf"></object></aside></article></body></html>''')
    assert {(obj['kind'],obj['url']) for obj in output['metadata']['embedded_objects']}=={
        ('document','https://example.org/owned.pdf'),('caption','https://example.org/owned.vtt'),
        ('youtube','https://www.youtube.com/watch?v=abcdefghijk')}


def result(value):
    return WorkerResult(SecurityCode.OK,seal_bytes(canonical_json(value),64*1024*1024),'a'*64)


def test_subtitle_acquisition_preserves_source_evidence_words_and_provenance(tmp_path):
    page=run_node(tmp_path,'<html><body><article><h1>Source</h1><p>Exact source.</p><video><track kind="subtitles" src="https://example.org/owned.vtt"></video></article></body></html>')
    class Dispatcher:
        quarantine=tmp_path
        def scope(self,value): return result(project_scope(value))
    class Broker:
        calls=[]
        def fetch(self,grant,target):
            self.calls.append(grant.url)
            data=b'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nExact spoken words.\n'
            target.write_bytes(data)
            return FetchResult(target,sha256_bytes(data),len(data),'text/vtt',200,grant.url,grant.url,(grant.url,),())
    broker=Broker(); public=SimpleNamespace(broker=broker,dispatcher=Dispatcher())
    handle=ExtractionHandle(result(page),None,'article','html_extract','https://example.org/article',('https://example.org/article',),('original',))
    merged=EmbeddedResources(public,None).complete(handle,ReadGrant('https://example.org/article'))
    output=read_worker(merged.worker_result)
    assert 'Exact spoken words.' in output['body_markdown'] and '00:00:01' not in output['body_markdown']
    assert any('00:00:01' in block['text'] for block in output['blocks'])
    assert merged.visit_roles==('original','transcript')
    assert broker.calls==['https://example.org/owned.vtt']


def test_extracted_embedded_text_and_original_pass_ordinary_publication(pipeline):
    pipeline.collector.pages[A]={'kind':'article','media':[{'kind':'presentation','url':A,'caption':'Original slides','available':True,'download_candidate_id':'slides'}]}
    def attachment(candidate):
        data=presentation();path=pipeline.collector.attachment_root/'slides.pptx';path.write_bytes(data)
        wrapper={'trust':'untrusted','inspection':'deferred','content_type':PPTX,'extension':'pptx','sha256':sha256_bytes(data),'size':len(data),'extracted_document':extract_document(data,PPTX)}
        return ExtractionHandle(result(wrapper),SimpleNamespace(path=path,visited_urls=(A,),resolved_url=A),'attachment','file_type_probe')
    pipeline.collector.capture_attachment=attachment
    report=pipeline.pipeline.ingest((RootInput('embedded',A,intent='content'),))
    assert report.document_count==1
    metadata,body=pipeline.documents()[A]
    assert b'Exact slide 2.' in body and body.index(b'Exact slide 2.')<body.index(b'Exact slide 1.')
    assert len(metadata['attachments'])==1 and metadata['attachments'][0]['path'].endswith('.pptx')
    assert 'extracted_document' not in metadata['attachments'][0]
    assert 'layout-reading-order-unverified' in metadata['capture_limitations']


def test_complete_dom_captions_suppress_duplicate_track_file_fetch(tmp_path):
    page=run_node(tmp_path,'<html><body><article><h1>Source</h1><p>Exact source.</p><video><track kind="subtitles" src="https://example.org/owned.vtt"></video></article></body></html>')
    # Use a complete full-duration synthetic DOM track.
    page['metadata']['embedded_dom_videos']=[{'video_index':0,'tracks':[{
        'kind':'subtitles','label':'English','language':'en','complete':True,
        'cues':[{'text':'Exact spoken words.','start_seconds':0,'end_seconds':10}],
        'observation':{'stable_cues_observed':True,'resource_loaded':True,'duration_seconds':10,'earliest_available_seconds':0}}]}]
    class Dispatcher:
        quarantine=tmp_path
        def scope(self,value): return result(project_scope(value))
    class Broker:
        def fetch(self,*args): pytest.fail('Duplicate caption file fetch')
    public=SimpleNamespace(broker=Broker(),dispatcher=Dispatcher())
    url='https://example.org/article'
    handle=ExtractionHandle(result(page),None,'article','html_extract',url,(url,),('original',))
    output=read_worker(EmbeddedResources(public,None).complete(handle,ReadGrant(url)).worker_result)
    assert output['body_markdown'].count('Exact spoken words.')==1


def test_native_x_article_wrapper_preserves_main_body(tmp_path):
    from test_lesswrong_projection import project,extract
    page='<html><body><div data-testid="twitterArticleReadView"><h1>Native article</h1><p>Exact article beginning.</p><p>Exact article ending.</p></div><aside>Excluded feed.</aside></body></html>'
    output=extract(tmp_path,project(page,url='https://x.com/i/articles/123'))
    assert output['complete']
    assert 'Exact article beginning.' in output['body_markdown'] and 'Exact article ending.' in output['body_markdown']
    assert 'Excluded' not in output['body_markdown']
