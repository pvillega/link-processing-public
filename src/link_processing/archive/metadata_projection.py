"""Allowlisted human metadata; operational records remain private and untrusted."""
from __future__ import annotations

import json
import re
from typing import Any

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode
from yaml.tokens import AliasToken, AnchorToken, TagToken

from link_processing.contracts import PipelineError, canonical_json, sha256_bytes
from link_processing.collect.publication_dates import normalize_publication_date

FIELDS = frozenset({"title", "source_url", "authors", "published", "processed", "type", "tags",
                    "limitations", "references", "parents", "part", "part_count", "previous_part", "next_part",
                    "archive_revision"})


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return list(dict.fromkeys(item for item in value if isinstance(item, str) and item))
    return []


def normalize_tags(value: Any) -> list[str]:
    """Render reviewed theme names as Obsidian tags, preserving Unicode letters."""
    result = []
    for tag in _strings(value):
        tag = re.sub(r"[^\w/-]+", "-", tag.strip().lstrip("#").lower(), flags=re.UNICODE)
        tag = re.sub(r"-+", "-", tag).strip("-/")
        if tag and tag not in result:
            result.append(tag)
    return result


def project_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Only source-backed author/publication values; never infer from capture time."""
    source = metadata.get("source_metadata", {})
    source = source if isinstance(source, dict) else {}
    fields: dict[str, Any] = {"title": metadata.get("title", "Links to review" if metadata.get("kind") == "interest-index" else "")}
    if isinstance(metadata.get("source_url"), str) and metadata["source_url"]:
        fields["source_url"] = metadata["source_url"]
    authors = _strings(source.get("authors")) or _strings(source.get("author"))
    if not authors:
        for item in source.get("source_items", []) if isinstance(source.get("source_items", []), list) else []:
            if isinstance(item, dict) and item.get("source_url") == metadata.get("source_url"):
                authors.extend(_strings(item.get("author")))
        authors = list(dict.fromkeys(authors))
    if authors:
        fields["authors"] = authors
    for name in ("published", "published_at", "date_published", "datePublished"):
        value = normalize_publication_date(source.get(name))
        if value:
            fields["published"] = value
            break
    if isinstance(metadata.get("captured_at"), str) and metadata["captured_at"]:
        fields["processed"] = metadata["captured_at"]
    fields["type"] = metadata.get("kind", "document")
    fields["tags"] = normalize_tags(metadata.get("tags", []))
    for original, projected in (("capture_limitations", "limitations"), ("reference_urls", "references"), ("parent_urls", "parents")):
        values = _strings(metadata.get(original))
        if values:
            fields[projected] = values
    for name in ("part", "part_count", "previous_part", "next_part"):
        if metadata.get(name) is not None:
            fields[name] = metadata[name]
    # One opaque revision reference binds each human projection to its private
    # authenticated envelope, even when its source text has not changed.
    fields["archive_revision"] = sha256_bytes(canonical_json(metadata))
    return fields


def dump_human_yaml(fields: dict[str, Any]) -> str:
    """Simple quoted YAML scalars and block sequences with no executable syntax."""
    if not isinstance(fields, dict) or not set(fields) <= FIELDS:
        raise PipelineError("invalid-human-frontmatter")
    lines = []
    for key, value in fields.items():
        if isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise PipelineError("invalid-human-frontmatter")
            lines.append(key + (":" if value else ": []"))
            lines.extend("  - " + json.dumps(item, ensure_ascii=False) for item in value)
        elif isinstance(value, str) or type(value) is int:
            lines.append(key + ": " + json.dumps(value, ensure_ascii=False))
        else:
            raise PipelineError("invalid-human-frontmatter")
    return "\n".join(lines)


def parse_human_yaml(data: bytes) -> dict[str, Any]:
    """Bounded flat YAML parsing: no tags, aliases, duplicate keys or objects."""
    if len(data) > 2 * 1024 * 1024:
        raise PipelineError("invalid-frontmatter")
    try:
        text = data.decode("utf-8", "strict")
        if any(isinstance(token, (AliasToken, AnchorToken, TagToken)) for token in yaml.scan(text)):
            raise ValueError
        node = yaml.compose(text, Loader=yaml.BaseLoader)
        if not isinstance(node, MappingNode):
            raise ValueError
        result = {}
        for key_node, value_node in node.value:
            if not isinstance(key_node, ScalarNode) or key_node.value not in FIELDS or key_node.value in result:
                raise ValueError
            key = key_node.value
            if isinstance(value_node, ScalarNode):
                value = value_node.value
                if key in {"part", "part_count"}:
                    if not re.fullmatch(r"[1-9][0-9]{0,8}", value):
                        raise ValueError
                    value = int(value)
            elif isinstance(value_node, SequenceNode) and all(isinstance(item, ScalarNode) for item in value_node.value):
                value = [item.value for item in value_node.value]
            else:
                raise ValueError
            result[key] = value
        # Enforce field shape, including scalar-only fields and list-only fields.
        for key, value in result.items():
            if key in {"authors", "tags", "limitations", "references", "parents"}:
                if not isinstance(value, list):
                    raise ValueError
            elif not isinstance(value, str) and not (key in {"part", "part_count"} and type(value) is int):
                raise ValueError
        return result
    except (UnicodeError, ValueError, yaml.YAMLError, RecursionError):
        raise PipelineError("invalid-frontmatter") from None
