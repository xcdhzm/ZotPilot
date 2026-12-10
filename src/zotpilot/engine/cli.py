"""Explicit-path JSON CLI. No implicit access to the user's production config."""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from .types import json_value


class JSONArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser() -> argparse.ArgumentParser:
    root = JSONArgumentParser(prog="python -m zotpilot.engine")
    commands = root.add_subparsers(dest="command", required=True)
    for command in ("diagnose", "plan", "index", "verify", "search"):
        sub = commands.add_parser(command)
        if command != "search":
            sub.add_argument("--data-dir", type=Path, required=True)
            sub.add_argument("--storage-dir", type=Path)
            sub.add_argument("--library-id", type=int, default=1)
        if command != "diagnose":
            sub.add_argument("--chroma-dir", type=Path, required=command in {"verify", "search"})
        if command in {"plan", "index", "search"}:
            sub.add_argument("--config", type=Path, help="Explicit JSON config (never auto-discovered)")
        if command in {"plan", "index"}:
            sub.add_argument("--item-key", action="append")
            sub.add_argument("--force", action="store_true")
            sub.add_argument("--dry-run", action="store_true")
            sub.add_argument("--allow-mass-delete", action="store_true")
        if command == "search":
            sub.add_argument("query")
            sub.add_argument("--top-k", type=int, default=5)
    return root


def _config(args):
    values = dict(
        embedding_provider="openai-compatible", embedding_model="bge-m3", embedding_dimensions=1024,
        embedding_base_url="http://127.0.0.1:11434/v1", embedding_api_key=None,
        embedding_timeout=120.0, embedding_max_retries=3, chunk_size=400, chunk_overlap=100,
        ocr_language="eng", vision_enabled=False, vision_provider="anthropic", vision_model="",
        gemini_api_key=None, gemini_base_url=None, dashscope_api_key=None,
        dashscope_embedding_endpoint="compatible",
    )
    if getattr(args, "config", None):
        values.update(json.loads(args.config.read_text(encoding="utf-8")))
    data_dir = getattr(args, "data_dir", None)
    # plan/index default index lives under the explicitly supplied data-dir, never a global path.
    chroma_dir = args.chroma_dir or values.get("chroma_db_path") or data_dir / "chroma"
    values.update(zotero_data_dir=data_dir, chroma_db_path=Path(chroma_dir),
                  library_id=getattr(args, "library_id", 1), storage_dir=getattr(args, "storage_dir", None))
    return SimpleNamespace(**values)


def _run(args):
    from .source import ZoteroSource
    from .store import VectorIndex

    if args.command == "diagnose":
        with ZoteroSource(args.data_dir, args.library_id, storage_dir=args.storage_dir) as source:
            return source.diagnose(), 0
    if args.command == "verify":
        with ZoteroSource(args.data_dir, args.library_id, storage_dir=args.storage_dir) as source:
            documents = source.iter_documents()
            with VectorIndex(args.chroma_dir, read_only=True) as store:
                report = store.verify(source.indexable_doc_ids(), {d.doc_id for d in documents if not d.exists})
                return report.to_dict(), 0 if report.ok else 1
    config = _config(args)
    if args.command == "search":
        from .embed import build_embedder
        from .query import QueryEngine

        with VectorIndex(config.chroma_db_path, build_embedder(config), config=config, read_only=True) as store:
            return json_value(QueryEngine(store).search(args.query, args.top_k)), 0
    from .compat import build_engine

    with build_engine(config) as engine:
        options = dict(item_keys=args.item_key, force=args.force)
        if args.command == "plan":
            return engine.plan(**options).to_dict(), 0
        report = engine.index(**options, dry_run=args.dry_run,
                              allow_mass_delete=args.allow_mass_delete)
        return report.to_dict(), 1 if report.failed or (report.verification and not report.verification.ok) else 0


def main(argv=None) -> int:
    try:
        args = parser().parse_args(argv)
        # Upstream extraction/provider libraries may print notices; stdout remains one JSON value.
        with contextlib.redirect_stdout(sys.stderr):
            output, code = _run(args)
    except Exception as exc:
        output, code = {"error": type(exc).__name__, "message": str(exc)}, 1
    print(json.dumps(json_value(output), ensure_ascii=False))
    return code
