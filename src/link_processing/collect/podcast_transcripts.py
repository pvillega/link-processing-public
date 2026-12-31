"""Data-only RSS identity and existing transcript parsing inside scope workers."""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

from ..contracts import strict_json
from .url_policy import canonical_url, parse_url
from .hls_captions import parse_vtt
from .video_transcripts import caption_plain_text

PODCAST_NS = "https://podcastindex.org/namespace/1.0"
FORMATS = frozenset({"text/plain", "text/vtt", "application/x-subrip", "application/srt", "application/json"})
MAX_BYTES = 8 * 1024 * 1024


def _text(value):
    if not isinstance(value, str) or "\x00" in value or len(value.encode()) > MAX_BYTES:
        raise ValueError("invalid-podcast-text")
    return value


def _url(raw, base):
    return parse_url(urljoin(base, raw), derived=True).url


def parse_feed(request):
    """Select a unique exact episode link, never a title or enclosure match."""
    text = _text(request["text"])
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
        raise ValueError("unsafe-podcast-feed")
    root = ET.fromstring(text, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True)))
    if root.tag != "rss" or sum(1 for _ in root.iter()) > 40_000:
        raise ValueError("unsupported-podcast-feed")
    source = canonical_url(request["url"]).rstrip("/")
    feed = canonical_url(request["feed_url"])
    matches = []
    items = root.findall("./channel/item")
    if len(items) > 2000:
        raise ValueError("podcast-feed-item-limit")
    for item in items:
        links = item.findall("link")
        if len(links) != 1 or not links[0].text:
            continue
        try:
            linked = _url(links[0].text.strip(), feed).rstrip("/")
        except ValueError:
            continue
        if linked == source:
            matches.append(item)
    if len(matches) != 1:
        return {"status": "episode-unverified", "transcripts": []}
    item = matches[0]
    transcripts = []
    entries = item.findall("{" + PODCAST_NS + "}transcript")
    if len(entries) > 16:
        raise ValueError("podcast-transcript-link-limit")
    for entry in entries:
        mime = entry.get("type", "").lower().split(";", 1)[0].strip()
        # A caption-only subset is not a complete spoken transcript.
        if mime not in FORMATS or entry.get("rel", "transcript") != "transcript":
            continue
        try:
            target = _url(entry.get("url", ""), feed) if entry.get("url") else None
        except ValueError:
            continue
        if target:
            transcripts.append({"url": target, "type": mime, "language": entry.get("language", "")[:256]})
    return {"status": "matched", "transcripts": transcripts,
            "evidence": ET.tostring(item, encoding="unicode")}


def _segments(text, mime):
    if mime == "text/plain":
        if re.match(r"\s*(?:<!doctype\s+html|<html\b)", text, re.I):
            raise ValueError("podcast-html-not-transcript")
        return [{"text": text}]
    if mime in {"text/vtt", "application/x-subrip", "application/srt"}:
        if mime != "text/vtt":
            # SRT's numeric identifiers are valid WebVTT cue identifiers. Only
            # timing-line separators change; spoken commas remain untouched.
            text = text.removeprefix("\ufeff").replace("\r\n", "\n")
            text = re.sub(r"(?m)^(\d{2,}:\d{2}:\d{2}),(\d{3})(\s+-->\s+\d{2,}:\d{2}:\d{2}),(\d{3})[ \t]*$",
                          r"\1.\2\3.\4", text)
            text = "WEBVTT\n\n" + text
        parsed = parse_vtt(text)
        if parsed["timestamp_map"] is not None:
            raise ValueError("podcast-segmented-transcript")
        segments = []
        for cue in parsed["cues"]:
            # Preserve a WebVTT voice label before removing cue markup.
            spoken = re.sub(r"<v(?:\.[^ >]+)*[ \t]+([^<>]+)>", r"\1: ", cue["text"])
            segments.append({"text": caption_plain_text(spoken), "start_seconds": cue["start_seconds"]})
        return segments
    data = strict_json(text.encode(), max_bytes=MAX_BYTES)
    if not isinstance(data, dict) or data.get("version") != "1.0.0" or not isinstance(data.get("segments"), list):
        raise ValueError("unsupported-podcast-json")
    if len(data["segments"]) > 10_000:
        raise ValueError("podcast-segment-limit")
    result = []
    for segment in data["segments"]:
        if not isinstance(segment, dict):
            raise ValueError("invalid-podcast-segment")
        start, end = segment.get("startTime"), segment.get("endTime")
        if any(type(value) not in {int, float} or value < 0 or value > 7 * 24 * 3600 or not math.isfinite(value) for value in (start, end)) or end < start:
            raise ValueError("invalid-podcast-time")
        output = {"text": _text(segment.get("body")), "start_seconds": start}
        if "speaker" in segment:
            output["speaker"] = _text(segment["speaker"])
        result.append(output)
    return result


def parse_transcript(request):
    from .scope import project_transcript, _block
    text = _text(request["text"])
    mime = request["content_type"]
    if mime not in FORMATS:
        raise ValueError("unsupported-podcast-transcript")
    segments = _segments(text, mime)
    if not any(segment["text"].strip() for segment in segments):
        raise ValueError("empty-podcast-transcript")
    result = project_transcript({"platform": "podcast", "url": request["url"],
        "source_identity": canonical_url(request["url"]), "title": request["title"],
        "transcript_source_url": request["transcript_url"], "language": request.get("language", ""),
        "segments": segments, "observation": {"response_complete": request["response_complete"] is True,
        "end_observed": request["response_complete"] is True, "identity_verified": True,
        "observed_segments": len(segments)}})
    # All original headers, comments, markup and JSON properties undergo source
    # screening, including evidence omitted by the spoken-text projection.
    result["blocks"].append(_block("metadata", text))
    return result
