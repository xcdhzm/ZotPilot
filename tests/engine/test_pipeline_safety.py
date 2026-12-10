from dataclasses import replace
from unittest.mock import Mock

import pytest

from zotpilot.engine import DocumentChunker, IndexPipeline, VectorIndex, ZoteroSource
from zotpilot.models import DocumentExtraction, PageExtraction


class MemoryBackend:
    def __init__(self, ids):
        self.ids = set(ids)
        self.deleted = []

    def get_indexed_doc_ids(self):
        return set(self.ids)

    def count(self):
        return len(self.ids)

    def get_document_meta(self, key):
        return None

    def delete_document(self, key):
        self.deleted.append(key)
        self.ids.remove(key)

    def clear_query_cache(self):
        pass


def pipeline(library, tmp_path, ids, *, extractor=None, embedder=None, store=None):
    backend = MemoryBackend(ids)
    return IndexPipeline(
        ZoteroSource(library.root), extractor or Mock(), DocumentChunker(), embedder,
        store or VectorIndex(tmp_path / "index", backend=backend),
    ), backend


def extraction(text="Introduction\nUseful scientific results."):
    return DocumentExtraction([PageExtraction(1, text, 0)], text, [], [], [], {}, "B")


def test_missing_existing_document_protected(library, tmp_path):
    parent = library.item("X")
    library.attachment("A", parent, exists=False)
    engine, backend = pipeline(library, tmp_path, {"X"})
    with engine:
        report = engine.index()
    assert backend.deleted == []
    assert report.verification.protected == {"X"}
    assert report.verification.ok and report.before == report.after == 1


def test_true_orphan_deleted_with_counts_and_progress(library, tmp_path):
    parent = library.item("Y")
    library.attachment("A", parent, exists=False)
    engine, backend = pipeline(library, tmp_path, {"X", "Y"})
    events = []
    with engine:
        report = engine.index(
            progress=lambda event, **payload: events.append((event, payload)),
            allow_mass_delete=True,
        )
    assert backend.deleted == ["X"] and report.deleted == {"X"}
    assert report.before == 2 and report.after == 1 and report.verification.ok
    assert all({"item_key", "title", "status", "phase"} <= payload.keys() for _, payload in events)


@pytest.mark.parametrize("count", [0, 11])
def test_empty_or_anomalous_snapshot_refuses_deletion(library, tmp_path, count):
    if count:
        owner = library.item("KEPT")
        library.attachment("A", owner, exists=False)
        for number in range(count):
            library.item(f"NOFILE{number}")
    engine, backend = pipeline(library, tmp_path, {"ORPHAN"})
    with engine:
        report = engine.index()
    assert not backend.deleted and report.deletion_refused
    assert report.would_delete == {"ORPHAN"}


def test_dry_run_does_not_extract_embed_write_or_delete(library, tmp_path):
    parent = library.item("Y")
    library.attachment("A", parent)
    extractor = Mock()
    engine, backend = pipeline(library, tmp_path, {"X"}, extractor=extractor)
    with engine:
        engine.plan(dry_run=False)
        report = engine.index(dry_run=True)
    extractor.extract.assert_not_called()
    assert not backend.deleted and report.would_delete == {"X"}
    assert report.before == report.after == 1 and not (tmp_path / "index").exists()


def test_scoped_force_never_reconciles_other_documents(library, tmp_path):
    parent = library.item("Y")
    library.attachment("A", parent, exists=False)
    engine, backend = pipeline(library, tmp_path, {"X", "Y"})
    with engine:
        report = engine.index(item_keys=["Y"], force=True)
    assert not backend.deleted and report.deletion_refused


def test_snapshot_failure_never_calls_store(library, tmp_path):
    source = Mock()
    source.iter_documents.side_effect = RuntimeError("broken snapshot")
    store = Mock()
    engine = IndexPipeline(source, Mock(), Mock(), Mock(), store)
    with pytest.raises(RuntimeError, match="broken snapshot"):
        engine.index()
    assert not store.mock_calls


def test_plan_and_index_use_same_snapshot(library, tmp_path):
    parent = library.item("Y")
    library.attachment("A", parent, exists=False)
    # Zotero runs in WAL mode; a long-lived read transaction must not block a
    # concurrent writer (rollback-journal mode would lock the fixture DB).
    library.conn.execute("PRAGMA journal_mode=WAL")
    library.conn.commit()
    engine, backend = pipeline(library, tmp_path, {"Y"})
    with engine:
        engine.plan()
        library.conn.execute("INSERT INTO deletedItems VALUES (?)", (parent,))
        library.conn.commit()
        report = engine.index()
    assert not backend.deleted and report.verification.protected == {"Y"}


