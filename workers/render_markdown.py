"""Deterministic deletion-only renderer for exact reviewed blocks.

Offsets are Unicode code points; no model replacements and no deletion across a
UTF-8 digest mismatch. Active markup outside educational code fences fails.
"""
import hashlib
import json
from pathlib import Path
import re
import sys
from link_processing.input.bookmarks import BookmarkLimits, strict_json


def render(request: dict) -> dict:
    if not isinstance(request,dict) or set(request)!={'blocks','removed_spans'} or not isinstance(request['blocks'],list) or not isinstance(request['removed_spans'],list): raise ValueError('invalid-render-input')
    blocks={}; order=[]
    for block in request['blocks']:
        if not isinstance(block,dict) or not {'block_id','text','sha256','emit'}<=set(block) or type(block['text']) is not str or type(block['emit']) is not bool or block['block_id'] in blocks: raise ValueError('invalid-render-block')
        if hashlib.sha256(block['text'].encode()).hexdigest()!=block['sha256']: raise ValueError('render-digest-mismatch')
        blocks[block['block_id']]=block; order.append(block['block_id'])
    removals={ident:[] for ident in blocks}
    for removal in request['removed_spans']:
        if not isinstance(removal,dict) or set(removal)!={'block_id','start','end'} or removal['block_id'] not in blocks or type(removal['start']) is not int or type(removal['end']) is not int: raise ValueError('invalid-render-span')
        if not 0<=removal['start']<removal['end']<=len(blocks[removal['block_id']]['text']): raise ValueError('invalid-render-span')
        removals[removal['block_id']].append((removal['start'],removal['end']))
    emitted=[]; count=0
    for ident in order:
        block=blocks[ident]; spans=sorted(removals[ident])
        if any(spans[i][1]>spans[i+1][0] for i in range(len(spans)-1)): raise ValueError('overlapping-render-spans')
        text=block['text']; cursor=0; parts=[]
        for start,end in spans: parts.append(text[cursor:start]); cursor=end
        parts.append(text[cursor:]); cleaned=''.join(parts); count+=len(spans)
        if block['emit']: emitted.append(cleaned)
    markdown='\n\n'.join(emitted)
    # Code fences hold source code inert. Do not interpret code or delete keywords.
    outside=[]; fence=None
    for line in markdown.splitlines():
        match=re.match(r'^\s{0,3}(`{3,}|~{3,})',line)
        if match:
            marker=match.group(1)
            if fence is None: fence=(marker[0],len(marker))
            elif marker[0]==fence[0] and len(marker)>=fence[1]: fence=None
            continue
        if fence is None: outside.append(line)
    plain='\n'.join(outside)
    if re.search(r'<\s*(?:script|iframe|object|embed|form|input|style|svg|math|link|meta)\b|\bon\w+\s*=|\]\(\s*(?:javascript|data|file|vbscript):',plain,re.I): raise ValueError('active-markdown')
    return {'schema_version':1,'body_markdown':markdown,'sha256':hashlib.sha256(markdown.encode()).hexdigest(),'removed_passages':count,'complete':True}

if __name__=='__main__':
    try:
        data=strict_json(Path(sys.argv[1] if len(sys.argv)>1 else '/input/data').read_bytes(),BookmarkLimits(max_bytes=24*1024*1024))
        result=render(data)
        with Path(sys.argv[2] if len(sys.argv)>2 else '/output/result.json').open('w',encoding='utf-8') as out: json.dump(result,out,ensure_ascii=False,allow_nan=False)
    except Exception:
        sys.stderr.write('render-markdown-failed\n'); raise SystemExit(2)
