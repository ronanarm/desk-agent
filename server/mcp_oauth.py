"""Remote MCP servers that desk connects itself: OAuth 2.1 (PKCE + dynamic client registration) or a static header.

Claude Code's own `/mcp` login needs an interactive terminal and a localhost callback, neither of
which exists in a headless CT. Here the login runs through desk's web UI instead: the provider
redirects back to desk's public URL, tokens live in the vault, and each Claude run gets a
short-lived `--mcp-config` file with a fresh bearer token.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

import httpx

from server import config, settings_store

CALLBACK_PATH = "/api/mcp/oauth/callback"
_pending: dict[str, dict] = {}  # state -> {id, verifier, redirect, ts}
_TTL = 600
# A run's --mcp-config holds one bearer for its whole life, so hand out tokens with room to spare,
# and refresh one server at a time: providers that rotate refresh tokens reject (or revoke on) a second use.
_MARGIN = 600
_locks: dict[str, asyncio.Lock] = {}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20, follow_redirects=True)


def _servers() -> list[dict]:
    return settings_store.get().setdefault("mcp", {}).setdefault("servers", [])


def listing() -> list[dict]:
    return list(_servers())


def get(sid: str) -> Optional[dict]:
    return next((s for s in _servers() if s["id"] == sid), None)


def _secret(sid: str, field: str) -> dict | str | None:
    raw = settings_store.get_secret("mcp", sid, field)
    if raw is None or field == "header":
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _put(sid: str, field: str, value: Any) -> None:
    settings_store.put_secret("mcp", sid, field, value if isinstance(value, str) else json.dumps(value))


def tool_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def _signed_in(tok: Any) -> bool:
    """A login that can still produce a token: unexpired, or with a refresh token the provider hasn't rejected."""
    return isinstance(tok, dict) and bool(tok.get("refresh_token") or tok.get("expires_at", 0) > time.time())


def view(s: dict) -> dict:
    """What the UI sees: never a token."""
    connected = _signed_in(_secret(s["id"], "tokens")) if s["auth"] == "oauth" else bool(_secret(s["id"], "header")) if s["auth"] == "header" else True
    return {"id": s["id"], "name": s["name"], "url": s["url"], "auth": s["auth"], "enabled": s.get("enabled", True), "connected": connected}


def add(name: str, url: str, auth: str, header_name: str = "Authorization", header_value: str = "") -> dict:
    if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
        raise ValueError("Enter the server's full http(s) URL")
    if auth not in ("oauth", "header", "none"):
        raise ValueError("auth must be oauth, header or none")
    base = re.sub(r"[^a-z0-9_-]+", "-", (name or urlparse(url).hostname or "mcp").lower()).strip("-") or "mcp"
    sid, n = base, 2
    while get(sid):
        sid, n = f"{base}-{n}", n + 1
    entry = {"id": sid, "name": sid, "url": url, "auth": auth, "enabled": True}
    if auth == "header":
        if not header_value:
            raise ValueError("Header value required")
        entry["header_name"] = header_name or "Authorization"
        _put(sid, "header", header_value)
    _servers().append(entry)
    settings_store.save()
    return entry


def remove(sid: str) -> bool:
    s = get(sid)
    if not s:
        return False
    _servers().remove(s)
    settings_store.drop_secrets("mcp", sid)
    settings_store.save()
    return True


def set_enabled(sid: str, enabled: bool) -> bool:
    s = get(sid)
    if not s:
        return False
    s["enabled"] = enabled
    settings_store.save()
    return True


# ---- OAuth ----------------------------------------------------------------
async def _json(c: httpx.AsyncClient, url: str) -> Optional[dict]:
    try:
        r = await c.get(url)
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


async def discover(c: httpx.AsyncClient, url: str) -> dict:
    """Protected-resource metadata -> authorization-server metadata (RFC 9728 / 8414)."""
    u = urlparse(url)
    origin = f"{u.scheme}://{u.netloc}"
    prm = (await _json(c, f"{origin}/.well-known/oauth-protected-resource{u.path.rstrip('/')}")
           or await _json(c, f"{origin}/.well-known/oauth-protected-resource") or {})
    issuer = (prm.get("authorization_servers") or [origin])[0].rstrip("/")
    meta = (await _json(c, f"{issuer}/.well-known/oauth-authorization-server")
            or await _json(c, f"{issuer}/.well-known/openid-configuration"))
    if not meta or not meta.get("authorization_endpoint") or not meta.get("token_endpoint"):
        raise ValueError("This server doesn't advertise OAuth. Use a header/API key instead.")
    return {"meta": meta, "resource": prm.get("resource") or url, "scopes": prm.get("scopes_supported") or []}


async def _register(c: httpx.AsyncClient, meta: dict, redirect: str) -> dict:
    if not meta.get("registration_endpoint"):
        raise ValueError("This server needs a pre-registered OAuth client, which desk can't create. Use a header/API key.")
    r = await c.post(meta["registration_endpoint"], json={
        "client_name": "desk-agent", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "token_endpoint_auth_method": "none"})
    r.raise_for_status()
    return r.json()


