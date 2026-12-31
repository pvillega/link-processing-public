"""Fixed networkless image OCR entry point. Never follow embedded URLs."""
import base64
import json
from pathlib import Path
import sys
from link_processing.contracts import strict_json
from link_processing.collect.image_text import extract_image

try:
    value = strict_json(Path(sys.argv[1]).read_bytes(), max_bytes=48 * 1024 * 1024)
    if set(value) != {"data_base64", "content_type"}: raise ValueError()
    result = extract_image(base64.b64decode(value["data_base64"], validate=True), value["content_type"])
    Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False))
except Exception:
    sys.stderr.write("image-text-extraction-failed\n")
    raise SystemExit(2)
