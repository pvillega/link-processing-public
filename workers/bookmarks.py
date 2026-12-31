"""Confined bookmark normalization entry point, private output only."""
import base64
import json
from pathlib import Path
import sys
from link_processing.input.bookmarks import BookmarkLimits, normalize_bookmark_input, strict_json

try:
    request = strict_json(Path(sys.argv[1] if len(sys.argv)>1 else '/input/data').read_bytes(), BookmarkLimits(max_bytes=12*1024*1024))
    if not isinstance(request, dict) or set(request) != {'format','data_base64'} or type(request['format']) is not str or type(request['data_base64']) is not str:
        raise ValueError('invalid-input')
    data = base64.b64decode(request['data_base64'], validate=True)
    result = normalize_bookmark_input(data, format=request['format'])
    output = Path(sys.argv[2] if len(sys.argv)>2 else '/output/result.json')
    with output.open('w', encoding='utf-8') as stream: json.dump(result, stream, ensure_ascii=False, allow_nan=False)
except Exception:
    sys.stderr.write('normalize-input-failed\n')
    raise SystemExit(2)
