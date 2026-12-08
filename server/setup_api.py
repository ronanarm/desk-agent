"""First-run setup + connector management API (the /setup wizard talks to this)."""
from __future__ import annotations

import asyncio
import json
import subprocess
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from server import config, settings_store
from server.connectors import calendar as cal
from server.connectors import mail, sshkeys
from server.providers.claude_cli import ClaudeCLI
from server.tools import web

router = APIRouter(prefix="/api/setup", tags=["setup"])


class Operator(BaseModel):
    name: str = ""
    wake_word: str = "jarvis"


class MailIn(BaseModel):
    label: str = ""
    imap_host: str = ""
    imap_port: int = 993
    smtp_host: str = ""
    smtp_port: int = 587
    username: str
    password: str = ""


class CalendarIn(BaseModel):
    label: str = ""
    url: str
    username: str = ""
    password: str = ""


class SshIn(BaseModel):
    label: str = ""
    host: str
    user: str
    port: int = 22
    private_key: str = ""


class ClaudeIn(BaseModel):
    mode: str = "subscription"  # subscription | api
    api_key: str = ""


class SearchIn(BaseModel):
    provider: str = "auto"  # auto | searxng | brave | tavily | duckduckgo
    url: str = ""
    api_key: str = ""
    enabled: bool = True


class TtsIn(BaseModel):
    provider: str = "auto"  # auto | kokoro | clone | edge | openai | custom | browser
    base_url: str = ""
    model: str = ""
    voice: str = ""
    api_key: str = ""


class RemoteIn(BaseModel):
    public_url: str = ""


class NotifyIn(BaseModel):
    browser: bool = True
    ntfy_url: str = ""
    ntfy_topic: str = ""


def _find(kind: str, item_id: str) -> Optional[dict]:
    for item in settings_store.get().get(kind, []):
        if item["id"] == item_id:
            return item
    return None


@router.get("")
async def state() -> dict:
    data = settings_store.public()
    data["paths"] = {"data": str(config.DATA_DIR), "workdirs": str(config.WORKDIR_ROOT)}
    data["claude_status"] = await asyncio.to_thread(_claude_status)
    return data


def _claude_status() -> dict:
    cli = ClaudeCLI().binary()
    if not cli:
        return {"installed": False, "logged_in": False}
    try:
        out = subprocess.run([cli, "auth", "status"], capture_output=True, text=True, timeout=20).stdout
        info = json.loads(out)
        return {
            "installed": True,
            "logged_in": bool(info.get("loggedIn")),
            "email": info.get("email"),
            "plan": info.get("subscriptionType"),
            "path": cli,
        }
    except Exception as exc:  # noqa: BLE001
        return {"installed": True, "logged_in": False, "error": str(exc)[:160], "path": cli}


# ---- operator ---------------------------------------------------
@router.post("/operator")
async def set_operator(body: Operator) -> dict:
    settings_store.update({"operator": {"name": body.name, "wake_word": body.wake_word or "jarvis"}})
    return {"ok": True}


# ---- mail ---------------------------------------------------------------
@router.get("/mail/guess")
async def guess_mail(email: str) -> dict:
    return mail.guess(email)


@router.post("/mail")
async def add_mail(body: MailIn, save_anyway: bool = False) -> dict:
    if not body.username:
        raise HTTPException(400, "enter the email address")
    g = mail.guess(body.username)
    account = {"id": "", "label": body.label or body.username, "username": body.username,
               "imap_host": body.imap_host or g["imap_host"], "imap_port": body.imap_port or g["imap_port"],
               "smtp_host": body.smtp_host or g["smtp_host"], "smtp_port": body.smtp_port or g["smtp_port"]}
    result = await asyncio.to_thread(mail.test, account, body.password)  # test before storing anything
    if not result["ok"] and not save_anyway:
        return {"ok": False, "test": result, "account": account}
    saved = settings_store.add_account("mail", {**{k: v for k, v in account.items() if k != "id"}, "password": body.password})
    return {"ok": result["ok"], "account": {k: v for k, v in saved.items() if "password" not in k}, "test": result}


