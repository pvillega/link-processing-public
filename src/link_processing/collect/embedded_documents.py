"""Inert PDF and PPTX text extraction, used only by the isolated binary worker."""
from io import BytesIO
import re
from zipfile import ZipFile
from xml.etree import ElementTree as ET

MAX_BYTES = 64 * 1024 * 1024


def extract_document(data, content_type):
    if len(data) > MAX_BYTES:
        raise ValueError("embedded-document-byte-limit")
    pages = []
    if content_type == "application/pdf":
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted or not 0 < len(reader.pages) <= 1000:
            raise ValueError("unsupported-pdf")
        for page in reader.pages:
            pages.append(page.extract_text(extraction_mode="plain") or "")
    elif content_type == "application/vnd.openxmlformats-officedocument.presentationml.presentation":
        with ZipFile(BytesIO(data)) as archive:
            info = archive.infolist()
            if len(info) > 10000 or sum(item.file_size for item in info) > MAX_BYTES:
                raise ValueError("presentation-expansion-limit")
            if len({item.filename for item in info}) != len(info):
                raise ValueError("ambiguous-presentation")
            def xml(name):
                raw = archive.read(name)
                if b"\x00" in raw: raise ValueError("unsupported-presentation-encoding")
                if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                    raise ValueError("unsafe-presentation-xml")
                return ET.fromstring(raw)
            # Presentation relationships establish slide order; filenames do not.
            rels = xml("ppt/_rels/presentation.xml.rels")
            targets = {item.attrib["Id"]: item.attrib.get("Target", "") for item in rels
                       if item.attrib.get("TargetMode") != "External"}
            root = xml("ppt/presentation.xml")
            ns = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
                  "a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
            for slide in root.findall("p:sldIdLst/p:sldId", ns):
                target = targets.get(slide.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"), "")
                if not re.fullmatch(r"slides/slide[0-9]+\.xml", target):
                    raise ValueError("invalid-slide-relationship")
                slide_root = xml("ppt/" + target)
                paragraphs = []
                for paragraph in slide_root.findall(".//a:p", ns):
                    lines=[]
                    for node in paragraph.iter():
                        if node.tag == "{"+ns["a"]+"}t": lines.append(node.text or "")
                        elif node.tag == "{"+ns["a"]+"}br": lines.append("\n")
                    paragraphs.append("".join(lines))
                pages.append("\n".join(paragraphs))
                if len(pages) > 1000:
                    raise ValueError("presentation-slide-limit")
    else:
        raise ValueError("unsupported-embedded-document")
    if not pages: raise ValueError("empty-embedded-document")
    if sum(len(page.encode()) for page in pages) > 16 * 1024 * 1024:
        raise ValueError("embedded-text-limit")
    return {"format": "pdf" if content_type == "application/pdf" else "pptx",
            "pages": pages, "text_available": any(page.strip() for page in pages),
            "limitation": "layout-reading-order-unverified" if any(page.strip() for page in pages) else "embedded-text-unavailable"}
