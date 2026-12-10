from pathlib import Path
from unittest.mock import Mock

import pytest

from zotpilot.config import _config_hash
from zotpilot.engine import DocumentChunker, DocumentRef, QueryEngine, VectorIndex
from zotpilot.engine.store import ConfigDriftError
from zotpilot.models import ExtractedFigure, ExtractedFormula, ExtractedTable

from .test_pipeline_safety import extraction


def test_upstream_schema_all_chunk_types_replace_and_search(tmp_path, config, embedder):
    doc = DocumentRef("PAPER", title="A paper", year=2020)
    extracted = extraction()
    extracted.tables = [ExtractedTable(1, 0, (0, 0, 10, 10), ["Value"], [["42"]], "Table 1")]
    extracted.figures = [ExtractedFigure(1, 0, (0, 0, 10, 10), "Figure 1")]
    extracted.formulas = [ExtractedFormula(1, 0, (0, 0, 10, 10), "x=1")]
    records = DocumentChunker().chunk(doc, extracted)
    with VectorIndex(config.chroma_db_path, embedder, config=config) as store:
        store.replace_document(doc, records, extracted, "hash")
        assert store.count() == 4 and store.doc_ids() == {"PAPER"}
        metadata = store.get_document_meta("PAPER")
        assert metadata["doc_title"] == "A paper" and metadata["pdf_hash"] == "hash"
        assert store._backend.collection.name == "chunks"
        assert store._backend.collection.metadata["embedding_dimensions"] == 4
        assert {r.metadata["chunk_type"] for r in store.search("scientific", top_k=4)} == {
            "text", "table", "figure", "formula"}
        assert QueryEngine(store).search("scientific", 1)[0].doc_id == "PAPER"
        assert QueryEngine(store).get_passage_context("PAPER", 0)
        store.replace_document(doc, records, extraction(), "new-hash")
        assert store.count() == 1
        assert (config.chroma_db_path / "config_hash.txt").read_text() == _config_hash(config)


def test_read_snapshot_never_mutates_original_and_cleans_up(tmp_path, config, embedder):
    doc = DocumentRef("PAPER")
    extracted = extraction()
    records = DocumentChunker().chunk(doc, extracted)
    with VectorIndex(config.chroma_db_path, embedder, config=config) as writable:
        writable.replace_document(doc, records, extracted, "hash")
    before = {str(p.relative_to(config.chroma_db_path)): (p.read_bytes(), p.stat().st_mtime_ns)
              for p in config.chroma_db_path.rglob("*") if p.is_file()}
    with VectorIndex(config.chroma_db_path, embedder, config=config, read_only=True) as store:
        assert store.doc_ids() == {"PAPER"} and store.count() == 1
        assert store.search("results")
        temporary = Path(store._temp.name)
        assert store._backend.db_path != config.chroma_db_path
        with pytest.raises(PermissionError):
            store.delete_documents({"PAPER"})
    assert not temporary.exists()
    after = {str(p.relative_to(config.chroma_db_path)): (p.read_bytes(), p.stat().st_mtime_ns)
             for p in config.chroma_db_path.rglob("*") if p.is_file()}
    assert before == after


def test_hash_drift_blocks_deletion_and_force_cannot_bypass(tmp_path, config, embedder):
    config.chroma_db_path.mkdir()
    (config.chroma_db_path / "config_hash.txt").write_text("other-model")
    with VectorIndex(config.chroma_db_path, embedder, config=config) as store:
        with pytest.raises(ConfigDriftError):
            store.delete_documents({"X"})
        assert not (config.chroma_db_path / "chroma.sqlite3").exists()


def test_unknown_hash_nonempty_index_blocks_writes(tmp_path, config):
    backend = Mock()
    backend.count.return_value = 1
    with VectorIndex(config.chroma_db_path, config=config, backend=backend) as store:
        with pytest.raises(ConfigDriftError, match="no config_hash"):
            store.delete_documents({"X"})
        backend.delete_document.assert_not_called()


def test_query_validation(tmp_path):
    query = QueryEngine(Mock())
    with pytest.raises(ValueError):
        query.search(" ")
    with pytest.raises(ValueError):
        query.search("x", 0)
    with pytest.raises(ValueError):
        query.get_passage_context("X", 0, 6)


def test_stored_text_sanitizes_lone_surrogate(tmp_path, config, embedder):
    doc = DocumentRef("SURR", title="Surrogate")
    extracted = extraction("Introduction \ud800 broken text")
    records = DocumentChunker().chunk(doc, extracted)
    with VectorIndex(config.chroma_db_path, embedder, config=config) as store:
        store.replace_document(doc, records, extracted, "hash")
        stored = store._backend.collection.get(where={"doc_id": "SURR"}, include=["documents"])
    assert stored["documents"] and all("\ud800" not in text for text in stored["documents"])


def test_interrupted_multibatch_replace_stays_pending(tmp_path, embedder):
    class Collection:
        def get(self, **kwargs):
            return {"ids": []}

        def upsert(self, **kwargs):
            raise RuntimeError("second batch failed")

    class Backend:
        collection = Collection()
        client = Mock()
        client.get_max_batch_size.return_value = 1

        def get_document_meta(self, doc_id):
            return {"doc_id": doc_id, "pdf_hash": "new-hash"}

        def clear_query_cache(self):
            pass

    backend = Backend()
    doc = DocumentRef("DOC", title="Doc")
    records = DocumentChunker(chunk_size=10, overlap=1).chunk(doc, extraction())
    assert len(records) > 1
    store = VectorIndex(tmp_path / "index", embedder, backend=backend)
    with pytest.raises(RuntimeError, match="second batch failed"):
        store.replace_document(doc, records, extraction(), "new-hash")
    assert store.get_document_meta("DOC")["pdf_hash"] == "__pending__"
