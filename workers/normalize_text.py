"""No rewrite normalization: validate exact UTF-8 text, IDs and digest."""
import hashlib
import json
from pathlib import Path
import sys
import uuid
from link_processing.input.bookmarks import BookmarkLimits, strict_json
try:
    data=strict_json(Path(sys.argv[1] if len(sys.argv)>1 else '/input/data').read_bytes(),BookmarkLimits(max_bytes=24*1024*1024))
    if not isinstance(data,dict) or set(data)!={'text','kind'} or type(data['text']) is not str or data['kind'] not in {'note','text','markdown'} or '\x00' in data['text']: raise ValueError()
    text=data['text']; digest=hashlib.sha256(text.encode()).hexdigest()
    result={'schema_version':1,'text':text,'sha256':digest,'blocks':[{'block_id':str(uuid.uuid4()),'kind':data['kind'],'text':text,'source_item_id':None,'emit':True,'sha256':digest}],'complete':True}
    with Path(sys.argv[2] if len(sys.argv)>2 else '/output/result.json').open('w',encoding='utf-8') as out: json.dump(result,out,ensure_ascii=False,allow_nan=False)
except Exception:
    sys.stderr.write('normalize-text-failed\n'); raise SystemExit(2)
