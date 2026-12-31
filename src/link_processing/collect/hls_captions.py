"""Deterministic, bounded HLS subtitle/WebVTT parsing; no I/O.

Based on RFC 8216 sections 3.5 and 4, and the W3C WebVTT syntax. This intentionally
supports a narrow unencrypted, finite subtitle profile. Returned routing URLs are
private broker data and may contain signatures; never expose them in documents or
to a reviewer. Cue payloads and source metadata remain untrusted text.
"""
from __future__ import annotations

import math
import re
import unicodedata
from urllib.parse import urljoin

from link_processing.collect.url_policy import parse_url, URLPolicyError


MAX_PLAYLIST_BYTES = 512 * 1024
MAX_VTT_BYTES = 2 * 1024 * 1024
MAX_ASSEMBLY_BYTES = 24 * 1024 * 1024
MAX_SEGMENTS = 256
MAX_CUES = 10_000
MAX_CUE_BYTES = 64 * 1024
MAX_SECONDS = 7 * 24 * 60 * 60
_MPEGTS_WRAP = 1 << 33
_ATTRIBUTE_NAME = re.compile(r"([A-Z0-9-]+)=")


CAPTION_LIMITATIONS = frozenset({
    "invalid-caption-text", "caption-byte-limit", "invalid-playlist-encoding",
    "invalid-playlist-number", "invalid-playlist-duration", "unsafe-caption-uri",
    "invalid-playlist-header", "invalid-playlist-attributes", "invalid-master-variant",
    "invalid-playlist-rendition", "caption-rendition-limit", "duplicate-caption-rendition",
    "invalid-playlist-version", "unsupported-caption-encryption-or-init",
    "unsupported-master-directive", "subtitle-group-unavailable", "playlist-data-after-end",
    "missing-subtitle-duration", "caption-segment-limit", "non-subtitle-segment",
    "subtitle-duration-exceeds-target", "caption-duration-limit", "invalid-subtitle-duration",
    "invalid-subtitle-target-duration", "invalid-subtitle-sequence", "subtitle-beginning-unverified",
    "unsupported-subtitle-playlist-type", "missing-subtitle-segment", "unsupported-subtitle-directive",
    "subtitle-playlist-incomplete", "invalid-vtt-timestamp", "invalid-vtt-settings",
    "invalid-vtt-header", "unsupported-vtt-header", "invalid-vtt-timestamp-map",
    "unsupported-vtt-style-or-region", "invalid-vtt-cue", "vtt-cue-order-mismatch",
    "caption-cue-limit", "caption-segments-incomplete", "invalid-caption-segment",
    "caption-segment-order-mismatch", "caption-assembly-limit", "caption-timeline-ambiguous",
    "invalid-caption-request", "caption-parser-failed",
})


class HLSCaptionError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def unavailable_result(error: HLSCaptionError) -> dict:
    """Expose only fixed structural outcomes, never error text or source values."""
    code = error.code if error.code in CAPTION_LIMITATIONS else "caption-parser-failed"
    return {"schema_version": 1, "status": "unavailable", "limitation": code}


def _text(value: object, maximum: int, *, hls: bool = False) -> str:
    if type(value) is not str:
        raise HLSCaptionError("invalid-caption-text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError:
        raise HLSCaptionError("invalid-caption-text") from None
    if size > maximum:
        raise HLSCaptionError("caption-byte-limit")
    if any(ord(char) < 32 and char not in ("\r", "\n", "\t" if not hls else "\n")
           or 127 <= ord(char) <= 159 for char in value):
        raise HLSCaptionError("invalid-caption-text")
    if hls and (value.startswith("\ufeff") or unicodedata.normalize("NFC", value) != value
                or "\r" in value.replace("\r\n", "")):
        raise HLSCaptionError("invalid-playlist-encoding")
    return value


def _uint(value: object, maximum: int = (1 << 63) - 1) -> int:
    if type(value) is int:
        result = value
    elif type(value) is str and re.fullmatch(r"[0-9]{1,20}", value):
        result = int(value)
    else:
        raise HLSCaptionError("invalid-playlist-number")
    if not 0 <= result <= maximum:
        raise HLSCaptionError("invalid-playlist-number")
    return result


def _duration(value: object) -> float:
    if type(value) is str:
        if not re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,9})?", value):
            raise HLSCaptionError("invalid-playlist-duration")
        result = float(value)
    elif type(value) in {int, float}:
        if value <= 0 or value > MAX_SECONDS:
            raise HLSCaptionError("invalid-playlist-duration")
        result = float(value)
    else:
        raise HLSCaptionError("invalid-playlist-duration")
    if not math.isfinite(result) or not 0 < result <= MAX_SECONDS:
        raise HLSCaptionError("invalid-playlist-duration")
    return result


