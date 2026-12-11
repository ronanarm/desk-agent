"""Devices: the shared browser, computer use and the login vault agents use (server/tools/devices.py).

Settings → Devices manages the vault (logins, 2FA seeds, passkeys), turns each tool on or off, shows
live agent browser sessions (to watch, or to log in by hand) and plays back recordings.
"""
from __future__ import annotations

import asyncio

from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from credentials.broker import broker
from server import settings_store
from server.tools import browser, computer, devices, recorder


class Toggles(BaseModel):
    browser: bool | None = None
    computer: bool | None = None
    vault: bool | None = None
    recordings: bool | None = None
    web_task: bool | None = None
    record_web: bool | None = None


class Login(BaseModel):
    service: str
    username: str = ""
    password: str = ""
    totp: str = ""
    url: str = ""
    note: str = ""
    reveal: bool = False


class OpenIn(BaseModel):
    url: str = ""


def _passkeys() -> list[dict]:
    return [{"rp": p.get("rpId", ""), "id": p.get("credentialId", ""), "user": p.get("userName") or p.get("userDisplayName") or "",
             "uses": p.get("signCount", 0)} for p in broker.passkeys()]


def _state() -> dict:
    d = settings_store.get().get("devices") or {}
    sessions = [{"id": k, "url": s.page.url if s.page else "", "recording": bool(s.recorder), "agent": k.startswith("b")}
                for k, s in browser.SESSIONS.items()]
    return {"tools": {n: d.get(n, True) is not False for n in devices.NAMES}, "record_web": d.get("record_web", True) is not False,
            "computer": computer.status(), "ffmpeg": recorder.ffmpeg(), "sessions": sessions,
            "recordings": browser.recordings()[:50], "vault": broker.entries(), "passkeys": _passkeys(),
            "trash": broker.trashed(), "trashed_recordings": browser.trashed_recordings()}


def setup(app, ctx) -> None:
    @app.get("/api/devices")
    async def state() -> dict:
        return await asyncio.to_thread(_state)

    @app.put("/api/devices")
    async def toggle(body: Toggles) -> dict:
        settings_store.update({"devices": body.model_dump(exclude_none=True)})
        return await asyncio.to_thread(_state)

    @app.post("/api/vault")
    async def save_login(body: Login) -> dict:
        service = body.service.strip().lower()
        if not service or ":" in service:
            raise HTTPException(400, "give the login a name without ':'")
        if body.totp:
            try:
                broker.put(service, "totp", body.totp.replace(" ", "").upper())
                broker.totp(service)
            except Exception:  # noqa: BLE001
                broker.drop(service, "totp")
                raise HTTPException(400, "the 2FA secret must be the base32 setup key (letters A-Z and digits 2-7)")
        for kind in ("username", "password", "url", "note"):
            if value := getattr(body, kind).strip() if kind != "password" else body.password:
                broker.put(service, kind, value)
        if body.reveal:
            broker.put(service, "reveal", "1")
        else:
            broker.drop(service, "reveal")
        if not any(e["service"] == service for e in broker.entries()):
            raise HTTPException(400, "nothing to save")
        return await asyncio.to_thread(_state)

    @app.delete("/api/vault/{service}")
    async def drop_login(service: str) -> dict:
        if ":" in service or not broker.trash(service):
            raise HTTPException(404, "no such login")
        return await asyncio.to_thread(_state)

    @app.delete("/api/passkeys/{rp}/{cred_id:path}")
    async def drop_passkey(rp: str, cred_id: str) -> dict:
        broker.trash(f"passkey:{rp}", cred_id)
        return await asyncio.to_thread(_state)

    @app.post("/api/vault/restore/{trash_id}")
    async def restore(trash_id: str) -> dict:
        if not broker.restore(trash_id):
            raise HTTPException(404, "nothing to restore")
        return await asyncio.to_thread(_state)

    @app.post("/api/recordings/{name}/restore")
    async def restore_recording(name: str) -> dict:
        if not browser.restore_recording(name):
            raise HTTPException(404, "nothing to restore")
        return await asyncio.to_thread(_state)

    @app.post("/api/devices/browser")
    async def open_browser(body: OpenIn) -> dict:
        s = await browser.open_session(body.url)
        return {"id": s.task_id, "url": s.page.url}

    @app.delete("/api/devices/browser/{sid}")
    async def close_browser(sid: str) -> dict:
        if s := browser.SESSIONS.get(sid):
            await s.stop()
        return await asyncio.to_thread(_state)

    @app.post("/api/devices/computer/access")
    async def computer_access() -> dict:
        return await asyncio.to_thread(computer.request_access)

    @app.post("/api/devices/computer/screenshot")
    async def computer_shot() -> Response:
        import base64

        out = await computer.run({"action": "screenshot"})
        return Response(base64.b64decode(out["image"]), media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/recordings/{name}")
    async def recording(name: str):
        if not (f := browser.recording_file(name)):
            raise HTTPException(404, "no such recording")
        return FileResponse(f, media_type="video/webm" if f.suffix == ".webm" else "video/mp4")

    @app.delete("/api/recordings/{name}")
    async def drop_recording(name: str) -> dict:
        if f := browser.recording_file(name):
            browser.trash_recording(f)
        return await asyncio.to_thread(_state)
