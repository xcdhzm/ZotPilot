"""WAL visibility and snapshot lifetime without a Zotero installation."""
import sqlite3

import pytest

from zotpilot.zotero_client import ZoteroClient
from zotpilot.zotero_snapshot import ZoteroSnapshot


@pytest.fixture
def wal_db(tmp_path):
    conn = sqlite3.connect(tmp_path / "zotero.sqlite")
    conn.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA wal_autocheckpoint=0;
        CREATE TABLE items (itemID INTEGER PRIMARY KEY, key TEXT, libraryID INTEGER);
        INSERT INTO items VALUES (1, 'OLD', 1);
    """)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.execute("INSERT INTO items VALUES (2, 'NEW', 1)")
    conn.commit()
    try:
        yield tmp_path, conn
    finally:
        conn.close()


@pytest.mark.parametrize("mode,expected", [
    ("immutable", {"OLD"}),
    ("auto", {"OLD", "NEW"}),
    ("snapshot", {"OLD", "NEW"}),
    ("wal", {"OLD", "NEW"}),
    ("live", {"OLD", "NEW"}),
])
def test_wal_visibility_and_real_storage(wal_db, mode, expected):
    data_dir, _writer = wal_db
    attachment = data_dir / "storage" / "ATT" / "paper.pdf"
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(b"test")
    with ZoteroClient(data_dir, read_mode=mode) as client:
        assert client.get_existing_item_keys() == expected
        assert client._resolve_pdf_path("storage:paper.pdf", 0, "ATT") == attachment
        copied_db = client.db_path
        if mode in {"auto", "snapshot"}:
            assert copied_db != data_dir / "zotero.sqlite"
            assert client.snapshot_verified
        conn = client._connect()
        try:
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("DELETE FROM items")
        finally:
            conn.close()
    if mode in {"auto", "snapshot"}:
        assert not copied_db.parent.exists()
    with pytest.raises(RuntimeError, match="closed"):
        client.get_existing_item_keys()


def test_snapshot_is_stable_until_refresh(wal_db):
    data_dir, writer = wal_db
    with ZoteroClient(data_dir, read_mode="snapshot") as client:
        writer.execute("INSERT INTO items VALUES (3, 'LATER', 1)")
        writer.commit()
        assert not client.item_exists("LATER")
        old_dir = client.db_path.parent
        client.refresh()
        assert client.item_exists("LATER")
        assert not old_dir.exists()


def test_live_refreshes_private_snapshot_on_source_change(wal_db):
    data_dir, writer = wal_db
    with ZoteroClient(data_dir, read_mode="live") as client:
        assert not client.item_exists("LATER")
        writer.execute("INSERT INTO items VALUES (3, 'LATER', 1)")
        writer.commit()
        assert client.item_exists("LATER")
        assert client.snapshot_verified


def test_live_reads_snapshot_under_exclusive_lock(tmp_path):
    writer = sqlite3.connect(tmp_path / "zotero.sqlite")
    try:
        writer.executescript("""
            PRAGMA locking_mode=EXCLUSIVE;
            PRAGMA journal_mode=WAL;
            CREATE TABLE items (key TEXT, libraryID INTEGER);
            INSERT INTO items VALUES ('X', 1);
        """)
        with ZoteroClient(tmp_path, read_mode="live") as client:
            assert client.get_existing_item_keys() == {"X"}
    finally:
        writer.close()


def test_auto_without_wal_and_custom_storage(tmp_path):
    with sqlite3.connect(tmp_path / "zotero.sqlite") as conn:
        conn.execute("CREATE TABLE items (key TEXT, libraryID INTEGER)")
    with ZoteroClient(tmp_path, storage_dir=tmp_path / "custom") as client:
        assert client.db_path == tmp_path / "zotero.sqlite"
        assert client.storage_dir == tmp_path / "custom"
    with pytest.raises(ValueError, match="read mode"):
        ZoteroClient(tmp_path, read_mode="invalid")


def test_snapshot_copy_failure_cleans_temp_dir(tmp_path, monkeypatch):
    made = tmp_path / "snapshot"
    made.mkdir()
    monkeypatch.setattr("zotpilot.zotero_snapshot.tempfile.mkdtemp", lambda **_: str(made))
    with pytest.raises(FileNotFoundError):
        ZoteroSnapshot(tmp_path / "absent")
    assert not made.exists()


def test_snapshot_rejects_concurrent_source_changes(wal_db, monkeypatch, tmp_path):
    import shutil

    data_dir, _writer = wal_db
    made = tmp_path / "copy"
    made.mkdir()
    copy = shutil.copy2

    def copy_and_change(source, target):
        copy(source, target)
        if str(source).endswith("-wal"):
            with open(source, "ab") as handle:
                handle.write(b"changed")

    monkeypatch.setattr("zotpilot.zotero_snapshot.tempfile.mkdtemp", lambda **_: str(made))
    monkeypatch.setattr("zotpilot.zotero_snapshot.shutil.copy2", copy_and_change)
    with pytest.raises(RuntimeError, match="changed while copying"):
        ZoteroSnapshot(data_dir)
    assert not made.exists()
