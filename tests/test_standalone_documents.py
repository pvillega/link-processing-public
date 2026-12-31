from io import BytesIO
from types import SimpleNamespace

import pytest

from link_processing.cli import SelectedCollector
from link_processing.collect.adapters import AdapterError, ExtractionHandle
from link_processing.collect.embedded import read_worker
from link_processing.collect.egress import FetchResult, ReadGrant
from link_processing.contracts import RootInput, sha256_bytes
from link_processing.pipeline import capture_from_handle
from test_embedded_resources import result
from test_reference_policy import pipeline


SOURCE = "https://example.org/source.pdf"


def pdf_bytes(pages):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

    writer = PdfWriter()
    for words in pages:
        page = writer.add_blank_page(width=600, height=800)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):
            DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        if words:
            stream = DecodedStreamObject()
            stream.set_data(b"BT /F1 12 Tf 50 700 Td (" + words.encode("ascii") + b") Tj ET")
            page[NameObject("/Contents")] = writer._add_object(stream)
    original = BytesIO()
    writer.write(original)
    return original.getvalue()


def collector(tmp_path, pages, *, extraction_fails=False):
    from link_processing.collect.embedded_documents import extract_document

    data = pdf_bytes(pages)
    path = tmp_path / "original.pdf"
    path.write_bytes(data)
    wrapper = {"trust": "untrusted", "inspection": "deferred", "content_type": "application/pdf",
        "extension": "pdf", "sha256": sha256_bytes(data), "size": len(data)}

    class Dispatcher:
        def document_text(self, original, content_type):
            assert original == data
            if extraction_fails:
                raise AdapterError("embedded-document-extraction-failed")
            return result(extract_document(original, content_type))

    def capture(grant):
        assert grant.url == SOURCE
        return ExtractionHandle(result(wrapper),
            FetchResult(path, sha256_bytes(data), len(data), "application/pdf", 200,
                        SOURCE, SOURCE, (SOURCE,), ()), "attachment", "file_type_probe")

    public = SimpleNamespace(capture=capture, dispatcher=Dispatcher(), broker=None)
    return SelectedCollector(public, None, False), data


def test_standalone_pdf_retains_all_pages_original_and_no_reference_traversal(pipeline, tmp_path):
    pipeline.pipeline.collector, original = collector(tmp_path,
        ["Exact first page.", "https://example.org/citation", "Exact final page."])
    report = pipeline.pipeline.ingest((RootInput("pdf", SOURCE, intent="content"),))
    assert report.document_count == 1
    metadata, body = pipeline.documents()[SOURCE]
    assert body.index(b"Exact first page.") < body.index(b"https://example.org/citation") < body.index(b"Exact final page.")
    assert b"Document page 1" in body and b"Document page 3" in body
    assert b"[Original document]" in body
    assert len(pipeline.documents()) == 1
    assert "layout-reading-order-unverified" in metadata["capture_limitations"]
    attachment = metadata["attachments"][0]
    assert "extracted_document" not in attachment
    assert attachment["sha256"] == sha256_bytes(original)
    assert attachment["trust"] == "untrusted"
    saved_originals = list((pipeline.project / "media").rglob("*.pdf"))
    assert len(saved_originals) == 1 and saved_originals[0].read_bytes() == original
    from link_processing.archive.audit import audit_current
    audit = audit_current(pipeline.pipeline.writer)
    assert audit["documents"][0]["document_text"] == {
        "status": "extracted", "format": "pdf", "pages": 3, "text_pages": 3,
        "characters": sum(map(len, ["Exact first page.", "https://example.org/citation", "Exact final page."])),
        "page_text_preserved_in_order": True,
    }


def test_rejected_standalone_pdf_text_cannot_publish_original(pipeline, tmp_path):
    pipeline.pipeline.collector, _ = collector(tmp_path, ["Exact first page.", "REJECTME"])
    pipeline.pipeline.ingest((RootInput("pdf", SOURCE, intent="content"),))
    assert pipeline.pipeline.writer.read_current().graph_manifest is None
    assert not list((pipeline.project / "media").rglob("*.pdf"))


@pytest.mark.parametrize("pages", [[""], ["Original text.", ""]])
def test_textless_pages_have_an_explicit_capture_gap(tmp_path, pages):
    selected, _ = collector(tmp_path, pages)
    handle = selected.capture(ReadGrant(SOURCE))
    capture, _, _ = capture_from_handle(handle, "resource", SOURCE, maximum=1024 * 1024)
    assert "document-pages-without-text" in capture.capture_limitations
    if not any(pages):
        assert "embedded-text-unavailable" in capture.capture_limitations


def test_parser_failure_keeps_original_with_an_explicit_gap(tmp_path):
    selected, original = collector(tmp_path, ["Original words."], extraction_fails=True)
    handle = selected.capture(ReadGrant(SOURCE))
    capture, data, _ = capture_from_handle(handle, "resource", SOURCE, maximum=1024 * 1024)
    assert data == original and capture.body_markdown == ""
    assert capture.capture_limitations == ("embedded-document-extraction-failed",)


def test_standalone_pdf_uses_the_same_extractor_in_browser_mode(tmp_path):
    selected, _ = collector(tmp_path, ["Original words."])
    def no_viewer(grant):
        pytest.fail("Standalone PDFs must use HTTP acquisition, not Chrome's PDF viewer")
    selected.browser = SimpleNamespace(capture=no_viewer)
    selected.use_browser = True
    value = read_worker(selected.capture(ReadGrant(SOURCE)).worker_result)
    assert value["extracted_document"]["pages"] == ["Original words."]
