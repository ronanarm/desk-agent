"""Search connector: a self-hosted SearXNG instance (bundled in the compose stack).

Falls back to nothing rather than scraping a search engine directly — the bundle ships its
own so results stay private and there are no API keys.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from server import settings_store


def _settings() -> dict:
    return settings_store.get().get("search", {})


def configured() -> bool:
    s = _settings()
    return bool(s.get("enabled") and s.get("url"))


def test(url: str | None = None) -> dict:
    base = (url or _settings().get("url") or "").rstrip("/")
    if not base:
        return {"ok": False, "error": "no URL configured"}
    start = time.time()
    try:
        with httpx.Client(timeout=15) as client:
            r = client.get(f"{base}/search", params={"q": "test", "format": "json"})
            r.raise_for_status()
            data = r.json()
        return {
            "ok": True,
            "results": len(data.get("results", [])),
            "ms": int((time.time() - start) * 1000),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def search(query: str, limit: int = 5) -> list[dict]:
    s = _settings()
    if not (s.get("enabled") and s.get("url")):
        return []
    try:
        with httpx.Client(timeout=20) as client:
            r = client.get(
                s["url"].rstrip("/") + "/search",
                params={"q": query, "format": "json", "safesearch": 0},
            )
            r.raise_for_status()
            data = r.json()
    except Exception:
        return []
    out = []
    for item in data.get("results", [])[:limit]:
        out.append(
            {
                "title": (item.get("title") or "")[:120],
                "url": item.get("url") or "",
                "snippet": (item.get("content") or "")[:240],
            }
        )
    return out


def digest(query: str, limit: int = 4) -> str:
    results = search(query, limit)
    if not results:
        return "Search is not configured, or returned nothing."
    return "\n".join(f"- {r['title']}: {r['snippet'][:160]}" for r in results)
