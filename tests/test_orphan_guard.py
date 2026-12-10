"""Fail-closed orphan deletion with real synthetic Zotero snapshots."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from zotpilot.index_authority import reconcile_orphaned_index_docs
from zotpilot.indexer import Indexer
from zotpilot.zotero_client import ZoteroClient


@pytest.fixture
def guarded_indexer(tmp_path):
    with sqlite3.connect(tmp_path / "zotero.sqlite") as conn:
        conn.executescript('''
            CREATE TABLE items (itemID INTEGER PRIMARY KEY, key TEXT, libraryID INTEGER);
            CREATE TABLE deletedItems (itemID INTEGER);
            INSERT INTO items VALUES (1, 'CURRENT', 1), (2, 'MISSING', 1), (3, 'TRASHED', 1);
            INSERT INTO deletedItems VALUES (3);
        ''')
    with ZoteroClient(tmp_path, read_mode="snapshot") as client:
        indexer = Indexer.__new__(Indexer)
        indexer.zotero = client
        indexer.config = SimpleNamespace(zotero_data_dir=tmp_path)
        indexer.store = MagicMock()
        indexer.store.get_indexed_doc_ids.return_value = {"CURRENT", "MISSING", "TRASHED", "GONE"}
        yield indexer


def _current_items(tmp_path):
    path = tmp_path / "current.pdf"
    path.write_bytes(b"PDF")
    return [SimpleNamespace(item_key="CURRENT", pdf_path=path)]


def test_existing_missing_and_trashed_items_never_deleted(guarded_indexer, tmp_path):
    result = guarded_indexer._reconcile_library(_current_items(tmp_path))
    assert result["snapshot_verified"] is True
    assert result["protected_doc_ids"] == ["MISSING", "TRASHED"]
    assert result["deleted_count"] == 1  # Exactly 25%: the truly absent item only.
    guarded_indexer.store.delete_document.assert_called_once_with("GONE")


def test_second_confirmation_protects_existing_item(guarded_indexer, tmp_path, monkeypatch):
    # Simulate an incomplete initial item-key read. The targeted second lookup
    # must still protect X, including during a transient parent-chain change.
    monkeypatch.setattr(guarded_indexer.zotero, "get_existing_item_keys", lambda: {"CURRENT"})
    result = guarded_indexer._reconcile_library(_current_items(tmp_path))
    assert result["protected_doc_ids"] == ["MISSING", "TRASHED"]
    guarded_indexer.store.delete_document.assert_called_once_with("GONE")


def test_verification_failure_never_deletes(guarded_indexer, tmp_path, monkeypatch):
    monkeypatch.setattr(guarded_indexer.zotero, "item_exists", MagicMock(side_effect=sqlite3.DatabaseError("bad")))
    result = guarded_indexer._reconcile_library(_current_items(tmp_path))
    assert result["snapshot_verified"] is False
    guarded_indexer.store.delete_document.assert_not_called()


@pytest.mark.parametrize("force", [False, True])
def test_unverified_and_empty_reads_refuse_even_force(force):
    store = MagicMock()
    store.get_indexed_doc_ids.return_value = {"X"}
    for current, verified in [({"OTHER"}, False), (set(), True)]:
        result = reconcile_orphaned_index_docs(store, current, snapshot_verified=verified, allow_mass_delete=force)
        assert result["refused_mass_delete"]
        assert result["deleted_count"] == 0
    store.delete_document.assert_not_called()


def test_mass_delete_requires_force_and_cannot_override_protection():
    store = MagicMock()
    store.get_indexed_doc_ids.return_value = {"X", "PROTECTED"}
    result = reconcile_orphaned_index_docs(store, {"OTHER"}, protected_doc_ids={"PROTECTED"})
    assert result["refused_mass_delete"]
    store.delete_document.assert_not_called()
    result = reconcile_orphaned_index_docs(
        store, {"OTHER"}, protected_doc_ids={"PROTECTED"}, allow_mass_delete=True,
    )
    assert result["deleted_count"] == 1
    store.delete_document.assert_called_once_with("X")