def _uri(value: object, base_url: object) -> str:
    try:
        value = _text(value, 8192)
        if not value or any(ord(char) < 33 or ord(char) == 127 for char in value) or "{$" in value or "#" in value:
            raise HLSCaptionError("unsafe-caption-uri")
        base = parse_url(base_url, allow_secret_query=True, derived=True)
        return parse_url(urljoin(base.url, value), allow_secret_query=True, derived=True).url
    except (URLPolicyError, TypeError, ValueError) as exc:
        if isinstance(exc, HLSCaptionError):
            raise
        raise HLSCaptionError("unsafe-caption-uri") from None


def _lines(text: object) -> list[str]:
    text = _text(text, MAX_PLAYLIST_BYTES, hls=True)
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0] != "#EXTM3U" or len(lines) > 20_000:
        raise HLSCaptionError("invalid-playlist-header")
    return lines[1:]


def _attributes(value: str) -> dict[str, str]:
    """Parse quoted commas without interpreting escapes or accepting duplicates."""
    result = {}
    cursor = 0
    while cursor < len(value):
        match = _ATTRIBUTE_NAME.match(value, cursor)
        if not match or len(result) >= 64 or len(match[1]) > 128:
            raise HLSCaptionError("invalid-playlist-attributes")
        name = match[1]
        cursor = match.end()
        if cursor >= len(value):
            raise HLSCaptionError("invalid-playlist-attributes")
        if value[cursor] == '"':
            end = value.find('"', cursor + 1)
            if end < 0:
                raise HLSCaptionError("invalid-playlist-attributes")
            item = value[cursor + 1:end]
            cursor = end + 1
        else:
            end = value.find(",", cursor)
            if end < 0:
                end = len(value)
            item = value[cursor:end]
            cursor = end
            if not item or re.search(r'[\s"\\]', item):
                raise HLSCaptionError("invalid-playlist-attributes")
        if name in result or len(item.encode()) > 8192:
            raise HLSCaptionError("invalid-playlist-attributes")
        result[name] = item
        if cursor < len(value):
            if value[cursor] != "," or cursor == len(value) - 1:
                raise HLSCaptionError("invalid-playlist-attributes")
            cursor += 1
    if not result:
        raise HLSCaptionError("invalid-playlist-attributes")
    return result


def _yesno(attributes: dict, key: str) -> bool:
    value = attributes.get(key, "NO")
    if value not in {"YES", "NO"}:
        raise HLSCaptionError("invalid-playlist-attributes")
    return value == "YES"


