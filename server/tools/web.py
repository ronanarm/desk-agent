"""Web search + page fetch for any executor. Results are trimmed text, never raw HTML.

Search backends, first configured wins: SearXNG (self-hosted) → Brave → Tavily → DuckDuckGo
HTML (no key, always available as the fallback).
"""
from __future__ import annotations

import asyncio
import html
import os
import re
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from server import settings_store

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
_client: httpx.AsyncClient | None = None
_cache: dict[str, tuple[float, Any]] = {}
CACHE_SECS = 900


def client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": UA},
                                    limits=httpx.Limits(max_connections=20))
    return _client


def _cached(key: str) -> Any:
    hit = _cache.get(key)
    return hit[1] if hit and time.time() - hit[0] < CACHE_SECS else None


def _store(key: str, value: Any) -> Any:
    if len(_cache) > 500:
        _cache.clear()
    _cache[key] = (time.time(), value)
    return value


def _settings() -> dict:
    s = dict(settings_store.get().get("search", {}))
    if not s.get("url") and os.environ.get("DESK_SEARXNG_URL"):
        s["url"] = os.environ["DESK_SEARXNG_URL"]  # bundled SearXNG in docker compose
    return s


def backend() -> str:
    s = _settings()
    p = s.get("provider") or "auto"
    if p != "auto":
        return p
    if s.get("url"):
        return "searxng"
    if settings_store.get_secret("search", "main", "api_key"):
        return "brave"
    return "duckduckgo"


async def search(query: str, limit: int = 6) -> list[dict]:
    query = (query or "").strip()
    if not query:
        return []
    key = f"s:{backend()}:{limit}:{query}"
    if (hit := _cached(key)) is not None:
        return hit
    b = backend()
    try:
        results = await {"searxng": _searxng, "brave": _brave, "tavily": _tavily}.get(b, _ddg)(query, limit)
    except Exception:
        results = []
    if not results and b != "duckduckgo":
        results = await _ddg(query, limit)
    return _store(key, results[:limit])


async def _searxng(query: str, limit: int) -> list[dict]:
    r = await client().get(_settings()["url"].rstrip("/") + "/search", params={"q": query, "format": "json"})
    r.raise_for_status()
    return [_hit(i.get("title"), i.get("url"), i.get("content")) for i in r.json().get("results", [])[:limit]]


async def _brave(query: str, limit: int) -> list[dict]:
    key = settings_store.get_secret("search", "main", "api_key") or ""
    r = await client().get("https://api.search.brave.com/res/v1/web/search", params={"q": query, "count": limit},
                           headers={"X-Subscription-Token": key, "Accept": "application/json"})
    r.raise_for_status()
    return [_hit(i.get("title"), i.get("url"), i.get("description")) for i in (r.json().get("web") or {}).get("results", [])]


async def _tavily(query: str, limit: int) -> list[dict]:
    key = settings_store.get_secret("search", "main", "api_key") or ""
    r = await client().post("https://api.tavily.com/search", json={"api_key": key, "query": query, "max_results": limit})
    r.raise_for_status()
    return [_hit(i.get("title"), i.get("url"), i.get("content")) for i in r.json().get("results", [])]


DDG_RESULT = re.compile(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?(?:class="result__snippet"[^>]*>(.*?)</a>)?', re.S)


async def _ddg(query: str, limit: int) -> list[dict]:
    r = await client().post("https://html.duckduckgo.com/html/", data={"q": query})
    r.raise_for_status()
    out = []
    for href, title, snippet in DDG_RESULT.findall(r.text):
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        if href.startswith("//"):
            href = "https:" + href
        if "duckduckgo.com/y.js" in href:
            continue  # ads
        out.append(_hit(_strip(title), href, _strip(snippet or "")))
        if len(out) >= limit:
            break
    return out


def _hit(title: Any, url: Any, snippet: Any) -> dict:
    return {"title": _strip(str(title or ""))[:140], "url": str(url or ""), "snippet": _strip(str(snippet or ""))[:300]}


def _strip(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


DROP = re.compile(r"<(script|style|noscript|svg|nav|footer|header|form|iframe|aside)\b.*?</\1>", re.S | re.I)
BLOCK = re.compile(r"</?(p|div|br|li|h[1-6]|tr|section|article|pre|blockquote)\b[^>]*>", re.I)


async def fetch(url: str, max_chars: int = 6000) -> dict:
    """Readable text of a page, trimmed. Cached for 15 minutes."""
    key = f"f:{max_chars}:{url}"
    if (hit := _cached(key)) is not None:
        return hit
    try:
        r = await client().get(url)
        ctype = r.headers.get("content-type", "")
        if "html" not in ctype and "text" not in ctype and "json" not in ctype:
            return {"url": url, "title": "", "text": f"(non-text content: {ctype})", "ok": False}
        raw = r.text
        title = _strip((re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I) or [None, ""])[1])[:160]
        main = re.search(r"<(article|main)\b.*?</\1>", raw, re.S | re.I)
        body = main.group(0) if main and len(main.group(0)) > 1500 else raw
        body = BLOCK.sub("\n", DROP.sub(" ", body))
        lines = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", ln)).split()) for ln in body.split("\n")]
        text = "\n".join(ln for ln in lines if len(ln) > 30)
        return _store(key, {"url": str(r.url), "title": title, "text": text[:max_chars], "ok": r.status_code < 400})
    except Exception as exc:  # noqa: BLE001
        return {"url": url, "title": "", "text": f"(fetch failed: {type(exc).__name__})", "ok": False}


async def research_context(query: str, pages: int = 3, per_page: int = 3500) -> tuple[str, list[dict]]:
    """Search, fetch the top pages in parallel, and return a compact cited context block."""
    hits = await search(query, 6)
    if not hits:
        return "No search results.", []
    docs = await asyncio.gather(*(fetch(h["url"], per_page) for h in hits[:pages]))
    parts = []
    for i, (h, d) in enumerate(zip(hits[:pages], docs), 1):
        parts.append(f"[{i}] {h['title']} — {h['url']}\n{d['text'] if d.get('ok') else h['snippet']}")
    for j, h in enumerate(hits[pages:], pages + 1):
        parts.append(f"[{j}] {h['title']} — {h['url']}\n{h['snippet']}")
    return "\n\n".join(parts), hits
