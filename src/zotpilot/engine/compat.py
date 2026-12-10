"""Opt-in adapters only: the existing Indexer and MCP tools are untouched."""
from .chunk import DocumentChunker
from .embed import build_embedder
from .extract import DocumentExtractor
from .pipeline import IndexPipeline
from .source import ZoteroSource
from .store import VectorIndex


def build_engine(config) -> IndexPipeline:
    """Build lazily; callers own lifetime via ``with build_engine(config)``."""
    embedder = build_embedder(config)
    return IndexPipeline(
        ZoteroSource(config.zotero_data_dir, library_id=getattr(config, "library_id", 1),
                     storage_dir=getattr(config, "storage_dir", None)),
        DocumentExtractor(ocr_language=config.ocr_language, vision_api=_vision_api(config)),
        DocumentChunker(config.chunk_size, config.chunk_overlap),
        embedder, VectorIndex(config.chroma_db_path, embedder, config=config),
    )


def _vision_api(config):
    if not getattr(config, "vision_enabled", False):
        return None
    if getattr(config, "vision_provider", "anthropic") == "dashscope":
        if not getattr(config, "dashscope_api_key", None):
            raise ValueError("vision_enabled requires dashscope_api_key; set vision_enabled=False to disable")
        from zotpilot.feature_extraction.dashscope_vision_api import DashScopeVisionAPI

        return DashScopeVisionAPI(api_key=config.dashscope_api_key, model=config.vision_model)
    if not getattr(config, "anthropic_api_key", None):
        raise ValueError("vision_enabled requires anthropic_api_key; set vision_enabled=False to disable")
    from zotpilot.feature_extraction.vision_api import VisionAPI

    return VisionAPI(api_key=config.anthropic_api_key, model=config.vision_model)


def index_compat(config, **kwargs):
    """Translate old keyword names, but never translate force into a global wipe."""
    if "force_reindex" in kwargs:
        kwargs["force"] = kwargs.pop("force_reindex")
    item_key = kwargs.pop("item_key", None)
    if item_key is not None:
        if "item_keys" in kwargs:
            raise ValueError("Specify item_key or item_keys, not both")
        kwargs["item_keys"] = [item_key]
    sink = kwargs.pop("progress_sink", None)
    if sink is not None:
        kwargs["progress"] = sink.emit
    supported = {"item_keys", "force", "dry_run", "progress", "allow_mass_delete"}
    if kwargs.keys() - supported:
        raise TypeError(f"Unsupported engine options: {', '.join(sorted(kwargs.keys() - supported))}")
    with build_engine(config) as engine:
        return engine.index(**kwargs)
