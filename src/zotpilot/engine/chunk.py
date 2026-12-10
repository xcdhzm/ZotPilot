"""Normalize upstream chunk records without changing its section classifier."""
from zotpilot.models import DocumentExtraction
from zotpilot.pdf.chunker import Chunker

from .types import ChunkRecord, DocumentRef


class DocumentChunker:
    def __init__(self, chunk_size: int = 400, overlap: int = 100) -> None:
        if chunk_size <= 0 or overlap < 0 or overlap >= chunk_size:
            raise ValueError("Require 0 <= overlap < chunk_size")
        self.upstream = Chunker(chunk_size=chunk_size, overlap=overlap)

    def chunk(self, doc: DocumentRef, extraction: DocumentExtraction) -> list[ChunkRecord]:
        chunks = self.upstream.chunk(extraction.full_markdown, extraction.pages, extraction.sections)
        return [ChunkRecord(doc.doc_id, c.chunk_index, c.text, c.section, c.page_num, metadata={
            "char_start": c.char_start, "char_end": c.char_end, "section_confidence": c.section_confidence,
        }) for c in chunks]
