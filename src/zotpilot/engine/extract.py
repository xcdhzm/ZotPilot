"""PDF delegates to upstream; EPUB uses PyMuPDF's paginated text reader."""
from __future__ import annotations

from zotpilot.models import DocumentExtraction, PageExtraction, SectionSpan
from zotpilot.pdf.section_classifier import categorize_heading

from .types import DocumentRef

# The specification calls this ExtractedDocument; upstream's actual name is DocumentExtraction.
ExtractedDocument = DocumentExtraction


class DocumentExtractor:
    def __init__(self, **pdf_options) -> None:
        self.pdf_options = pdf_options

    def extract(self, doc: DocumentRef) -> DocumentExtraction:
        if not doc.exists or doc.path is None:
            raise FileNotFoundError(f"{doc.doc_id}: {doc.reason or 'missing_file'}")
        if doc.content_type == "application/pdf":
            from zotpilot.pdf.extractor import extract_document

            return extract_document(doc.path, **self.pdf_options)
        if doc.content_type != "application/epub+zip":
            raise ValueError(f"Unsupported content type: {doc.content_type}")
        import pymupdf

        pages, parts, headings = [], [], []
        offset = 0
        with pymupdf.open(doc.path) as epub:
            for number, page in enumerate(epub, 1):
                text = page.get_text()
                pages.append(PageExtraction(number, text, offset))
                local = 0
                for line in text.splitlines(keepends=True):
                    heading = line.strip()
                    if len(heading) < 100:
                        label, _ = categorize_heading(heading)
                        if label:
                            headings.append((offset + local, label, heading))
                    local += len(line)
                parts.append(text)
                offset += len(text) + 1
        full_text = "\n".join(parts)
        sections = [SectionSpan(label, start, headings[i + 1][0] if i + 1 < len(headings) else len(full_text),
                                heading, 1.0)
                    for i, (start, label, heading) in enumerate(headings)]
        text_pages = sum(bool(p.markdown.strip()) for p in pages)
        return DocumentExtraction(
            pages=pages, full_markdown=full_text, sections=sections, tables=[], figures=[],
            stats={"total_pages": len(pages), "text_pages": text_pages, "ocr_pages": 0,
                   "empty_pages": len(pages) - text_pages}, quality_grade="B" if text_pages else "F",
        )
