"""Full interest-list preparation; never an append-to-file publication API."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any
from link_processing.contracts import PipelineError
from link_processing.state import require_id
from .render import render_document

AGGREGATE_DOCUMENT_ID = "links-to-review"
PROJECTION_NAME = "links-to-review.md"


def escape_plain_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]").replace("*", "\\*").replace("_", "\\_").replace("`", "\\`").replace("<", "&lt;").replace(">", "&gt;")


@dataclass(frozen=True)
class InterestProposal:
    revision_id: str
    base_revision: str | None
    entry_ids: tuple[str, ...]
    snapshot: bytes
    sha256: str


def prepare_snapshot(entries: tuple[dict[str, Any], ...], *, revision_id: str,
                     base_revision: str | None, generation_id: str, max_bytes: int,
                     manual_followups: list | None = None) -> InterestProposal:
    """Inputs are reviewed private records; result still needs whole-list review."""
    require_id(revision_id)
    require_id(generation_id)
    if base_revision is not None:
        require_id(base_revision)
    ids, chunks = [], []
    for entry in entries:
        identifier = require_id(entry["entry_id"])
        if identifier in ids:
            raise PipelineError("duplicate-interest-entry")
        ids.append(identifier)
        label, url = entry["resource_label"], entry["source_url"]
        if not isinstance(label, str) or not isinstance(url, str):
            raise PipelineError("invalid-interest-text")
        # The public list contains reviewed labels and URLs. Full source provenance
        # and imported observations are screened separately before private storage.
        chunks.append(f"## {identifier}\n\n{escape_plain_text(label)}\n\n<{url}>\n\n")
    metadata = {"schema_version": 2, "document_id": AGGREGATE_DOCUMENT_ID, "kind": "interest-index",
                "revision_id": revision_id, "generation_id": generation_id,
                "safety": {"content_trust": "untrusted", "status": "reviewed", "removed_passages": 0},
                "entries": list(entries)}
    if manual_followups:
        from .review_followups import followup_markdown
        metadata["manual_followups"] = manual_followups
        chunks.append(followup_markdown(manual_followups, entries))
    data = render_document(metadata, "".join(chunks))
    if len(data) > max_bytes:
        raise PipelineError("needs-aggregate-capacity")
    return InterestProposal(revision_id, base_revision, tuple(ids), data, hashlib.sha256(data).hexdigest())