def parse_master(text: object, base_url: object) -> dict:
    """Return TYPE=SUBTITLES renditions only; never select media variants."""
    # Validate even a master with no URI; no DNS/network is performed here.
    _uri(".", base_url)
    renditions = []
    referenced_subtitle_groups = set()
    variant_pending = False
    seen_version = False
    for line in _lines(text):
        if not line or line.startswith("#") and not line.startswith("#EXT"):
            continue
        if variant_pending:
            if line.startswith("#"):
                raise HLSCaptionError("invalid-master-variant")
            _uri(line, base_url)  # Validate, discard, never follow audiovisual URI.
            variant_pending = False
            continue
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = _attributes(line.partition(":")[2])
            if attrs.get("TYPE") not in {"AUDIO", "VIDEO", "SUBTITLES", "CLOSED-CAPTIONS"}:
                raise HLSCaptionError("invalid-playlist-rendition")
            if attrs["TYPE"] != "SUBTITLES":
                if "URI" in attrs:
                    _uri(attrs["URI"], base_url)
                continue
            required = {"TYPE", "GROUP-ID", "NAME", "URI"}
            allowed = required | {"LANGUAGE", "ASSOC-LANGUAGE", "DEFAULT", "AUTOSELECT", "FORCED", "CHARACTERISTICS"}
            if not required <= set(attrs) <= allowed or not attrs["GROUP-ID"] or not attrs["NAME"]:
                raise HLSCaptionError("invalid-playlist-rendition")
            if len(renditions) >= 16:
                raise HLSCaptionError("caption-rendition-limit")
            default, autoselect = _yesno(attrs, "DEFAULT"), _yesno(attrs, "AUTOSELECT")
            if default and not autoselect:
                raise HLSCaptionError("invalid-playlist-rendition")
            rendition = {"url": _uri(attrs["URI"], base_url), "group_id": attrs["GROUP-ID"],
                         "name": attrs["NAME"], "language": attrs.get("LANGUAGE", ""),
                         "default": default, "autoselect": autoselect, "forced": _yesno(attrs, "FORCED")}
            if any(item["group_id"] == rendition["group_id"] and item["name"] == rendition["name"] for item in renditions):
                raise HLSCaptionError("duplicate-caption-rendition")
            renditions.append(rendition)
        elif line.startswith("#EXT-X-STREAM-INF:"):
            attrs = _attributes(line.partition(":")[2])
            if not _uint(attrs.get("BANDWIDTH", "0")):
                raise HLSCaptionError("invalid-master-variant")
            if "SUBTITLES" in attrs:
                group = attrs["SUBTITLES"]
                if not group or len(group.encode()) > 8192:
                    raise HLSCaptionError("invalid-master-variant")
                referenced_subtitle_groups.add(group)
            variant_pending = True
        elif line.startswith("#EXT-X-I-FRAME-STREAM-INF:"):
            attrs = _attributes(line.partition(":")[2])
            if not _uint(attrs.get("BANDWIDTH", "0")) or "URI" not in attrs:
                raise HLSCaptionError("invalid-master-variant")
            _uri(attrs["URI"], base_url)
        elif line.startswith("#EXT-X-VERSION:"):
            if seen_version or not _uint(line.partition(":")[2], 99):
                raise HLSCaptionError("invalid-playlist-version")
            seen_version = True
        elif line == "#EXT-X-INDEPENDENT-SEGMENTS":
            pass
        elif line.startswith(("#EXT-X-KEY", "#EXT-X-SESSION-KEY", "#EXT-X-MAP", "#EXT-X-BYTERANGE")):
            raise HLSCaptionError("unsupported-caption-encryption-or-init")
        else:
            raise HLSCaptionError("unsupported-master-directive")
    if variant_pending:
        raise HLSCaptionError("invalid-master-variant")
    known_groups = {rendition["group_id"] for rendition in renditions}
    if not referenced_subtitle_groups <= known_groups:
        raise HLSCaptionError("subtitle-group-unavailable")
    return {"schema_version": 1, "renditions": [rendition for rendition in renditions
                                                if rendition["group_id"] in referenced_subtitle_groups]}


