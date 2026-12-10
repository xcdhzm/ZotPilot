"""Independent library/index engine; importing this package performs no I/O."""
from .types import ChunkRecord, DocumentRef, IndexPlan, IndexReport, VerifyReport

__all__ = [
    "ChunkRecord", "DocumentRef", "IndexPlan", "IndexReport", "VerifyReport", "ZoteroSource",
    "DocumentExtractor", "DocumentChunker", "EngineEmbedder", "VectorIndex", "IndexPipeline", "QueryEngine",
    "build_engine", "index_compat",
]


def __getattr__(name):
    from importlib import import_module

    modules = {
        "ZoteroSource": "source", "DocumentExtractor": "extract", "DocumentChunker": "chunk",
        "EngineEmbedder": "embed", "VectorIndex": "store", "IndexPipeline": "pipeline", "QueryEngine": "query",
        "build_engine": "compat", "index_compat": "compat",
    }
    if name in modules:
        return getattr(import_module(f"{__name__}.{modules[name]}"), name)
    raise AttributeError(name)
