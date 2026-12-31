from copy import deepcopy
from itertools import combinations

import pytest
import test_pipeline as fixtures

from link_processing.contracts import PipelineError, canonical_json, sha256_bytes
from link_processing.operations.related_report import _excerpts, _metadata, _render, _text, render_related_report
from test_pipeline import A, B, RootInput


@pytest.fixture
def archive():
    value = fixtures.PipelineTests()
    value.setUp()
    value.collector.pages[A] = {"body": "Earlier integration behavior.\nPrivate synthetic source text.\n"}
    value.collector.pages[B] = {"body": "Later integration behavior replaces previous behavior.\nPrivate synthetic source text.\n"}
    value.pipeline.ingest((RootInput("a", A, intent="content"), RootInput("b", B, intent="content")))
    yield value
    value.tearDown()


def result_for(archive, relation="left-obsolete", reasons=None):
    graph = archive.graph()
    identifiers = sorted(graph["content"])
    results = [{"document_id": identifier, "representation": "content", "status": "classified",
                "topics": ["software-testing", "software-tdd"], "confidence": "high", "coverage": "complete"} for identifier in identifiers]
    relations = [{"pair_id": sha256_bytes(canonical_json([left, right]))[:32], "left": left, "right": right,
                  "status": "compared", "relation": relation, "confidence": "high", "coverage": "complete-pair",
                  "related_topics": ["software-testing"], "reason_codes": reasons or ["explicit-replacement"]}
                 for left, right in combinations(identifiers, 2)]
    records = _metadata(archive.pipeline.writer, graph["generation_id"])
    for row in relations:
        for side in ("left", "right"):
            block_id, text = next(iter(records[row[side]]["evidence_blocks"].items()))
            quote = "integration behavior"
            start = text.index(quote)
            row[side + "_evidence"] = [{"block_id": block_id, "start": start, "end": start + len(quote), "quote_sha256": sha256_bytes(quote.encode())}]
    return {"status": "archive-related-audit", "generation_id": graph["generation_id"], "results": results,
            "groups": {topic: identifiers for topic in ("software-tdd", "software-testing")}, "relations": relations,
            "topic_total": len(results), "topic_pending": 0, "topic_unresolved": 0, "topics_complete": True,
            "pair_total": len(relations), "pair_pending": 0, "pair_unresolved": 0,
            "candidate_scope": "all-pairs-sharing-specific-topic"}


def focused_result_for(archive):
    from link_processing.operations.related_candidates import candidate_policy, select_candidates

    result = result_for(archive)
    records = _metadata(archive.pipeline.writer, result["generation_id"])
    documents = {key: {"capsule": records[key]["capsule"], "representation": row["representation"], "topics": row["topics"]}
                 for row in result["results"] for key in [row["document_id"]]}
    broad = {row["pair_id"]: (row["left"], row["right"]) for row in result["relations"]}
    selected = select_candidates(documents, broad)
    result.update(comparison_scope="closest", candidate_scope="closest-content-and-version-candidates",
                  candidate_pairs={key: list(pair) for key, pair in selected.items()}, candidate_policy_sha256=candidate_policy(),
                  broad_pair_total=len(broad), pair_unchecked=len(set(broad) - set(selected)), outside_topic_pair_total=len(set(selected) - set(broad)))
    return result


def test_report_has_many_to_many_groups_and_specific_obsolescence_without_source_bodies(archive):
    result = result_for(archive)
    destination = archive.project / "docs" / "related-documents.md"
    report = render_related_report(archive.pipeline.writer, result, destination=destination)
    text = destination.read_text()
    assert report["complete"] and report["groups"] == 2 and report["obsolete_documents"] == 1
    assert report["partially_outdated_documents"] == 0
    assert "**OBSOLETE relative to**" in text
    assert "published: unknown" in text
    assert "Private synthetic" not in text
    assert "“integration behavior”" in text
    assert "[Fixture source]" in text
    assert "2 saved items; 1 confirmed related pairs on this subject" in text
    assert "2 saved items; 0 confirmed related pairs on this subject" in text
    assert text.count("### Software") == 2
    assert "[Subject index](#subject-index)" in text
    assert "[Obsolete and partially outdated information](#obsolete-and-partially-outdated-information)" in text
    assert "| [Software Testing](#software-testing) | 2 | 1 |" in text
    assert "| [Software TDD](#software-tdd) | 2 | 0 |" in text
    assert "title" not in report and "body" not in report
    assert archive.graph()["generation_id"] == result["generation_id"]
    # Idempotent, byte-stable rerender.
    render_related_report(archive.pipeline.writer, result, destination=destination)
    assert destination.read_text() == text


