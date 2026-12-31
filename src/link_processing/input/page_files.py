"""Data-only supplied-page parsing. Run only in the enforced offline worker."""
from __future__ import annotations

import base64
from html import unescape
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit
import uuid

from markdown_it import MarkdownIt
import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
from yaml.tokens import AliasToken, AnchorToken, TagToken

from ..collect.podcast_transcripts import _segments
from ..collect.publication_dates import normalize_publication_date
from ..collect.url_policy import canonical_url, parse_url
from ..collect.video_transcripts import caption_plain_text, without_transcript_timestamps
from ..contracts import PipelineError, sha256_bytes, strict_json

MAX_BYTES = 8 * 1024 * 1024
MAX_HEADER = 64 * 1024
MAX_TOKENS = 200_000
FIELDS = frozenset({"source_url", "title", "authors", "published", "type"})
KINDS = frozenset({"article", "documentation", "repository", "transcript", "video-transcript", "podcast-transcript"})
FORMATS = frozenset({"markdown", "html", "text", "srt", "vtt"})


def _decode(value: object, maximum: int) -> bytes:
    if not isinstance(value, str) or len(value) > (maximum + 2) // 3 * 4:
        raise PipelineError("page-file-size-limit")
    raw = base64.b64decode(value, validate=True)
    if len(raw) > maximum:
        raise PipelineError("page-file-size-limit")
    return raw


def _yaml_header(text: str) -> dict:
    # Compose a tiny string/list schema without constructors, aliases or tags.
    for count, token in enumerate(yaml.scan(text, Loader=yaml.BaseLoader)):
        if count > 512 or isinstance(token, (AliasToken, AnchorToken, TagToken)):
            raise PipelineError("invalid-page-metadata")
    node = yaml.compose(text, Loader=yaml.BaseLoader)
    if not isinstance(node, MappingNode):
        raise PipelineError("invalid-page-metadata")
    result = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.value in result:
            raise PipelineError("invalid-page-metadata")
        if isinstance(value, ScalarNode):
            result[key.value] = value.value
        elif isinstance(value, SequenceNode) and len(value.value) <= 32 and all(isinstance(item, ScalarNode) for item in value.value):
            result[key.value] = [item.value for item in value.value]
        else:
            raise PipelineError("invalid-page-metadata")
    return result


def _metadata(value: object) -> dict:
    if not isinstance(value, dict) or not set(value) <= FIELDS or not isinstance(value.get("source_url"), str):
        raise PipelineError("invalid-page-metadata")
    for key in ("title", "published", "type"):
        if key in value and (not isinstance(value[key], str) or len(value[key]) > 16_384 or "\x00" in value[key]):
            raise PipelineError("invalid-page-metadata")
    authors = value.get("authors", [])
    if not isinstance(authors, list) or len(authors) > 32 or any(not isinstance(author, str) or len(author) > 4096 or "\x00" in author for author in authors):
        raise PipelineError("invalid-page-metadata")
    if value.get("type", "article") not in KINDS:
        raise PipelineError("invalid-page-kind")
    canonical_url(value["source_url"])
    if "published" in value and normalize_publication_date(value["published"]) is None:
        raise PipelineError("invalid-publication-date")
    return value


def _block(kind: str, text: str, *, emit: bool = False) -> dict:
    return {"block_id": uuid.uuid4().hex, "kind": kind, "text": text,
            "source_item_id": None, "emit": emit, "sha256": sha256_bytes(text.encode())}


class _Anchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


def _markdown_details(body: str, source: str) -> tuple[str, list[dict]]:
    parser = MarkdownIt("commonmark", {"html": True}).enable("table")
    tokens = parser.parse(body)
    if len(tokens) > MAX_TOKENS:
        raise PipelineError("page-token-limit")
    urls, title = [], ""
    count = 0
    for index, token in enumerate(tokens):
        if not title and token.type == "heading_open" and token.tag == "h1" and index + 1 < len(tokens):
            title = tokens[index + 1].content
        for item in (token, *(token.children or [])):
            count += 1
            if count > MAX_TOKENS:
                raise PipelineError("page-token-limit")
            if item.type == "link_open":
                urls.append((item.attrGet("href"), ""))
            elif item.type in {"html_inline", "html_block"}:
                anchors = _Anchors()
                anchors.feed(item.content)
                urls.extend((href, "") for href in anchors.links)
    candidates, seen = [], set()
    for href, label in urls:
        if not href or href.startswith("#"):
            continue
        try:
            raw = urljoin(source, unescape(href))
            _check_body_urls(raw)
            target = parse_url(raw, derived=True).url
        except ValueError:
            continue
        if target == source or target in seen:
            continue
        seen.add(target)
        if len(candidates) >= 4096:
            raise PipelineError("page-link-limit")
        candidates.append({"candidate_id": uuid.uuid4().hex, "url": target,
                           "label": label, "eligible": True, "purpose": "document", "context": ""})
    return title, candidates