@router.delete("/mail/{item_id}")
async def del_mail(item_id: str) -> dict:
    return {"ok": settings_store.remove_account("mail", item_id)}


@router.post("/mail/{item_id}/test")
async def test_mail(item_id: str) -> dict:
    item = _find("mail", item_id)
    if not item:
        raise HTTPException(404, "unknown account")
    return await asyncio.to_thread(mail.test, item)


# ---- calendar -----------------------------------------------------------
@router.post("/calendar")
async def add_calendar(body: CalendarIn) -> dict:
    if not body.url:
        raise HTTPException(400, "url is required")
    entry = settings_store.add_account(
        "calendar",
        {"label": body.label or "calendar", "url": body.url, "username": body.username, "password": body.password},
    )
    result = await asyncio.to_thread(cal.test, entry)
    return {"ok": result.get("ok", False), "calendar": entry, "test": result}


@router.delete("/calendar/{item_id}")
async def del_calendar(item_id: str) -> dict:
    return {"ok": settings_store.remove_account("calendar", item_id)}


@router.post("/calendar/{item_id}/test")
async def test_calendar(item_id: str) -> dict:
    item = _find("calendar", item_id)
    if not item:
        raise HTTPException(404, "unknown calendar")
    return await asyncio.to_thread(cal.test, item)


# ---- ssh ----------------------------------------------------------------
@router.post("/ssh")
async def add_ssh(body: SshIn) -> dict:
    if not body.host or not body.user:
        raise HTTPException(400, "host and user are required")
    entry = settings_store.add_account(
        "ssh",
        {
            "label": body.label or f"{body.user}@{body.host}",
            "host": body.host,
            "user": body.user,
            "port": body.port,
            "private_key": body.private_key,
        },
    )
    result = await asyncio.to_thread(sshkeys.test, entry)
    return {"ok": result.get("ok", False), "target": entry, "test": result}


@router.delete("/ssh/{item_id}")
async def del_ssh(item_id: str) -> dict:
    return {"ok": settings_store.remove_account("ssh", item_id)}


@router.post("/ssh/{item_id}/test")
async def test_ssh(item_id: str) -> dict:
    item = _find("ssh", item_id)
    if not item:
        raise HTTPException(404, "unknown target")
    return await asyncio.to_thread(sshkeys.test, item)


# ---- claude / search / notify ------------------------------------------
@router.post("/claude")
async def set_claude(body: ClaudeIn) -> dict:
    if body.api_key:
        settings_store.put_secret("claude", "primary", "api_key", body.api_key)
    settings_store.update({"claude": {"mode": body.mode, "has_api_key": bool(body.api_key) or
                                      bool(settings_store.get_secret("claude", "primary", "api_key"))}})
    return {"ok": True, "status": await asyncio.to_thread(_claude_status)}


async def _search_test() -> dict:
    hits = await web.search("open source software", 3)
    return {"ok": bool(hits), "backend": web.backend(), "results": len(hits)}


@router.post("/search")
async def set_search(body: SearchIn) -> dict:
    if body.api_key:
        settings_store.put_secret("search", "main", "api_key", body.api_key)
    settings_store.update({"search": {"url": body.url.rstrip("/"), "enabled": body.enabled, "provider": body.provider,
                                      "has_api_key": bool(settings_store.get_secret("search", "main", "api_key"))}})
    web._cache.clear()
    result = await _search_test()
    return {"ok": result["ok"], "test": result}


@router.post("/notify")
async def set_notify(body: NotifyIn) -> dict:
    settings_store.update({"notify": body.model_dump()})
    return {"ok": True}


@router.get("/tts")
async def tts_options() -> dict:
    from server.voice import TTS_PRESETS

    return {"presets": TTS_PRESETS, "current": settings_store.get()["voice"]["tts"]}


