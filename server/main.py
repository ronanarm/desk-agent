"""FastAPI + WebSocket surface for the desk agent."""
from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Optional

import httpx
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from loguru import logger
from pydantic import BaseModel

from . import config
from .db import Database
from .events import EventHub
from .orchestrator import TaskOrchestrator
from .voice_pipeline import VoiceAgent
from .claude_sessions import digest as claude_digest
from .setup_api import router as setup_router
from .workers import web_worker

UI_DIR = config.BASE_DIR / "ui"


# ---- request models -----------------------------------------------------
class TaskCreate(BaseModel):
    goal: str
    worker_type: str = "auto"


class AnswerIn(BaseModel):
    reply: str


class ToneIn(BaseModel):
    name: str = "wake"


class BrowserIn(BaseModel):
    action: str
    url: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    text: Optional[str] = None
    key: Optional[str] = None


db = Database()
hub = EventHub()
orch = TaskOrchestrator(db, hub)
voice: Optional[VoiceAgent] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global voice
    config.ensure_dirs()
    await db.connect()
    voice = VoiceAgent(orch, hub)
    orch.on_attention = _attention
    await orch.start()
    logger.info(f"desk-agent listening on {config.HOST}:{config.PORT}")
    yield
    if voice:
        await voice.shutdown()
    await orch.shutdown()
    await db.close()


async def _attention(spoken: str, task: dict) -> None:
    from .notify import push

    if voice:
        await voice.speak_alert(spoken)
    title = "Task needs attention" if (task or {}).get("status") == "waiting_for_human" else "Task update"
    if task:
        title = f"[{(task.get('status') or '').replace('_', ' ')}] {task.get('id', '')}".strip()
    await push(hub, title, spoken[:300], task)


app = FastAPI(title="Desk Agent", lifespan=lifespan)
app.include_router(setup_router)


# ---- voice --------------------------------------------------------------
@app.post("/api/offer")
async def offer(request: dict) -> JSONResponse:
    if voice is None:
        raise HTTPException(503, "voice not ready")
    try:
        from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequest

        req = SmallWebRTCRequest(**(request or {}))
        answer = await voice.handle_offer(req)
        return JSONResponse(answer)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("offer failed")
        raise HTTPException(500, str(exc)[:300])


# ---- events -------------------------------------------------------------
@app.websocket("/ws/events")
async def ws_events(ws: WebSocket) -> None:
    await ws.accept()
    await hub.register(ws)
    try:
        tasks = await orch.list(50)
        await ws.send_json({"type": "snapshot", "tasks": tasks})
        while True:
            msg = await ws.receive_text()
            if msg.strip() == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.debug("events socket closed")
    finally:
        await hub.unregister(ws)


@app.post("/api/wake/arm")
async def arm_mic() -> dict:
    """Manual 'listen now' — opens the wake window without the wake word."""
    if voice is None or not voice.task:
        raise HTTPException(409, "no live voice session")
    ok = await voice.arm()
    return {"ok": ok, "listening": voice.listening}


@app.post("/api/tone")
async def play_tone(body: ToneIn) -> dict:
    """Play wake/sleep/alert pip on the live voice session (debug + UI test button)."""
    if voice is None or not voice.task:
        raise HTTPException(409, "no live voice session")
    ok = await voice.play_named_tone(body.name)
    return {"ok": ok, "name": body.name}


# ---- tasks --------------------------------------------------------------
@app.get("/api/tasks")
async def list_tasks(limit: int = 50) -> dict:
    return {"tasks": await orch.list(limit)}


@app.post("/api/tasks")
async def create_task(body: TaskCreate) -> dict:
    try:
        return await orch.dispatch(body.goal, body.worker_type)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str) -> dict:
    task = await orch.get(task_id)
    if not task:
        raise HTTPException(404, "no such task")
    return task


@app.post("/api/tasks/{task_id}/answer")
async def answer_task(task_id: str, body: AnswerIn) -> dict:
    try:
        return await orch.answer(task_id, body.reply)
    except KeyError as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict:
    return await orch.cancel(task_id)