def parse_playlist(text: object, base_url: object) -> dict:
    """Parse a finite full-beginning subtitle playlist; no media/init/key URIs."""
    _uri(".", base_url)
    segments = []
    duration = None
    target = None
    media_sequence = 0
    seen_sequence = seen_version = seen_type = False
    endlist = False
    total = 0.0
    for line in _lines(text):
        if not line or line.startswith("#") and not line.startswith("#EXT"):
            continue
        if endlist:
            raise HLSCaptionError("playlist-data-after-end")
        if not line.startswith("#"):
            if duration is None or target is None:
                raise HLSCaptionError("missing-subtitle-duration")
            if len(segments) >= MAX_SEGMENTS:
                raise HLSCaptionError("caption-segment-limit")
            url = _uri(line, base_url)
            if not parse_url(url, allow_secret_query=True, derived=True).path.lower().endswith((".vtt", ".webvtt")):
                raise HLSCaptionError("non-subtitle-segment")
            if math.floor(duration + .5) > target:
                raise HLSCaptionError("subtitle-duration-exceeds-target")
            segments.append({"url": url, "duration_seconds": duration, "sequence": len(segments)})
            total += duration
            if total > MAX_SECONDS:
                raise HLSCaptionError("caption-duration-limit")
            duration = None
        elif line.startswith("#EXTINF:"):
            if duration is not None or "," not in line:
                raise HLSCaptionError("invalid-subtitle-duration")
            duration = _duration(line.partition(":")[2].partition(",")[0])
        elif line.startswith("#EXT-X-TARGETDURATION:"):
            if target is not None or segments or duration is not None:
                raise HLSCaptionError("invalid-subtitle-target-duration")
            target = _uint(line.partition(":")[2], MAX_SECONDS)
            if target == 0:
                raise HLSCaptionError("invalid-subtitle-target-duration")
        elif line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            if seen_sequence or segments or duration is not None:
                raise HLSCaptionError("invalid-subtitle-sequence")
            media_sequence = _uint(line.partition(":")[2])
            if media_sequence != 0:
                raise HLSCaptionError("subtitle-beginning-unverified")
            seen_sequence = True
        elif line.startswith("#EXT-X-PLAYLIST-TYPE:"):
            if seen_type or segments or line.partition(":")[2] != "VOD":
                raise HLSCaptionError("unsupported-subtitle-playlist-type")
            seen_type = True
        elif line.startswith("#EXT-X-VERSION:"):
            if seen_version or not _uint(line.partition(":")[2], 99):
                raise HLSCaptionError("invalid-playlist-version")
            seen_version = True
        elif line == "#EXT-X-ENDLIST":
            if duration is not None:
                raise HLSCaptionError("missing-subtitle-segment")
            endlist = True
        elif line == "#EXT-X-INDEPENDENT-SEGMENTS":
            pass
        elif line.startswith(("#EXT-X-KEY", "#EXT-X-MAP", "#EXT-X-BYTERANGE")):
            raise HLSCaptionError("unsupported-caption-encryption-or-init")
        else:
            # Reject discontinuities, LL-HLS parts, gaps, starts and variants.
            raise HLSCaptionError("unsupported-subtitle-directive")
    if not endlist or not segments or target is None or duration is not None:
        raise HLSCaptionError("subtitle-playlist-incomplete")
    return {"schema_version": 1, "segments": segments, "target_duration_seconds": target,
            "media_sequence": media_sequence, "total_duration_seconds": total, "endlist": True}


def _timestamp_ms(value: str) -> int:
    match = re.fullmatch(r"(?:(\d{2,7}):)?(\d{2}):(\d{2})\.(\d{3})", value)
    if not match:
        raise HLSCaptionError("invalid-vtt-timestamp")
    hour, minute, second, millis = (int(item or 0) for item in match.groups())
    total = ((hour * 60 + minute) * 60 + second) * 1000 + millis
    if minute >= 60 or second >= 60 or total > MAX_SECONDS * 1000:
        raise HLSCaptionError("invalid-vtt-timestamp")
    return total


