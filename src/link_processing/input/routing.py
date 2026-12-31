"""Deterministic routing gates over host-observed complete scope."""
from dataclasses import dataclass

@dataclass(frozen=True)
class ScopeCoverage:
    ordered_block_ids: tuple[str, ...]
    supplied_block_ids: tuple[str, ...]
    complete: bool
    capsule_digest: str


def resolve_route(intent: str, result: dict | None, coverage: ScopeCoverage, *, mixed_page_route="pending") -> str:
    if intent in {"content", "interest"}: return intent
    if intent != "auto": raise ValueError("invalid-intent")
    if result is None: return "needs-route"
    expected = {"route", "confidence", "resource_class", "evidence_block_ids", "capsule_digest"}
    if set(result) != expected or result["capsule_digest"] != coverage.capsule_digest: return "needs-route"
    if result["route"] not in {"content", "interest", "mixed", "uncertain", "unknown"} or result["confidence"] not in {"low", "medium", "high"}: return "needs-route"
    if result["resource_class"] not in {"article", "tutorial", "transcript", "post", "pdf", "readme", "app", "service", "course-catalog", "listing", "pricing", "landing", "mixed", "unknown", "explanatory", "app-service", "catalog-listing", "installable-artifact"}: return "needs-route"
    ids = result["evidence_block_ids"]
    if not isinstance(ids, list) or not ids or len(ids) > 32 or any(type(i) is not str or i not in coverage.ordered_block_ids for i in ids) or len(set(ids)) != len(ids): return "needs-route"
    resource = result["resource_class"]
    if resource in {"explanatory", "app-service", "catalog-listing", "installable-artifact", "mixed", "unknown"}:
        if not coverage.complete or coverage.supplied_block_ids != coverage.ordered_block_ids or result["confidence"] != "high": return "needs-route"
        expected = "content" if resource == "explanatory" else "interest" if resource in {"app-service", "catalog-listing", "installable-artifact"} else resource
        if result["route"] != expected: return "needs-route"
        if resource == "mixed": return "content" if mixed_page_route == "content" else "needs-route"
        return expected if expected in {"content", "interest"} else "needs-route"
    if result["route"] == "content" and result["confidence"] != "low": return "content"
    if result["route"] == "interest" and result["confidence"] == "high":
        if result["resource_class"] in {"article", "tutorial", "transcript", "post", "pdf", "readme", "mixed", "unknown"}: return "needs-route"
        if coverage.complete and coverage.ordered_block_ids and coverage.supplied_block_ids == coverage.ordered_block_ids: return "interest"
    return "needs-route"
