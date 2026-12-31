"""Supported bookmark parsers. Call only inside the parser sandbox.

No scanning for URL-looking strings: Netscape A/HREF, Chromium url nodes,
Firefox place/uri nodes, our declared bookmarks/url and export/source_url fields.
Unknown schemas and a malformed tree fail as a whole, never silently truncate.
"""
from __future__ import annotations
from dataclasses import dataclass
from html.parser import HTMLParser
import json
from link_processing.input.normalize import RootObservation, normalize_observations


class BookmarkError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)

@dataclass(frozen=True)
class BookmarkLimits:
    max_bytes: int = 8 * 1024 * 1024
    max_items: int = 10000
    max_depth: int = 32
    max_text: int = 16384


def _text(value: object, limits: BookmarkLimits, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if type(value) is not str or len(value) > limits.max_text or "\x00" in value:
        raise BookmarkError("invalid-bookmark-text")
    return value


def strict_json(data: bytes, limits: BookmarkLimits) -> object:
    if len(data) > limits.max_bytes:
        raise BookmarkError("input-size-limit")
    # Check depth before the Python JSON parser allocates a recursive tree.
    depth = 0
    quoted = escaped = False
    for byte in data:
        if quoted:
            if escaped: escaped = False
            elif byte == 92: escaped = True
            elif byte == 34: quoted = False
        elif byte == 34: quoted = True
        elif byte in (91, 123):
            depth += 1
            if depth > limits.max_depth: raise BookmarkError("input-depth-limit")
        elif byte in (93, 125): depth -= 1
    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in items:
            if key in result: raise BookmarkError("duplicate-json-key")
            result[key] = value
        return result
    try:
        return json.loads(data.decode("utf-8", errors="strict"), object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(BookmarkError("nonfinite-json")))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise BookmarkError("invalid-bookmark-json") from None


class _NetscapeParser(HTMLParser):
    def __init__(self, limits: BookmarkLimits):
        super().__init__(convert_charrefs=True)
        self.limits = limits
        self.marker = False
        self.dl_depth = 0
        self.folders: list[str] = []
        self.folder_at: list[int] = []
        self.pending_folder: str | None = None
        self.capture: str | None = None
        self.text: list[str] = []
        self.href: str | None = None
        self.observations: list[RootObservation] = []
        self.ignore_depth = 0
        self.note_target: int | None = None

    def handle_decl(self, decl: str) -> None:
        if decl.upper().startswith("DOCTYPE NETSCAPE-BOOKMARK-FILE-1"):
            self.marker = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style"}:
            self.ignore_depth += 1
            return
        if self.ignore_depth: return
        if tag == "dl":
            self.dl_depth += 1
            if self.dl_depth > self.limits.max_depth: raise BookmarkError("input-depth-limit")
            if self.pending_folder is not None:
                self.folders.append(self.pending_folder)
                self.folder_at.append(self.dl_depth)
                self.pending_folder = None
        elif tag == "h3":
            if self.capture is not None: raise BookmarkError("malformed-bookmark-html")
            self.capture, self.text = "folder", []
            self.note_target = None
        elif tag == "a":
            if self.capture is not None or self.dl_depth < 1: raise BookmarkError("malformed-bookmark-html")
            hrefs = [value for name, value in attrs if name.lower() == "href"]
            if len(hrefs) != 1 or hrefs[0] is None: raise BookmarkError("invalid-bookmark-url-field")
            self.capture, self.text, self.href = "bookmark", [], hrefs[0]
        elif tag == "dd":
            # Description belongs to the immediately preceding bookmark only.
            if self.capture is not None: raise BookmarkError("malformed-bookmark-html")
            self.capture, self.text = "note", []
        elif tag == "dt" and self.capture == "note":
            self._finish_note()

    def handle_data(self, value: str) -> None:
        if self.capture and not self.ignore_depth:
            self.text.append(value)
            if sum(map(len, self.text)) > self.limits.max_text: raise BookmarkError("input-text-limit")

    def _finish_note(self) -> None:
        if self.note_target is not None:
            previous = self.observations[self.note_target]
            from dataclasses import replace
            self.observations[self.note_target] = replace(previous, note="".join(self.text))
        self.capture, self.text = None, []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style"}:
            self.ignore_depth = max(0, self.ignore_depth - 1)
            return
        if self.ignore_depth: return
        if tag == "h3" and self.capture == "folder":
            self.pending_folder = "".join(self.text)
            self.capture, self.text = None, []
        elif tag == "a" and self.capture == "bookmark":
            self.observations.append(RootObservation(len(self.observations), _text(self.href, self.limits), "".join(self.text), tuple(self.folders)))
            self.note_target = len(self.observations) - 1
            if len(self.observations) > self.limits.max_items: raise BookmarkError("input-item-limit")
            self.capture, self.text, self.href = None, [], None
        elif tag == "dd" and self.capture == "note": self._finish_note()
        elif tag == "dl":
            if self.capture == "note": self._finish_note()
            if self.capture is not None or self.dl_depth < 1: raise BookmarkError("malformed-bookmark-html")
            if self.folder_at and self.folder_at[-1] == self.dl_depth:
                self.folder_at.pop(); self.folders.pop()
            self.dl_depth -= 1


def parse_bookmarks(data: bytes, *, format: str, limits: BookmarkLimits = BookmarkLimits()) -> list[RootObservation]:
    if len(data) > limits.max_bytes: raise BookmarkError("input-size-limit")
    result: list[RootObservation] = []
    def add(url: object, title: object = "", folders: tuple[str, ...] = (), note: object = None, intent: str = "auto") -> None:
        if len(result) >= limits.max_items: raise BookmarkError("input-item-limit")
        result.append(RootObservation(len(result), _text(url, limits), _text(title, limits), folders, _text(note, limits, optional=True), intent))
    if format == "netscape-html":
        parser = _NetscapeParser(limits)
        try: parser.feed(data.decode("utf-8-sig", errors="strict")); parser.close()
        except (UnicodeError, RecursionError): raise BookmarkError("invalid-bookmark-html") from None
        if not parser.marker or parser.dl_depth or parser.capture is not None or parser.ignore_depth:
            raise BookmarkError("malformed-bookmark-html")
        return parser.observations
    document = strict_json(data, limits)
    if not isinstance(document, dict): raise BookmarkError("unsupported-bookmark-schema")
    if format == "bookmarks-json":
        if set(document) != {"schema_version", "bookmarks"} or type(document["schema_version"]) is not int or document["schema_version"] != 1 or not isinstance(document["bookmarks"], list):
            raise BookmarkError("unsupported-bookmark-schema")
        for entry in document["bookmarks"]:
            if not isinstance(entry, dict) or not {"url"} <= set(entry) <= {"url", "title", "folders", "note"}:
                raise BookmarkError("invalid-bookmark-entry")
            folders = entry.get("folders", [])
            if not isinstance(folders, list) or len(folders) > limits.max_depth: raise BookmarkError("input-depth-limit")
            add(entry["url"], entry.get("title", ""), tuple(_text(f, limits) for f in folders), entry.get("note"))
    elif format == "chromium-json":
        roots = document.get("roots")
        if not isinstance(roots, dict) or not set(roots) <= {"bookmark_bar", "other", "synced"}: raise BookmarkError("unsupported-bookmark-schema")
        def walk_chromium(node: object, folders: tuple[str, ...], depth: int) -> None:
            if depth > limits.max_depth: raise BookmarkError("input-depth-limit")
            if not isinstance(node, dict): raise BookmarkError("malformed-bookmark-tree")
            kind = node.get("type")
            if kind == "url":
                if "children" in node: raise BookmarkError("malformed-bookmark-tree")
                add(node.get("url"), node.get("name", ""), folders)
            elif kind == "folder":
                if "url" in node or not isinstance(node.get("children"), list): raise BookmarkError("malformed-bookmark-tree")
                name = _text(node.get("name", ""), limits)
                for child in node["children"]: walk_chromium(child, folders + (name,), depth + 1)
            else: raise BookmarkError("unsupported-bookmark-node")
        for node in roots.values(): walk_chromium(node, (), 0)
    elif format == "firefox-json":
        def walk_firefox(node: object, folders: tuple[str, ...], depth: int) -> None:
            if depth > limits.max_depth: raise BookmarkError("input-depth-limit")
            if not isinstance(node, dict): raise BookmarkError("malformed-bookmark-tree")
            kind = node.get("type")
            if kind == "text/x-moz-place":
                if "children" in node: raise BookmarkError("malformed-bookmark-tree")
                add(node.get("uri"), node.get("title", ""), folders)
            elif kind == "text/x-moz-place-container":
                if "uri" in node or not isinstance(node.get("children"), list): raise BookmarkError("malformed-bookmark-tree")
                name = _text(node.get("title", ""), limits)
                for child in node["children"]: walk_firefox(child, folders + (name,), depth + 1)
            elif kind != "text/x-moz-place-separator": raise BookmarkError("unsupported-bookmark-node")
        walk_firefox(document, (), 0)
    elif format == "archive-export-json":
        if set(document) != {"schema_version", "format", "entries"} or type(document["schema_version"]) is not int or document["schema_version"] != 1 or document["format"] != "link-processing-primary-urls" or not isinstance(document["entries"], list):
            raise BookmarkError("unsupported-bookmark-schema")
        for entry in document["entries"]:
            # Other exported URL inventories are inert data, never root fields.
            if not isinstance(entry, dict) or "source_url" not in entry: raise BookmarkError("invalid-bookmark-entry")
            add(entry["source_url"], entry.get("title", ""), note=entry.get("user_note"))
    else: raise BookmarkError("unsupported-bookmark-format")
    return result


def normalize_bookmark_input(data: bytes, *, format: str, limits: BookmarkLimits = BookmarkLimits()) -> dict:
    from dataclasses import asdict
    observations = parse_bookmarks(data, format=format, limits=limits)
    roots = normalize_observations(observations)
    return {"schema_version": 1, "observation_count": len(observations), "roots": [asdict(root) for root in roots]}
