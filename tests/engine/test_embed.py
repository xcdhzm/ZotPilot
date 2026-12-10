from unittest.mock import Mock

import httpx
import pytest

from zotpilot.embeddings.base import EmbeddingError
from zotpilot.embeddings.openai_compat import OpenAICompatEmbedder
from zotpilot.engine.embed import EngineEmbedder, build_embedder


def test_surrogates_batches_and_query_task(tmp_path, embedder):
    embedder.batch_size = 2
    assert len(embedder.embed_texts(["bad\ud800text", "ok", "bad\udfff"])) == 3
    assert embedder.provider.calls[0][0] == ["bad\ufffdtext", "ok"]
    assert len(embedder.provider.calls) == 2
    assert embedder.embed_query("q")
    assert embedder.provider.calls[-1][1] == "RETRIEVAL_QUERY"
    assert embedder.embed([]) == []


@pytest.mark.parametrize("vectors", [[], [[1]], [[1, 2, 3, float("nan")]]])
def test_bad_vector_contract_rejected(tmp_path, vectors):
    provider = Mock(dimensions=4)
    provider.base_url = None
    provider.embed.return_value = vectors
    with pytest.raises(EmbeddingError):
        EngineEmbedder(provider).embed_texts(["one"])


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_local_http_requests_bypass_proxy_without_global_mutation(tmp_path, monkeypatch, host):
    original_client = httpx.Client
    monkeypatch.setenv("HTTP_PROXY", "http://unusable.invalid:1")
    monkeypatch.setenv("NO_PROXY", "[::1]")
    requests = []

    def response(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 2]}]})

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        return original_client(**kwargs, transport=httpx.MockTransport(response))

    monkeypatch.setattr(httpx, "Client", client)
    raw = OpenAICompatEmbedder(model="test", dimensions=2, base_url=f"http://{host}:11434/v1", max_retries=1)
    embedded = EngineEmbedder(raw).embed_query("test\ud800")
    assert embedded == [1, 2] and len(requests) == 1
    assert httpx.Client is client
    import os

    assert os.environ["NO_PROXY"] == "[::1]"


def test_factory_and_disabled_provider(tmp_path, config, monkeypatch):
    provider = Mock(dimensions=4, base_url=None)
    factory = Mock(return_value=provider)
    monkeypatch.setattr("zotpilot.engine.embed.create_embedder", factory)
    assert build_embedder(config).provider is provider
    factory.assert_called_once_with(config)
    with pytest.raises(EmbeddingError, match="disabled"):
        EngineEmbedder(None)


def test_local_gemini_client_options(tmp_path, config, monkeypatch):
    config.embedding_provider = "gemini"
    config.gemini_base_url = "http://localhost:9999"
    config.gemini_api_key = "test"
    client = Mock()
    monkeypatch.setattr("google.genai.Client", client)
    build_embedder(config)
    options = client.call_args.kwargs["http_options"]
    assert options.client_args["trust_env"] is False
    assert options.async_client_args["trust_env"] is False
