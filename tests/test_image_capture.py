import struct
import sysconfig
import zlib
from pathlib import Path

import pytest
from test_reference_policy import pipeline


def image_bytes():
    """Synthetic high-contrast PNG; no image decoding in the test coordinator."""
    font={
        'H':['10001','10001','10001','11111','10001','10001','10001'],
        'E':['11111','10000','10000','11110','10000','10000','11111'],
        'L':['10000','10000','10000','10000','10000','10000','11111'],
        'O':['01110','10001','10001','10001','10001','10001','01110'],
        'W':['10001','10001','10001','10101','10101','10101','01010'],
        'R':['11110','10001','10001','11110','10100','10010','10001'],
        'D':['11110','10001','10001','10001','10001','10001','11110'],
        ' ':['00000']*7}
    scale=8; width=11*6*scale+64;height=7*scale+64
    pixels=bytearray([255])*(width*height)
    for index,letter in enumerate('HELLO WORLD'):
        for y,row in enumerate(font[letter]):
            for x,value in enumerate(row):
                if value=='1':
                    for sy in range(scale):
                        offset=(32+y*scale+sy)*width+32+(index*6+x)*scale
                        pixels[offset:offset+scale]=b'\0'*scale
    def chunk(kind,data):
        return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data)&0xffffffff)
    raw=b''.join(b'\0'+pixels[y*width:(y+1)*width] for y in range(height))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!2I5B',width,height,8,0,0,0,0))+chunk(b'IDAT',zlib.compress(raw))+chunk(b'IEND',b'')


NATIVE_LIBRARIES = Path('/usr/lib') / (sysconfig.get_config_var('MULTIARCH') or 'unknown')


@pytest.mark.skipif(not (NATIVE_LIBRARIES / 'libtesseract.so.5').exists(),reason='optional native OCR packages unavailable')
def test_ocr_synthetic_image_uses_native_text_without_rewriting(monkeypatch):
    from link_processing.collect import image_text
    monkeypatch.setattr(image_text,'LIBRARY',str(NATIVE_LIBRARIES / 'libtesseract.so.5'))
    monkeypatch.setattr(image_text,'LEPTONICA',str(NATIVE_LIBRARIES / 'liblept.so.5'))
    monkeypatch.setattr(image_text,'LANGUAGE_DATA','/usr/share/tesseract-ocr/5/tessdata')
    result=image_text.extract_image(image_bytes(),'image/png')
    assert result['text'].strip()=='HELLO WORLD'
    assert result['language']=='eng'
    assert 0<=result['mean_confidence']<=100


def test_scoped_html_images_are_owned_objects_without_following_image_links(tmp_path):
    from test_extract_workers import run_node
    page=run_node(tmp_path,'<html><body><article><h1>Original</h1><p>Original words.</p><img src="https://example.org/owned.png" alt="Exact caption"><a href="https://example.org/citation.png">Citation</a><aside><img src="https://example.org/excluded.png"></aside></article></body></html>')
    assert page['metadata']['embedded_objects']==[{'kind':'image','url':'https://example.org/owned.png','caption':'Exact caption'}]


def test_x_inline_article_and_images_have_distinct_owned_capture_records():
    from link_processing.collect.scope import project_scope
    url='https://x.com/author/status/111'
    post={'post_id':'111','author_id':'author','url':url,'text':'','timestamp':'2026-10-01',
          'reply_to_id':None,'quote_id':None,'expanded':True,'end_observed':True,
          'inline_article_url':url,'images':[{'url':'https://pbs.twimg.com/media/fixture.png','caption':'Original label'}]}
    value=project_scope({'platform':'x','url':url,'title':'Original','root_post_id':'111',
                         'posts':[post],'observation':{'response_complete':True,'thread_end_observed':True}})
    assert value['complete']
    assert value['metadata']['embedded_objects']==[
        {'kind':'x-inline-article','url':url},
        {'kind':'image','url':'https://pbs.twimg.com/media/fixture.png','caption':'Original label'}]
    from link_processing.collect.scope import ScopeError
    post['inline_article_url']='https://x.com/other/status/222'
    with pytest.raises(ScopeError,match='social-identity-mismatch'):
        project_scope({'platform':'x','url':url,'title':'Original','root_post_id':'111',
                       'posts':[post],'observation':{}})


