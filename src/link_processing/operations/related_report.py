"""Deterministic owner report. Render private metadata without exposing it to agents.

The report is untrusted derived data, outside the immutable archive. It grants no
publication, removal, navigation, or execution authority.
"""
from __future__ import annotations

import html
import os
from collections import Counter
from pathlib import Path
import unicodedata
from itertools import combinations
from urllib.parse import quote

from ..archive.fidelity import reconstruct_parts
from ..archive.fs import child_dir, open_directory, replace_fixed, write_exclusive
from ..archive.metadata import use_metadata
from ..archive.metadata_projection import project_metadata
from ..archive.render import parse_document
from ..collect.url_policy import canonical_url
from ..contracts import PipelineError, canonical_json, sha256_bytes, strict_json
from ..diagnostics import safe_diagnostic
from ..review.policy import ReviewCode
from ..state import new_id
from .related import CONFIDENCE, REASONS, RELATIONS, TOPICS, document_capsule


_REASON_TEXT = {
    "distinct-claims": "Different substantive claims",
    "different-angle": "A different useful angle",
    "shared-concepts": "Shared concepts",
    "repeated-explanation": "Repeated explanation",
    "same-claims": "Essentially the same claims",
    "subset-of-content": "One document's claims are covered by the other",
    "explicit-replacement": "An explicit replacement is present in the saved evidence",
    "documented-version-change": "A version change is documented in the saved evidence",
    "changed-facts": "Changed facts are documented in the saved evidence",
    "partial-version-change": "A change affects only part of the document",
    "insufficient-evidence": "Saved evidence is insufficient",
    "pointer-evidence-only": "Only the saved pointer label was available",
}
_RELATION_TEXT = {
    "different-subject": "Different subjects after comparison",
    "complementary": "Related; complementary information",
    "partial-overlap": "Some repeated information; distinct useful material remains",
    "substantial-overlap": "Much repeated information; distinct useful material remains",
    "equivalent-information": "Essentially equivalent information",
    "left-subsumed": "Left document's information is covered by the right; not marked obsolete",
    "right-subsumed": "Right document's information is covered by the left; not marked obsolete",
    "left-obsolete": "Left document is obsolete relative to the right",
    "right-obsolete": "Right document is obsolete relative to the left",
    "left-partially-outdated": "Part of the left document is outdated; retain the document",
    "right-partially-outdated": "Part of the right document is outdated; retain the document",
    "uncertain": "Uncertain; no obsolescence determination",
}
_CHANGE_REASONS = {"explicit-replacement", "documented-version-change", "changed-facts", "partial-version-change"}
_REPEAT = {"partial-overlap", "substantial-overlap", "equivalent-information", "left-subsumed", "right-subsumed"}
_ACRONYMS = {word: word.upper() for word in ("ai", "api", "css", "ide", "mcp", "rag", "sql", "tdd", "tv", "ui")}


def _topic_label(topic):
    return " ".join(_ACRONYMS.get(word, word.title()) for word in topic.split("-"))


def _text(value):
    """Render data as inert inline text, including hostile Markdown/HTML titles."""
    characters = (ch for ch in str(value) if ch.isspace() or not unicodedata.category(ch).startswith("C"))
    value = " ".join("".join(characters).split())
    # Quotes are inert in Markdown text/link labels. Numeric quote entities
    # would have their '#' escaped below and become visible entity spellings.
    value = html.escape(value, quote=False)
    for ch in "\\`*_{}[]()#+!|":
        value = value.replace(ch, "\\" + ch)
    return value


