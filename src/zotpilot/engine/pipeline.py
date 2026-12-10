"""One source snapshot from planning through verification and reconciliation."""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from .types import IndexPlan, IndexReport

logger = logging.getLogger(__name__)


def file_fingerprint(path) -> str:
    """Match upstream ``Indexer._pdf_hash`` exactly (first 64 KiB).

    ``pdf_hash`` is shared with the upstream index. Hashing the whole file
    would make every existing document look changed and trigger a full
    re-embedding of the 800+ paper library.
    """
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        digest.update(stream.read(65536))
    return digest.hexdigest()


class IndexPipeline:
    def __init__(self, source, extractor, chunker, embedder, store):
        self.source, self.extractor, self.chunker = source, extractor, chunker
        self.embedder, self.store = embedder, store
        self._documents = None
        self._expected = None
        self._protected = None

    def __enter__(self):
        self._snapshot()
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        try:
            self.store.close()
        finally:
            self.source.close()

    def _snapshot(self):
        if self._documents is None:
            documents = self.source.iter_documents()  # Any failure propagates before writes/deletion.
            supported = self.source.indexable_doc_ids()
            self._documents = documents
            # All surviving owners protect existing data, even when attachment type has changed.
            self._protected = {d.doc_id for d in documents if not d.exists}
            self._expected = set(supported)
        return self._documents

    def verify(self):
        self._snapshot()
        return self.store.verify(self._expected, self._protected)

    def plan(self, *, item_keys=None, force=False, dry_run=True) -> IndexPlan:
        documents = self._snapshot()
        wanted = {item_keys} if isinstance(item_keys, str) else set(item_keys) if item_keys is not None else None
        known = {doc.doc_id for doc in documents}
        if wanted is not None and wanted - known:
            raise ValueError(f"Unknown item keys: {', '.join(sorted(wanted - known))}")
        selected = [doc for doc in documents if wanted is None or doc.doc_id in wanted]
        to_index, skipped, fingerprints = [], {}, {}
        for doc in selected:
            if not doc.exists:
                skipped[doc.doc_id] = doc.reason
                continue
            fingerprint = file_fingerprint(doc.path)
            fingerprints[doc.doc_id] = fingerprint
            stored = self.store.get_document_meta(doc.doc_id)
            if not force and stored and stored.get("pdf_hash") == fingerprint:
                skipped[doc.doc_id] = "current"
            else:
                to_index.append(doc)
        return IndexPlan(selected, to_index, skipped, self.verify(), fingerprints, dry_run)

    @staticmethod
    def _emit(progress, event, **payload):
        if progress:
            try:
                progress(event, **payload)
            except Exception:
                logger.exception("Engine progress observer failed")

    def index(self, *, item_keys=None, force=False, dry_run=False, progress=None,
              allow_mass_delete=False) -> IndexReport:
        """Acquire the cross-process index lease, then run the pipeline."""
        lease = None
        db_path = getattr(self.store, "db_path", None)
        if not dry_run and isinstance(db_path, (str, Path)):
            from zotpilot.index_authority import IndexLease, acquire_lease, release_lease

            lease = IndexLease(Path(db_path).parent / "index_lease.json")
            acquire_lease(lease)
        try:
            return self._index_locked(
                item_keys=item_keys, force=force, dry_run=dry_run, progress=progress,
                allow_mass_delete=allow_mass_delete,
            )
        finally:
            if lease is not None:
                release_lease(lease)

    def _index_locked(self, *, item_keys=None, force=False, dry_run=False, progress=None,
                      allow_mass_delete=False) -> IndexReport:
        from zotpilot.index_authority import MASS_DELETE_FRACTION_FLOOR

        plan = self.plan(item_keys=item_keys, force=force, dry_run=dry_run)
        before_documents = len(self.store.doc_ids())
        report = IndexReport(
            plan, before=self.store.count(), before_documents=before_documents, dry_run=dry_run
        )
        def emit(event, **payload):
            self._emit(progress, event, **payload)
        emit("run_started", item_key="", title="", status="started", phase="planning", dry_run=dry_run)
        if not dry_run:
            self.store.assert_config_current()
        for doc in plan.documents:
            common = {"item_key": doc.doc_id, "title": doc.title}
            if doc.doc_id in plan.skipped:
                result = {**common, "status": "skipped", "phase": "planning", "reason": plan.skipped[doc.doc_id]}
            elif dry_run:
                result = {**common, "status": "planned", "phase": "planning"}
            else:
                emit("paper_started", **common, status="started", phase="extracting")
                try:
                    extraction = self.extractor.extract(doc)
                    records = self.chunker.chunk(doc, extraction)
                    if not records and not (extraction.tables or extraction.figures or extraction.formulas):
                        report.empty.append(doc.doc_id)
                        result = {**common, "status": "empty", "phase": "chunking"}
                    else:
                        # A moving attachment must not get a fingerprint for different bytes.
                        if file_fingerprint(doc.path) != plan.fingerprints[doc.doc_id]:
                            raise RuntimeError("Attachment changed after planning; retry with a new snapshot")
                        emit("paper_progress", **common, status="started", phase="storing")
                        self.store.replace_document(doc, records, extraction, plan.fingerprints[doc.doc_id])
                        report.indexed.append(doc.doc_id)
                        result = {**common, "status": "indexed", "phase": "storing", "n_chunks": len(records)}
                except Exception as exc:
                    report.failed[doc.doc_id] = f"{type(exc).__name__}: {exc}"
                    result = {**common, "status": "failed", "phase": "indexing", "reason": str(exc)}
            report.results.append(result)
            emit("paper_finished", **result)
        # Verify immediately before reconcile; never derive orphan IDs from a filtered plan.
        verification = self.verify()
        report.would_delete = verification.orphaned - self._protected
        verified = getattr(self.source, "snapshot_verified", False) is True
        if not verified:
            report.deletion_refused = "Zotero snapshot is not verified; refusing orphan deletion"
        elif not self._expected or len(self._expected) < len(self._documents) * 0.1:
            report.deletion_refused = "Empty or anomalously small indexable snapshot (<10% of total items)"
        elif item_keys is not None:
            report.deletion_refused = "Scoped indexing does not reconcile unrelated documents"
        elif report.failed:
            report.deletion_refused = "Indexing failures; reconciliation deferred"
        elif (not allow_mass_delete and before_documents
              and len(report.would_delete) / before_documents > MASS_DELETE_FRACTION_FLOOR):
            report.deletion_refused = (
                f"proposed deletion of {len(report.would_delete)}/{before_documents} indexed "
                f"document(s) exceeds the {MASS_DELETE_FRACTION_FLOOR:.0%} safety floor"
            )
        elif not dry_run and report.would_delete:
            self.store.delete_documents(report.would_delete)
            report.deleted = set(report.would_delete)
        report.after = self.store.count()
        report.after_documents = len(self.store.doc_ids())
        report.verification = self.verify()
        emit("reconcile_finished", item_key="", title="", status="planned" if dry_run else "finished",
             phase="reconcile", before=report.before, after=report.after,
             deleted=sorted(report.deleted), refused=report.deletion_refused)
        emit("run_finished", item_key="", title="", status="failed" if report.failed else "finished",
             phase="verify", indexed=len(report.indexed), failed=len(report.failed))
        return report
