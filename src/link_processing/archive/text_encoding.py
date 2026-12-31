"""Lossless visible representation of screened controls and active syntax.

Decoding is an internal fidelity operation, never a public reader operation.
Offsets distinguish generated escapes from identical literal source text.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any
import unicodedata

from ..contracts import PipelineError, canonical_json, sha256_bytes
from .inert_syntax import inspect_body, reject_dangerous_uris

VERSION = "visible-unicode-v1"
SYNTAX_VERSION = "visible-inert-syntax-v2"
FIELD = "text_encoding"


def prohibited(character: str) -> bool:
    category = unicodedata.category(character)
    return category == "Cf" or (category == "Cc" and character not in "\n\t")


def _encode(text: str, literal_offsets: frozenset[int] = frozenset()) -> tuple[str, list[list]]:
    pieces, replacements, offset = [], [], 0
    for source_offset, character in enumerate(text):
        if prohibited(character) or source_offset in literal_offsets:
            codepoint = f"{ord(character):04X}"
            piece = "\\u{" + codepoint + "}"
            replacements.append([offset, codepoint])
        else:
            piece = character
        pieces.append(piece)
        offset += len(piece)
    return "".join(pieces), replacements


def encode_representation(metadata: dict[str, Any], body: str) -> tuple[dict[str, Any], str]:
    """Apply before output review; original text must already be screened."""
    metadata, body = restore_representation(metadata, body)
    inspection = inspect_body(body)
    reject_dangerous_uris(inspection)
    entries = []

    def encode(value, path):
        if isinstance(value, str):
            encoded, replacements = _encode(value, inspection.literal_offsets if path is None else frozenset())
            if replacements:
                entries.append({"path": path, "replacements": replacements,
                    "original_sha256": sha256_bytes(value.encode()),
                    "encoded_sha256": sha256_bytes(encoded.encode())})
            return encoded
        if isinstance(value, dict):
            # Keys define schemas/identities, and cannot be renamed safely.
            if any(not isinstance(key, str) or any(prohibited(c) for c in key) for key in value):
                raise PipelineError("invalid-frontmatter-key")
            return {key: encode(item, path + [key]) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [encode(item, path + [index]) for index, item in enumerate(value)]
        return value

    metadata = encode(metadata, [])
    body = encode(body, None)
    if entries:
        entries.sort(key=lambda entry: canonical_json(entry["path"]))
        metadata[FIELD] = {"version": SYNTAX_VERSION if inspection.literal_offsets else VERSION,
                           "offset_unit": "unicode-codepoint", "entries": entries}
    return metadata, body


def restore_representation(metadata: dict[str, Any], body: str) -> tuple[dict[str, Any], str]:
    """Validate and reconstruct exact originals privately; never execute them."""
    metadata = deepcopy(metadata)
    manifest = metadata.pop(FIELD, None)
    if manifest is None:
        return metadata, body
    try:
        if (not isinstance(manifest, dict) or set(manifest) != {"version", "offset_unit", "entries"}
                or manifest["version"] not in {VERSION, SYNTAX_VERSION} or manifest["offset_unit"] != "unicode-codepoint"
                or not isinstance(manifest["entries"], list) or not manifest["entries"]):
            raise ValueError
        seen, syntax_replacement = set(), False
        for entry in manifest["entries"]:
            if not isinstance(entry, dict) or set(entry) != {"path", "replacements", "original_sha256", "encoded_sha256"}:
                raise ValueError
            path = entry["path"]
            if path is not None and (not isinstance(path, list) or not path or
                    any(type(item) not in {str, int} for item in path) or path[0] == FIELD):
                raise ValueError
            identity = None if path is None else tuple(path)
            if identity in seen:
                raise ValueError
            seen.add(identity)
            target = metadata
            if path is not None:
                for component in path[:-1]:
                    if type(component) is int and component < 0:
                        raise ValueError
                    target = target[component]
                if type(path[-1]) is int and path[-1] < 0:
                    raise ValueError
            encoded = body if path is None else target[path[-1]]
            if not isinstance(encoded, str) or sha256_bytes(encoded.encode()) != entry["encoded_sha256"]:
                raise ValueError
            replacements = entry["replacements"]
            if not isinstance(replacements, list) or not replacements:
                raise ValueError
            pieces, end = [], 0
            for replacement in replacements:
                if not isinstance(replacement, list) or len(replacement) != 2:
                    raise ValueError
                offset, codepoint = replacement
                if type(offset) is not int or offset < end or not isinstance(codepoint, str):
                    raise ValueError
                character = chr(int(codepoint, 16))
                literal_syntax = manifest["version"] == SYNTAX_VERSION and path is None and character in "<!"
                if not (prohibited(character) or literal_syntax) or codepoint != f"{ord(character):04X}":
                    raise ValueError
                syntax_replacement = syntax_replacement or literal_syntax
                token = "\\u{" + codepoint + "}"
                if encoded[offset:offset + len(token)] != token:
                    raise ValueError
                pieces.extend((encoded[end:offset], character))
                end = offset + len(token)
            pieces.append(encoded[end:])
            original = "".join(pieces)
            offsets = frozenset()
            if manifest["version"] == SYNTAX_VERSION and path is None:
                inspection = inspect_body(original)
                reject_dangerous_uris(inspection)
                offsets = inspection.literal_offsets
            if sha256_bytes(original.encode()) != entry["original_sha256"] or _encode(original, offsets) != (encoded, replacements):
                raise ValueError
            if path is None:
                body = original
            else:
                target[path[-1]] = original
        if manifest["version"] == SYNTAX_VERSION and not syntax_replacement:
            raise ValueError
    except (ValueError, TypeError, KeyError, IndexError, OverflowError):
        raise PipelineError("invalid-text-encoding") from None
    return metadata, body
