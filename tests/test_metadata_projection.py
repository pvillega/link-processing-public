"""Synthetic human metadata and hostile YAML, never archive source content."""
import pytest

from link_processing.archive.metadata_projection import dump_human_yaml, parse_human_yaml, project_metadata
from link_processing.archive.metadata import use_metadata
from link_processing.archive.render import parse_document, render_document
from link_processing.contracts import PipelineError


def test_flat_human_metadata_omits_operational_fields():
    fields = project_metadata({"title": "Synthetic title", "source_url": "https://example.org/article",
        "kind": "article", "captured_at": "2026-10-14T10:00:00Z", "tags": ["Machine Learning", "machine-learning", "AI Systems"],
        "source_metadata": {"authors": ["Example Author"], "published_at": "2026-10-01"},
        "document_id": "private-id", "safety": {"status": "reviewed"},
        "reference_urls": ["https://example.org/reference"], "capture_limitations": ["partial-source"]})
    assert len(fields.pop("archive_revision")) == 64
    assert fields == {"title": "Synthetic title", "source_url": "https://example.org/article",
        "authors": ["Example Author"], "published": "2026-10-01", "processed": "2026-10-14T10:00:00Z",
        "type": "article", "tags": ["machine-learning", "ai-systems"],
        "limitations": ["partial-source"], "references": ["https://example.org/reference"]}
    encoded = dump_human_yaml(fields)
    assert "tags:\n  - " in encoded
    assert parse_human_yaml(encoded.encode()) == fields


def test_unknown_publication_is_absent_and_never_capture_time():
    fields = project_metadata({"kind": "article", "captured_at": "2026-10-14T10:00:00Z",
                               "source_metadata": {"published_at": "Yesterday"}})
    assert "published" not in fields
    assert fields["processed"] == "2026-10-14T10:00:00Z"


def test_only_primary_social_author_is_projected():
    fields = project_metadata({"source_url": "https://example.org/root", "source_metadata": {"source_items": [
        {"author": "Root Author", "source_url": "https://example.org/root"},
        {"author": "Quoted Author", "source_url": "https://example.org/quote"}]}})
    assert fields["authors"] == ["Root Author"]


@pytest.mark.parametrize("raw", [
    b'title: one\ntitle: two', b'title: &a text\ntype: *a', b'title: !!str text',
    b'title: {nested: value}', b'tags: text', b'title: [text]', b'private_id: hidden',
    b'part: -1', b'tags: [[nested]]', b'title: text\n---\ntitle: extra',
])
def test_strict_yaml_rejects_unsupported_constructs(raw):
    with pytest.raises(PipelineError, match="invalid-frontmatter"):
        parse_human_yaml(raw)


def test_yaml_quoted_values_cannot_inject_keys_or_tags():
    fields = {"title": 'Synthetic\n---\nprivate: !unsafe "text"', "type": "article", "tags": []}
    encoded = dump_human_yaml(fields)
    assert parse_human_yaml(encoded.encode()) == fields


def test_native_yaml_requires_private_envelope():
    unregistered = (b'---\ntitle: Synthetic\ntype: article\ntags: []\n'
                    b'archive_revision: deadbeef\n---\n\nExact body.')
    with pytest.raises(PipelineError, match="missing-private-metadata"):
        parse_document(unregistered)

    class MissingStore:
        def get(self, data):
            return None

    with use_metadata(MissingStore()):
        with pytest.raises(PipelineError, match="missing-private-metadata"):
            parse_document(unregistered)


def test_standalone_renderer_can_parse_its_exact_new_bytes():
    original = {"schema_version": 2, "title": "Synthetic", "kind": "article", "document_id": "synthetic-id"}
    data = render_document(original, "Exact body.")
    assert parse_document(data) == (original, "Exact body.")

    class MissingStore:
        def get(self, data):
            return None

    # A standalone cache entry cannot substitute for an installed envelope.
    with use_metadata(MissingStore()):
        with pytest.raises(PipelineError, match="missing-private-metadata"):
            parse_document(data)