@pytest.mark.parametrize("relation,reasons,obsolete,partial", [
    ("left-subsumed", ["subset-of-content"], 0, 0),
    ("right-partially-outdated", ["partial-version-change"], 0, 1),
    ("equivalent-information", ["same-claims"], 0, 0),
])
def test_partial_changes_and_redundancy_do_not_mark_whole_document_obsolete(archive, relation, reasons, obsolete, partial):
    result = result_for(archive, relation, reasons)
    destination = archive.project / "docs" / "related-documents.md"
    report = render_related_report(archive.pipeline.writer, result, destination=destination)
    assert report["obsolete_documents"] == obsolete
    assert report["partially_outdated_documents"] == partial
    assert ("**PARTIALLY OUTDATED**" in destination.read_text()) == bool(partial)


def test_incomplete_report_makes_pending_coverage_explicit(archive):
    result = result_for(archive)
    result.update(relations=[], pair_pending=1)
    destination = archive.project / "docs" / "related-documents.md"
    report = render_related_report(archive.pipeline.writer, result, destination=destination)
    assert not report["complete"]
    assert "PARTIAL AUDIT" in destination.read_text()
    assert "1 pending" in destination.read_text()


def test_repeated_pairs_mark_subject_members_and_return_source_free_subject_counts(archive):
    result = result_for(archive, 'partial-overlap', ['repeated-explanation'])
    body, summary = _render(_metadata(archive.pipeline.writer, result['generation_id']), result)
    text = body.decode()
    subject_section = text.split('## Subject groups')[1].split('## Obsolete')[0]
    assert subject_section.count('**Repeated information:**') == 4
    assert summary['documents_with_repeated_information'] == 2
    assert summary['repeated_relation_counts'] == {'partial-overlap': 1}
    assert summary['repeated_subject_counts'] == {'software-testing': 1}


def test_uncertainty_reason_combinations_are_not_processing_errors(archive):
    result = result_for(archive, 'uncertain', ['insufficient-evidence', 'shared-concepts'])
    body, summary = _render(_metadata(archive.pipeline.writer, result['generation_id']), result)
    assert summary['uncertain_reason_combinations'] == {'insufficient-evidence + shared-concepts': 1}
    assert summary['uncertain_reason_counts'] == {'insufficient-evidence': 1, 'shared-concepts': 1}
    assert summary['unresolved_pairs'] == []
    assert b'Saved evidence is insufficient; Shared concepts | 1 |' in body


def test_unresolved_pairs_are_linked_and_preserve_bounded_diagnostics(archive):
    result = result_for(archive)
    row = result['relations'][0]
    row.update(status='unresolved', code='invalid-review', diagnostic={'reason': 'review-value-invalid', 'source_text': 'never expose'})
    result['pair_unresolved'] = 1
    body, summary = _render(_metadata(archive.pipeline.writer, result['generation_id']), result)
    assert len(summary['unresolved_pairs']) == 1
    assert summary['unresolved_diagnostic_reasons'] == {'review-value-invalid': 1}
    assert not summary['complete']
    section = body.decode().split('## Unresolved comparisons')[1]
    assert '[Fixture source]' in section and 'invalid-review' in section
    assert b'never expose' not in body


def test_focused_report_preserves_subject_groups_and_states_actual_comparison_scope(archive):
    result = focused_result_for(archive)
    destination = archive.project / "docs" / "related-documents.md"
    summary = render_related_report(archive.pipeline.writer, result, destination=destination)
    text = destination.read_text()
    assert summary["comparison_scope"] == "closest" and summary["complete"]
    assert summary["groups"] == 2 and summary["broad_pair_total"] == summary["pair_total"] == 1
    assert summary["pair_unchecked"] == summary["outside_topic_pair_total"] == 0
    assert "Focused audit complete for selected candidate pairs" in text
    assert "Absence of a finding does not establish absence of overlap" in text
    assert "Audit complete for the saved archive" not in text