def corroborated_publication(metadata: dict, body: str) -> str | None:
    """A header claim alone cannot become a verified publication date."""
    selected = normalize_publication_date(metadata.get("published"))
    if selected:
        for line in body.splitlines():
            if len(line) > 512 or re.search(r"\b(updated|modified|copyright)\b|©", line, re.I):
                continue
            visible = re.sub(r"^[\s#>*_]+|[*_]+$", "", line).strip()
            if normalize_publication_date(visible) == selected:
                return selected
    return None


def _check_body_urls(body: str) -> None:
    for match in re.finditer(r"https?://[^\s<>\"'`]+", body, re.I):
        raw = unescape(match.group())
        try:
            parsed = urlsplit(raw)
            if parsed.username is not None or parsed.password is not None:
                raise PipelineError("source-secret-url")
            canonical_url(raw)
        except ValueError as error:
            if getattr(error, "code", "") == "needs-safe-provenance":
                raise PipelineError("source-secret-url") from None


def parse_page_file(request: dict) -> dict:
    if (not isinstance(request, dict) or set(request) != {"schema_version", "format", "data_base64", "sidecar_base64"}
            or type(request["schema_version"]) is not int or request["schema_version"] != 1 or request["format"] not in FORMATS):
        raise PipelineError("invalid-page-file")
    raw = _decode(request["data_base64"], MAX_BYTES)
    sidecar = _decode(request["sidecar_base64"], MAX_HEADER)
    text = raw.decode("utf-8-sig", errors="strict")
    if "\x00" in text:
        raise PipelineError("invalid-page-text")
    format = request["format"]
    if format == "markdown":
        if sidecar or not text.startswith(("---\n", "---\r\n")):
            raise PipelineError("page-frontmatter-required")
        separator = re.search(r"(?m)^---\r?$", text[text.index("\n") + 1:])
        start = text.index("\n") + 1
        if separator is None or separator.start() > MAX_HEADER:
            raise PipelineError("invalid-page-metadata")
        header = text[start:start + separator.start()]
        if len(header.encode()) > MAX_HEADER:
            raise PipelineError("invalid-page-metadata")
        # Delimiter owns its newline; retain every subsequent body byte.
        end = start + separator.end()
        body = text[end + 1:] if text[end:end + 1] == "\n" else text[end:]
        supplied = _metadata(_yaml_header(header))
    else:
        if not sidecar:
            raise PipelineError("page-sidecar-required")
        supplied = _metadata(strict_json(sidecar, max_bytes=MAX_HEADER, max_depth=3))
        header = sidecar.decode("utf-8")
        body = text
    if not body.strip():
        raise PipelineError("empty-page-file")
    source = canonical_url(supplied["source_url"])
    hashes = {"input_sha256": sha256_bytes(raw), "sidecar_sha256": sha256_bytes(sidecar), "format": format}
    if format == "html":
        return {"schema_version": 1, "source_url": source, "html": body,
                "supplied_metadata": supplied, "header_text": header, "file_provenance": hashes}
    kind = supplied.get("type", "transcript" if format in {"srt", "vtt"} else "article")
    if format in {"srt", "vtt"} and kind not in {"transcript", "video-transcript", "podcast-transcript"}:
        raise PipelineError("page-transcript-kind-required")
    original_body = body
    _check_body_urls(body)
    if format in {"srt", "vtt"}:
        mime = "text/vtt" if format == "vtt" else "application/x-subrip"
        body = "\n\n".join(segment["text"] for segment in _segments(body, mime))
    if kind in {"transcript", "video-transcript", "podcast-transcript"}:
        if format not in {"srt", "vtt"}:
            body = caption_plain_text(body)
        body = without_transcript_timestamps(body)
    if not body.strip():
        raise PipelineError("empty-page-file")
    title, candidates = _markdown_details(body, source) if format == "markdown" else ("", [])
    # Plain text, including transcripts, has no Markdown link semantics. Extract
    # only explicit HTTP(S) URLs for independent relevance review.
    if format != "markdown":
        _, candidates = _markdown_details("\n".join("<" + url + ">" for url in re.findall(r"https?://[^\s<>]+", body)), source)
    body_block = _block("body", body, emit=True)
    for candidate in candidates:
        candidate["block_id"] = body_block["block_id"]
    metadata = {"supplied_metadata": supplied}
    if supplied.get("authors"):
        metadata["authors"] = supplied["authors"]
    published = corroborated_publication(supplied, original_body)
    if published:
        metadata["published_at"] = published
    return {"schema_version": 1, "source_url": source, "title": supplied.get("title") or title or "Supplied article",
            "kind": kind, "body_markdown": body, "blocks": [_block("metadata", header),
            *([_block("caption", original_body)] if original_body != body else []), body_block],
            "candidates": candidates, "metadata": metadata, "complete": True, "capture_limitations": [],
            "completeness_evidence": {"owner_supplied_complete": True, "local_file_complete": True,
                                      "online_response_observed": False, "body_preserved": True},
            "file_provenance": hashes}