def test_incremental_change_force_and_failure_preservation(library, tmp_path, embedder, config):
    parent = library.item("Y")
    library.attachment("A", parent)
    extractor = Mock()
    extractor.extract.return_value = extraction()
    store = VectorIndex(config.chroma_db_path, embedder, config=config)
    engine, _ = pipeline(library, tmp_path, set(), extractor=extractor, embedder=embedder, store=store)
    with engine:
        first = engine.index()
        assert first.indexed == ["Y"] and first.verification.ok
        assert engine.index().plan.skipped == {"Y": "current"}
        assert extractor.extract.call_count == 1
        assert engine.index(item_keys=["Y"], force=True).indexed == ["Y"]
        path = engine._documents[0].path
        path.write_bytes(b"changed attachment")
        assert engine.index().indexed == ["Y"]
        old_meta = store.get_document_meta("Y")
        embedder.provider.error = RuntimeError("embedding unavailable")
        failed = engine.index(force=True)
        assert "Y" in failed.failed
        assert store.get_document_meta("Y") == old_meta
        assert store.count() > 0


def test_empty_reextract_preserves_existing(library, tmp_path, embedder, config):
    parent = library.item("Y")
    library.attachment("A", parent)
    extractor = Mock()
    extractor.extract.return_value = extraction()
    store = VectorIndex(config.chroma_db_path, embedder, config=config)
    engine, _ = pipeline(library, tmp_path, set(), extractor=extractor, embedder=embedder, store=store)
    with engine:
        engine.index()
        count = store.count()
        extractor.extract.return_value = extraction("")
        assert engine.index(force=True).empty == ["Y"]
        assert store.count() == count


def test_unknown_requested_key_and_changed_attachment(library, tmp_path):
    parent = library.item("Y")
    library.attachment("A", parent)
    extractor = Mock()
    engine, _ = pipeline(library, tmp_path, set(), extractor=extractor)
    with engine:
        with pytest.raises(ValueError, match="Unknown"):
            engine.plan(item_keys=["TYPO"])
        path = engine._documents[0].path

        def mutate(doc):
            path.write_bytes(b"updated")
            return extraction()

        extractor.extract.side_effect = mutate
        report = engine.index()
        assert "Attachment changed" in report.failed["Y"]


def test_progress_failure_does_not_break_index(library, tmp_path):
    parent = library.item("Y")
    library.attachment("A", parent, exists=False)
    engine, _ = pipeline(library, tmp_path, {"Y"})
    with engine:
        assert engine.index(progress=Mock(side_effect=RuntimeError("observer"))).verification.ok


def test_non_pdf_owner_also_protects_existing_data(library, tmp_path):
    library.item("X")
    parent = library.item("Y")
    library.attachment("A", parent, exists=False)
    engine, backend = pipeline(library, tmp_path, {"X", "Y"})
    with engine:
        assert engine.index().verification.protected == {"X", "Y"}
    assert backend.deleted == []


def test_ten_percent_boundary_allows_reconcile(library, tmp_path):
    owner = library.item("KEEP")
    library.attachment("A", owner, exists=False)
    for number in range(9):
        library.item(f"NOFILE{number}")
    engine, backend = pipeline(library, tmp_path, {"ORPHAN"})
    with engine:
        assert engine.index(allow_mass_delete=True).deleted == {"ORPHAN"}
    assert backend.deleted == ["ORPHAN"]


def test_plan_returns_copy_of_snapshot_list(library, tmp_path):
    parent = library.item("Y")
    library.attachment("A", parent, exists=False)
    engine, _ = pipeline(library, tmp_path, {"Y"})
    with engine:
        plan = engine.plan()
        assert replace(plan.documents[0], title="Other").doc_id == "Y"


def test_mass_delete_floor_refuses_large_orphan_fraction(library, tmp_path):
    parent = library.item("KEEP")
    library.attachment("A", parent, exists=False)
    engine, backend = pipeline(library, tmp_path, {"KEEP"} | {f"DOC{i}" for i in range(100)})
    with engine:
        refused = engine.index()
        allowed = engine.index(allow_mass_delete=True)
    assert refused.deletion_refused and refused.deleted == set()
    assert allowed.deleted == {f"DOC{i}" for i in range(100)}


def test_active_index_lease_blocks_second_writer(library, tmp_path):
    from zotpilot.index_authority import (
        IndexLease,
        LeaseContentionError,
        acquire_lease,
        release_lease,
    )

    parent = library.item("Y")
    library.attachment("A", parent)
    engine, backend = pipeline(library, tmp_path, {"X"})
    lease = IndexLease(tmp_path / "index_lease.json")
    acquire_lease(lease)
    try:
        with engine:
            with pytest.raises(LeaseContentionError):
                engine.index()
    finally:
        release_lease(lease)
    assert backend.deleted == []
