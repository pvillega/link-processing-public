"""Bounded signature check only; originals remain untrusted/deferred."""
import base64
import hashlib
import json
from pathlib import Path
import sys
from link_processing.input.bookmarks import BookmarkLimits, strict_json


def probe(data: bytes, declared_type: str) -> dict:
    if len(data)>64*1024*1024: raise ValueError('binary-size-limit')
    signature=None
    if data.startswith(b'%PDF-') and len(data)>=8: signature=('application/pdf','pdf')
    elif data.startswith(b'\x89PNG\r\n\x1a\n'): signature=('image/png','png')
    elif data.startswith(b'\xff\xd8\xff'): signature=('image/jpeg','jpg')
    elif data.startswith((b'GIF87a',b'GIF89a')): signature=('image/gif','gif')
    elif data.startswith(b'RIFF') and data[8:12]==b'WEBP': signature=('image/webp','webp')
    elif len(data)>=16 and data[4:8]==b'ftyp' and data[8:12] in {b'isom',b'iso2',b'mp41',b'mp42',b'avc1',b'M4V ',b'qt  '}: signature=('video/mp4','mp4')
    elif declared_type=='application/vnd.openxmlformats-officedocument.presentationml.presentation' and data.startswith(b'PK\x03\x04'):
        from io import BytesIO
        from zipfile import ZipFile
        with ZipFile(BytesIO(data)) as archive:
            names=archive.namelist()
            if '[Content_Types].xml' in names and 'ppt/presentation.xml' in names:
                signature=(declared_type,'pptx')
    if not signature or signature[0]!=declared_type: raise ValueError('unverified-binary-type')
    return {'schema_version':1,'content_type':signature[0],'extension':signature[1],'sha256':hashlib.sha256(data).hexdigest(),'size':len(data),'trust':'untrusted','inspection':'deferred'}

if __name__=='__main__':
    try:
        request=strict_json(Path(sys.argv[1] if len(sys.argv)>1 else '/input/data').read_bytes(),BookmarkLimits(max_bytes=90*1024*1024))
        if not isinstance(request,dict) or set(request)!={'data_base64','content_type'} or type(request['content_type']) is not str: raise ValueError()
        result=probe(base64.b64decode(request['data_base64'],validate=True),request['content_type'])
        with Path(sys.argv[2] if len(sys.argv)>2 else '/output/result.json').open('w',encoding='utf-8') as out: json.dump(result,out)
    except Exception:
        sys.stderr.write('file-type-probe-failed\n'); raise SystemExit(2)
