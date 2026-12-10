from unittest.mock import Mock
from zipfile import ZIP_STORED, ZipFile

import pytest

from zotpilot.engine import DocumentChunker, DocumentExtractor, DocumentRef


def make_epub(path):
    with ZipFile(path, "w") as book:
        book.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        book.writestr("META-INF/container.xml", '''<?xml version="1.0"?>
            <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
            <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/>
            </rootfiles></container>''')
        book.writestr("content.opf", '''<?xml version="1.0"?>
            <package version="2.0" xmlns="http://www.idpf.org/2007/opf" unique-identifier="id">
            <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
            <dc:title>Test Book</dc:title><dc:identifier id="id">test</dc:identifier>
            <dc:language>en</dc:language></metadata><manifest>
            <item id="body" href="body.xhtml" media-type="application/xhtml+xml"/>
            </manifest><spine><itemref idref="body"/></spine></package>''')
        book.writestr("body.xhtml", '''<html xmlns="http://www.w3.org/1999/xhtml"><head>
            <title>Test</title></head><body><h1>Introduction</h1>
            <p>Useful scientific results from the synthetic EPUB book.</p></body></html>''')


def test_epub_body_and_upstream_chunk_mapping(tmp_path):
    path = tmp_path / "book.epub"
    make_epub(path)
    doc = DocumentRef("BOOK", content_type="application/epub+zip", path=path, exists=True)
    extracted = DocumentExtractor().extract(doc)
    assert "Useful scientific results" in extracted.full_markdown
    assert extracted.pages and extracted.stats["text_pages"] > 0
    assert extracted.tables == extracted.figures == []
    records = DocumentChunker().chunk(doc, extracted)
    assert records[0].doc_id == "BOOK" and records[0].section == "introduction"
    assert records[0].page_num == 1 and "char_end" in records[0].metadata


def test_pdf_passes_all_options_to_upstream(tmp_path, monkeypatch):
    path = tmp_path / "file.pdf"
    path.touch()
    doc = DocumentRef("PDF", content_type="application/pdf", path=path, exists=True)
    upstream = Mock(return_value=object())
    monkeypatch.setattr("zotpilot.pdf.extractor.extract_document", upstream)
    options = {"write_images": True, "images_dir": tmp_path, "ocr_language": "chi_sim", "vision_api": None}
    assert DocumentExtractor(**options).extract(doc) is upstream.return_value
    upstream.assert_called_once_with(path, **options)


def test_missing_and_unsupported_extract_fail_explicitly(tmp_path):
    with pytest.raises(FileNotFoundError):
        DocumentExtractor().extract(DocumentRef("MISSING"))
    with pytest.raises(ValueError, match="Unsupported"):
        DocumentExtractor().extract(DocumentRef("HTML", path=tmp_path, exists=True, content_type="text/html"))
