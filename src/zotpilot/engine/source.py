"""Read a stable Zotero database view without ignoring committed WAL rows."""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path

from .types import DocumentRef

CONTENT_TYPES = {"application/pdf", "application/epub+zip"}


class ZoteroSource:
    def __init__(self, data_dir: Path, library_id: int = 1, *,
                 storage_dir: Path | None = None, read_mode: str = "auto") -> None:
        if read_mode not in {"auto", "readonly"}:
            raise ValueError("read_mode must be 'auto' or 'readonly'; immutable reads are unsafe")
        self.data_dir = Path(data_dir).resolve()
        self.storage_dir = Path(storage_dir).resolve() if storage_dir else self.data_dir / "storage"
        self.library_id = library_id
        self.read_mode = read_mode
        self._temp = None
        self._conn = None
        self._documents = None
        self._diagnostics = {}
        self._closed = False

    def __enter__(self) -> ZoteroSource:
        self._open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        if self._temp is not None:
            # Chroma/SQLite may still hold a short-lived handle on Windows even
            # after close(); do not turn housekeeping into an indexing failure.
            self._temp.cleanup()
            self._temp = None
        self._closed = True

    def _open(self) -> None:
        if self._closed:
            raise RuntimeError("Source is closed; create a new source for a new snapshot")
        if self._conn is not None:
            return
        db = self.data_dir / "zotero.sqlite"
        wal = db.with_name(db.name + "-wal")
        if not db.is_file():
            raise FileNotFoundError(db)
        try:
            # Always snapshot in auto mode: a live Zotero may hold a write lock
            # even with an empty WAL, and a direct read then fails with
            # "database is locked" mid-diagnose or mid-index.
            if self.read_mode == "auto":
                self._temp = tempfile.TemporaryDirectory(
                    prefix="zotpilot-source-", ignore_cleanup_errors=True
                )
                target = Path(self._temp.name) / db.name
                # Detect a moving source rather than accepting a torn file copy.
                def signature():
                    return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None
                            for p in (db, wal)]

                before = signature()
                for suffix in ("", "-wal", "-shm"):
                    path = db.with_name(db.name + suffix)
                    if path.exists():
                        shutil.copy2(path, target.with_name(target.name + suffix))
                if signature() != before:
                    raise RuntimeError("Zotero changed while copying the snapshot; retry when idle")
                copy = sqlite3.connect(target)
                try:
                    checkpoint = copy.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    if checkpoint[0]:
                        raise RuntimeError("Snapshot WAL checkpoint failed")
                    if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise RuntimeError("Invalid Zotero snapshot")
                finally:
                    # On Windows an open checkpoint connection keeps the copied
                    # zotero.sqlite locked, so TemporaryDirectory.cleanup() fails.
                    copy.close()
                db = target
            self._conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA query_only=ON")
            self._conn.execute("BEGIN")  # Pin one SQLite snapshot, including the direct-read path.
            rows = self._conn.execute("SELECT COUNT(*) FROM items WHERE libraryID=?", (self.library_id,))
            self._diagnostics = {"wal_visible_rows": rows.fetchone()[0], "snapshot_copied": bool(self._temp)}
        except Exception:
            self.close()
            raise

    def _path(self, row) -> Path | None:
        value = row["path"]
        if not value:
            return None
        if value.startswith("storage:"):
            base = (self.storage_dir / row["attachment_key"]).resolve()
            path = (base / value[len("storage:"):]).resolve()
            return path if path.is_relative_to(base) else None
        if row["linkMode"] == 2:
            path = Path(value)
            # attachments: requires Zotero's external base-dir preference; never guess it.
            return path if path.is_absolute() else None
        return None

    def iter_documents(self) -> list[DocumentRef]:
        self._open()
        if self._documents is not None:
            return list(self._documents)
        conn = self._conn
        items = conn.execute("""
            SELECT i.itemID, i.key, t.typeName FROM items i
            JOIN itemTypes t ON i.itemTypeID=t.itemTypeID
            WHERE i.libraryID=? AND t.typeName NOT IN ('note','annotation')
              AND NOT EXISTS (SELECT 1 FROM deletedItems d WHERE d.itemID=i.itemID)
              AND NOT EXISTS (SELECT 1 FROM itemAttachments a
                              WHERE a.itemID=i.itemID AND a.parentItemID IS NOT NULL)
            ORDER BY i.itemID
        """, (self.library_id,)).fetchall()
        fields = {}
        for row in conn.execute("""
            SELECT d.itemID, f.fieldName, v.value FROM itemData d
            JOIN fields f ON d.fieldID=f.fieldID JOIN itemDataValues v ON d.valueID=v.valueID
            JOIN items i ON i.itemID=d.itemID WHERE i.libraryID=?
        """, (self.library_id,)):
            fields.setdefault(row["itemID"], {})[row["fieldName"]] = row["value"]
        attachments = {}
        deleted = 0
        for row in conn.execute("""
            SELECT a.*, i.key AS attachment_key,
                   COALESCE(a.parentItemID,a.itemID) AS owner,
                   EXISTS (SELECT 1 FROM deletedItems d WHERE d.itemID=a.itemID
                           OR d.itemID=a.parentItemID) AS deleted
            FROM itemAttachments a JOIN items i ON i.itemID=a.itemID
            WHERE i.libraryID=? ORDER BY
                CASE a.linkMode WHEN 0 THEN 0 WHEN 1 THEN 1 WHEN 2 THEN 2 ELSE 3 END,
                a.itemID DESC
        """, (self.library_id,)):
            if row["deleted"]:
                deleted += 1
            else:
                attachments.setdefault(row["owner"], []).append(row)
        # Keep the same metadata names and formatting used by upstream VectorStore.
        authors = {}
        for row in conn.execute("""
            SELECT ic.itemID, c.firstName, c.lastName FROM itemCreators ic
            JOIN creators c ON c.creatorID=ic.creatorID ORDER BY ic.orderIndex
        """):
            authors.setdefault(row["itemID"], []).append((row["firstName"], row["lastName"]))
        tags = self._names("SELECT it.itemID, t.name FROM itemTags it JOIN tags t ON it.tagID=t.tagID")
        collections = self._names("SELECT ci.itemID, c.collectionName FROM collectionItems ci "
                                  "JOIN collections c ON ci.collectionID=c.collectionID")
        citation_keys = self._citation_keys()
        documents = []
        for item in items:
            item_id = item["itemID"]
            meta = fields.get(item_id, {})
            candidates = [a for a in attachments.get(item_id, [])
                          if a["contentType"] in CONTENT_TYPES and a["linkMode"] in (0, 1, 2)]
            selected = candidates[0] if candidates else None
            path = None
            for candidate in candidates:
                candidate_path = self._path(candidate)
                if candidate_path and candidate_path.is_file():
                    selected, path = candidate, candidate_path
                    break
            reason = "" if path else ("missing_file" if candidates else
                                      "non_pdf_only" if attachments.get(item_id) else "no_attachment")
            date = str(meta.get("date", ""))[:4]
            names = authors.get(item_id, [])
            author = "[No Author]"
            if names:
                first, last = names[0]
                author = f"{last} et al." if len(names) > 1 else last + (f", {first[0]}." if first else "")
            documents.append(DocumentRef(
                doc_id=item["key"], title=meta.get("title") or "[No Title]",
                year=int(date) if date.isdigit() else None,
                content_type=selected["contentType"] if selected is not None else "",
                attachment_key=selected["attachment_key"] if selected is not None else None,
                path=path, exists=path is not None, reason=reason, item_type=item["typeName"],
                metadata={"authors": author, "publication": meta.get("publicationTitle", ""),
                          "doi": meta.get("DOI", ""), "tags": tags.get(item_id, ""),
                          "collections": collections.get(item_id, ""),
                          "citation_key": citation_keys.get(item["key"], "")},
            ))
        self._documents = documents
        self._diagnostics.update(
            total_items=len(documents), with_file=sum(d.exists for d in documents),
            missing_file=sum(d.reason == "missing_file" for d in documents),
            non_pdf_only=sum(d.reason == "non_pdf_only" for d in documents),
            no_attachment=sum(d.reason == "no_attachment" for d in documents),
            deleted_attachments_skipped=deleted,
        )
        # The complete view is materialized now. Release rollback-journal read
        # locks so an idle engine cannot block Zotero writes; cached rows remain
        # the authoritative snapshot for every later plan/index/verify call.
        conn.rollback()
        return list(documents)

    def _citation_keys(self) -> dict[str, str]:
        """Read BetterBibTeX keys without touching the Zotero database."""
        path = self.data_dir / "better-bibtex.sqlite"
        if not path.is_file():
            return {}
        try:
            conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            try:
                return {row[0]: row[1] for row in conn.execute(
                    "SELECT itemKey, citationKey FROM citationkey"
                )}
            finally:
                conn.close()
        except sqlite3.Error:
            return {}

    def _names(self, sql: str) -> dict[int, str]:
        names = {}
        for item_id, name in self._conn.execute(sql):
            names.setdefault(item_id, []).append(name)
        return {key: "; ".join(values) for key, values in names.items()}

    @property
    def snapshot_verified(self) -> bool:
        """A live, pinned read transaction counts as a stable snapshot view."""
        return self._conn is not None and not self._closed

    def indexable_doc_ids(self) -> set[str]:
        """Supported attachment owners, including temporarily missing files."""
        return {d.doc_id for d in self.iter_documents() if d.content_type in CONTENT_TYPES}

    def diagnose(self) -> dict:
        self.iter_documents()
        return dict(self._diagnostics)