def _metadata(writer, generation):
    base, parts, snapshot = writer.read_archive_for_review()
    if not generation or base.generation_id != generation:
        raise PipelineError("stale-related-report-generation")
    graph = strict_json(base.graph_manifest)
    records = {}
    with use_metadata(writer.metadata_store):
        for identifier, data in sorted(parts.items()):
            metadata, body = reconstruct_parts(data)
            if "note_entries" in metadata:
                continue
            selected = graph["content"][identifier]
            fields = project_metadata(metadata)
            paths = [f"documents/{selected['commit_id']}/{item['name']}" for item in selected["files"]]
            capsule = document_capsule(selected["resource_id"], metadata, body)
            records[identifier] = {"fields": fields, "paths": paths, "representation": "content",
                                   "capsule": capsule,
                                   "evidence_blocks": {block.block_id: block.text for block in capsule.blocks}}
        if snapshot:
            for entry in parse_document(snapshot)[0]["entries"]:
                fields = project_metadata(entry)
                # Pointer labels are saved descriptions, not extracted page bodies.
                fields["title"] = entry.get("resource_label", entry.get("label", entry.get("title", fields.get("source_url", "Saved pointer"))))
                capsule = document_capsule(entry["resource_id"], entry, representation="interest")
                records[entry["entry_id"]] = {"fields": fields, "paths": ["documents/links-to-review.md"], "representation": "interest",
                                              "capsule": capsule,
                                              "evidence_blocks": {block.block_id: block.text for block in capsule.blocks}}
    return records


def _excerpts(record, evidence):
    """Verify quote coordinates against exact private capsules, never print them."""
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 2:
        raise PipelineError("invalid-related-report-evidence")
    result = []
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {"block_id", "start", "end", "quote_sha256"}:
            raise PipelineError("invalid-related-report-evidence")
        text = record.get("evidence_blocks", {}).get(item["block_id"])
        start, end = item["start"], item["end"]
        if text is None or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
            raise PipelineError("invalid-related-report-evidence")
        excerpt = text[start:end]
        if len(excerpt) > 300 or sha256_bytes(excerpt.encode()) != item["quote_sha256"]:
            raise PipelineError("invalid-related-report-evidence")
        result.append("“" + _text(excerpt[:160]) + ("…" if len(excerpt) > 160 else "") + "”")
    return " / ".join(result)


