"""Fixed supplied-page parser entrypoint. Never echo payloads or exceptions."""
from pathlib import Path
import sys

from link_processing.contracts import PipelineError, canonical_json, strict_json
from link_processing.input.page_files import parse_page_file

try:
    request = strict_json(Path(sys.argv[1] if len(sys.argv) > 1 else "/input/data").read_bytes(), max_bytes=24 * 1024 * 1024)
    result = {"status": "ok", "page": parse_page_file(request)}
except Exception as error:
    result = {"status": "failed", "code": error.code if isinstance(error, PipelineError) else "invalid-page-file"}
Path(sys.argv[2] if len(sys.argv) > 2 else "/output/result.json").write_bytes(canonical_json(result))