@app.get("/api/tasks/{task_id}/events")
async def task_events(task_id: str, limit: int = 100) -> dict:
    return {"events": await db.events_for(task_id, limit)}


# ---- manual browser takeover -------------------------------------------
@app.get("/api/tasks/{task_id}/frame")
async def browser_frame(task_id: str) -> Response:
    session = web_worker.get_session(task_id)
    if not session or not session.page:
        raise HTTPException(409, "no live browser for this task")
    try:
        jpeg = await asyncio.wait_for(session.screenshot(), timeout=8)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"frame failed: {exc}")
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/tasks/{task_id}/browser-info")
async def browser_info(task_id: str) -> dict:
    session = web_worker.get_session(task_id)
    if not session or not session.page:
        raise HTTPException(409, "no live browser for this task")
    return {
        "url": session.page.url,
        "title": await session.page.title(),
        "viewport": {"width": config.BROWSER_VIEWPORT[0], "height": config.BROWSER_VIEWPORT[1]},
    }


@app.post("/api/tasks/{task_id}/browser")
async def browser_input(task_id: str, body: BrowserIn) -> dict:
    session = web_worker.get_session(task_id)
    if not session or not session.page:
        raise HTTPException(409, "no live browser for this task")
    page = session.page
    try:
        if body.action == "goto" and body.url:
            await page.goto(body.url, wait_until="domcontentloaded", timeout=45000)
        elif body.action == "click" and body.x is not None and body.y is not None:
            await page.mouse.click(body.x, body.y)
            await page.wait_for_timeout(400)
        elif body.action == "type" and body.text:
            await page.keyboard.type(body.text, delay=25)
        elif body.action == "key" and body.key:
            await page.keyboard.press(body.key)
        elif body.action == "reload":
            await page.reload(wait_until="domcontentloaded")
        elif body.action == "done_login":
            await orch.answer(task_id, "logged in manually — continue")
            return {"ok": True, "url": page.url}
        else:
            raise HTTPException(400, "unsupported browser action")
        return {"ok": True, "url": page.url}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, str(exc)[:300])


@app.get("/api/claude-sessions")
async def claude_sessions(days: float = 7, limit: int = 20) -> dict:
    """Compact roll-up of Claude Code sessions (readable by the operator, not raw logs)."""
    return {"days": days, "digest": await asyncio.to_thread(claude_digest, days, limit, 4000)}


# ---- health -------------------------------------------------------------
@app.get("/api/health")
async def health() -> dict:
    async with httpx.AsyncClient(timeout=6) as client:
        out: dict[str, Any] = {
            "voice_connected": bool(voice and voice.task),
            "listening": bool(voice and voice.listening),
            "wake_word": config.WAKE_WORD,
            "wake_sleep_secs": config.WAKE_SLEEP_SECS,
            "tts_mode": config.TTS_MODE,
            "checks": {},
        }

        async def probe(name: str, url: str) -> None:
            try:
                r = await client.get(url)
                out["checks"][name] = "ok" if r.status_code < 400 else f"http {r.status_code}"
            except Exception as exc:  # noqa: BLE001
                out["checks"][name] = f"down ({type(exc).__name__})"

        await probe("stt", config.STT_BASE_URL.rstrip("/") + "/models")
        if config.TTS_MODE == "clone":
            await probe("tts", config.CLONE_TTS_URL.rstrip("/") + "/health")
        else:
            await probe("tts", config.TTS_BASE_URL.replace("/v1", "").rstrip("/") + "/health")
        await probe("router", config.ROUTER_BASE_URL.rstrip("/") + "/models")
    out["ok"] = all(v == "ok" for v in out["checks"].values())
    return out


# ---- UI -----------------------------------------------------------------
@app.get("/")
async def index() -> FileResponse:
    return FileResponse(UI_DIR / "index.html")


@app.get("/setup")
async def setup_page() -> FileResponse:
    return FileResponse(UI_DIR / "setup.html")


@app.get("/api/notify/test")
async def notify_test() -> dict:
    from .notify import push

    await push(hub, "Desk agent", "This is a test notification from your desk agent.", None)
    return {"ok": True}


@app.get("/favicon.ico")
async def favicon() -> Response:
    return Response(status_code=204)