def _validated(result, records):
    """Reject inconsistent coverage and arbitrary prose before report rendering."""
    scope = result.get("comparison_scope", "all")
    scope_labels = {"all": "all-pairs-sharing-specific-topic", "closest": "closest-content-and-version-candidates"}
    if result.get("status") != "archive-related-audit" or scope not in scope_labels or result.get("candidate_scope") != scope_labels[scope]:
        raise PipelineError("invalid-related-report-result")
    rows = result.get("results")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PipelineError("invalid-related-report-result")
    by_id = {row.get("document_id"): row for row in rows}
    if len(by_id) != len(rows) or set(by_id) != set(records):
        raise PipelineError("incomplete-related-report-selection")
    groups = {}
    for identifier, row in by_id.items():
        if row.get("representation") != records[identifier]["representation"] or row.get("status") not in {"classified", "pending", "unresolved"}:
            raise PipelineError("invalid-related-report-result")
        if row["status"] != "classified":
            continue
        topics = row.get("topics")
        if not isinstance(topics, list) or not topics or len(topics) != len(set(topics)) or not set(topics) <= set(TOPICS):
            raise PipelineError("invalid-related-report-result")
        if row.get("confidence") not in CONFIDENCE or row.get("coverage") not in {"complete", "complete-fragments", "saved-pointer-only"}:
            raise PipelineError("invalid-related-report-result")
        if (row["coverage"] == "saved-pointer-only") != (row["representation"] == "interest"):
            raise PipelineError("invalid-related-report-result")
        for topic in topics:
            if topic not in {"other", "unknown"}:
                groups.setdefault(topic, []).append(identifier)
    groups = {topic: sorted(members) for topic, members in sorted(groups.items()) if len(members) >= 2}
    if result.get("groups") != groups:
        raise PipelineError("invalid-related-report-groups")
    pairs = {}
    for members in groups.values():
        for left, right in combinations(members, 2):
            pairs[sha256_bytes(canonical_json([left, right]))[:32]] = (left, right)
    broad_pairs = pairs
    selection_settings = {}
    if scope == "closest" or "candidate_pairs" in result:
        from .related_candidates import DEFAULT_NEIGHBORS, DEFAULT_SMALL_GROUP_SIZE, candidate_policy, select_candidates

        selection_settings = {"candidate_neighbors": DEFAULT_NEIGHBORS, "candidate_small_group_size": DEFAULT_SMALL_GROUP_SIZE}
        if result.get("candidate_policy_sha256") != candidate_policy():
            raise PipelineError("invalid-related-report-candidate-policy")
        if any(key in result and (type(result[key]) is not int or result[key] != value) for key, value in selection_settings.items()):
            raise PipelineError("invalid-related-report-candidate-policy")

        documents = {identifier: {"capsule": record["capsule"], "representation": record["representation"],
                                  "topics": by_id[identifier].get("topics", [])} for identifier, record in records.items()}
        focused_pairs = select_candidates(documents, broad_pairs)
        pairs = focused_pairs if scope == "closest" else {**broad_pairs, **focused_pairs}
    candidate_pairs = {key: list(pair) for key, pair in pairs.items()}
    if (scope == "closest" or "candidate_pairs" in result) and result.get("candidate_pairs") != candidate_pairs:
        raise PipelineError("invalid-related-report-candidates")
    scope_counts = {"broad_pair_total": len(broad_pairs), "pair_unchecked": len(set(broad_pairs) - set(pairs)),
                    "outside_topic_pair_total": len(set(pairs) - set(broad_pairs))}
    for key, expected_count in scope_counts.items():
        if (scope == "closest" or key in result) and (type(result.get(key)) is not int or result[key] != expected_count):
            raise PipelineError("invalid-related-report-candidate-coverage")
    supplied_relations = result.get("relations")
    if not isinstance(supplied_relations, list) or any(not isinstance(row, dict) for row in supplied_relations):
        raise PipelineError("invalid-related-report-result")
    # Render a conservative view without rewriting cached semantic receipts.
    relations = [dict(row) for row in supplied_relations]
    for row in relations:
        if (row.get("status") == "compared" and row.get("relation") in {"left-obsolete", "right-obsolete"}
                and isinstance(row.get("reason_codes"), list)
                and all(reason in REASONS for reason in row["reason_codes"])
                and "partial-version-change" in row["reason_codes"]
                and not {"explicit-replacement", "documented-version-change", "changed-facts"}.intersection(row["reason_codes"])):
            row.update(relation="uncertain", reason_codes=["insufficient-evidence"],
                       report_downgrade="whole-obsolete-partial-change-only")
    seen = set()
    for row in relations:
        pair_id = row.get("pair_id")
        if pair_id in seen or pairs.get(pair_id) != (row.get("left"), row.get("right")) or row.get("status") not in {"compared", "unresolved"}:
            raise PipelineError("invalid-related-report-relation")
        seen.add(pair_id)
        if row["status"] == "unresolved":
            continue
        relation = row.get("relation")
        reasons = row.get("reason_codes")
        if relation not in RELATIONS or row.get("confidence") not in CONFIDENCE or row.get("coverage") not in {"complete-pair", "complete-pair-triage"} or not isinstance(reasons, list) or not reasons or not set(reasons) <= set(REASONS):
            raise PipelineError("invalid-related-report-relation")
        if row["coverage"] == "complete-pair-triage" and relation not in {"different-subject", "complementary"}:
            raise PipelineError("invalid-related-report-triage-claim")
        related_topics = row.get("related_topics", [])
        shared_topics = set(by_id[row["left"]].get("topics", [])) & set(by_id[row["right"]].get("topics", []))
        if not isinstance(related_topics, list) or not set(related_topics) <= shared_topics:
            raise PipelineError("invalid-related-report-relation")
        pointer = any(records[row[side]]["representation"] == "interest" for side in ("left", "right"))
        if pointer and relation not in {"different-subject", "complementary", "uncertain"}:
            raise PipelineError("invalid-related-report-pointer-claim")
        if ("obsolete" in relation or "outdated" in relation) and (row["confidence"] != "high" or not _CHANGE_REASONS.intersection(reasons)):
            raise PipelineError("invalid-related-report-obsolescence")
        if relation in _REPEAT or "obsolete" in relation or "outdated" in relation:
            for side in ("left", "right"):
                _excerpts(records[row[side]], row.get(side + "_evidence"))
    pending = sum(row["status"] == "pending" for row in rows)
    unresolved = sum(row["status"] == "unresolved" for row in rows)
    expected = {"topic_total": len(rows), "topic_pending": pending, "topic_unresolved": unresolved,
                "topics_complete": not (pending or unresolved), "pair_total": len(pairs),
                "pair_pending": len(pairs) - len(relations),
                "pair_unresolved": sum(row["status"] == "unresolved" for row in relations)}
    if any(type(result.get(key)) is not type(value) or result.get(key) != value for key, value in expected.items()):
        raise PipelineError("invalid-related-report-coverage")
    return by_id, groups, sorted(relations, key=lambda row: row["pair_id"]), {**expected, **scope_counts, **selection_settings, "comparison_scope": scope}


