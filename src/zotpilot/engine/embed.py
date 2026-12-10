"""Provider-compatible embedding sanitation and per-instance proxy isolation."""
from __future__ import annotations

import math
import re
from types import FunctionType, MethodType
from urllib.parse import urlsplit

import httpx

from zotpilot.embeddings import create_embedder
from zotpilot.embeddings.base import EmbeddingError


def sanitize_text(text: str) -> str:
    return re.sub(r"[\ud800-\udfff]", "\ufffd", text)


def is_local_url(url: str | None) -> bool:
    return bool(url) and urlsplit(url).hostname in {"localhost", "127.0.0.1", "::1"}


class _DirectHTTPX:
    """A private module facade; never patch httpx or process proxy variables."""
    def __getattr__(self, name):
        return getattr(httpx, name)

    @staticmethod
    def Client(*args, **kwargs):
        return httpx.Client(*args, **{**kwargs, "trust_env": False})


def _isolate_httpx(provider) -> None:
    if not is_local_url(getattr(provider, "base_url", None)):
        return
    # Reuse the upstream retry/parser implementations with an instance-local HTTP factory.
    # Their functions resolve httpx in module globals; copy globals instead of modifying them.
    for name in ("_post_with_retry", "_embed_batch"):
        method = getattr(provider, name, None)
        function = getattr(method, "__func__", None)
        if function is not None and "httpx" in function.__globals__:
            isolated = FunctionType(function.__code__, {**function.__globals__, "httpx": _DirectHTTPX()},
                                    function.__name__, function.__defaults__, function.__closure__)
            isolated.__kwdefaults__ = function.__kwdefaults__
            setattr(provider, name, MethodType(isolated, provider))


class EngineEmbedder:
    def __init__(self, provider, batch_size: int = 16) -> None:
        if provider is None:
            raise EmbeddingError("Embedding is disabled (embedding_provider='none')")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self.provider = provider
        self.dimensions = provider.dimensions
        self.batch_size = batch_size
        _isolate_httpx(provider)

    def embed_texts(self, texts: list[str], task_type: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        clean = [sanitize_text(text) for text in texts]
        result = []
        for start in range(0, len(clean), self.batch_size):
            batch = clean[start:start + self.batch_size]
            vectors = self.provider.embed(batch, task_type=task_type)
            if len(vectors) != len(batch):
                raise EmbeddingError("Embedding provider returned the wrong vector count")
            for vector in vectors:
                if len(vector) != self.dimensions or not all(math.isfinite(float(v)) for v in vector):
                    raise EmbeddingError("Embedding provider returned invalid dimensions or non-finite values")
            result.extend([[float(v) for v in vector] for vector in vectors])
        return result

    def embed(self, texts: list[str], task_type: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        return self.embed_texts(texts, task_type)

    def embed_query(self, query: str) -> list[float]:
        return self.embed_texts([query], "RETRIEVAL_QUERY")[0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed_texts(texts)


def build_embedder(config) -> EngineEmbedder:
    if config.embedding_provider == "gemini" and is_local_url(getattr(config, "gemini_base_url", None)):
        from google import genai
        from google.genai import types

        from zotpilot.embeddings.gemini import GeminiEmbedder

        provider = GeminiEmbedder.__new__(GeminiEmbedder)
        provider.client = genai.Client(api_key=config.gemini_api_key, http_options=types.HttpOptions(
            base_url=config.gemini_base_url.rstrip("/"),
            client_args={"trust_env": False}, async_client_args={"trust_env": False},
        ))
        provider.model, provider.dimensions = config.embedding_model, config.embedding_dimensions
        provider.timeout, provider.max_retries = config.embedding_timeout, config.embedding_max_retries
    else:
        provider = create_embedder(config)
    return EngineEmbedder(provider)
