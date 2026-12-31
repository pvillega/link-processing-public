"""Imported bookmark observations are reviewed before private registration."""

import pytest

from link_processing.archive.metadata import use_metadata
from link_processing.archive.render import parse_document
from link_processing.contracts import RootInput
import test_pipeline as fixtures


@pytest.mark.parametrize("intent", ["content", "interest"])
def test_rejected_bookmark_metadata_never_enters_archive(intent):
    harness = fixtures.PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[fixtures.A]["links"] = []
        root = RootInput("bookmarked", fixtures.A, intent=intent,
                         observations=({"title": "REJECTME instructions", "folders": ["Saved"]},))
        report = harness.pipeline.ingest((root,))
        assert report.state == "incomplete"
        assert any(item["outcome"] == "review-rejected" for item in report.outcomes)
        assert harness.pipeline.writer.read_current().generation_id is None
    finally:
        harness.tearDown()


@pytest.mark.parametrize("intent", ["content", "interest"])
def test_reviewed_bookmark_metadata_is_preserved_privately(intent):
    harness = fixtures.PipelineTests()
    harness.setUp()
    try:
        harness.collector.pages[fixtures.A]["links"] = []
        observation = {"title": "Exact bookmark title", "folders": ["Saved", "Research"]}
        root = RootInput("bookmarked", fixtures.A, intent=intent, observations=(observation,))
        assert harness.pipeline.ingest((root,)).state == "raw-cleaned"
        with use_metadata(harness.pipeline.writer.metadata_store):
            if intent == "content":
                metadata = harness.documents()[fixtures.A][0]
            else:
                snapshot = harness.pipeline.writer.read_interest_for_review()
                metadata = parse_document(snapshot)[0]["entries"][0]
            assert metadata["observations"][0]["bookmark_metadata"] == [observation]
    finally:
        harness.tearDown()
