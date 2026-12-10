"""EPUB spine order, reflow, and indexing lifetime regressions."""
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pymupdf
import pytest

from zotpilot.epub import epub_to_pdf
from zotpilot.indexer import Indexer
from zotpilot.models import ZoteroItem


@pytest.fixture
def epub_book(tmp_path):
    path = tmp_path / "book.epub"
    with zipfile.ZipFile(path, "w") as book:
        book.writestr("mimetype", "application/epub+zip")
        book.writestr("META-INF/container.xml", '''<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
            <rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>''')
        book.writestr("OPS/book.opf", '''<package xmlns="http://www.idpf.org/2007/opf">
            <manifest><item id="second" href="second.xhtml" media-type="application/xhtml+xml"/>
            <item id="first" href="first.xhtml" media-type="application/xhtml+xml"/></manifest>
            <spine><itemref idref="first"/><itemref idref="second"/></spine></package>''')
        for name, text in [
            ("first", "First chapter body&nbsp;with entity"),
            ("second", "Second chapter body"),
        ]:
            book.writestr(f"OPS/{name}.xhtml", f'''<html xmlns="http://www.w3.org/1999/xhtml">
                <head><title>Book</title></head><body><p>{text}</p></body></html>''')
    return path


@pytest.mark.parametrize("explicit_path", [True, False])
def test_epub_conversion_contains_body_in_spine_order(epub_book, tmp_path, explicit_path):
    output = epub_to_pdf(epub_book, tmp_path / "result.pdf" if explicit_path else None)
    try:
        with pymupdf.open(output) as doc:
            assert doc.is_pdf
            text = "".join(page.get_text() for page in doc)
        assert text.index("First chapter body") < text.index("Second chapter body")
    finally:
        output.unlink()


@pytest.mark.parametrize("fail", [False, True])
def test_index_document_converts_epub_and_cleans_after_use(epub_book, tmp_path, monkeypatch, fail):
    item = ZoteroItem("EPUB", "Book", "Author", 2026, epub_book, content_type="application/epub+zip")
    indexer = Indexer.__new__(Indexer)
    indexer.config = SimpleNamespace(chroma_db_path=tmp_path / "chroma", ocr_language="eng")
    indexer._vision_api = None
    indexer.journal = None
    extraction = SimpleNamespace(pending_vision=None)
    seen = []

    def extract(path, **kwargs):
        seen.append(path)
        assert path != epub_book
        with pymupdf.open(path) as pdf:
            assert "First chapter body" in pdf[0].get_text()
        if fail:
            raise RuntimeError("extract failed")
        return extraction

    def index(*args):
        assert seen[0].exists()
        assert item.pdf_path == epub_book  # Hashes must track the original source.
        return (1, 0, "", {}, "A")

    monkeypatch.setattr("zotpilot.indexer.extract_document", extract)
    indexer._index_extraction = MagicMock(side_effect=index)
    if fail:
        with pytest.raises(RuntimeError, match="extract failed"):
            indexer._index_document_detailed(item)
    else:
        assert indexer._index_document_detailed(item)[0] == 1
    assert not seen[0].exists()
    assert epub_book.exists()


@pytest.mark.parametrize("fail_indexing", [False, True])
def test_batch_keeps_converted_pdf_until_indexing_and_cleans_on_failure(
    epub_book, tmp_path, monkeypatch, fail_indexing,
):
    item = ZoteroItem("EPUB", "Book", "Author", 2026, epub_book, content_type="application/epub+zip")
    indexer = Indexer.__new__(Indexer)
    indexer.config = SimpleNamespace(
        zotero_data_dir=tmp_path, chroma_db_path=tmp_path, ocr_language="eng",
        formula_ocr_enabled=False, chunk_size=400, chunk_overlap=100,
        embedding_provider="local", embedding_model="test", embedding_dimensions=2,
        dashscope_embedding_endpoint="compatible", vision_enabled=False,
        vision_provider="anthropic", vision_model="", max_pages=0,
    )
    indexer.zotero = MagicMock()
    indexer.zotero.snapshot_verified = True
    indexer.zotero.get_all_items_with_pdfs.return_value = [item]
    indexer.zotero.get_existing_item_keys.return_value = {"EPUB"}
    indexer.store = MagicMock()
    indexer.store.get_indexed_doc_ids.return_value = set()
    indexer._config_hash_path = tmp_path / "config_hash.txt"
    indexer._empty_docs_path = tmp_path / "empty_docs.json"
    indexer._vision_api = None
    indexer.journal = None
    extraction = SimpleNamespace(pages=[1], pending_vision=None)
    seen = []

    def extract(path, **kwargs):
        seen.append(path)
        with pymupdf.open(path) as doc:
            assert "First chapter body" in doc[0].get_text()
        return extraction

    def index(*args):
        assert seen[0].exists()
        if fail_indexing:
            raise RuntimeError("index failed")
        return (1, 0, "", {}, "A")

    monkeypatch.setattr("zotpilot.indexer.extract_document", extract)
    indexer._index_extraction = MagicMock(side_effect=index)
    result = indexer.index_all(max_pages=10)
    assert result["failed" if fail_indexing else "indexed"] == 1
    assert len(seen) == 1
    assert not seen[0].exists()
    assert epub_book.exists()