def redirect_uri(base: str) -> str:
    return (config.PUBLIC_URL or base).rstrip("/") + CALLBACK_PATH


async def start(sid: str, base: str) -> str:
    """Begin the login for server `sid`; returns the provider's authorize URL."""
    s = get(sid)
    if not s or s["auth"] != "oauth":
        raise ValueError("Not an OAuth server")
    redirect = redirect_uri(base)
    async with _client() as c:
        d = await discover(c, s["url"])
        client = _secret(sid, "client")
        if not client or client.get("redirect") != redirect:  # re-register when the public URL changed
            client = {**await _register(c, d["meta"], redirect), "redirect": redirect}
            _put(sid, "client", client)
    now = time.time()
    for k in [k for k, v in _pending.items() if now - v["ts"] > _TTL]:
        del _pending[k]
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    _pending[state] = {"id": sid, "verifier": verifier, "redirect": redirect, "ts": now}
    q = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect, "state": state,
         "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(),
         "code_challenge_method": "S256", "resource": d["resource"]}
    if d["scopes"]:
        q["scope"] = " ".join(d["scopes"])
    return d["meta"]["authorization_endpoint"] + ("&" if "?" in d["meta"]["authorization_endpoint"] else "?") + urlencode(q)


def _store_tokens(sid: str, tok: dict, old: Optional[dict] = None) -> None:
    if not tok.get("access_token"):
        raise ValueError("The server returned no access token")
    _put(sid, "tokens", {"access_token": tok["access_token"],
                         "refresh_token": tok.get("refresh_token") or (old or {}).get("refresh_token", ""),
                         "expires_at": time.time() + float(tok.get("expires_in") or 3600)})


def _token_body(client: dict, body: dict) -> tuple[dict, Optional[tuple[str, str]]]:
    if client.get("client_secret"):
        return body, (client["client_id"], client["client_secret"])
    return {**body, "client_id": client["client_id"]}, None


async def finish(state: str, code: str) -> dict:
    """OAuth callback: swap the code for tokens. Raises ValueError for an unknown/expired state."""
    p = _pending.pop(state, None)
    if not p or time.time() - p["ts"] > _TTL:
        raise ValueError("This login link expired. Start again from desk's settings.")
    s, client = get(p["id"]), _secret(p["id"], "client")
    if not s or not client:
        raise ValueError("That server was removed.")
    async with _client() as c:
        meta = (await discover(c, s["url"]))["meta"]
        body, basic = _token_body(client, {"grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect"],
                                           "code_verifier": p["verifier"]})
        r = await c.post(meta["token_endpoint"], data=body, auth=basic)
    if r.status_code != 200:
        raise ValueError(f"Token exchange failed ({r.status_code}): {r.text[:200]}")
    _store_tokens(p["id"], r.json())
    return s


async def _bearer(s: dict) -> Optional[str]:
    async with _locks.setdefault(s["id"], asyncio.Lock()):
        return await _fresh(s)


async def _fresh(s: dict) -> Optional[str]:
    tok = _secret(s["id"], "tokens")
    if not tok:
        return None
    left = tok["expires_at"] - time.time()
    if left > _MARGIN:
        return tok["access_token"]
    current = tok["access_token"] if left > 60 else None  # still usable if the refresh can't happen
    client = _secret(s["id"], "client")
    if not tok.get("refresh_token") or not client:
        return current
    try:
        async with _client() as c:
            meta = (await discover(c, s["url"]))["meta"]
            body, basic = _token_body(client, {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
            r = await c.post(meta["token_endpoint"], data=body, auth=basic)
        if r.status_code in (400, 401):  # refresh token rejected: show the server as signed out so it can be reconnected
            _put(s["id"], "tokens", {**tok, "refresh_token": ""})
        if r.status_code != 200:
            return current
        _store_tokens(s["id"], r.json(), tok)
        return r.json()["access_token"]
    except (httpx.HTTPError, ValueError):
        return current


# ---- per-run config ---------------------------------------------------------
def enabled() -> list[dict]:
    return [s for s in _servers() if s.get("enabled", True)]


async def config_file() -> Optional[str]:
    """Write an `--mcp-config` file (0600) for the enabled servers that have credentials; the caller deletes it."""
    out: dict[str, dict] = {}
    for s in enabled():
        if s["auth"] == "oauth":
            if tok := await _bearer(s):
                out[s["id"]] = {"type": "http", "url": s["url"], "headers": {"Authorization": f"Bearer {tok}"}}
        elif s["auth"] == "header":
            if val := _secret(s["id"], "header"):
                out[s["id"]] = {"type": "http", "url": s["url"], "headers": {s.get("header_name", "Authorization"): val}}
        else:
            out[s["id"]] = {"type": "http", "url": s["url"]}
    if not out:
        return None
    fd, path = tempfile.mkstemp(prefix="mcp-", suffix=".json", dir=str(settings_store.CONFIG_PATH.parent))
    with os.fdopen(fd, "w") as f:
        json.dump({"mcpServers": out}, f)
    return path
