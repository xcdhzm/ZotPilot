"""Upstream Chroma format, read snapshots, and prepared document replacement."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from zotpilot.config import _config_hash
from zotpilot.models import Chunk
from zotpilot.vector_store import VectorStore

from .types import VerifyReport


class ConfigDriftError(RuntimeError):
    """Refuse mixing an unknown or different embedding space into an index."""


_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def _sanitize(value):
    """Replace lone UTF-16 surrogates in text and nested metadata."""
    if isinstance(value, str):
        return _SURROGATE_RE.sub("�", value)
    if isinstance(value, dict):
        return {key: _sanitize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    return value


class _Collector:
    def __init__(self):
        self.rows = {"ids": [], "documents": [], "embeddings": [], "metadatas": []}

    def add(self, **rows):
        for key, values in rows.items():
            self.rows[key].extend(values)


class VectorIndex:
    def __init__(self, db_path: Path, embedder=None, *, config=None, read_only: bool = False,
                 backend=None) -> None:
        self.db_path = Path(db_path).resolve()
        self.embedder = embedder
        self.config = config
        self.read_only = read_only
        self._backend = backend
        self._injected = backend is not None
        self._temp = None
        self._writing = False
        self._state_path = self.db_path / "engine_index_state.json"

    def _load_state(self) -> dict:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_state(self, state: dict) -> None:
        self.db_path.mkdir(parents=True, exist_ok=True)
        temporary = self._state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, self._state_path)

    def _open_read(self):
        if self._backend is not None:
            return self._backend
        if not (self.db_path / "chroma.sqlite3").is_file():
            return None
        self._temp = tempfile.TemporaryDirectory(
            prefix="zotpilot-index-read-", ignore_cleanup_errors=True
        )
        target = Path(self._temp.name) / "chroma"
        try:
            shutil.copytree(self.db_path, target)
            # Include committed SQLite WAL state, without checkpointing the original index.
            src = sqlite3.connect((self.db_path / "chroma.sqlite3").as_uri() + "?mode=ro", uri=True)
            dest = sqlite3.connect(target / "chroma.sqlite3")
            try:
                src.backup(dest)
            finally:
                # sqlite3's context manager commits but does not close; leaving
                # these open blocks TemporaryDirectory.cleanup() on Windows.
                dest.close()
                src.close()
            self._backend = VectorStore(target, self.embedder)
            return self._backend
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._backend is not None and not self._injected:
            # Chroma keeps native handles alive; stop this instance before removing its temp tree.
            client = self._backend.client
            if hasattr(client, "close"):
                client.close()
            else:  # Chroma < 1.5 has no public per-client close.
                client._system.stop()
                client._identifier_to_system.pop(client._identifier, None)
            self._backend = None
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None
        self._writing = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _write_backend(self):
        if self.read_only:
            raise PermissionError("VectorIndex is read-only")
        if not self._writing:
            self.assert_config_current()
            if not self._injected:
                self.close()
                self._backend = VectorStore(self.db_path, self.embedder)
            self._writing = True
        if self.config is not None:
            path = self.db_path / "config_hash.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text(_config_hash(self.config), encoding="utf-8")
        return self._backend

    def assert_config_current(self) -> None:
        if self.config is None:
            return
        path = self.db_path / "config_hash.txt"
        expected = _config_hash(self.config)
        if path.exists():
            if path.read_text(encoding="utf-8").strip() != expected:
                raise ConfigDriftError("Index config hash differs; use a separate matching index (force cannot bypass)")
        elif self.count():
            raise ConfigDriftError("Nonempty index has no config_hash.txt; refusing unknown embedding space")

    def doc_ids(self) -> set[str]:
        store = self._open_read()
        return store.get_indexed_doc_ids() if store else set()

    def count(self) -> int:
        store = self._open_read()
        return store.count() if store else 0

    def get_document_meta(self, doc_id: str) -> dict | None:
        store = self._open_read()
        stored = store.get_document_meta(doc_id) if store else None
        state = self._load_state().get(doc_id)
        if state == "__pending__":
            # A replacement that failed before completion must be retried.
            return {**(stored or {}), "pdf_hash": "__pending__"}
        if state:
            return {**(stored or {}), "pdf_hash": state}
        return stored

    def verify(self, expected_ids, protected_ids=()) -> VerifyReport:
        indexed, expected, protected = self.doc_ids(), set(expected_ids), set(protected_ids)
        return VerifyReport(missing=expected - indexed - protected,
                            orphaned=indexed - expected - protected, protected=indexed & protected)

    def delete_documents(self, ids) -> None:
        ids = set(ids)
        if ids:
            backend = self._write_backend()
            for doc_id in sorted(ids):
                backend.delete_document(doc_id)
            backend.clear_query_cache()

    def replace_document(self, doc, records, extraction, fingerprint: str) -> None:
        # Run upstream serializers and all embedding calls in memory before changing any rows.
        collector = _Collector()
        prepared = VectorStore.__new__(VectorStore)
        prepared.embedder, prepared.collection = self.embedder, collector
        meta = {**doc.metadata, "title": doc.title, "year": doc.year,
                "pdf_hash": fingerprint, "quality_grade": extraction.quality_grade}
        chunks = [Chunk(c.text, c.chunk_index, c.page_num, c.metadata.get("char_start", 0),
                        c.metadata.get("char_end", len(c.text)), c.section,
                        c.metadata.get("section_confidence", 1.0)) for c in records]
        prepared.add_chunks(doc.doc_id, meta, chunks)
        prepared.add_tables(doc.doc_id, meta, [t for t in extraction.tables if not t.artifact_type])
        prepared.add_figures(doc.doc_id, meta, extraction.figures)
        prepared.add_formulas(doc.doc_id, meta, extraction.formulas)
        rows = collector.rows
        if not rows["ids"]:
            raise ValueError("Refusing to replace a document with no chunks")
        if len(set(rows["ids"])) != len(rows["ids"]):
            raise ValueError("Duplicate prepared chunk IDs")
        rows["documents"] = [_sanitize(document) for document in rows["documents"]]
        rows["metadatas"] = [_sanitize(metadata) for metadata in rows["metadatas"]]
        backend = self._write_backend()
        old = set(backend.collection.get(where={"doc_id": doc.doc_id}, include=[])["ids"])
        batch = backend.client.get_max_batch_size()
        # A multi-batch replace is not atomic. Mark it pending first so an
        # interrupted run can never look "current" via one early new chunk.
        state = self._load_state()
        state[doc.doc_id] = "__pending__"
        self._save_state(state)
        for start in range(0, len(rows["ids"]), batch):
            backend.collection.upsert(**{key: value[start:start + batch] for key, value in rows.items()})
        stale = old - set(rows["ids"])
        if stale:
            backend.collection.delete(ids=sorted(stale))
        state[doc.doc_id] = fingerprint
        self._save_state(state)
        backend.clear_query_cache()

    def search(self, query: str, top_k: int = 10, filters=None):
        if top_k < 1:
            raise ValueError("top_k must be positive")
        self.assert_config_current()
        store = self._open_read()
        return store.search(query, top_k=top_k, filters=filters) if store and self.count() else []

    def get_adjacent_chunks(self, doc_id: str, chunk_index: int, window: int = 2):
        store = self._open_read()
        return store.get_adjacent_chunks(doc_id, chunk_index, window) if store else []