@router.post("/tts")
async def set_tts(body: TtsIn) -> dict:
    """Save the TTS provider, then synthesize a sentence so the wizard can report and play it."""
    import base64

    from server import voice as voice_mod
    from server.main import voice

    if body.provider not in voice_mod.TTS_PRESETS and body.provider != "auto":
        raise HTTPException(400, "unknown provider")
    if body.api_key:
        settings_store.put_secret("tts", "main", "api_key", body.api_key)
    settings_store.update({"voice": {"tts": {
        "provider": body.provider, "base_url": body.base_url.strip(), "model": body.model.strip(), "voice": body.voice.strip(),
        "has_api_key": bool(settings_store.get_secret("tts", "main", "api_key"))}}})
    voice.tts = None
    voice._kokoro_failed = False
    try:
        pcm = await voice.synth("Systems online. This is how I sound.")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "provider": voice.provider(), "error": str(exc)[:200] or type(exc).__name__}
    if pcm is None:
        return {"ok": voice.provider() == "browser", "provider": voice.provider(), "browser": True,
                "error": "" if voice.provider() == "browser" else "provider unavailable — the browser will speak instead"}
    return {"ok": True, "provider": voice.provider(), "audio": base64.b64encode(pcm).decode()}


def _caddyfile(host: str, upstream: str) -> str:
    return (f"{host or 'desk.example.com'} {{\n\tencode zstd gzip\n\treverse_proxy {upstream} {{\n\t\tflush_interval -1\n"
            "\t\ttransport http {\n\t\t\tread_timeout 1h\n\t\t\twrite_timeout 1h\n\t\t}\n\t}\n}\n")


def _remote_state() -> dict:
    from urllib.parse import urlparse

    from server import main

    url = main.public_url()
    host = urlparse(url).hostname or ""
    token = main.refresh_auth()
    return {"public_url": url, "host": host, "required": bool(token), "token": token, "port": config.PORT, "from_env": bool(config.PUBLIC_URL),
            "caddy_host": _caddyfile(host, f"127.0.0.1:{config.PORT}"), "caddy_docker": _caddyfile(host, "agent:8088"),
            "mic_ok": url.startswith("https://") or not url}


@router.get("/remote")
async def remote_state() -> dict:
    return _remote_state()


@router.post("/remote")
async def set_remote(body: RemoteIn, response: Response) -> dict:
    """Reaching the desk through a proxy at this URL turns the access token on (generated once, kept in data/token)."""
    from urllib.parse import urlparse

    url = body.public_url.strip().rstrip("/")
    if url and "://" not in url:
        url = "https://" + url
    if url and not urlparse(url).hostname:
        raise HTTPException(400, "not a valid URL")
    settings_store.update({"remote": {"public_url": url}})
    state = _remote_state()
    if state["token"]:  # keep this browser signed in
        response.set_cookie("desk_token", state["token"], httponly=True, samesite="lax", max_age=90 * 86400)
    return state


@router.post("/complete")
async def complete() -> dict:
    settings_store.update({"setup_complete": True})
    return {"ok": True, "state": settings_store.public()}


@router.get("/checks")
async def checks() -> dict:
    """Everything the wizard shows as a status list."""
    data = settings_store.get()
    t = asyncio.to_thread
    mail_r, cal_r, ssh_r, claude, search = await asyncio.gather(  # in parallel: each check is bounded by its own timeout
        asyncio.gather(*(t(mail.test, a) for a in data.get("mail", []))),
        asyncio.gather(*(t(cal.test, c) for c in data.get("calendar", []))),
        asyncio.gather(*(t(sshkeys.test, x) for x in data.get("ssh", []))),
        t(_claude_status), _search_test())
    pick = lambda items, res: [{"id": i["id"], "label": i.get("label"), **r} for i, r in zip(items, res)]  # noqa: E731
    out: dict[str, Any] = {"mail": pick(data.get("mail", []), mail_r), "calendar": pick(data.get("calendar", []), cal_r),
                           "ssh": pick(data.get("ssh", []), ssh_r), "claude": claude, "search": search}
    return out