@pytest.mark.parametrize("field", ["candidate_pairs", "candidate_policy_sha256", "pair_unchecked"])
def test_focused_report_independently_checks_selection_and_coverage(archive, field):
    result = focused_result_for(archive)
    result[field] = {} if field == "candidate_pairs" else "forged" if field == "candidate_policy_sha256" else 100
    with pytest.raises(PipelineError, match="invalid-related-report-candidate"):
        render_related_report(archive.pipeline.writer, result, destination=archive.project / "docs" / "related-documents.md")


def test_focused_report_counts_unselected_broad_pairs_as_unchecked(archive, monkeypatch):
    from link_processing.operations import related_candidates

    result = focused_result_for(archive)
    result.update(candidate_pairs={}, relations=[], pair_total=0, pair_pending=0, pair_unchecked=1)
    monkeypatch.setattr(related_candidates, "select_candidates", lambda documents, broad_pairs: {})
    destination = archive.project / "docs" / "related-documents.md"
    summary = render_related_report(archive.pipeline.writer, result, destination=destination)
    assert summary["complete"] and summary["pair_total"] == 0 and summary["pair_unchecked"] == 1
    assert summary["groups"] == 2
    assert "Other same-subject pairs remain unchecked" in destination.read_text()


@pytest.mark.parametrize("scope", ["closest", "all"])
def test_version_family_candidates_outside_topics_do_not_reduce_unchecked_count(archive, monkeypatch, scope):
    from link_processing.operations import related_candidates

    result = focused_result_for(archive)
    result["results"][1]["topics"] = ["python"]
    result["groups"] = {}
    result["relations"][0]["related_topics"] = []
    result.update(broad_pair_total=0, pair_unchecked=0, outside_topic_pair_total=1, comparison_scope=scope,
                  candidate_scope="closest-content-and-version-candidates" if scope == "closest" else "all-pairs-sharing-specific-topic")
    selected = {key: tuple(pair) for key, pair in result["candidate_pairs"].items()}
    monkeypatch.setattr(related_candidates, "select_candidates", lambda documents, broad_pairs: selected)
    summary = render_related_report(archive.pipeline.writer, result, destination=archive.project / "docs" / "related-documents.md")
    assert summary["pair_total"] == summary["outside_topic_pair_total"] == 1
    assert summary["broad_pair_total"] == summary["pair_unchecked"] == 0


def test_full_body_triage_is_accepted_only_for_complementary_or_distinct_pairs(archive):
    result = result_for(archive, "complementary", ["different-angle"])
    row = result["relations"][0]
    row.update(coverage="complete-pair-triage", left_evidence=[], right_evidence=[])
    destination = archive.project / "docs" / "related-documents.md"
    summary = render_related_report(archive.pipeline.writer, result, destination=destination)
    assert summary["complete_body_triage_pairs"] == 1
    assert summary["grounded_comparison_pairs"] == 0
    assert "complete-body triage without saved quote evidence" in destination.read_text()
    row.update(relation="left-obsolete", reason_codes=["explicit-replacement"])
    with pytest.raises(PipelineError, match="invalid-related-report-triage-claim"):
        render_related_report(archive.pipeline.writer, result, destination=destination)


def test_partial_change_alone_cannot_mark_a_whole_document_obsolete(archive):
    result = result_for(archive, "left-obsolete", ["partial-version-change"])
    original = deepcopy(result)
    destination = archive.project / "docs" / "related-documents.md"
    summary = render_related_report(archive.pipeline.writer, result, destination=destination)
    text = destination.read_text()
    assert summary["complete"] and summary["whole_obsolescence_downgraded_pairs"] == 1
    assert summary["obsolete_documents"] == summary["partially_outdated_documents"] == 0
    assert "**OBSOLETE relative to**" not in text
    assert "Uncertain; no obsolescence determination" in text
    assert "Saved evidence is insufficient" in text
    assert "1 whole-document obsolescence claims were conservatively downgraded" in text
    assert result == original  # Cached outcomes retain their original authenticated values.


def test_inert_quoted_evidence_preserves_apostrophes_quotes_and_word_boundaries():
    from markdown_it import MarkdownIt

    quote = "Author's \"guide\"\nkeeps [words] & <script>\u200b."
    evidence = [{"block_id": "saved", "start": 0, "end": len(quote), "quote_sha256": sha256_bytes(quote.encode())}]
    rendered = _excerpts({"evidence_blocks": {"saved": quote}}, evidence)
    html = MarkdownIt().renderInline(rendered)
    assert "Author's" in html and '&quot;guide&quot; keeps [words]' in html
    assert "&amp; &lt;script&gt;." in html
    assert "x27" not in html and "<script>" not in html and "\u200b" not in html
    assert _text("title's \"quote\"") == "title's \"quote\""


