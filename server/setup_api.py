"""First-run setup + connector management API (the /setup wizard talks to this)."""
from __future__ import annotations

import asyncio
import shutil
import subprocess
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from server import config, settings_store
from server.connectors import calendar as cal
from server.connectors import mail, search, sshkeys

router = APIRouter(prefix="/api/setup", tags=["setup"])


class Operator(BaseModel):
    name: str = ""
    wake_word: str = "jarvis"


class MailIn(BaseModel):
    label: str = ""
    imap_host: str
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
    url: str = ""
    enabled: bool = True


class NotifyIn(BaseModel):
    browser: bool = True
    ntfy_url: str = ""
    ntfy_topic: str = ""


class VoiceIn(BaseModel):
    tts_mode: str = "clone"
    clone_url: str = ""
    kokoro_voice: str = "bm_george"


def _find(kind: str, item_id: str) -> Optional[dict]:
    for item in settings_store.get().get(kind, []):
        if item["id"] == item_id:
            return item
    return None


@router.get("")
async def state() -> dict:
    data = settings_store.public()
    data["paths"] = {"data": str(config.DATA_DIR), "workdirs": str(config.WORKDIR_ROOT)}
    data["claude_status"] = _claude_status()
    return data


def _claude_status() -> dict:
    cli = config.CLAUDE_CLI_PATH or shutil.which("claude") or ""
    if not cli:
        return {"installed": False, "logged_in": False}
    try:
        out = subprocess.run([cli, "auth", "status"], capture_output=True, text=True, timeout=20).stdout
        import json as _json

        info = _json.loads(out)
        return {
            "installed": True,
            "logged_in": bool(info.get("loggedIn")),
            "email": info.get("email"),
            "plan": info.get("subscriptionType"),
            "path": cli,
        }
    except Exception as exc:  # noqa: BLE001
        return {"installed": True, "logged_in": False, "error": str(exc)[:160], "path": cli}


# ---- operator / voice ---------------------------------------------------
@router.post("/operator")
async def set_operator(body: Operator) -> dict:
    settings_store.update({"operator": {"name": body.name, "wake_word": body.wake_word or "jarvis"}})
    return {"ok": True}


@router.post("/voice")
async def set_voice(body: VoiceIn) -> dict:
    settings_store.update({"voice": body.model_dump()})
    return {"ok": True}


# ---- mail ---------------------------------------------------------------
@router.post("/mail")
async def add_mail(body: MailIn) -> dict:
    if not body.imap_host or not body.username:
        raise HTTPException(400, "imap_host and username are required")
    account = settings_store.add_account(
        "mail",
        {
            "label": body.label or body.username,
            "imap_host": body.imap_host,
            "imap_port": body.imap_port,
            "smtp_host": body.smtp_host or body.imap_host.replace("imap.", "smtp."),
            "smtp_port": body.smtp_port,
            "username": body.username,
            "password": body.password,
        },
    )
    result = await asyncio.to_thread(mail.test, account)
    return {"ok": result.get("ok", False), "account": {k: v for k, v in account.items() if "password" not in k}, "test": result}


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
    return {"ok": True, "status": _claude_status()}


@router.post("/search")
async def set_search(body: SearchIn) -> dict:
    settings_store.update({"search": {"url": body.url, "enabled": body.enabled, "provider": "searxng"}})
    result = await asyncio.to_thread(search.test, body.url) if body.enabled else {"ok": True}
    return {"ok": result.get("ok", False), "test": result}


@router.post("/notify")
async def set_notify(body: NotifyIn) -> dict:
    settings_store.update({"notify": body.model_dump()})
    return {"ok": True}


@router.post("/complete")
async def complete() -> dict:
    settings_store.update({"setup_complete": True})
    return {"ok": True, "state": settings_store.public()}


@router.get("/checks")
async def checks() -> dict:
    """Everything the wizard shows as a status list."""
    data = settings_store.get()
    out: dict[str, Any] = {
        "mail": [{"id": a["id"], "label": a.get("label"), **(await asyncio.to_thread(mail.test, a))} for a in data.get("mail", [])],
        "calendar": [{"id": c["id"], "label": c.get("label"), **(await asyncio.to_thread(cal.test, c))} for c in data.get("calendar", [])],
        "ssh": [{"id": s["id"], "label": s.get("label"), **(await asyncio.to_thread(sshkeys.test, s))} for s in data.get("ssh", [])],
        "claude": _claude_status(),
        "search": await asyncio.to_thread(search.test, None) if search.configured() else {"ok": False, "error": "not configured"},
    }
    return out