@pytest.mark.parametrize('text', ['Exact image words.','REJECTME'])
def test_image_original_and_ocr_text_publish_only_after_screening(pipeline,text):
    from types import SimpleNamespace
    from link_processing.collect.adapters import ExtractionHandle
    from link_processing.contracts import RootInput,sha256_bytes
    from test_embedded_resources import result
    from test_pipeline import A
    data=image_bytes();path=pipeline.collector.attachment_root/'image.png';path.write_bytes(data)
    pipeline.collector.pages[A]={'body':'Original post.','media':[{'kind':'image','url':A,'caption':'Original label','available':True,'download_candidate_id':'image'}]}
    def attachment(candidate):
        assert candidate=='image'
        wrapper={'trust':'untrusted','inspection':'deferred','content_type':'image/png','extension':'png',
                 'sha256':sha256_bytes(data),'size':len(data),'extracted_image':{
                     'text':text,'language':'eng','mean_confidence':90,'limitation':'ocr-accuracy-language-reading-order-unverified'}}
        return ExtractionHandle(result(wrapper),SimpleNamespace(path=path,visited_urls=(A,),resolved_url=A),'attachment','file_type_probe')
    pipeline.collector.capture_attachment=attachment
    pipeline.pipeline.ingest((RootInput('image',A,intent='content'),))
    metadata,body=pipeline.documents()[A]
    saved=list((pipeline.project/'media').rglob('*.png'))
    if text=='REJECTME':
        assert not saved and b'REJECTME' not in body
        assert metadata['media'][0]['available'] is False
    else:
        assert text.encode() in body
        assert len(saved)==1 and saved[0].read_bytes()==data
        assert 'extracted_image' not in metadata['attachments'][0]
        assert metadata['source_metadata']['image_text'][0]['characters']==len(text)


def test_supplied_image_url_in_browser_mode_uses_http_ocr_and_retains_original(pipeline,tmp_path):
    from types import SimpleNamespace
    from link_processing.cli import SelectedCollector
    from link_processing.collect.adapters import HTTPCollector
    from link_processing.collect.egress import FetchResult
    from link_processing.contracts import RootInput,sha256_bytes
    from link_processing.archive.audit import audit_current
    from test_embedded_resources import result
    url='https://example.org/image.png';original=image_bytes()
    class Broker:
        def fetch(self,grant,path):
            assert grant.url==url
            path.write_bytes(original)
            return FetchResult(path,sha256_bytes(original),len(original),'image/png',200,url,url,(url,),())
    class Dispatcher:
        quarantine=tmp_path
        def binary(self,data,mime):
            assert data==original and mime=='image/png'
            return result({'trust':'untrusted','inspection':'deferred','content_type':mime,'extension':'png',
                           'sha256':sha256_bytes(data),'size':len(data)})
        def image_text(self,data,mime):
            return result({'text':'HELLO WORLD\n','language':'eng','mean_confidence':90,
                           'limitation':'ocr-accuracy-language-reading-order-unverified'})
    def no_image_viewer(grant):
        pytest.fail('Supplied raster images must not use the Chrome viewer')
    pipeline.pipeline.collector=SelectedCollector(HTTPCollector(Broker(),Dispatcher()),
        SimpleNamespace(capture=no_image_viewer),True)
    pipeline.pipeline.ingest((RootInput('image',url,intent='content'),))
    _,body=pipeline.documents()[url]
    assert b'HELLO WORLD' in body and b'[Original document]' in body
    saved=list((pipeline.project/'media').rglob('*.png'))
    assert len(saved)==1 and saved[0].read_bytes()==original
    assert audit_current(pipeline.pipeline.writer)['documents'][0]['image_text']=={'images':1,'characters':12}