@pytest.mark.parametrize("mutation", ["coverage", "low-confidence", "no-change-evidence", "unknown-reason", "unknown-group", "unknown-document"])
def test_report_rejects_inconsistent_or_unsupported_claims(archive, mutation):
    result = result_for(archive)
    if mutation == "coverage":
        result["pair_pending"] = 9
    elif mutation == "low-confidence":
        result["relations"][0]["confidence"] = "low"
    elif mutation == "no-change-evidence":
        result["relations"][0]["reason_codes"] = ["same-claims"]
    elif mutation == "unknown-reason":
        result["relations"][0]["reason_codes"] = ["hostile model prose"]
    elif mutation == "unknown-group":
        result["groups"]["hostile model prose"] = result["groups"]["software-tdd"]
    else:
        result["results"][0]["document_id"] = "unallocated"
    with pytest.raises(PipelineError):
        render_related_report(archive.pipeline.writer, result, destination=archive.project / "docs" / "related-documents.md")


def test_report_rejects_stale_generation_and_arbitrary_destinations(archive):
    result = result_for(archive)
    destination = archive.project / "docs" / "related-documents.md"
    stale = deepcopy(result)
    stale["generation_id"] = "stale"
    with pytest.raises(PipelineError, match="stale-related-report-generation"):
        render_related_report(archive.pipeline.writer, stale, destination=destination)
    with pytest.raises(PipelineError, match="invalid-related-report-destination"):
        render_related_report(archive.pipeline.writer, result, destination=archive.project / "documents" / "report.md")


def test_report_refuses_ungrounded_evidence(archive):
    result = result_for(archive)
    result["relations"][0]["left_evidence"][0]["quote_sha256"] = "0" * 64
    with pytest.raises(PipelineError, match="invalid-related-report-evidence"):
        render_related_report(archive.pipeline.writer, result, destination=archive.project / "docs" / "related-documents.md")


def test_report_never_follows_output_symlink(archive, tmp_path):
    result = result_for(archive)
    directory = archive.project / "docs"
    directory.mkdir()
    destination = directory / "related-documents.md"
    target = tmp_path / "untouched"
    target.write_text("original")
    destination.symlink_to(target)
    with pytest.raises(PipelineError, match="unsafe-fixed-projection"):
        render_related_report(archive.pipeline.writer, result, destination=destination)
    assert target.read_text() == "original"
    assert not list(directory.glob("related-report-*.tmp"))


def test_report_pointer_labels_support_subjects_only():
    records = {
        "a": {"fields": {"title": "Saved [tool] | <script>", "source_url": A}, "paths": ["documents/links-to-review.md"], "representation": "interest"},
        "b": {"fields": {"title": "Guide", "source_url": B}, "paths": ["documents/id/guide.md"], "representation": "content"},
    }
    pair_id = sha256_bytes(canonical_json(["a", "b"]))[:32]
    result = {"status": "archive-related-audit", "generation_id": "synthetic", "candidate_scope": "all-pairs-sharing-specific-topic",
              "results": [{"document_id": key, "representation": record["representation"], "status": "classified", "topics": ["developer-tools"],
                           "confidence": "high", "coverage": "saved-pointer-only" if key == "a" else "complete"} for key, record in records.items()],
              "groups": {"developer-tools": ["a", "b"]}, "relations": [{"pair_id": pair_id, "left": "a", "right": "b", "status": "compared", "relation": "uncertain",
                           "confidence": "high", "coverage": "complete-pair", "reason_codes": ["pointer-evidence-only"], "related_topics": []}],
              "topic_total": 2, "topic_pending": 0, "topic_unresolved": 0, "topics_complete": True, "pair_total": 1, "pair_pending": 0, "pair_unresolved": 0}
    data, counts = _render(records, result)
    assert b"saved pointer only" in data and counts["obsolete_documents"] == 0
    assert b"\\[tool\\] \\| &lt;script&gt;" in data
    result["relations"][0].update(relation="left-obsolete", reason_codes=["explicit-replacement"])
    with pytest.raises(PipelineError, match="invalid-related-report-pointer-claim"):
        _render(records, result)
