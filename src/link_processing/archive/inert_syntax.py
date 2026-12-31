"""Fixed, payload-free Markdown syntax inspection and literalization positions.

This module inspects data only. It never selects navigation or executes markup.
Offsets refer to the original string; fenced code stays literal source text.
"""
from __future__ import annotations

from dataclasses import dataclass
import html
import re

from ..contracts import PipelineError


_PATTERNS = {
    "active-html": re.compile(r"<\s*/?\s*(?:script|iframe|form|input|object|embed|svg|style|img|video|audio|link|meta)\b", re.I),
    "remote-image": re.compile(r"!\[[^\]]*\]\(\s*(?:https?:)?//", re.I),
    "reference-image": re.compile(r"!\[[^\]]*\](?!\()"),
    "html-action-attribute": re.compile(r"<[^>]*\b(?:on[a-z][a-z0-9_-]*|src|srcset|poster|background|action|formaction|style)\s*=", re.I),
    "html-dangerous-link": re.compile(r"<[^>]*\bhref\s*=\s*[\"']?\s*(?:javascript|data|file|vbscript):", re.I),
    "reference-dangerous-link": re.compile(r"^ {0,3}\[[^\]]+\]:\s*<?\s*(?:javascript|data|file|vbscript):", re.I | re.M),
    "raw-html": re.compile(r"<\s*/?\s*[a-z][a-z0-9-]*(?:\s|/?>)", re.I),
    "markdown-image": re.compile(r"!\["),
    "dangerous-uri": re.compile(r"(?:\]\(|<)\s*(?:javascript|data|file|vbscript):", re.I),
}
_DANGEROUS = frozenset({"dangerous-uri", "html-dangerous-link", "reference-dangerous-link"})
_HTML = frozenset({"active-html", "html-action-attribute", "raw-html"})
_IMAGE = frozenset({"remote-image", "reference-image", "markdown-image"})
_PUNCTUATION_ESCAPE = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])")


def fence_line(line: str, fence: tuple[str, int] | None) -> tuple[tuple[str, int] | None, bool]:
    """Recognize supported CommonMark fences; invalid openers remain inspected."""
    match = re.match(r" {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\n"))
    if match is None:
        return fence, False
    marker, information = match[1], match[2]
    if fence is None:
        # Backtick fence information cannot itself contain a backtick. Treating
        # that line as a fence would hide following active rendered markup.
        if marker[0] == "`" and "`" in information:
            return None, False
        return (marker[0], len(marker)), True
    if marker[0] == fence[0] and len(marker) >= fence[1] and not information.strip():
        return None, True
    return fence, True


@dataclass(frozen=True)
class SyntaxInspection:
    counts: dict[str, int]
    literal_offsets: frozenset[int]
    unbalanced_fence: bool


def inspect_body(body: str) -> SyntaxInspection:
    """Return fixed categories/counts and source offsets, never source excerpts."""
    fence: tuple[str, int] | None = None
    outside = []
    for line in body.splitlines(keepends=True):
        fence, marker_line = fence_line(line, fence)
        # Preserve all offsets and line breaks while excluding fenced bytes.
        outside.append(re.sub(r"[^\n]", " ", line) if marker_line or fence is not None else line)
    assembled = "".join(outside)
    # CommonMark removes ASCII punctuation backslashes and decodes character
    # references in destinations. Check that interpretation without changing
    # the visible source or creating a public decoding API.
    decoded = html.unescape(_PUNCTUATION_ESCAPE.sub(r"\1", assembled))
    counts, offsets = {}, set()
    for category, pattern in _PATTERNS.items():
        text = decoded if category in _DANGEROUS else assembled
        count = 0
        for match in pattern.finditer(text):
            if category == "markdown-image":
                previous = match.start() - 1
                while previous >= 0 and text[previous] == "\\":
                    previous -= 1
                # Markdown unescapes backslash pairs: only an odd-length run
                # escapes the bang itself. Relative images need this too.
                if (match.start() - previous - 1) % 2:
                    continue
            count += 1
            if category in _HTML | _IMAGE:
                offsets.add(match.start())
        if count:
            counts[category] = count
    return SyntaxInspection(counts, frozenset(offsets), fence is not None)


def reject_dangerous_uris(inspection: SyntaxInspection) -> None:
    """Literalization must never hide forbidden destination syntax."""
    if _DANGEROUS.intersection(inspection.counts):
        raise PipelineError("active-markdown-output", {
            "syntax_counts": inspection.counts, "stage": "render", "retryable": False})
