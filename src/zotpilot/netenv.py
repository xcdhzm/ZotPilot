"""Repair proxy exclusions and identify loopback embedding endpoints."""
import os
from urllib.parse import urlsplit


def sanitize_proxy_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a repaired copy and apply its proxy exclusions to this process."""
    cleaned = dict(os.environ if env is None else env)
    entries: list[str] = []
    seen: set[str] = set()
    for name in ("NO_PROXY", "no_proxy"):
        for entry in cleaned.get(name, "").split(","):
            entry = entry.strip()
            if entry and not any(c in entry for c in "[]") and entry.lower() not in seen:
                entries.append(entry)
                seen.add(entry.lower())
    for host in ("localhost", "127.0.0.1", "::1"):
        if host not in seen:
            entries.append(host)
    cleaned["NO_PROXY"] = ",".join(entries)
    os.environ["NO_PROXY"] = cleaned["NO_PROXY"]
    # httpx prefers the lower-case spelling when both are present.
    cleaned["no_proxy"] = cleaned["NO_PROXY"]
    os.environ["no_proxy"] = cleaned["NO_PROXY"]
    return cleaned


def is_local_url(url: str) -> bool:
    """Whether the URL's host is an explicitly supported loopback address."""
    try:
        return urlsplit(url).hostname in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        return False
