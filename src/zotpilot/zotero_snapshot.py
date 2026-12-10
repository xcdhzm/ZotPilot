"""Private, checkpointed copies of Zotero's database, including its WAL."""
import shutil
import sqlite3
import tempfile
from pathlib import Path


class ZoteroSnapshot:
    """Copy only SQLite files; attachment storage stays at its original location.

    Fail closed when a writer changes the source during copying. This detects
    common copy races, but is not a substitute for stopping Zotero sync before
    a bulk indexing run.
    """

    def __init__(self, data_dir: Path, storage_dir: Path | None = None):
        data_dir = Path(data_dir)
        self.storage_dir = Path(storage_dir) if storage_dir is not None else data_dir / "storage"
        self._temp_dir: Path | None = Path(tempfile.mkdtemp(prefix="zotpilot-snap-"))
        self.db_path = self._temp_dir / "zotero.sqlite"
        sources = [data_dir / ("zotero.sqlite" + suffix) for suffix in ("", "-wal", "-shm")]

        def signature():
            return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None for p in sources]

        try:
            if not sources[0].is_file():
                raise FileNotFoundError(f"Zotero database not found: {sources[0]}")
            before = signature()
            for source in sources:
                if source.exists():
                    shutil.copy2(source, self._temp_dir / source.name)
            if before != signature():
                raise RuntimeError("Zotero database changed while copying snapshot; stop sync and retry")
            conn = sqlite3.connect(self.db_path)
            try:
                if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] != 0:
                    raise RuntimeError("Could not checkpoint Zotero snapshot")
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Zotero snapshot failed SQLite integrity check")
            finally:
                conn.close()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._temp_dir is not None:
            # A transient Windows handle must not turn cleanup into a crash.
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