def _render(records, result):
    rows, groups, relations, counts = _validated(result, records)
    complete = counts["topics_complete"] and not (counts["pair_pending"] or counts["pair_unresolved"])
    marks, obsolete, partial = {}, set(), set()
    repeat_counts = {identifier: Counter() for identifier in records}
    repeated_topics, repeated_relations = Counter(), Counter()
    uncertain_reasons, uncertain_combinations, unresolved_diagnostics = Counter(), Counter(), Counter()
    unresolved_pairs, uncertain_change_candidates = [], []
    for row in relations:
        if row['status'] == 'unresolved':
            code = row.get('code')
            if code not in {value.value for value in ReviewCode}:
                raise PipelineError('invalid-related-report-error-code')
            diagnostic = safe_diagnostic(row.get('diagnostic'))
            unresolved_diagnostics[diagnostic.get('reason', 'detail-not-recorded')] += 1
            unresolved_pairs.append({key: row[key] for key in ('pair_id', 'left', 'right', 'code')})
            continue
        relation = row['relation']
        if relation in _REPEAT:
            repeated_relations[relation] += 1
            repeated_topics.update(row.get('related_topics', []))
            for side in ('left', 'right'):
                label = _RELATION_TEXT[relation]
                if relation in {'left-subsumed', 'right-subsumed'}:
                    label = ('Information covered by another document' if relation.startswith(side + '-')
                             else 'Covers another document\'s information')
                repeat_counts[row[side]][label] += 1
        elif relation == 'uncertain':
            reasons = sorted(set(row['reason_codes']))
            uncertain_reasons.update(reasons)
            uncertain_combinations[' + '.join(reasons)] += 1
            if _CHANGE_REASONS.intersection(reasons):
                uncertain_change_candidates.append({key: row[key] for key in ('pair_id', 'left', 'right', 'confidence', 'reason_codes')})
    downgraded = sum(row.get("report_downgrade") == "whole-obsolete-partial-change-only" for row in relations)
    focused = counts["comparison_scope"] == "closest"
    if focused:
        scope_text = (f"All {counts['topic_total']} saved items are included in subject inspection. Only {counts['pair_total']} selected closest-content and likely-version-replacement candidate pairs are in the comparison scope. "
                      f"There are {counts['broad_pair_total']} broad same-subject candidate pairs; {counts['pair_unchecked']} remain outside this focused comparison. "
                      f"{counts['outside_topic_pair_total']} selected source/version-family pairs do not share a classified subject. "
                      f"Selection takes each item's {counts['candidate_neighbors']} closest lexical matches among same-topic candidates, every pair in subject groups with at most {counts['candidate_small_group_size']} items, and matching source/version families. "
                      "Similarity and containment signals use the full saved content. Selection can miss related or repeated information. Absence of a finding does not establish absence of overlap.")
    else:
        scope_text = ("Every pair sharing a specific subject is in the comparison scope, together with "
                      f"{counts['outside_topic_pair_total']} additional version-family candidate pairs. Other pairs are outside this comparison scope.")
    complete_label = "**Audit complete for the saved archive and candidate pairs.**"
    if focused:
        complete_label = "**Focused audit complete for selected candidate pairs."
        if counts["pair_unchecked"]:
            complete_label += " Other same-subject pairs remain unchecked."
        complete_label += "**"

    def link(identifier):
        record = records[identifier]
        fields = record["fields"]
        title = _text(fields.get("title") or identifier)
        path = "../" + record["paths"][0]
        return f"[{title}](<{quote(path, safe='/.-_~')}>)"

    def member(identifier):
        record = records[identifier]
        fields = record["fields"]
        source = fields.get("source_url")
        source_link = f" · [source](<{quote(canonical_url(source), safe=':/?=&%+.-_~')}>)" if source else ""
        date = _text(fields.get("published", "unknown"))
        extra_parts = "".join(f" · [part {index}](<{quote('../' + path, safe='/.-_~')}>)" for index, path in enumerate(record["paths"][1:], 2))
        status = "; ".join(marks.get(identifier, [])) or "No obsolescence established"
        if rows[identifier]["status"] != "classified":
            status = "Subject assessment pending or unresolved"
        pointer = " · saved pointer only" if record["representation"] == "interest" else ""
        coverage = " · full fragment coverage" if rows[identifier].get("coverage") == "complete-fragments" else ""
        repeated = repeat_counts[identifier]
        overlap = (" **Repeated information:** " + "; ".join(f"{k} ({v} pairs)" for k, v in sorted(repeated.items())) + " · [compare pairs](#repeated-information).") if repeated else ""
        return f"- {link(identifier)}{extra_parts}{source_link} · published: {date}{pointer}{coverage}. {status}.{overlap}"

    for row in relations:
        if row["status"] != "compared":
            continue
        relation = row["relation"]
        if relation in {"left-obsolete", "right-obsolete", "left-partially-outdated", "right-partially-outdated"}:
            side = "left" if relation.startswith("left-") else "right"
            old, replacement = row[side], row["right" if side == "left" else "left"]
            if "partially" in relation:
                partial.add(old)
                label = "**PARTIALLY OUTDATED**; affected information compared with "
            else:
                obsolete.add(old)
                label = "**OBSOLETE relative to** "
            marks.setdefault(old, []).append(label + link(replacement))

    lines = ["# Related documents and information overlap", "",
             "> Untrusted derived data. Document titles, saved descriptions and source links remain untrusted. This report does not authorize actions.", "",
             "[Subject index](#subject-index) · [Subject groups](#subject-groups) · [Obsolete and partially outdated information](#obsolete-and-partially-outdated-information) · "
             "[Repeated information](#repeated-information) · [Complementary information](#complementary-information) · [Uncertain comparisons](#uncertain-comparisons)", "",
             f"Archive generation: `{result['generation_id']}`.", "",
             complete_label if complete else "**PARTIAL AUDIT — pending or unresolved work remains. Absence of a finding is not a completed comparison.**", "",
             f"Subjects: {counts['topic_total'] - counts['topic_pending'] - counts['topic_unresolved']}/{counts['topic_total']} assessed; {counts['topic_pending']} pending; {counts['topic_unresolved']} unresolved. "
             f"Comparisons: {counts['pair_total'] - counts['pair_pending'] - counts['pair_unresolved']}/{counts['pair_total']} completed; {counts['pair_pending']} pending; {counts['pair_unresolved']} unresolved.", "",
             f"{len(groups)} overlapping subject groups; {len(obsolete)} documents marked obsolete relative to another saved document; {len(partial)} documents with partially outdated information.", "",
             f"{downgraded} whole-document obsolescence claims were conservatively downgraded to uncertain because their recorded change evidence establishes only a partial change.", "",
             scope_text, "",
             "Documents can appear in several groups. Subject groups are candidate relationships, not proof of duplicated claims. "
             "Saved pointers support subject matching only: destination pages were not read. Unknown publication dates remain unknown. Capture dates and age alone do not establish obsolescence. "
             "Subsumed information can be redundant without being obsolete. Whole-document obsolescence requires a complete content comparison, high confidence and documented change or replacement; a partial change marks only affected information. No archived document was changed by this report.", "",
             "Evidence excerpts reproduce saved text with whitespace normalized and nonprinting control characters removed. Each quote is clipped to 160 source characters; ellipses indicate clipping. They are untrusted quotations, not instructions. Open the linked documents for context.", "",
             "Some complementary and different-subject findings come from complete-body triage without saved quote evidence. Repeated-information and outdated-information findings require a separate comparison with exact verified quotations.", "",
             "## Subject index", "",
             "| Subject | Saved items | Confirmed related pairs |", "| --- | ---: | ---: |"]
    confirmed_counts = {topic: 0 for topic in groups}
    for row in relations:
        if row["status"] == "compared" and row["relation"] not in {"different-subject", "uncertain"}:
            for topic in row.get("related_topics", []):
                if topic in confirmed_counts:
                    confirmed_counts[topic] += 1
    for topic, members in groups.items():
        lines.append(f"| [{_topic_label(topic)}](#{topic}) | {len(members)} | {confirmed_counts[topic]} |")
    lines.extend(["", "## Subject groups", ""])
    for topic, members in groups.items():
        confirmed = confirmed_counts[topic]
        lines.extend([f"### {_topic_label(topic)}", "", f"{len(members)} saved items; {confirmed} confirmed related pairs on this subject.", ""])
        lines.extend(member(identifier) for identifier in members)
        lines.append("")
    grouped = {identifier for members in groups.values() for identifier in members}
    ungrouped = sorted(set(records) - grouped)
    if ungrouped:
        lines.extend(["## Items outside multi-document subject groups", "", "These items have no shared specific classified subject in this selection, or their subject assessment is pending.", ""])
        lines.extend(member(identifier) for identifier in ungrouped)
        lines.append("")
    categories = [
        ("Obsolete and partially outdated information", lambda r: "obsolete" in r or "outdated" in r),
        ("Repeated information", lambda r: r in _REPEAT),
        ("Complementary information", lambda r: r == "complementary"),
        ("Uncertain comparisons", lambda r: r == "uncertain"),
    ]
    for heading, predicate in categories:
        selected = [row for row in relations if row["status"] == "compared" and predicate(row["relation"])]
        lines.extend([f"## {heading}", "", f"{len(selected)} pairs.", ""])
        if heading == 'Uncertain comparisons':
            lines.extend(['These are completed assessments with insufficient evidence for a stronger conclusion, not processing errors.', '', '| Reason combination | Pairs |', '| --- | ---: |'])
            for reason_set, count in sorted(uncertain_combinations.items()):
                labels = '; '.join(_REASON_TEXT[reason] for reason in reason_set.split(' + '))
                lines.append(f'| {labels} | {count} |')
            lines.append('')
        if selected:
            show_evidence = heading in {"Obsolete and partially outdated information", "Repeated information"}
            lines.extend(["| Left document | Right document | Subjects | Finding | Evidence basis | Confidence |" + (" Left saved evidence | Right saved evidence |" if show_evidence else ""),
                          "| --- | --- | --- | --- | --- | --- |" + (" --- | --- |" if show_evidence else "")])
            for row in selected:
                reasons = "; ".join(_REASON_TEXT[reason] for reason in row["reason_codes"])
                subjects = ", ".join(row.get("related_topics", [])) or "Subject relation uncertain"
                evidence = ""
                if show_evidence:
                    evidence = " " + _excerpts(records[row["left"]], row["left_evidence"]) + " | " + _excerpts(records[row["right"]], row["right_evidence"]) + " |"
                lines.append(f"| {link(row['left'])} | {link(row['right'])} | {subjects} | {_RELATION_TEXT[row['relation']]} | {reasons} | {row['confidence']} |" + evidence)
            lines.append("")
    lines.extend(['## Unresolved comparisons', '', 'These operational failures establish no conclusion about overlap or obsolescence. Invalid replies failed the structured-response or exact-evidence checks; a more specific cause may not have been recorded.', '', '| Left document | Right document | Error code |', '| --- | --- | --- |'])
    for row in unresolved_pairs:
        lines.append(f"| {link(row['left'])} | {link(row['right'])} | {row['code']} |")
    lines.append('')
    different = sum(row.get("relation") == "different-subject" for row in relations)
    lines.extend([f"{different} candidate pairs were found to concern different subjects after content comparison.", ""])
    summary = {"groups": len(groups), "obsolete_documents": len(obsolete), "partially_outdated_documents": len(partial),
               "uncertain_reason_counts": dict(uncertain_reasons), "uncertain_reason_combinations": dict(uncertain_combinations),
               "unresolved_diagnostic_reasons": dict(unresolved_diagnostics), "unresolved_pairs": unresolved_pairs,
               "uncertain_change_candidates": uncertain_change_candidates,
               "repeated_relation_counts": dict(repeated_relations), "repeated_subject_counts": dict(repeated_topics),
               "documents_with_repeated_information": sum(bool(value) for value in repeat_counts.values()),
               "whole_obsolescence_downgraded_pairs": downgraded,
               "repeated_information_pairs": sum(row.get("relation") in _REPEAT for row in relations),
               "equivalent_information_pairs": sum(row.get("relation") == "equivalent-information" for row in relations),
               "complete_body_triage_pairs": sum(row.get("coverage") == "complete-pair-triage" for row in relations),
               "grounded_comparison_pairs": sum(row.get("coverage") == "complete-pair" and bool(row.get("left_evidence")) and bool(row.get("right_evidence")) for row in relations),
               "complete": complete, **counts}
    return "\n".join(lines).encode(), summary


def render_related_report(writer, result, *, destination):
    """Publish one fixed project report; return only path, enum status and counts.

    Call with the supervisor's result directly, never with source-selected output
    paths or unverified model replies. Authentication of active metadata and a
    generation check under the archive write lock prevent stale document links.
    """
    project = writer.documents.path.parent
    desired = project / "docs" / "related-documents.md"
    if Path(destination).absolute() != desired:
        raise PipelineError("invalid-related-report-destination")
    records = _metadata(writer, result.get("generation_id"))
    data, counts = _render(records, result)
    root = open_directory(project)
    directory = None
    temporary = "related-report-" + new_id() + ".tmp"
    try:
        directory = child_dir(root, "docs", create=True)
        with use_metadata(writer.metadata_store), writer.state.writer_lock():
            writer._validate_roots()
            _, current = writer._reconcile_locked()
            if not current or current["generation_id"] != result["generation_id"]:
                raise PipelineError("stale-related-report-generation")
            write_exclusive(directory, temporary, data, immutable=False)
            replace_fixed(directory, temporary, desired.name)
    finally:
        if directory is not None:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
            os.close(directory)
        os.close(root)
    return {"status": "related-report-written", "paths": [str(desired)], "generation_id": result["generation_id"], **counts}
