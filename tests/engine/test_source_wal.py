import sqlite3

import pytest

from zotpilot.engine import ZoteroSource


def test_wal_new_rows_visible_without_changing_original(library):
    conn = library.conn
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    library.item("WAL_ONLY")
    db = library.root / "zotero.sqlite"
    wal = library.root / "zotero.sqlite-wal"
    if not wal.exists() or wal.stat().st_size == 0:
        pytest.skip("SQLite/platform did not retain a live WAL after commit")
    before = db.read_bytes(), wal.read_bytes(), db.stat().st_mtime_ns, wal.stat().st_mtime_ns
    with sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True) as immutable:
        if immutable.execute("SELECT COUNT(*) FROM items").fetchone()[0]:
            pytest.skip("Platform SQLite immutable mode unexpectedly sees WAL rows")
    with ZoteroSource(library.root) as source:
        assert [d.doc_id for d in source.iter_documents()] == ["WAL_ONLY"]
        stats = source.diagnose()
        assert stats["wal_visible_rows"] == 1 and stats["snapshot_copied"]
        temp = source._temp.name
    from pathlib import Path

    assert not Path(temp).exists()
    assert before == (db.read_bytes(), wal.read_bytes(), db.stat().st_mtime_ns, wal.stat().st_mtime_ns)


def test_immutable_source_mode_explicitly_rejected(library):
    with pytest.raises(ValueError, match="immutable"):
        ZoteroSource(library.root, read_mode="immutable")


def test_copy_failure_fails_closed(library, monkeypatch):
    library.conn.execute("PRAGMA journal_mode=WAL")
    library.item("WAL")

    def fail(*args, **kwargs):
        raise OSError("copy failed")

    monkeypatch.setattr("zotpilot.engine.source.shutil.copy2", fail)
    source = ZoteroSource(library.root)
    with pytest.raises(OSError, match="copy failed"):
        source.iter_documents()
    assert source._conn is None and source._temp is None
