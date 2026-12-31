"""Bounded provenance checks for actual visits and distinct root inventories."""
from __future__ import annotations

from typing import Any
from link_processing.contracts import PipelineError
from link_processing.state import require_id


def validate_visited_urls(events: list[dict[str, Any]], *, resource_id: str) -> None:
    identifiers = set()
    for event in events:
        if not isinstance(event, dict) or event.get("resource_id") != resource_id:
            raise PipelineError("visit-resource-mismatch")
        identifier = require_id(event.get("event_id"))
        if identifier in identifiers:
            raise PipelineError("duplicate-visit-event")
        identifiers.add(identifier)
        if event.get("role") not in {"original", "redirect", "same-document-page", "thread", "quote", "transcript", "attachment"}:
            raise PipelineError("invalid-visit-role")
        if event.get("outcome") not in {"visited", "unavailable", "failed"}:
            raise PipelineError("unvisited-event-in-inventory")
        if type(event.get("redacted", False)) is not bool:
            raise PipelineError("invalid-visit-redaction")


def metadata_relations(graph: dict[str, Any], endpoint_id: str) -> dict[str, Any]:
    endpoint = graph["endpoints"][endpoint_id]
    fields: dict[str, Any] = {"reference_depth": endpoint["reference_depth"],
                              "root_groups": {group: graph["root_groups"][group] for group in endpoint["root_groups"]},
                              "pending_reference_ids": endpoint["pending_references"]}
    for relation, stem in (("parents", "parent"), ("references", "reference")):
        fields[f"{stem}_document_ids"] = [graph["endpoints"][other]["document_id"] for other in endpoint[relation] if graph["endpoints"][other]["kind"] == "content"]
        fields[f"{stem}_interest_entry_ids"] = [graph["endpoints"][other]["entry_id"] for other in endpoint[relation] if graph["endpoints"][other]["kind"] == "interest"]
    return fields