def _settings(value: str) -> str:
    seen = set()
    for item in value.split():
        name, separator, setting = item.partition(":")
        if not separator or name in seen:
            raise HLSCaptionError("invalid-vtt-settings")
        seen.add(name)
        if name == "vertical":
            valid = setting in {"rl", "lr"}
        elif name == "align":
            valid = setting in {"start", "center", "end", "left", "right"}
        elif name == "region":
            valid = bool(setting) and len(setting.encode()) <= 256 and "-->" not in setting
        elif name == "line":
            valid = bool(re.fullmatch(r"(?:auto|-?[0-9]{1,7}|[0-9]{1,3}(?:\.[0-9]{1,3})?%)(?:,(?:start|center|end))?", setting))
        elif name in {"position", "size"}:
            valid = bool(re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?%(?:,(?:line-left|center|line-right|auto))?" if name == "position" else r"[0-9]{1,3}(?:\.[0-9]{1,3})?%", setting))
        else:
            valid = False
        if valid and name in {"line", "position", "size"} and "%" in setting:
            percent = setting.split(",")[0].rstrip("%")
            valid = 0 <= float(percent) <= 100
        if not valid:
            raise HLSCaptionError("invalid-vtt-settings")
    return value


def parse_vtt(text: object) -> dict:
    """Parse header, timestamps/settings and literal cue payload without HTML."""
    text = _text(text, MAX_VTT_BYTES).removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    sections = re.split(r"\n(?:[\t ]*\n)+", text)
    header = sections[0].split("\n")
    if not header or not re.fullmatch(r"WEBVTT(?:[\t ].*)?", header[0]) or "-->" in header[0]:
        raise HLSCaptionError("invalid-vtt-header")
    timestamp_map = None
    for line in header[1:]:
        if not line:
            continue
        if not line.startswith("X-TIMESTAMP-MAP=") or timestamp_map is not None:
            raise HLSCaptionError("unsupported-vtt-header")
        values = line.partition("=")[2].split(",")
        mapping = {}
        for value in values:
            key, colon, item = value.partition(":")
            if not colon or key in mapping or key not in {"LOCAL", "MPEGTS"}:
                raise HLSCaptionError("invalid-vtt-timestamp-map")
            mapping[key] = item
        if set(mapping) != {"LOCAL", "MPEGTS"}:
            raise HLSCaptionError("invalid-vtt-timestamp-map")
        timestamp_map = {"local_seconds": _timestamp_ms(mapping["LOCAL"]) / 1000,
                         "mpegts": _uint(mapping["MPEGTS"], _MPEGTS_WRAP - 1)}
    cues = []
    last_start = -1
    for section in sections[1:]:
        if not section.strip():
            continue
        lines = section.split("\n")
        if re.fullmatch(r"NOTE(?:[\t ].*)?", lines[0]):
            continue  # Source comments are inert and are not spoken caption text.
        if lines[0] in {"STYLE", "REGION"}:
            raise HLSCaptionError("unsupported-vtt-style-or-region")
        identifier = ""
        if "-->" not in lines[0]:
            identifier = _text(lines.pop(0), 4096)
        if not lines:
            raise HLSCaptionError("invalid-vtt-cue")
        timing = re.fullmatch(r"([0-9:.]+)[\t ]+-->[\t ]+([0-9:.]+)(?:[\t ]+(.*))?", lines[0])
        if not timing:
            raise HLSCaptionError("invalid-vtt-cue")
        start, end = _timestamp_ms(timing[1]), _timestamp_ms(timing[2])
        if end <= start or start < last_start:
            raise HLSCaptionError("vtt-cue-order-mismatch")
        payload = _text("\n".join(lines[1:]).rstrip("\n"), MAX_CUE_BYTES)
        if "-->" in payload:
            raise HLSCaptionError("invalid-vtt-cue")
        if len(cues) >= MAX_CUES:
            raise HLSCaptionError("caption-cue-limit")
        cues.append({"text": payload, "start_seconds": start / 1000, "end_seconds": end / 1000,
                     "identifier": identifier, "settings": _settings(timing[3] or ""),
                     "source_start_timestamp": timing[1], "source_end_timestamp": timing[2]})
        last_start = start
    return {"schema_version": 1, "cues": cues, "timestamp_map": timestamp_map}


def _display_timestamp(seconds: float) -> str:
    millis = round(seconds * 1000)
    hour, remainder = divmod(millis, 3_600_000)
    minute, remainder = divmod(remainder, 60_000)
    second, fraction = divmod(remainder, 1000)
    return f"{hour:02}:{minute:02}:{second:02}.{fraction:03}"


def assemble_vtt(segments: object, *, expected_segments: object) -> dict:
    """Require every seq0..N-1 file; preserve all repeats and source cue order.

    MPEGTS maps use 90kHz ticks and are unwrapped across ordered segments. The
    result reports the clock basis explicitly; it never subtracts an invented
    video origin. Unmapped local timestamps are not shifted by EXTINF durations.
    """
    if type(expected_segments) is not int or not 1 <= expected_segments <= MAX_SEGMENTS:
        raise HLSCaptionError("caption-segment-limit")
    if type(segments) is not list or len(segments) != expected_segments:
        raise HLSCaptionError("caption-segments-incomplete")
    parsed = []
    total_bytes = 0
    total_duration = 0.0
    for sequence, segment in enumerate(segments):
        if type(segment) is not dict or set(segment) != {"text", "duration_seconds", "sequence"}:
            raise HLSCaptionError("invalid-caption-segment")
        if type(segment["sequence"]) is not int or segment["sequence"] != sequence:
            raise HLSCaptionError("caption-segment-order-mismatch")
        source = _text(segment["text"], MAX_VTT_BYTES)
        total_bytes += len(source.encode())
        total_duration += _duration(segment["duration_seconds"])
        if total_bytes > MAX_ASSEMBLY_BYTES or total_duration > MAX_SECONDS:
            raise HLSCaptionError("caption-assembly-limit")
        parsed.append(parse_vtt(source))
    mapped = [item["timestamp_map"] is not None for item in parsed]
    if any(mapped) and not all(mapped):
        raise HLSCaptionError("caption-timeline-ambiguous")
    cues, maps = [], []
    previous_raw = previous_unwrapped = None
    output_bytes = 0
    for sequence, item in enumerate(parsed):
        mapping = item["timestamp_map"]
        offset_ticks = 0
        if mapping is not None:
            raw = mapping["mpegts"]
            if previous_raw is None:
                unwrapped = raw
            else:
                delta = raw - previous_raw
                if abs(delta) == _MPEGTS_WRAP // 2:
                    raise HLSCaptionError("caption-timeline-ambiguous")
                if delta < -_MPEGTS_WRAP / 2:
                    delta += _MPEGTS_WRAP
                elif delta > _MPEGTS_WRAP / 2:
                    delta -= _MPEGTS_WRAP
                unwrapped = previous_unwrapped + delta
            if unwrapped < 0:
                raise HLSCaptionError("caption-timeline-ambiguous")
            offset_ticks = unwrapped - round(mapping["local_seconds"] * 90_000)
            previous_raw, previous_unwrapped = raw, unwrapped
            maps.append({"sequence": sequence, **mapping, "unwrapped_mpegts": unwrapped})
        for cue in item["cues"]:
            start = (round(cue["start_seconds"] * 90_000) + offset_ticks) / 90_000
            end = (round(cue["end_seconds"] * 90_000) + offset_ticks) / 90_000
            if start < 0 or end > MAX_SECONDS + _MPEGTS_WRAP / 90_000:
                raise HLSCaptionError("caption-timeline-ambiguous")
            if len(cues) >= MAX_CUES:
                raise HLSCaptionError("caption-cue-limit")
            output_bytes += len(cue["text"].encode())
            if output_bytes > MAX_ASSEMBLY_BYTES:
                raise HLSCaptionError("caption-assembly-limit")
            cues.append({**cue, "start_seconds": start, "end_seconds": end,
                         "timestamp": _display_timestamp(start), "source_segment_sequence": sequence})
    return {"schema_version": 1, "cues": cues, "timeline_basis": "mpegts" if all(mapped) else "local",
            "evidence": {"expected_segments": expected_segments, "observed_segments": len(segments),
                         "ordered_sequences": list(range(expected_segments)), "total_duration_seconds": total_duration,
                         "timestamp_maps": maps, "complete": True}}


def dispatch(request: object) -> dict:
    if type(request) is not dict:
        raise HLSCaptionError("invalid-caption-request")
    operation = request.get("operation")
    if type(operation) is not str:
        raise HLSCaptionError("invalid-caption-request")
    if operation in {"master", "playlist"} and set(request) == {"operation", "text", "base_url"}:
        return (parse_master if operation == "master" else parse_playlist)(request["text"], request["base_url"])
    if operation == "assemble" and set(request) == {"operation", "segments", "expected_segments"}:
        return assemble_vtt(request["segments"], expected_segments=request["expected_segments"])
    raise HLSCaptionError("invalid-caption-request")
