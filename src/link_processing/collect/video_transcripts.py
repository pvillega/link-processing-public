"""Bounded normalization of existing HTML caption observations.

Call this inside the isolated scope worker, before screening. Caption text and
metadata remain untrusted data, including text resembling markup or instructions.
This module has no I/O and never fetches subtitles, downloads audiovisual media,
or infers speech. A caller must separately establish whole-track completeness;
nonempty ``TextTrack.cues`` alone does not establish it for streamed media.
"""
from __future__ import annotations

import math
import re
from html import unescape


class CaptionError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


MAX_CAPTION_CUES = 10_000
MAX_CAPTION_BYTES = 2 * 1024 * 1024
MAX_CUE_BYTES = 64 * 1024
MAX_CAPTION_SECONDS = 7 * 24 * 60 * 60

# Strip only caption syntax. Escaped angle brackets represent literal spoken
# text, so decode entities after removing tags, without a second stripping pass.
_CUE_TAG = re.compile(r'</?(?:X-word-ms|b|i|u|c|v|lang|ruby|rt)(?=[\s.>])[^<>]*>', re.IGNORECASE)
_CUE_TIMESTAMP = re.compile(r'<(?:[0-9]{2,}:)?[0-5][0-9]:[0-5][0-9]\.[0-9]{3}>')
_DISPLAY_TIME = r'[0-9]+:[0-5][0-9](?::[0-5][0-9])?(?:[.,][0-9]{1,3})?'
_LEADING_TIMESTAMP = re.compile(
    r'(?m)^([ \t]*)(?:\[' + _DISPLAY_TIME + r'\]|\(' + _DISPLAY_TIME + r'\)|' + _DISPLAY_TIME + r')(?=[ \t]|$)[ \t]*'
)


def caption_plain_text(text: str) -> str:
    """Project existing cue words; retain the original payload for screening."""
    return unescape(_CUE_TIMESTAMP.sub('', _CUE_TAG.sub('', text)))


def without_transcript_timestamps(text: str) -> str:
    """Remove displayed line-leading time labels, never times within speech."""
    return _LEADING_TIMESTAMP.sub(r'\1', text)


def _text(value: object, maximum: int) -> str:
    if type(value) is not str or "\x00" in value:
        raise CaptionError("invalid-caption-text")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        raise CaptionError("invalid-caption-text") from None
    if len(encoded) > maximum:
        raise CaptionError("caption-byte-limit")
    return value


def _seconds(value: object) -> int | float:
    if type(value) not in {int, float}:
        raise CaptionError("invalid-caption-time")
    # Compare before coercing: adversarial arbitrary-sized ints must not overflow
    # float conversion or leak parser diagnostics.
    if value < 0 or value > MAX_CAPTION_SECONDS or not math.isfinite(value):
        raise CaptionError("invalid-caption-time")
    return value


def _timestamp(seconds: int | float) -> str:
    milliseconds = round(seconds * 1000)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, fraction = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{whole_seconds:02}.{fraction:03}"


def normalize_caption_track(track: object) -> dict:
    """Validate one already observed caption track without rewriting cue text.

    Required fields: ``kind``, ``label``, ``language``, ``complete`` and ``cues``.
    Each cue has ``text``, ``start_seconds`` and ``end_seconds``. Optional
    ``automatic_captions`` is a source-observed bool or ``None``; it is never
    inferred from a label. ``complete`` is an explicit collector observation;
    it is insufficient without a matching ``observation`` mapping containing
    ``stable_cues_observed``, ``resource_loaded``, ``duration_seconds`` and
    ``earliest_available_seconds``. The mediator supplies stability after two
    bounded identical cue observations. Resource-loaded must describe a normal
    HTML track element in LOADED state, not an in-band/segmented text track.

    Return status ``available`` only for a nonempty explicitly complete track;
    otherwise return ``incomplete`` or ``unavailable``. Preserve overlapping cues,
    repeated/rolling captions and source order. Reject reordered timestamps and
    bounds violations instead of sorting, deduplicating or silently truncating.
    """
    required = {"kind", "label", "language", "complete", "cues"}
    if type(track) is not dict or not required <= set(track) <= required | {"automatic_captions", "observation"}:
        raise CaptionError("invalid-caption-track")
    if type(track["kind"]) is not str or track["kind"] not in {"captions", "subtitles"}:
        raise CaptionError("invalid-caption-kind")
    if type(track["complete"]) is not bool:
        raise CaptionError("invalid-caption-completeness")
    label = _text(track["label"], 4096)
    language = _text(track["language"], 256)
    automatic = track.get("automatic_captions")
    if automatic is not None and type(automatic) is not bool:
        raise CaptionError("invalid-caption-mode")
    observation = track.get("observation")
    if observation is not None:
        expected = {"stable_cues_observed", "resource_loaded", "duration_seconds", "earliest_available_seconds"}
        if type(observation) is not dict or set(observation) != expected:
            raise CaptionError("invalid-caption-observation")
        if type(observation["stable_cues_observed"]) is not bool or type(observation["resource_loaded"]) is not bool:
            raise CaptionError("invalid-caption-observation")
        duration = _seconds(observation["duration_seconds"])
        earliest = _seconds(observation["earliest_available_seconds"])
    else:
        duration = earliest = 0
    cues = track["cues"]
    if type(cues) is not list or len(cues) > MAX_CAPTION_CUES:
        raise CaptionError("caption-cue-limit")
    total_bytes = len(label.encode("utf-8")) + len(language.encode("utf-8"))
    segments = []
    last_start: int | float = -1
    for cue in cues:
        if type(cue) is not dict or set(cue) != {"text", "start_seconds", "end_seconds"}:
            raise CaptionError("invalid-caption-cue")
        text = _text(cue["text"], MAX_CUE_BYTES)
        start, end = _seconds(cue["start_seconds"]), _seconds(cue["end_seconds"])
        if end < start or start < last_start:
            raise CaptionError("caption-order-mismatch")
        total_bytes += len(text.encode("utf-8"))
        if total_bytes > MAX_CAPTION_BYTES:
            raise CaptionError("caption-byte-limit")
        segments.append({"text": text, "timestamp": _timestamp(start),
                         "start_seconds": start, "end_seconds": end})
        last_start = start
    has_text = any(segment["text"].strip() for segment in segments)
    # A two-second range tolerance accommodates timestamp rounding; it does not
    # assert that every second must contain speech. Conservative false negatives
    # (silent openings/endings) are recorded as gaps rather than guessed complete.
    range_covered = bool(segments and duration > 0 and earliest == 0
                         and segments[0]["start_seconds"] <= 2
                         and duration - 2 <= max(segment["end_seconds"] for segment in segments) <= duration + 2)
    evidence_complete = bool(observation and observation["stable_cues_observed"]
                             and observation["resource_loaded"] and range_covered)
    complete = bool(has_text and track["complete"] and evidence_complete)
    return {
        "status": "available" if complete else "incomplete" if has_text else "unavailable",
        "kind": track["kind"], "label": label, "language": language,
        "automatic_captions": automatic, "segments": segments,
        "cue_count": len(segments), "complete": complete,
        "completeness_evidence": {"stable_cues_observed": bool(observation and observation["stable_cues_observed"]),
                                  "resource_loaded": bool(observation and observation["resource_loaded"]),
                                  "range_covered": range_covered},
    }
