"""Dependency-free contracts for the independent indexing engine."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path


def json_value(value):
    """Convert engine contracts (including sets and paths) to JSON values."""
    if hasattr(value, "__dataclass_fields__"):
        return json_value(asdict(value))
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, set):
        return sorted(json_value(v) for v in value)
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    return str(value) if isinstance(value, Path) else value


class Report:
    def to_dict(self) -> dict:
        return json_value(self)


@dataclass(frozen=True)
class DocumentRef(Report):
    doc_id: str
    title: str = "[No Title]"
    year: int | None = None
    content_type: str = ""
    attachment_key: str | None = None
    path: Path | None = None
    exists: bool = False
    reason: str = ""
    item_type: str = "document"
    metadata: dict = field(default_factory=dict)

    @property
    def item_key(self) -> str:
        return self.doc_id

    @property
    def pdf_path(self) -> Path | None:
        return self.path


@dataclass
class ChunkRecord(Report):
    doc_id: str
    chunk_index: int
    text: str
    section: str
    page_num: int
    chunk_type: str = "text"
    metadata: dict = field(default_factory=dict)


@dataclass
class VerifyReport(Report):
    missing: set[str] = field(default_factory=set)
    orphaned: set[str] = field(default_factory=set)
    protected: set[str] = field(default_factory=set)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.orphaned

    def to_dict(self) -> dict:
        return {**super().to_dict(), "ok": self.ok}


@dataclass
class IndexPlan(Report):
    documents: list[DocumentRef]
    to_index: list[DocumentRef]
    skipped: dict[str, str]
    verification: VerifyReport
    fingerprints: dict[str, str]
    dry_run: bool = True

    def to_dict(self) -> dict:
        return {**super().to_dict(), "verification": self.verification.to_dict()}


@dataclass
class IndexReport(Report):
    plan: IndexPlan
    indexed: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    empty: list[str] = field(default_factory=list)
    deleted: set[str] = field(default_factory=set)
    would_delete: set[str] = field(default_factory=set)
    deletion_refused: str = ""
    before: int = 0
    after: int = 0
    before_documents: int = 0
    after_documents: int = 0
    verification: VerifyReport | None = None
    results: list[dict] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict:
        result = super().to_dict()
        result["verification"] = self.verification.to_dict() if self.verification else None
        result["plan"]["verification"] = self.plan.verification.to_dict()
        return result
