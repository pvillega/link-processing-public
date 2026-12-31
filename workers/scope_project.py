import json
from pathlib import Path
import sys
from link_processing.input.bookmarks import BookmarkLimits, strict_json
from link_processing.collect.scope import project_scope
try:
    data=strict_json(Path(sys.argv[1] if len(sys.argv)>1 else '/input/data').read_bytes(),BookmarkLimits(max_bytes=24*1024*1024))
    result=project_scope(data)
    with Path(sys.argv[2] if len(sys.argv)>2 else '/output/result.json').open('w',encoding='utf-8') as out:
        json.dump(result,out,ensure_ascii=False,allow_nan=False)
except Exception:
    sys.stderr.write('scope-project-failed\n')
    raise SystemExit(2)
