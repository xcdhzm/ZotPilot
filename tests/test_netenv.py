"""Proxy repair and local embedding transport regressions."""
import os
from unittest.mock import MagicMock

import pytest

from zotpilot.netenv import is_local_url, sanitize_proxy_env


def test_sanitize_proxy_env_repairs_both_spellings(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "old")
    original = {"NO_PROXY": "[::1],localhost,example.org,localhost,[bad]", "no_proxy": "127.0.0.1,::1,example.org"}
    cleaned = sanitize_proxy_env(original)
    assert original["NO_PROXY"].startswith("[::1]")
    assert cleaned["NO_PROXY"] == "localhost,example.org,127.0.0.1,::1"
    assert cleaned["no_proxy"] == cleaned["NO_PROXY"]
    assert os.environ["NO_PROXY"] == cleaned["NO_PROXY"]


def test_default_environment_is_sanitized_without_changing_other_values(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "[::1],Example.ORG,LOCALHOST,localhost")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example:8080")
    cleaned = sanitize_proxy_env()
    assert cleaned["NO_PROXY"].split(",") == ["Example.ORG", "LOCALHOST", "127.0.0.1", "::1"]
    assert cleaned["HTTP_PROXY"] == "http://proxy.example:8080"


def test_cli_entry_repairs_proxy_before_dispatch(monkeypatch):
    from zotpilot.cli import main

    monkeypatch.setenv("NO_PROXY", "[::1]")
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "[" not in os.environ["NO_PROXY"]


def test_server_entry_repairs_proxy_before_start(monkeypatch):
    from zotpilot import server

    monkeypatch.setenv("NO_PROXY", "[::1]")
    monkeypatch.setattr(server, "_redirect_pymupdf_messages", lambda: None)
    monkeypatch.setattr(server, "_check_skill_drift", lambda: None)
    monkeypatch.setattr(server.mcp, "run", lambda: None)
    server.main()
    assert "[" not in os.environ["NO_PROXY"]


@pytest.mark.parametrize("url,expected", [
    ("http://localhost:11434/v1", True),
    ("http://127.0.0.1/v1", True),
    ("http://[::1]:11434/v1", True),
    ("https://LOCALHOST/v1", True),
    ("https://localhost.example.org/v1", False),
    ("https://example.org/v1", False),
    ("not a url", False),
    ("http://[invalid", False),
])
def test_is_local_url(url, expected):
    assert is_local_url(url) is expected


@pytest.mark.parametrize("base_url,trust_env", [
    ("http://localhost:11434/v1", False),
    ("http://[::1]:11434/v1", False),
    ("https://example.org/v1", True),
])
def test_embedder_transport_ignores_proxy_for_local_only(monkeypatch, base_url, trust_env):
    from zotpilot.embeddings.openai_compat import OpenAICompatEmbedder

    client = MagicMock()
    client.return_value.__enter__.return_value.post.return_value.json.return_value = {
        "data": [{"index": 0, "embedding": [0.1, 0.2]}],
    }
    monkeypatch.setattr("zotpilot.embeddings.openai_compat.httpx.Client", client)
    embedder = OpenAICompatEmbedder("test", 2, api_key="test", base_url=base_url)
    assert embedder.embed_query("body") == [0.1, 0.2]
    assert client.call_args.kwargs["trust_env"] is trust_env
