"""Build one note document from reviewed observations without rewriting them."""
from __future__ import annotations

import re

from link_processing.contracts import PipelineError
from link_processing.state import require_id

NOTES_RESOURCE = "user-notes:aggregate-v1"


def collect_notes(records: dict, interests: dict, graph: dict, *, aggregate_id: str) -> list[dict]:
    result, seen = [], set()
    for identifier, (metadata, body) in records.items():
        if identifier == aggregate_id:
            continue
        selection = graph["content"].get(identifier)
        link = (f"../{selection['commit_id']}/{selection['files'][0]['name']}" if selection else None)
        observations = metadata.get("observations", [])
        for observation in observations:
            text = observation.get("user_note", "")
            if text:
                append_note(result, seen, observation["observation_id"], text, identifier, link)
        if metadata.get("note") and not any(item.get("user_note") == metadata["note"] for item in observations):
            append_note(result, seen, "legacy-" + identifier, metadata["note"], identifier, link)
        if metadata.get("kind") == "note":
            append_note(result, seen, "standalone-" + identifier, body, identifier, link)
    for identifier, entry in interests.items():
        for observation in entry.get("observations", []):
            if observation.get("user_note"):
                append_note(result, seen, observation["observation_id"], observation["user_note"], identifier,
                            "../links-to-review.md#" + identifier)
    return result


def append_note(result, seen, identifier, text, source_id=None, source_path=None):
    require_id(identifier)
    if not isinstance(text, str):
        raise PipelineError("invalid-user-note")
    if identifier in seen:
        return
    seen.add(identifier)
    result.append({"note_id": identifier, "body": text, "source_id": source_id, "source_path": source_path})


def render_notes(entries: list[dict]) -> str:
    chunks = []
    for entry in entries:
        require_id(entry["note_id"])
        chunks.append("## " + entry["note_id"] + "\n\n")
        if entry.get("source_path"):
            chunks.append("[Source document](" + entry["source_path"] + ")\n\n")
        # A longer enclosing fence contains even unmatched source fences and
        # active Markdown/HTML without changing any character in the note.
        body = entry["body"]
        marker = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", body)), default=0))
        chunks.append(marker + "text\n" + body)
        chunks.append(("" if body.endswith("\n") else "\n") + marker + "\n\n")
    return "".join(chunks)
