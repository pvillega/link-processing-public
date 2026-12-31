"""Installed HLS caption parser entry point; isolated runtime supplies paths."""
import json
from pathlib import Path
import sys

from link_processing.collect.hls_captions import (
    dispatch, MAX_ASSEMBLY_BYTES, HLSCaptionError, unavailable_result,
)
from link_processing.input.bookmarks import BookmarkLimits, strict_json

try:
    source = Path(sys.argv[1] if len(sys.argv) > 1 else "/input/data")
    with source.open("rb") as stream:
        raw = stream.read(MAX_ASSEMBLY_BYTES + 1)
    try:
        request = strict_json(raw, BookmarkLimits(max_bytes=MAX_ASSEMBLY_BYTES))
    except ValueError:
        result = unavailable_result(HLSCaptionError("invalid-caption-request"))
    else:
        try:
            result = dispatch(request)
        except HLSCaptionError as error:
            result = unavailable_result(error)
    output = Path(sys.argv[2] if len(sys.argv) > 2 else "/output/result.json")
    with output.open("w", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False)
except Exception:
    sys.stderr.write("hls-captions-failed\n")
    raise SystemExit(2)
