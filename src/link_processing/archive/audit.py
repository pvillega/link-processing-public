"""Payload-free diagnostics of authenticated current archive selections.

Only the installed supervisor calls this reader. Source-bearing bodies and
metadata stay internal; outputs are IDs, fixed enums and bounded counts. Archive
authentication does not make captured text trusted or provide instructions.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from link_processing.collect.hls_captions import CAPTION_LIMITATIONS
from link_processing.collect.adapters import adapter_for_url
from link_processing.collect.url_policy import canonical_url
from link_processing.contracts import strict_json
from .fidelity import reconstruct_parts
from .metadata import metadata_context
from .text_encoding import FIELD, VERSION, SYNTAX_VERSION, restore_representation
from .writer import ArchiveWriter


# Never pass through a source-bearing diagnostic string, including one that
# resembles an enum. Unknown old/foreign metadata has one fixed outcome.
CAPTION_AUDIT_LIMITATIONS = CAPTION_LIMITATIONS | frozenset({
    "caption-playlist-unavailable", "caption-no-subtitle-rendition", "caption-forced-only",
    "caption-track-empty", "caption-playlist-incomplete", "caption-target-denied",
    "invalid-caption-grant", "invalid-caption-result", "caption-candidate-limit",
    "caption-fidelity-mismatch", "invalid-caption-encoding", "caption-acquisition-failed",
    "caption-video-identity-unavailable", "caption-video-identity-conflict",
    "caption-playlist-not-observed", "access-denied", "rate-limited",
    "repeated-rate-limit", "retry-budget", "bot-challenge", "request-budget",
    "time-budget", "byte-budget", "unverified-content-type", "transport-unavailable",
    "redirect-downgrade", "redirect-grant-required", "path-grant-required",
    "redirect-limit", "invalid-redirect", "unsafe-url", "private-address",
    "unknown-caption-limitation", "legacy-caption-detail-unavailable",
})
_CAPTION_STATUSES = frozenset({"available", "incomplete", "unavailable"})


def _adapter_gap(metadata: dict[str, Any]) -> str | None:
    """An old generic article does not establish a typed destination capture."""
    if metadata.get("kind") != "article":
        return None
    url = metadata.get("resolved_url") or metadata.get("source_url")
    if not isinstance(url, str):
        return None
    try:
        adapter = adapter_for_url(canonical_url(url))
    except ValueError:
        return None
    return adapter if adapter in {"repository", "youtube", "podcast", "x", "linkedin"} else None


def _count(value: object, maximum: int = 100_000) -> int:
    return value if type(value) is int and 0 <= value <= maximum else 0


def _read_date_valid(value: object) -> bool:
    if type(value) is not str or len(value) > 100:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except (ValueError, OverflowError):
        return False


def _caption_counts(metadata: dict[str, Any]) -> dict[str, Any]:
    source = metadata.get("source_metadata", {})
    entries = source.get("video_transcripts", []) if isinstance(source, dict) else []
    if not isinstance(entries, list):
        entries = []
    statuses: Counter[str] = Counter()
    limitations: Counter[str] = Counter()
    videos = []
    dom_tracks = hls_tracks = hls_cues = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_status = entry.get("status")
        status = raw_status if type(raw_status) is str and raw_status in _CAPTION_STATUSES else "unavailable"
        statuses[status] += 1
        tracks = entry.get("tracks", [])
        if isinstance(tracks, list):
            dom_tracks += sum(isinstance(track, dict) and track.get("complete") is True for track in tracks)
        hls = entry.get("hls")
        cue_count = 0
        limitation = None
        if isinstance(hls, dict) and hls.get("status") == "available":
            hls_tracks += 1
            cue_count = _count(hls.get("cue_count"), 10_000)
            hls_cues += cue_count
        elif isinstance(hls, dict) and hls.get("status") == "unavailable":
            raw_limitation = hls.get("limitation")
            limitation = raw_limitation if type(raw_limitation) is str and raw_limitation in CAPTION_AUDIT_LIMITATIONS else "unknown-caption-limitation"
        elif status != "available":
            limitation = "legacy-caption-detail-unavailable"
        if limitation is not None:
            limitations[limitation] += 1
        videos.append({"video_index": _count(entry.get("video_index"), 7),
                       "status": status, "hls_cue_count": cue_count,
                       "hls_limitation": limitation})
    return {"videos": videos, "counts": {"videos": len(videos),
            **{status: statuses[status] for status in sorted(_CAPTION_STATUSES)},
            "dom_complete_tracks": dom_tracks, "hls_available_tracks": hls_tracks,
            "hls_cues": hls_cues}, "limitations": dict(sorted(limitations.items()))}


def _document_text_counts(metadata: dict[str, Any], body: str) -> dict[str, Any] | None:
    """Check standalone document text without releasing any extracted strings."""
    metadata, body = restore_representation(metadata, body)
    source = metadata.get("source_metadata")
    attachment = source.get("attachment") if isinstance(source, dict) else None
    if not isinstance(attachment, dict):
        return None
    extraction = attachment.get("extracted_document")
    if not isinstance(extraction, dict):
        return {"status": "unavailable"}
    pages = extraction.get("pages")
    format_ = extraction.get("format")
    if (format_ not in ("pdf", "pptx") or not isinstance(pages, list)
            or not 0 < len(pages) <= 1000 or any(not isinstance(page, str) for page in pages)
            or sum(len(page.encode()) for page in pages) > 16 * 1024 * 1024):
        return {"status": "invalid"}
    from link_processing.collect.scope import _caption_fence
    expected = "".join(f"\nDocument page {index}\n\n" + _caption_fence(page) + "\n"
                       for index, page in enumerate(pages, 1))
    return {"status": "extracted", "format": format_, "pages": len(pages),
            "text_pages": sum(bool(page.strip()) for page in pages),
            "characters": sum(len(page) for page in pages),
            "page_text_preserved_in_order": expected in body}


@metadata_context
def audit_current(writer: ArchiveWriter, *, contains_text: tuple[str, ...] = ()) -> dict[str, Any]:
    """Verify selected immutable artifacts, returning only operational fields."""
    if len(contains_text)>32 or any(not isinstance(text,str) or not text.strip() or len(text)>4096 for text in contains_text):
        from link_processing.contracts import PipelineError
        raise PipelineError("invalid-text-probe")
    base = writer.read_current()
    graph = strict_json(base.graph_manifest) if base.graph_manifest else None
    documents = []
    totals: Counter[str] = Counter()
    encoding_versions: Counter[str] = Counter()
    caption_totals: Counter[str] = Counter()
    caption_limitations: Counter[str] = Counter()
    endpoints = {endpoint["document_id"]: endpoint for endpoint in graph["endpoints"].values()
                 if endpoint["kind"] == "content"} if graph else {}
    for document_id, selection in sorted(graph["content"].items()) if graph else []:
        metadata, body = reconstruct_parts(writer._read_content(selection))
        endpoint = endpoints[document_id]
        date_valid = _read_date_valid(metadata.get("captured_at"))
        totals["read_dates_valid" if date_valid else "read_dates_invalid"] += 1
        encoding = metadata.get(FIELD)
        # reconstruct_parts already verifies every entry and the known version.
        version = encoding["version"] if isinstance(encoding, dict) and encoding.get("version") in {VERSION, SYNTAX_VERSION} else "none"
        encoding_versions[version] += 1
        captions = _caption_counts(metadata)
        caption_totals.update(captions["counts"])
        caption_limitations.update(captions["limitations"])
        parts = len(selection["files"])
        from .reference_dismissals import ReferenceDismissals
        pending_resources = ReferenceDismissals(writer.state, writer.authority).pending(document_id, endpoint)
        pending = len(pending_resources)
        totals["parts"] += parts
        totals["pending_references"] += pending
        documents.append({"document_id": document_id, "resource_id": selection["resource_id"],
            "root_resource_ids": sorted({graph["root_groups"][group]["root_resource_id"] for group in endpoint["root_groups"]}),
            "reference_depth": endpoint["reference_depth"], "part_count": parts,
            "reference_count": len(endpoint["references"]), "parent_count": len(endpoint["parents"]),
            "pending_reference_count": pending, "pending_reference_ids": pending_resources,
            "captured_at_valid": date_valid, "encoding_version": version,
            "adapter_gap": _adapter_gap(metadata),
            "captions": captions,
            "document_text": _document_text_counts(metadata, body.decode())})
        source_metadata=metadata.get('source_metadata',{})
        images=source_metadata.get('image_text',[]) if isinstance(source_metadata,dict) else []
        original_attachment=source_metadata.get('attachment',{}) if isinstance(source_metadata,dict) else {}
        standalone=original_attachment.get('extracted_image') if isinstance(original_attachment,dict) else None
        if isinstance(standalone,dict) and isinstance(standalone.get('text'),str):
            images=[{'characters':len(standalone['text'])}]
        if isinstance(images,list):
            documents[-1]['image_text']={'images':len(images),
                'characters':sum(_count(image.get('characters'),2*1024*1024) for image in images if isinstance(image,dict))}
        if contains_text:
            _, original=restore_representation(metadata,body.decode())
            normalized=" ".join(original.split())
            documents[-1]['text_matches']=[" ".join(text.split()) in normalized for text in contains_text]
    return {"status": "authenticated-archive-audit", "generation_id": base.generation_id,
        "counts": {"documents": len(documents), "parts": totals["parts"],
            "interest_entries": len(graph["interest"]["entry_ids"]) if graph and graph["interest"] else 0,
            "pending_references": totals["pending_references"],
            "read_dates_valid": totals["read_dates_valid"], "read_dates_invalid": totals["read_dates_invalid"]},
        "encoding_versions": dict(sorted(encoding_versions.items())),
        "caption_counts": {key: caption_totals[key] for key in (
            "videos", "available", "incomplete", "unavailable", "dom_complete_tracks", "hls_available_tracks", "hls_cues")},
        "caption_limitations": dict(sorted(caption_limitations.items())), "documents": documents}
