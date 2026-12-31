"""Fixed isolated parser. Never execute document code, media or relationships."""
import base64
import json
from pathlib import Path
import sys
from link_processing.contracts import strict_json
from link_processing.collect.embedded_documents import extract_document

try:
    data = strict_json(Path(sys.argv[1]).read_bytes(), max_bytes=90 * 1024 * 1024)
    if set(data) != {"data_base64", "content_type"}:
        raise ValueError()
    result = extract_document(base64.b64decode(data["data_base64"], validate=True), data["content_type"])
    Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False))
except Exception:
    sys.stderr.write("embedded-document-extraction-failed\n")
    raise SystemExit(2)
