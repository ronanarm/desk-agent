"""FastAPI + WebSocket surface for the desk agent."""
from __future__ import annotations

import asyncio
import base64
from urllib.parse import quote
import functools
import gzip
import hashlib
import hmac
import html
import json
import ipaddress
import secrets
import stat
import subprocess
import time
import uuid
from pathlib import Path
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Optional

import httpx
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from loguru import logger
from pydantic import BaseModel

from . import __version__, agents_hub, artifact_site, artifacts, auth, briefing, config, links, mcp, mcp_oauth, providers, schedules, settings_store, spaces, update, uploads, worktrees
from . import ext, groups, profiles, signin
from . import claude_sessions, desk_context, plan_usage, projects_home
from .claude_sessions import digest as claude_digest
from .db import TERMINAL, Database
from .director import Director
from .events import EventHub
from .orchestrator import TaskOrchestrator, classify, public
from .providers.openai_api import PRESETS
from .setup_api import router as setup_router
from .tools import web
from .voice import Voice, Session as VoiceSession, available as voice_available

UI_DIR = config.BASE_DIR / "ui"
GOAL_HINTS = ("until ", "overnight", "over the next", "keep ", "every day", "every hour", "every week", "monitor",
              "long-term", "long term", "ongoing", "make sure", "goal:", "achieve", "by the end of", "track ")


class CommandIn(BaseModel):
    text: str
    mode: str = "auto"  # auto | ask | task | goal
    kind: str = "auto"
    tier: str = "auto"
    provider: str = ""
    cwd: str = ""
    route: bool = False  # pick the project / personal space from the text when no cwd is given
    parent: str = ""  # continue a chat session: same folder, linked to the previous turn
    group: str = ""  # the project task (group of threads) this starts in; empty sorts it automatically
    access: str = ""  # plan | edit | full: what the agent may do (empty: the executor's default, full)
    model: str = ""  # an exact model for the chosen executor, instead of the tier's


class SendIn(BaseModel):
    text: str
    now: bool = False  # interrupt the running turn instead of queueing behind it
    access: Optional[str] = None
    provider: Optional[str] = None
    tier: Optional[str] = None
    kind: Optional[str] = None
    model: Optional[str] = None


class TaskIn(BaseModel):
    goal: str
    kind: str = "auto"
    worker_type: str = ""  # legacy alias of kind
    tier: str = "auto"
    provider: str = ""
    cwd: str = ""
    title: str = ""


class GoalIn(BaseModel):
    objective: str
    title: str = ""
    criteria: str = ""
    workspace: str = ""
    max_usd: Optional[float] = None
    max_tasks: Optional[int] = None


class GoalPatch(BaseModel):
    title: Optional[str] = None
    objective: Optional[str] = None
    criteria: Optional[str] = None
    workspace: Optional[str] = None
    max_usd: Optional[float] = None
    max_tasks: Optional[int] = None
    notes: Optional[str] = None


class TextIn(BaseModel):
    reply: str = ""
    text: str = ""

    @property
    def value(self) -> str:
        return (self.reply or self.text).strip()


class MemoryIn(BaseModel):
    text: str
    kind: str = "fact"
    pinned: bool = False


class MemoryPatch(BaseModel):
    text: Optional[str] = None
    kind: Optional[str] = None
    pinned: Optional[bool] = None


class ApiIn(BaseModel):
    preset: str = ""
    id: str = ""
    label: str = ""
    base_url: str = ""
    api_key: str = ""
    models: dict[str, str] = {}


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
director = Director(db, hub, orch)
voice = Voice(db, orch, director)


def _loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in ("localhost", "")


def public_url() -> str:
    """Where browsers reach this desk from outside. Profiles share the main desk's address, under their own path."""
    url = config.PUBLIC_URL
    if not url and not config.PROFILE:
        url = (settings_store.get().get("remote") or {}).get("public_url", "")
    elif not url:
        try:
            url = (json.loads((config.PARENT_DATA / "config.json").read_text()).get("remote") or {}).get("public_url", "")
        except (OSError, ValueError):
            pass
    return url.rstrip("/") + config.WEB_PREFIX if url else ""


def refresh_auth() -> str:
    global TOKEN
    TOKEN = desk_context.TOKEN = auth_token()
    return TOKEN


def auth_token() -> str:
    """DESK_TOKEN, or a generated one persisted in data/ when exposed beyond loopback."""
    if config.TOKEN:
        return config.TOKEN
    if _loopback(config.HOST) and not public_url() and not auth.configured() and not config.PROFILE:
        return ""
    path = config.DATA_DIR / "token"
    if not path.exists():
        config.ensure_dirs()
        path.write_text(secrets.token_urlsafe(24))
        path.chmod(0o600)
    return path.read_text().strip()


TOKEN = ""


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    refresh_auth()
    await db.connect()
    orch.on_attention = _attention
    await orch.start()
    await director.start()
    await ext.start(_ctx())
    try:
        if n := await groups.backfill(db):
            logger.info(f"sorted {n} earlier threads into tasks")
    except Exception as exc:  # noqa: BLE001 — sorting old threads is a convenience
        logger.warning(f"task backfill failed: {exc}")
    art = None
    if config.ARTIFACT_PORT and not config.PROFILE:
        import uvicorn

        art = uvicorn.Server(uvicorn.Config(artifact_site.app, host=config.HOST, port=config.ARTIFACT_PORT, log_level="warning"))
        art.install_signal_handlers = lambda: None
        bg_art = asyncio.create_task(art.serve())
    bg = [asyncio.create_task(briefing.loop(db, hub, voice)), asyncio.create_task(profiles.follow_parent() if config.PROFILE else update.loop(db, hub)),
          asyncio.create_task(schedules.loop(db, _run_schedule)), asyncio.create_task(projects_home.loop(db))]
    if not config.PROFILE:
        await profiles.start()
    logger.info(f"desk-agent {__version__} on http://{config.HOST}:{config.PORT}")
    if TOKEN:
        logger.info(f"API token required — {'DESK_TOKEN' if config.TOKEN else config.DATA_DIR / 'token'}")
    yield
    signin.cancel()
    await profiles.stop()
    if art:
        art.should_exit = True
        await bg_art
    for t in bg:
        t.cancel()
    await ext.stop()
    await director.shutdown()
    await orch.shutdown()  # waits for task handles before the DB closes
    from .workers import web_worker

    await web_worker.shutdown()
    await db.close()


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(db=db, hub=hub, orch=orch, director=director, run_command=lambda *a, **k: _run_command(*a, **k))


async def _attention(spoken: str, task: dict) -> None:
    from .notify import push

    await voice.alert(spoken, task)
    status = (task or {}).get("status", "")
    title = {"waiting_for_human": "Needs you", "blocked": "Goal needs you", "done": "Goal complete",
             "failed": "Task failed", "paused": "Goal paused"}.get(status, "Desk agent")
    actions, click = _actions(task or {})
    await push(hub, title, spoken[:300], task, actions, click)


def _actions(task: dict) -> tuple[list, str]:
    """Phone buttons that answer straight from the notification; only when desk has a public URL."""
    base = public_url()
    if not base:
        return [], ""
    tid, gid, status = task.get("id"), task.get("goal_id"), task.get("status")
    if status == "waiting_for_human" and tid:
        if (task.get("meta") or {}).get("question_kind") == "approval":
            return [("http", "Approve", links.url(base, "task", tid, "approve")), ("http", "Reject", links.url(base, "task", tid, "reject")),
                    ("view", "Open", base)], base
        return [("view", "Reply", links.page(base, "task", tid))], base
    if status in ("blocked", "paused") and gid:
        return [("view", "Reply", links.page(base, "goal", gid))], base
    return [], base


app = FastAPI(title="Desk Agent", version=__version__, lifespan=lifespan)
ext.load(app, _ctx())
app.include_router(setup_router)
app.include_router(profiles.router)
app.include_router(signin.router)
app.add_middleware(GZipMiddleware, minimum_size=1500, compresslevel=5)  # 9 costs several times the CPU for a few percent


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _same_origin(headers: Any) -> bool:
    """Block cross-site requests and DNS rebinding: browsers always send Origin on cross-origin calls."""
    host = headers.get("host", "")
    origin = headers.get("origin", "")
    if origin and origin.split("://", 1)[-1] != host:
        return False
    if not TOKEN:  # without a token, only loopback Host names are trusted
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        return name in LOCAL_HOSTS or not host
    return True


def _authorized(headers: Any, cookies: Any, query: Any) -> bool:
    if not _same_origin(headers):
        return False
    if not TOKEN:
        return True
    bearer = headers.get("authorization", "")  # a proxy's Basic auth header must not shadow our token
    supplied = (bearer[7:].strip() if bearer.startswith("Bearer ") else "") or cookies.get("desk_token", "") or query.get("token", "")
    return bool(supplied) and hmac.compare_digest(supplied, TOKEN) or auth.valid_session(cookies.get(auth.COOKIE, ""))


@app.middleware("http")
async def auth_mw(request: Request, call_next):
    path = request.url.path
    if path == mcp_oauth.CALLBACK_PATH:  # arrives cross-site from the provider; the one-time `state` is the credential
        return await call_next(request)
    if path.startswith("/api/") or path in ("/", "/setup", "/mcp"):
        if not _same_origin(request.headers):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        if (path.startswith("/api/") or path == "/mcp") and path not in ("/api/auth", "/api/login") and not _authorized(request.headers, request.cookies, request.query_params):
            return JSONResponse({"detail": "token required"}, status_code=401)
    return await call_next(request)


app.add_middleware(profiles.Gateway)  # last added, so outermost: a profile's traffic skips everything above


@app.get("/api/auth")
async def auth_check(request: Request, response: Response) -> dict:
    ok = _authorized(request.headers, request.cookies, request.query_params)
    if TOKEN and ok:  # lets pages that can't send headers (setup, snapshots) stay signed in
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        response.set_cookie("desk_token", TOKEN, httponly=True, samesite="lax", secure=secure, max_age=90 * 86400)
    return {"required": bool(TOKEN), "ok": ok, "mode": "password" if auth.configured() else "token"}


class LoginIn(BaseModel):
    username: str
    password: str


def _secure(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


@app.post("/api/login")
async def login(body: LoginIn, request: Request, response: Response) -> dict:
    client = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "?")
    if not auth.allow_attempt(client):
        raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
    if not auth.configured() or not await asyncio.to_thread(auth.check_password, body.username, body.password):
        auth.failed(client)
        raise HTTPException(401, "Wrong username or password")
    response.set_cookie(auth.COOKIE, auth.make_session(auth.username()), httponly=True, samesite="lax",
                        secure=_secure(request), max_age=auth.SESSION_DAYS * 86400)
    return {"ok": True}


@app.post("/api/logout")
async def logout(response: Response) -> dict:
    response.delete_cookie(auth.COOKIE)
    response.delete_cookie("desk_token")
    return {"ok": True}


class AccountIn(BaseModel):
    username: str = ""
    password: str = ""
    current: str = ""


@app.get("/api/account")
async def account() -> dict:
    return {"configured": auth.configured(), "username": auth.username()}


@app.put("/api/account")
async def set_account(body: AccountIn, request: Request, response: Response) -> dict:
    if auth.configured() and not await asyncio.to_thread(auth.check_password, auth.username(), body.current):
        raise HTTPException(403, "Current password is wrong")
    user = body.username.strip() or auth.username()
    if not user or len(body.password) < 8:
        raise HTTPException(400, "Pick a username and a password of at least 8 characters")
    await asyncio.to_thread(auth.set_credentials, user, body.password)
    refresh_auth()
    response.set_cookie(auth.COOKIE, auth.make_session(user), httponly=True, samesite="lax",
                        secure=_secure(request), max_age=auth.SESSION_DAYS * 86400)
    return {"configured": True, "username": user}


@app.delete("/api/account")
async def clear_account(current: str = "") -> dict:
    if auth.configured() and not await asyncio.to_thread(auth.check_password, auth.username(), current):
        raise HTTPException(403, "Current password is wrong")
    auth.clear()
    refresh_auth()
    return {"configured": False, "username": ""}


# ---- events -------------------------------------------------------------
@app.websocket("/ws/events")
async def ws_events(ws: WebSocket) -> None:
    if not _authorized(ws.headers, ws.cookies, ws.query_params):
        await ws.close(code=4401)
        return
    await ws.accept()

    async def snapshot() -> dict:
        return {"type": "snapshot", "tasks": [public(t) for t in await orch.list(100)],
                "goals": await db.list_goals(light=True), "read": await db.seen_state()}
    try:
        await hub.register(ws, snapshot)
        while True:
            if (await ws.receive_text()).strip() == "ping":
                await hub.send(ws, {"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        logger.debug("events socket closed")
    finally:
        await hub.unregister(ws)


# ---- read state ---------------------------------------------------------
class SeenIn(BaseModel):
    id: str
    at: float  # updated_at of what was on screen (server time, so device clocks don't matter)


@app.post("/api/seen")
async def mark_seen(body: SeenIn) -> dict:
    if not 0 < len(body.id) <= 64 or body.id.startswith("_"):
        raise HTTPException(400, "bad id")
    at = await db.mark_seen(body.id, min(body.at, time.time()))
    await hub.broadcast({"type": "seen", "id": body.id, "at": at})
    return {"id": body.id, "at": at}


# ---- the one input box --------------------------------------------------
async def _run_command(text: str, mode: str = "auto", kind: str = "auto", tier: str = "auto", provider: str = "",
                       cwd: str = "", meta: Optional[dict] = None, route: bool = False, group: str = "",
                       access: str = "", model: str = "") -> dict:
    text = text.strip()
    if not text:
        raise HTTPException(400, "say something")
    words = uploads.plain(text)
    routed = {}
    if route and not cwd:
        recent: dict[str, list[str]] = {}
        for t in await db.list_tasks(300, light=True):
            if not (t["meta"] or {}).get("parent") and (p := groups.scope(t["cwd"])):
                recent.setdefault(p, []).append(t["title"] or t["goal"])
        cwd, why = await spaces.pick(words, recent)
        routed = {"routed": {"cwd": cwd, "why": why}}
    if not (meta or {}).get("parent"):  # a new thread: file it under a task in its project
        meta = {**(meta or {}), "group": group.strip()[:60] or groups.pick(words, await groups.existing(db, groups.scope(cwd)))}
    if mode == "auto":
        low = f" {words.lower()} "
        mode = "goal" if any(h in low for h in GOAL_HINTS) else "task"
    meta = {**(meta or {}), **{k: v for k, v in (("access", access), ("model", model)) if v}}
    # every new thread in a git project gets its own worktree (and branch), so parallel sessions never edit the same checkout.
    # Keyword classification misses plain requests ("add a dark mode toggle"), so only web/research/explicit-ask are skipped.
    if "parent" not in meta and cwd and worktrees.enabled() and (mode == "goal" or (mode != "ask" and kind != "ask" and (classify(words, cwd) if kind == "auto" else kind) not in ("web", "research"))):
        if wt := await asyncio.to_thread(worktrees.ensure, groups.scope(cwd) or cwd, f"{groups.label(words)}-{uuid.uuid4().hex[:4]}"):
            cwd, meta = wt["path"], {**meta, "worktree": wt}
    try:
        if mode == "goal":
            goal = await director.create(text.removeprefix("goal:").strip(), workspace=cwd, meta={k: meta[k] for k in ("group", "worktree") if k in meta} if meta else None)
            return {"type": "goal", "goal": goal, **routed}
        if mode == "ask" and kind == "auto":
            kind = "research" if classify(words) == "research" else "ask"
        task = await orch.submit(text, kind=kind, tier=tier, provider=provider, cwd=cwd, meta=meta)
        return {"type": "task", "task": public(task), **routed}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/command")
async def command(body: CommandIn) -> dict:
    meta, cwd = None, body.cwd
    if body.parent:
        prev = await db.get_task(body.parent)
        if not prev:
            raise HTTPException(404, "no such task")
        meta, cwd = {"parent": prev["id"]}, cwd or prev["cwd"]
    return await _run_command(body.text, body.mode, body.kind, body.tier, body.provider, cwd, meta=meta, route=body.route and not body.parent,
                              group=body.group, access=body.access, model=body.model)


# ---- sessions: talk to one like a terminal agent --------------------------
@app.post("/api/sessions/{root_id}/send")
async def session_send(root_id: str, body: SendIn) -> dict:
    if not body.text.strip():
        raise HTTPException(400, "empty message")
    try:
        return await orch.send(root_id, body.text.strip(), now=body.now, access=body.access, provider=body.provider,
                               tier=body.tier, kind=body.kind, model=body.model)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/sessions/{root_id}/stop")
async def session_stop(root_id: str) -> dict:
    return {"stopped": await orch.stop(root_id)}


@app.delete("/api/sessions/{root_id}/queue/{index}")
async def session_unqueue(root_id: str, index: int) -> dict:
    try:
        return {"queue": await orch.unqueue(root_id, index)}
    except KeyError as exc:
        raise HTTPException(404, str(exc))


@app.get("/api/sessions/{root_id}/transcript")
async def session_transcript(root_id: str) -> dict:
    """Every turn's full reply and live steps (tool calls, results, the agent's own words)."""
    turns = await orch.session_turns(root_id)
    if not turns:
        raise HTTPException(404, "no such session")
    ids = [t["id"] for t in turns]
    steps, results = await db.steps_for(ids), await db.results_for(ids)
    return {"turns": [{"id": t["id"], "result": results.get(t["id"], ""), "steps": steps.get(t["id"], [])} for t in turns]}


@app.post("/api/tasks/{task_id}/fork")
async def fork_task(task_id: str, body: SendIn) -> dict:
    await _task(task_id)
    try:
        return public(await orch.fork(task_id, body.text.strip() or "Continue from here.", access=body.access,
                                      provider=body.provider, tier=body.tier, kind=body.kind))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class GroupRename(BaseModel):
    project: str = ""
    old: str
    new: str


@app.post("/api/threads/{thread_id}/group")
async def move_thread(thread_id: str, body: TextIn) -> dict:
    if not body.value:
        raise HTTPException(400, "name the task")
    if t := await db.get_task(thread_id):
        await groups.assign(db, "task", t, body.value)
        await orch._publish(thread_id)
    elif g := await db.get_goal(thread_id):
        await groups.assign(db, "goal", g, body.value)
        await director._publish(thread_id)
    else:
        raise HTTPException(404, "no such thread")
    return {"ok": True, "group": body.value[:60]}


class ArchiveIn(BaseModel):
    archived: bool = True


async def _thread(thread_id: str) -> tuple[str, dict]:
    if t := await db.get_task(thread_id):
        return "task", t
    if g := await db.get_goal(thread_id):
        return "goal", g
    raise HTTPException(404, "no such thread")


async def _save_thread(kind: str, thread_id: str, **fields) -> None:
    await (db.update_goal if kind == "goal" else db.update_task)(thread_id, **fields)
    await (director if kind == "goal" else orch)._publish(thread_id)


@app.post("/api/threads/{thread_id}/rename")
async def rename_thread(thread_id: str, body: TextIn) -> dict:
    if not body.value:
        raise HTTPException(400, "give it a name")
    kind, _ = await _thread(thread_id)
    await _save_thread(kind, thread_id, title=body.value[:120])
    return {"ok": True}


@app.post("/api/threads/{thread_id}/archive")
async def archive_thread(thread_id: str, body: ArchiveIn) -> dict:
    kind, _ = await _thread(thread_id)
    await _save_thread(kind, thread_id, meta=lambda m: {k: v for k, v in m.items() if k != "archived"} | ({"archived": True} if body.archived else {}))
    return {"ok": True}


class PinIn(BaseModel):
    pinned: bool = True


@app.post("/api/threads/{thread_id}/pin")
async def pin_thread(thread_id: str, body: PinIn) -> dict:
    kind, _ = await _thread(thread_id)
    await _save_thread(kind, thread_id, meta=lambda m: {k: v for k, v in m.items() if k != "pinned"} | ({"pinned": True} if body.pinned else {}))
    return {"ok": True}


@app.delete("/api/threads/{thread_id}")
async def delete_thread(thread_id: str) -> dict:
    """A thread and everything in it: a chat's turns, or a goal and the tasks it ran."""
    kind, _ = await _thread(thread_id)
    rows = await (db.list_tasks(-1, thread_id, light=True) if kind == "goal" else orch.session_turns(thread_id))
    ids = [t["id"] for t in rows] or ([] if kind == "goal" else [thread_id])
    for t in rows:
        if t["status"] not in TERMINAL:
            await orch.cancel(t["id"])
    if kind == "goal":
        await director.set_status(thread_id, "cancelled")
        await db.delete_goal(thread_id)
    if ids:
        await db.delete_tasks(ids)
    await hub.broadcast({"type": "deleted", "ids": [thread_id, *ids]})
    return {"ok": True, "deleted": len(ids) + (kind == "goal")}


@app.post("/api/groups/rename")
async def rename_group(body: GroupRename) -> dict:
    try:
        n = await groups.rename(db, body.project, body.old, body.new)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "moved": n}


# ---- tasks --------------------------------------------------------------
@app.get("/api/tasks")
async def list_tasks(limit: int = 100, goal_id: Optional[str] = None) -> dict:
    return {"tasks": [public(t) for t in await db.list_tasks(limit, goal_id, light=True)]}


@app.post("/api/tasks")
async def create_task(body: TaskIn) -> dict:
    try:
        return public(await orch.submit(body.goal, body.worker_type or body.kind, body.tier, body.provider,
                                        body.title, cwd=body.cwd))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


async def _task(task_id: str) -> dict:
    t = await orch.get(task_id)
    if not t:
        raise HTTPException(404, "no such task")
    return t


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str) -> dict:
    return await _task(task_id)


@app.post("/api/tasks/{task_id}/answer")
async def answer_task(task_id: str, body: TextIn) -> dict:
    try:
        return public(await orch.answer(task_id, body.value))
    except KeyError as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict:
    await _task(task_id)
    return public(await orch.cancel(task_id))


@app.post("/api/tasks/{task_id}/retry")
async def retry_task(task_id: str) -> dict:
    await _task(task_id)
    return public(await orch.retry(task_id))


@app.post("/api/tasks/{task_id}/followup")
async def followup_task(task_id: str, body: TextIn) -> dict:
    await _task(task_id)
    if not body.value:
        raise HTTPException(400, "empty message")
    return public(await orch.followup(task_id, body.value))


def _shimmed(f: Path, scope: str, download: bool) -> bytes:
    data = f.read_bytes()
    return artifacts.with_shim(data, scope) if f.suffix.lower() in (".html", ".htm") and not download else data


def _artifact(f: Path, scope: str, download: bool, headers: dict) -> Response:
    if f.suffix.lower() in artifacts.VIDEO_EXT:
        return FileResponse(f, media_type=artifacts.mime(f), headers=headers)
    return Response(_shimmed(f, scope, download), media_type=artifacts.mime(f), headers=headers)


class ArtifactStoreIn(BaseModel):
    task_id: str = ""
    root: str = ""
    data: dict


@app.post("/api/artifact-store")
async def artifact_store(body: ArtifactStoreIn) -> dict:
    scope = f"t:{(await _task(body.task_id))['id']}" if body.task_id else f"p:{_project_root(body.root)}"
    if len(json.dumps(body.data)) > 1_000_000:
        raise HTTPException(413, "too large")
    artifacts.store_put(scope, body.data)
    return {"ok": True}


@app.get("/api/tasks/{task_id}/files/{path:path}")
async def task_file(task_id: str, request: Request, path: str, download: bool = False) -> Response:
    t = await _task(task_id)
    f = artifacts.resolve(t["cwd"], path)
    if not f:
        raise HTTPException(404, "file not found or too large")
    headers = {"Content-Disposition": f'attachment; filename="{f.name}"'} if download else {}
    # generated pages run in an opaque origin, never as part of the dashboard origin
    headers["Content-Security-Policy"] = artifacts.csp(f"{request.url.scheme}://{request.url.netloc}")
    return await asyncio.to_thread(_artifact, f, f"t:{t['id']}", download, headers)


class ArtifactLinkIn(BaseModel):
    path: str
    task_id: str = ""
    root: str = ""


@app.post("/api/artifact-url")
async def artifact_url(body: ArtifactLinkIn, request: Request) -> dict:
    """Signed link to a page on the separate artifact origin ('' when that origin is off)."""
    root = (await _task(body.task_id))["cwd"] if body.task_id else str(_project_root(body.root))
    if not config.ARTIFACT_PORT or not artifacts.resolve(root, body.path):
        return {"url": ""}
    if not config.ARTIFACT_URL and _secure(request):  # an http origin inside an https dashboard is blocked as mixed content
        return {"url": ""}
    base = config.ARTIFACT_URL or f"http://{request.url.hostname}:{config.ARTIFACT_PORT}"
    return {"url": f"{base}/a/{artifact_site.mint(root)}/" + "/".join(quote(x) for x in body.path.split("/"))}


@app.get("/api/tasks/{task_id}/events")
async def task_events(task_id: str, limit: int = 200, after: int = 0) -> dict:
    return {"events": await db.events_for(task_id, limit, after)}


# ---- uploads ------------------------------------------------------------
@app.post("/api/uploads")
async def upload(name: str, request: Request) -> dict:
    """The raw file as the body; returns the path to name in a message."""
    try:
        return await uploads.save(name, request.stream())
    except uploads.TooLarge as exc:
        raise HTTPException(413, str(exc))


@app.get("/api/uploads/{ident}/{name}")
async def uploaded(ident: str, name: str) -> Response:
    f = uploads.resolve(ident, name)
    if not f:
        raise HTTPException(404, "no such file")
    mime = artifacts.mime(f)
    return FileResponse(f, media_type=mime, filename=f.name, content_disposition_type="inline" if mime.startswith("image/") else "attachment",
                        headers={"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})


# ---- goals --------------------------------------------------------------
@app.get("/api/goals")
async def list_goals(light: bool = False) -> dict:
    return {"goals": await db.list_goals(light=light)}


@app.post("/api/goals")
async def create_goal(body: GoalIn) -> dict:
    try:
        return await director.create(body.objective, body.title, body.criteria, body.workspace, body.max_usd, body.max_tasks)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


async def _goal(goal_id: str) -> dict:
    g = await db.get_goal(goal_id)
    if not g:
        raise HTTPException(404, "no such goal")
    return g


@app.get("/api/goals/{goal_id}")
async def get_goal(goal_id: str) -> dict:
    g = await _goal(goal_id)
    return {**g, "tasks": [public(t) for t in await db.list_tasks(200, goal_id, light=True)],
            "events": await db.events_for(goal_id, 60)}


@app.patch("/api/goals/{goal_id}")
async def patch_goal(goal_id: str, body: GoalPatch) -> dict:
    await _goal(goal_id)
    try:
        return await director.update(goal_id, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/goals/{goal_id}/answer")
async def answer_goal(goal_id: str, body: TextIn) -> dict:
    await _goal(goal_id)
    try:
        return await director.answer(goal_id, body.value)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/goals/{goal_id}/{action}")
async def goal_action(goal_id: str, action: str) -> dict:
    await _goal(goal_id)
    status = {"pause": "paused", "resume": "active", "cancel": "cancelled", "complete": "done"}.get(action)
    if action == "step":
        director.kick(goal_id)
        return await _goal(goal_id)
    if not status:
        raise HTTPException(400, "unknown action")
    return await director.set_status(goal_id, status)


@app.delete("/api/goals/{goal_id}")
async def delete_goal(goal_id: str) -> dict:
    await director.set_status(goal_id, "cancelled")
    await db.delete_goal(goal_id)
    return {"ok": True}


# ---- memory -------------------------------------------------------------
@app.get("/api/memory")
async def list_memory(q: str = "", limit: int = 200, kind: str = "") -> dict:
    return {"memories": await db.list_memories(q, limit, kind), "kinds": await db.memory_kinds()}


@app.get("/api/memory/preview")
async def preview_memory(q: str) -> dict:
    """Exactly the memory block a task with this prompt would be sent."""
    from .orchestrator import recall_block

    block = await recall_block(db, q)
    return {"block": block, "chars": len(block)}


@app.get("/api/memory/export")
async def export_memory() -> dict:
    return {"memories": await db.list_memories("", 100000)}


@app.delete("/api/memory")
async def prune_memory(kind: str, older_than_days: float = 30) -> dict:
    return {"deleted": await db.prune_memories(kind, older_than_days)}


@app.post("/api/memory")
async def add_memory(body: MemoryIn) -> dict:
    mid = await db.remember(body.text, body.kind, "operator", pinned=body.pinned)
    if not mid:
        raise HTTPException(400, "empty memory")
    return {"id": mid}


@app.patch("/api/memory/{mem_id}")
async def patch_memory(mem_id: int, body: MemoryPatch) -> dict:
    fields = {k: (int(v) if k == "pinned" else v) for k, v in body.model_dump().items() if v is not None}
    await db.update_memory(mem_id, **fields)
    return {"ok": True}


@app.delete("/api/memory/{mem_id}")
async def delete_memory(mem_id: int) -> dict:
    await db.forget(mem_id)
    return {"ok": True}


# ---- agents on this machine ----------------------------------------------
@app.get("/api/agents")
async def list_agents(days: float = 14, limit: int = 40) -> dict:
    ours = await db.session_ids()  # sessions the desk itself started are already in Tasks
    return {"agents": (await asyncio.to_thread(agents_hub.list_agents, days, limit, ours))[:limit]}


class CloudIn(BaseModel):
    session: str
    label: str = ""


@app.post("/api/agents/cloud")
async def add_cloud_session(body: CloudIn) -> dict:
    sid = body.session.strip().rstrip("/").split("/")[-1].split("?")[0]
    if not sid:
        raise HTTPException(400, "paste a session id or claude.ai/code URL")
    data = settings_store.get()
    data["cloud_sessions"] = [c for c in data.get("cloud_sessions", []) if c["id"] != sid]
    data["cloud_sessions"].insert(0, {"id": sid, "label": body.label.strip(), "added_at": time.time()})
    settings_store.save()
    agents_hub._cache.clear()
    return {"ok": True, "id": sid}


@app.delete("/api/agents/cloud/{sid}")
async def remove_cloud_session(sid: str) -> dict:
    data = settings_store.get()
    data["cloud_sessions"] = [c for c in data.get("cloud_sessions", []) if c["id"] != sid]
    settings_store.save()
    agents_hub._cache.clear()
    return {"ok": True}


@app.post("/api/agents/{source}/{agent_id}/message")
async def message_agent(source: str, agent_id: str, body: TextIn) -> dict:
    if not body.value:
        raise HTTPException(400, "empty message")
    agent = await asyncio.to_thread(agents_hub.find, source, agent_id)
    if not agent:
        raise HTTPException(404, "no such agent session")
    if source == "antigravity":
        from .providers.base import stream_lines
        from .providers.gemini_cli import Antigravity

        ag = Antigravity()
        ok, why = ag.available()
        if not ok:
            raise HTTPException(409, why)
        out = "\n".join([ln async for ln in stream_lines([ag.binary(), "send-message", agent_id, body.value], "", 60)])
        return {"ok": True, "output": out[:500]}
    if source == "claude-cloud":
        task = await orch.submit(body.value, kind="ask", provider="claude", title=f"☁ {agent['title'][:60]}",
                                 meta={"cloud_session": agent_id, "agent": f"{source}:{agent_id}"})
        return {"ok": True, "task": public(task)}
    cwd = agent["cwd"] if agent.get("cwd") and __import__("os").path.isdir(agent["cwd"]) else ""
    task = await orch.submit(body.value, kind="code", provider=source, title=f"→ {agent['title'][:60]}",
                             cwd=cwd, resume=agent_id, meta={"agent": f"{source}:{agent_id}"})
    return {"ok": True, "task": public(task)}


@app.get("/api/claude-sessions")
async def claude_sessions_digest(days: float = 7, limit: int = 20) -> dict:
    return {"days": days, "digest": await asyncio.to_thread(claude_digest, days, limit, 4000)}


# ---- executors, routing, settings ----------------------------------------
@app.get("/api/executors")
async def executors() -> dict:
    providers.invalidate()
    st = await asyncio.to_thread(providers.status)
    return {"executors": st, "routing": settings_store.get().get("routing"), "presets": PRESETS}


@app.get("/api/settings")
async def get_settings() -> dict:
    return settings_store.public()


@app.put("/api/settings")
async def put_settings(body: dict) -> dict:
    allowed = {k: v for k, v in (body or {}).items() if k in ("routing", "budget", "operator", "notify", "projects", "briefing", "update", "approvals", "projects_root", "mcp")}
    if "projects_root" in allowed:
        allowed["projects_root"] = str(allowed["projects_root"] or "").strip()
    access = ((body or {}).get("claude") or {}).get("access") if isinstance((body or {}).get("claude"), dict) else None
    if access in ("full", "lean"):  # only the access level; login mode and keys go through the setup wizard
        allowed["claude"] = {"access": access}
    if "routing" in allowed and isinstance(allowed["routing"], dict):
        # lists replace rather than merge
        r = settings_store.get()["routing"]
        for key in ("preference", "disabled"):
            if key in allowed["routing"]:
                r[key] = list(allowed["routing"].pop(key))
    settings_store.update(allowed)
    providers.invalidate()
    await orch.refresh_caps()  # a raised budget must lift the cap now, not at the next task start
    return settings_store.public()


@app.get("/api/mcp-servers")
async def mcp_servers() -> dict:
    from server.providers import claude_cli

    out: dict = {"servers": [], "managed": [mcp_oauth.view(s) for s in mcp_oauth.listing()]}
    binary = providers.registry()["claude"].binary()
    if not binary:
        return {**out, "error": "Claude Code isn't installed"}
    try:
        servers = await claude_cli.list_servers(binary)
    except Exception as e:
        return {**out, "error": f"claude mcp list failed: {e}"}
    allow = set((settings_store.get().get("mcp") or {}).get("allow") or [])
    return {**out, "servers": [dict(s, enabled=s["name"] in allow) for s in servers]}


class McpServerIn(BaseModel):
    name: str = ""
    url: str
    auth: str = "oauth"
    header_name: str = "Authorization"
    header_value: str = ""


def _base(request: Request) -> str:
    return public_url() or f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('host', request.url.netloc)}{config.WEB_PREFIX}"


@app.get("/api/mcp/servers")
async def mcp_list() -> dict:
    return {"managed": [mcp_oauth.view(s) for s in mcp_oauth.listing()]}


@app.post("/api/mcp/servers")
async def mcp_add(body: McpServerIn) -> dict:
    try:
        return mcp_oauth.view(mcp_oauth.add(body.name, body.url, body.auth, body.header_name, body.header_value))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/mcp/servers/{sid}/connect")
async def mcp_connect(sid: str, request: Request) -> dict:
    try:
        return {"url": await mcp_oauth.start(sid, _base(request))}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Couldn't reach the server: {e}")


@app.put("/api/mcp/servers/{sid}")
async def mcp_toggle(sid: str, body: dict) -> dict:
    if not mcp_oauth.set_enabled(sid, bool(body.get("enabled"))):
        raise HTTPException(404, "No such server")
    return {"ok": True}


@app.delete("/api/mcp/servers/{sid}")
async def mcp_remove(sid: str) -> dict:
    if not mcp_oauth.remove(sid):
        raise HTTPException(404, "No such server")
    return {"ok": True}


@app.get(mcp_oauth.CALLBACK_PATH)
async def mcp_callback(state: str = "", code: str = "", error: str = "") -> HTMLResponse:
    try:
        if error or not code:
            raise ValueError(error or "No authorization code returned")
        name = (await mcp_oauth.finish(state, code))["name"]
        msg, ok = f"Connected {name}.", True
    except (ValueError, httpx.HTTPError) as e:
        msg, ok = f"Couldn't connect: {e}", False
    return HTMLResponse(f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>desk</title><body style="font:16px system-ui;max-width:420px;margin:18vh auto;padding:0 20px;text-align:center">
<p>{html.escape(msg)}</p><p><a href="/#settings">Back to desk</a></p>
{'<script>setTimeout(()=>location.href="/#settings",1200)</script>' if ok else ''}""", status_code=200 if ok else 400)


@app.post("/api/apis")
async def add_api(body: ApiIn) -> dict:
    preset = PRESETS.get(body.preset, {})
    entry = {
        "id": (body.id or body.preset or f"api{secrets.token_hex(2)}").lower().replace(" ", "-"),
        "label": body.label or preset.get("label") or body.base_url,
        "base_url": body.base_url or preset.get("base_url", ""),
        "models": {**preset.get("models", {}), **{k: v for k, v in body.models.items() if v}},
        "api_key": body.api_key,
    }
    if not entry["base_url"]:
        raise HTTPException(400, "base_url or preset required")
    data = settings_store.get()
    data["apis"] = [a for a in data.get("apis", []) if a["id"] != entry["id"]]
    if entry["api_key"]:
        settings_store.put_secret("apis", entry["id"], "api_key", entry.pop("api_key"))
    else:
        entry.pop("api_key")
    entry["has_api_key"] = bool(settings_store.get_secret("apis", entry["id"], "api_key"))
    data["apis"].append(entry)
    settings_store.save()
    pref = data["routing"]["preference"]
    if "api" not in pref:
        pref.append("api")
        settings_store.save()
    providers.invalidate()
    return entry


@app.delete("/api/apis/{api_id}")
async def delete_api(api_id: str) -> dict:
    data = settings_store.get()
    data["apis"] = [a for a in data.get("apis", []) if a["id"] != api_id]
    settings_store.drop_secrets("apis", api_id)
    settings_store.save()
    providers.invalidate()
    return {"ok": True}


@app.post("/api/executors/{name}/test")
async def test_executor(name: str) -> dict:
    p = providers.registry().get(name)
    if not p:
        raise HTTPException(404, "unknown executor")
    start = time.time()
    try:
        model = providers.models_for(p).get("fast", "")
        res = await p.run(providers.RunSpec(prompt="Reply with exactly: ready", model=model, tools="none", timeout=90,
                                            max_turns=1, persist=False))
        ok = "ready" in res.text.lower()
        return {"ok": ok, "reply": res.text[:200], "model": res.model, "ms": int((time.time() - start) * 1000),
                "error": res.error}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:400], "ms": int((time.time() - start) * 1000)}


@app.get("/api/search")
async def search(q: str, limit: int = 6) -> dict:
    return {"backend": web.backend(), "results": await web.search(q, limit)}


@functools.lru_cache(maxsize=1)
def _build() -> str:
    """Short commit of a git install, so you can tell an update landed (the version number moves rarely)."""
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=config.BASE_DIR, capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


@app.get("/api/health")
async def health() -> dict:
    st = await asyncio.to_thread(providers.status)
    return {
        "ok": any(p["available"] for p in st), "version": __version__, "build": _build(),
        "executors": {p["name"]: p["available"] for p in st},
        "stats": await db.stats(), "search": web.backend(),
        "voice": {"status": voice.status, "sessions": len(voice.sessions)},
        "budget": settings_store.get().get("budget"), "spent": await db.spent_today(),
        "capped": sorted(providers._capped), "cooling": sorted(providers.cooling()),
        "plan": plan_usage.summary(),
    }


@app.get("/api/plan-usage")
async def plan_usage_status() -> dict:
    """Claude's plan limits as Claude Code last reported them, and whether desk is holding Claude back."""
    return plan_usage.summary()


async def _subscriptions() -> list[dict]:
    """Each attached flat-rate executor with what desk ran on it in the last 24 h and 7 days (list-price value)."""
    day, week = await db.provider_spend(86400), await db.provider_spend(7 * 86400)
    zero = {"usd": 0.0, "tasks": 0}
    return [{"name": p["name"], "label": p["label"], "day": day.get(p["name"], zero), "week": week.get(p["name"], zero)}
            for p in await asyncio.to_thread(providers.status)
            if p["available"] and p["enabled"] and providers.billing(p["name"]) == "subscription"]


_refreshing: set[asyncio.Task] = set()


@app.get("/api/usage")
async def usage(days: int = 14, tz: int = 0) -> dict:
    """Everything the top bar and dashboard charts draw: daily spend, the 7-day model split, plan windows and caps."""
    if providers.billing("claude") == "subscription" and (binary := providers.registry()["claude"].binary()):
        if plan_usage.known():  # answer with the last reading; a fresh one takes seconds and shows on the next poll
            t = asyncio.create_task(plan_usage.refresh(binary))
            _refreshing.add(t)
            t.add_done_callback(_refreshing.discard)
        else:
            await plan_usage.refresh(binary)
    return {**await db.usage(max(1, min(days, 60)), tz), "plan": plan_usage.summary(), "history": plan_usage.history(),
            "budget": settings_store.get().get("budget"), "spent": await db.spent_today(), "spent_week": await db.spent_today(7 * 86400),
            "capped": sorted(providers._capped), "subscriptions": await _subscriptions()}


@app.get("/api/update")
async def update_status(force: bool = False) -> dict:
    return await update.check(force)


@app.post("/api/update/apply")
async def update_apply(force: bool = False) -> dict:
    if not force and (await db.tasks_with_status("running", "queued") or await profiles.busy()):
        raise HTTPException(409, "tasks are running; an update restarts the app and interrupts them")
    res = await asyncio.to_thread(update.apply)
    if res["ok"]:
        async def later() -> None:
            await asyncio.sleep(1)  # let this answer reach the browser
            await update.restart()
        t = asyncio.create_task(later())
        _refreshing.add(t)
        t.add_done_callback(_refreshing.discard)
    return {**res, "restarting": res["ok"]}


@app.get("/api/briefing")
async def get_briefing(hours: float = 14) -> dict:
    return await briefing.build(db, hours)


@app.post("/api/briefing/send")
async def send_briefing() -> dict:
    """Deliver it now the way the scheduled one is: push, plus spoken on open voice sessions."""
    return await briefing.deliver(db, hub, voice)


@app.get("/api/budget")
async def budget_status() -> dict:
    spent = await db.spent_today()
    return {**settings_store.get().get("budget", {}), "spent": {k: round(v, 4) for k, v in spent.items()},
            "capped": sorted(providers._capped),
            "cooling": {k: round(v - time.time()) for k, v in providers.cooling().items()},
            "billing": {p["name"]: providers.billing(p["name"]) for p in providers.status()}}


@app.get("/api/notify/test")
async def notify_test() -> dict:
    from .notify import push

    await push(hub, "Desk agent", "This is a test notification from your desk agent.", None)
    return {"ok": True}


# ---- voice ------------------------------------------------------------------
@app.get("/api/voice")
async def voice_status() -> dict:
    missing = voice_available()
    return {"available": not missing, "detail": missing or voice.status, "status": voice.status,
            "tts": voice.provider() if voice.provider() != "kokoro" or voice.tts else "browser",
            "sessions": len(voice.sessions), "settings": settings_store.get()["voice"]}


@app.websocket("/ws/voice")
async def ws_voice(ws: WebSocket) -> None:
    if not _authorized(ws.headers, ws.cookies, ws.query_params):
        await ws.close(code=4401)
        return
    await ws.accept()
    if missing := voice_available():
        await ws.send_json({"type": "error", "text": missing})
        await ws.close()
        return
    try:
        if voice.status != "ready":
            await ws.send_json({"type": "state", "state": "loading"})
        await voice.load()
        session = VoiceSession(voice, ws)
    except Exception as exc:  # noqa: BLE001
        logger.exception("voice failed to start")
        await ws.send_json({"type": "error", "text": f"voice failed to start: {str(exc)[:200]}"})
        await ws.close()
        return
    voice.sessions.add(session)
    await session.set_state("sleeping")
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes"):
                await session.feed(msg["bytes"])
            elif msg.get("text"):
                await session.handle(json.loads(msg["text"]))
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        voice.sessions.discard(session)
        await session.barge_in()


# ---- live browser takeover -------------------------------------------------
def _browser_session(task_id: str) -> Any:
    from .workers import web_worker

    s = web_worker.get_session(task_id)
    if not s or not s.page:
        raise HTTPException(409, "no live browser for this task")
    return s


@app.get("/api/tasks/{task_id}/frame")
async def browser_frame(task_id: str) -> Response:
    s = _browser_session(task_id)
    try:
        jpeg = await asyncio.wait_for(s.screenshot(), timeout=8)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"frame failed: {exc}")
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/tasks/{task_id}/browser-info")
async def browser_info(task_id: str) -> dict:
    s = _browser_session(task_id)
    page = s.page
    return {"url": page.url, "title": await page.title(), "error": s.error,
            "viewport": {"width": config.BROWSER_VIEWPORT[0], "height": config.BROWSER_VIEWPORT[1]}}


@app.post("/api/tasks/{task_id}/browser")
async def browser_input(task_id: str, body: BrowserIn) -> dict:
    s = _browser_session(task_id)
    page = s.page
    try:
        if body.action == "goto" and body.url:
            s.error = ""
            await page.goto(body.url, wait_until="domcontentloaded", timeout=45000)
        elif body.action == "click" and body.x is not None and body.y is not None:
            await page.mouse.click(body.x, body.y)
        elif body.action == "type" and body.text:
            await page.keyboard.type(body.text, delay=25)
        elif body.action == "key" and body.key:
            await page.keyboard.press(body.key)
        elif body.action == "reload":
            await page.reload(wait_until="domcontentloaded")
        elif body.action == "done_login":
            await orch.answer(task_id, "logged in manually — continue")
        else:
            raise HTTPException(400, "unsupported browser action")
        return {"ok": True, "url": page.url}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, str(exc)[:300])


# ---- projects --------------------------------------------------------------
class ProjectIn(BaseModel):
    path: str
    create: bool = False


def _set_projects(paths: list[str]) -> dict:
    settings_store.update({"projects": paths})
    return settings_store.public()


@app.post("/api/projects")
async def add_project(body: ProjectIn) -> dict:
    raw = body.path.strip()
    if not raw:
        raise HTTPException(400, "enter a folder path")
    folder = Path(raw).expanduser()
    if not folder.is_dir():
        if not body.create:
            raise HTTPException(400, f"{folder} does not exist")
        folder.mkdir(parents=True, exist_ok=True)
    have = settings_store.get().get("projects", [])
    return _set_projects(have if raw in have else [*have, raw])


class NewProjectIn(BaseModel):
    name: str
    replace: str = ""  # a project whose folder is missing: point it here instead of adding a new one


class KeepIn(BaseModel):
    name: str = ""
    replace: str = ""


@app.post("/api/projects/new")
async def new_project(body: NewProjectIn) -> dict:
    """Make a fresh, git-tracked folder under the projects root and add it (or repoint a lost project)."""
    if not body.name.strip():
        raise HTTPException(400, "give the project a name")
    try:
        folder = await asyncio.to_thread(projects_home.new_folder, body.name)
    except OSError as exc:
        raise HTTPException(400, f"couldn't create the folder: {exc}") from exc
    out = await _adopt(str(folder), body.replace)
    return {**out, "path": str(folder)}


async def _adopt(folder: str, replace: str = "") -> dict:
    have = settings_store.get().get("projects", [])
    if replace and replace in have:
        return await relocate_project(RelocateIn(old=replace, new=folder))
    return _set_projects(have if folder in have else [*have, folder])


@app.get("/api/scratch")
async def list_scratch() -> dict:
    """Scratch folders tasks left work in (files or commits), newest first, with the task that made them."""
    items = await asyncio.to_thread(projects_home.scratch)
    out = []
    for it in items:
        t = await db.get_task(it["id"])
        g = await db.get_goal(t["goal_id"]) if t and t["goal_id"] else None
        out.append(projects_home.describe(it, t, g))
    return {"root": str(projects_home.root()), "scratch_root": str(projects_home.scratch_root()), "items": out}


@app.post("/api/scratch/{ident}/keep")
async def keep_scratch(ident: str, body: KeepIn) -> dict:
    """Move a scratch folder's work into the projects root as a project; its chats follow it."""
    try:
        src, dest = await asyncio.to_thread(projects_home.keep, ident, body.name)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(400, f"couldn't move it: {exc}") from exc
    # the clone inside first, then the scratch folder itself, as tasks recorded it and resolved
    for old in dict.fromkeys([str(src), str(projects_home.scratch_root() / ident), str(projects_home.scratch_dir_path(ident))]):
        await db.move_folder(old, str(dest))
    out = await _adopt(str(dest), body.replace)
    return {**out, "path": str(dest)}


@app.delete("/api/scratch/{ident}")
async def discard_scratch(ident: str) -> dict:
    try:
        await asyncio.to_thread(projects_home.discard, ident)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


class RelocateIn(BaseModel):
    old: str
    new: str


@app.get("/api/projects/missing")
async def missing_projects() -> dict:
    """Projects whose folder isn't on this machine, with same-named folders that might be it."""
    out = []
    for p in settings_store.get().get("projects", []):
        if not Path(p).expanduser().is_dir():
            _, cands = await asyncio.to_thread(spaces.resolve_folder, p)
            out.append({"path": p, "candidates": cands[:6]})
    return {"missing": out}


@app.post("/api/projects/relocate")
async def relocate_project(body: RelocateIn) -> dict:
    """Point a project at its real folder; its chats, goals and schedules follow."""
    new = Path(body.new.strip()).expanduser()
    if not new.is_dir():
        raise HTTPException(400, f"{new} does not exist")
    have = settings_store.get().get("projects", [])
    if body.old not in have:
        raise HTTPException(404, "no such project")
    old_full = str(Path(body.old).expanduser())
    await db.move_folder(old_full, str(new))
    if body.old != old_full:
        await db.move_folder(body.old, str(new))
    out = _set_projects(list(dict.fromkeys(str(new) if p == body.old else p for p in have)))
    for g in await db.list_goals():  # goals that stopped to ask where this folder went carry on
        if g["status"] == "blocked" and "workspace_candidates" in (g["meta"] or {}) and g["workspace"] == str(new):
            await director.answer(g["id"], str(new))
    return out


@app.delete("/api/projects")
async def remove_project(path: str) -> dict:
    return _set_projects([p for p in settings_store.get().get("projects", []) if p != path])


def _project_root(root: str) -> Path:
    allowed = [Path(p).expanduser().resolve() for p in settings_store.get().get("projects", [])] + [spaces.personal_dir().resolve()]
    path = Path(root).expanduser().resolve()
    if path not in allowed:
        raise HTTPException(403, "not a project folder")
    return path


@app.get("/api/projects/files")
async def project_files(root: str, sub: str = "") -> dict:
    base = _project_root(root)
    folder = (base / sub).resolve()
    if folder != base and base not in folder.parents or not folder.is_dir():
        raise HTTPException(404, "no such folder")
    return {"root": str(base), "sub": str(folder.relative_to(base)) if folder != base else "", "entries": await asyncio.to_thread(_entries, folder)}


def _entries(folder: Path) -> list[dict]:
    out = []
    for e in folder.iterdir():
        if e.name.startswith(".") or e.name in artifacts.SKIP_DIRS:
            continue
        try:
            st = e.stat()
        except OSError:  # a dangling link or a file that just went away must not hide the rest of the folder
            continue
        out.append({"name": e.name, "dir": stat.S_ISDIR(st.st_mode), "size": st.st_size if stat.S_ISREG(st.st_mode) else 0, "mtime": st.st_mtime})
    return sorted(out, key=lambda e: (not e["dir"], e["name"].lower()))[:500]


@app.get("/api/projects/f/{rid}/{path:path}")
async def project_file_path(rid: str, request: Request, path: str, download: bool = False) -> Response:
    """Same as /api/projects/file with the root in the URL path, so a page's relative CSS/JS/images resolve."""
    try:
        root = base64.urlsafe_b64decode(rid + "=" * (-len(rid) % 4)).decode()
    except ValueError:
        raise HTTPException(404, "file not found or too large")
    return await project_file(root, request, path, download)


@app.get("/api/projects/file")
async def project_file(root: str, request: Request, path: str, download: bool = False) -> Response:
    f = artifacts.resolve(str(_project_root(root)), path)
    if not f:
        raise HTTPException(404, "file not found or too large")
    headers = {"Content-Disposition": f'attachment; filename="{f.name}"'} if download else {}
    headers["Content-Security-Policy"] = artifacts.csp(f"{request.url.scheme}://{request.url.netloc}")
    return await asyncio.to_thread(_artifact, f, f"p:{_project_root(root)}", download, headers)


@app.get("/api/projects/suggest")
async def suggest_projects() -> dict:
    """Folders you have used with Claude Code recently, not yet added."""
    have = {str(Path(p).expanduser()) for p in settings_store.get().get("projects", [])}
    home = str(Path.home())
    seen: dict[str, None] = {}
    for sess in await asyncio.to_thread(claude_sessions.scan, 90, 200):  # may read hundreds of transcripts
        if sess.cwd and sess.cwd not in have and sess.cwd != home and Path(sess.cwd).is_dir():
            seen[sess.cwd] = None
    return {"folders": [f.replace(home, "~", 1) for f in list(seen)[:8]]}


# ---- schedules ------------------------------------------------------------
class ScheduleIn(BaseModel):
    prompt: str
    cron: str
    mode: str = "task"
    cwd: str = ""


async def _run_schedule(s: dict) -> dict:
    return await _run_command(s["prompt"], s["mode"], cwd=s["cwd"], meta={"scheduled": s["id"]})


@app.get("/api/schedules")
async def list_schedules() -> dict:
    return {"schedules": await db.list_schedules()}


@app.post("/api/schedules")
async def create_schedule(body: ScheduleIn) -> dict:
    if not body.prompt.strip():
        raise HTTPException(400, "say what to run")
    try:
        nxt = schedules.next_after(body.cron, time.time())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return await db.create_schedule(body.prompt.strip(), schedules.PRESETS.get(body.cron.strip().lower(), body.cron.strip()), nxt, body.mode, body.cwd)


@app.patch("/api/schedules/{sid}")
async def patch_schedule(sid: str, body: dict) -> dict:
    if not await db.get_schedule(sid):
        raise HTTPException(404, "no such schedule")
    return await db.update_schedule(sid, enabled=int(bool(body.get("enabled"))))  # type: ignore[return-value]


@app.post("/api/schedules/{sid}/run")
async def run_schedule_now(sid: str) -> dict:
    s = await db.get_schedule(sid)
    if not s:
        raise HTTPException(404, "no such schedule")
    res = await _run_schedule(s)
    await db.update_schedule(sid, last_run=time.time(), last_id=(res.get("task") or res.get("goal") or {}).get("id", ""))
    return res


@app.delete("/api/schedules/{sid}")
async def delete_schedule(sid: str) -> dict:
    await db.delete_schedule(sid)
    return {"ok": True}


# ---- MCP + phone replies ---------------------------------------------------
@app.get("/api/mcp")
async def mcp_info(request: Request, reveal: bool = False) -> dict:
    """What a client needs to connect: the URL, the tool list and, on request, the bearer token."""
    base = _base(request).rstrip("/")
    return {"url": f"{base}/mcp", "auth": bool(TOKEN), "token": TOKEN if reveal else "",
            "tools": [t["name"] for t in mcp.tools()], "stdio": "claude mcp add desk -- desk-agent mcp"}


@app.post("/mcp")
async def mcp_endpoint(request: Request) -> Response:
    try:
        msg = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, status_code=400)
    api = SimpleNamespace(db=db, orch=orch, director=director, version=__version__, task_id=request.query_params.get("task", ""),
                          command=lambda text, mode, cwd: _run_command(text, mode, cwd=cwd, route=True),
                          web=lambda text, tier: _web_task(text, tier))
    msgs = msg if isinstance(msg, list) else [msg]
    scope = request.query_params.get("scope", "")
    out = [r for r in [await mcp.handle(m, api, scope=scope if scope in mcp.SCOPES else "") for m in msgs] if r]
    if not out:
        return Response(status_code=202)
    return JSONResponse(out if isinstance(msg, list) else out[0])


async def _web_task(text: str, tier: str) -> dict:
    """A web task an agent started (web_task tool): filed under its own thread like any other."""
    r = await _run_command(text, "task", "web", tier if tier in ("fast", "standard", "deep") else "fast", meta={"by_agent": True})
    return r["task"]


async def _reply(kind: str, ident: str, text: str) -> str:
    """Deliver a signed-link reply, but only while the target is still waiting."""
    if kind == "task":
        await orch.answer(ident, text)  # KeyError unless waiting
    else:
        g = await db.get_goal(ident)
        if not g or g["status"] not in ("blocked", "paused") or not g["question"]:
            raise KeyError("goal is not waiting for an answer")
        await director.answer(ident, text)
    return "Sent."


def _page(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse('<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>Desk</title>'
                        '<style>body{font:17px/1.5 system-ui;max-width:520px;margin:12vh auto;padding:0 20px}textarea{width:100%;font:inherit;'
                        'padding:10px;box-sizing:border-box}button{font:inherit;padding:10px 18px;margin-top:10px}</style>' + body, status_code=status)


@app.post("/a/{kind}/{ident}/{act}")
async def signed_action(kind: str, ident: str, act: str, sig: str = "") -> HTMLResponse:
    if kind != "task" or act not in ("approve", "reject") or not links.verify(kind, ident, act, sig):
        return _page("<p>This link is invalid or has expired.</p>", 403)
    try:
        await _reply(kind, ident, "approve" if act == "approve" else "reject")
    except KeyError:
        return _page("<p>Already handled.</p>", 409)
    return _page(f"<p>{'Approved' if act == 'approve' else 'Rejected'}.</p>")


@app.get("/reply/{kind}/{ident}")
async def reply_form(kind: str, ident: str, sig: str = "") -> HTMLResponse:
    if kind not in ("task", "goal") or not links.verify(kind, ident, "reply", sig):
        return _page("<p>This link is invalid or has expired.</p>", 403)
    item = await (db.get_task(ident) if kind == "task" else db.get_goal(ident))
    q = (item or {}).get("question", "")
    if not q:
        return _page("<p>Nothing is waiting on you here.</p>", 409)
    return _page(f'<h3>{html.escape(q)}</h3><form method=post><textarea name=text rows=4 autofocus></textarea>'
                 '<button>Send</button></form>')


@app.post("/reply/{kind}/{ident}")
async def reply_submit(kind: str, ident: str, request: Request, sig: str = "") -> HTMLResponse:
    if kind not in ("task", "goal") or not links.verify(kind, ident, "reply", sig):
        return _page("<p>This link is invalid or has expired.</p>", 403)
    from urllib.parse import parse_qs

    text = (parse_qs((await request.body()).decode()).get("text") or [""])[0].strip()
    if not text:
        return _page("<p>Write an answer first.</p>", 400)
    try:
        await _reply(kind, ident, text)
    except KeyError:
        return _page("<p>Already handled.</p>", 409)
    return _page("<p>Sent. You can close this.</p>")


# ---- UI -------------------------------------------------------------------
_shell: dict[tuple, tuple[tuple, str, bytes, bytes]] = {}  # files -> (their versions, etag, body, gzipped body)


def _ui(request: Request, mime: str, *files: Path) -> Response:
    """Part of the app shell. The browser and the service worker revalidate every file on each launch, so an unchanged
    one is a 304, and a changed one is read and compressed once instead of per request."""
    ver = tuple((s.st_mtime_ns, s.st_size) for s in (f.stat() for f in files))
    hit = _shell.get(files)
    if not hit or hit[0] != ver:
        body = files[0].read_bytes() if len(files) == 1 else "\n".join(f"/* {f.name} */\n{f.read_text()}" for f in files).encode()
        packed = gzip.compress(body, 9) if not mime.startswith("image/png") else b""
        hit = _shell[files] = (ver, hashlib.sha256(body).hexdigest()[:24], body, packed)
    _, tag, body, packed = hit
    headers = {"Cache-Control": "no-cache", "ETag": f'"{tag}"', "Vary": "Accept-Encoding"}
    if tag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    if packed and "gzip" in request.headers.get("accept-encoding", ""):
        return Response(packed, media_type=mime, headers={**headers, "Content-Encoding": "gzip"})
    return Response(body, media_type=mime, headers=headers)


@app.get("/ext.js")
async def ext_js(request: Request) -> Response:
    """The browser halves of the extensions (ui/ext/*.js), as one script."""
    return _ui(request, "text/javascript", *sorted((UI_DIR / "ext").glob("*.js")))


@app.get("/")
async def index(request: Request) -> Response:
    return _ui(request, "text/html", UI_DIR / "index.html")


@app.get("/setup")
async def setup_page(request: Request) -> Response:
    return _ui(request, "text/html", UI_DIR / "setup.html")


PWA = {"/manifest.webmanifest": "application/manifest+json", "/sw.js": "text/javascript", "/icon-192.png": "image/png",
       "/icon-512.png": "image/png", "/icon-maskable-192.png": "image/png", "/icon-maskable-512.png": "image/png",
       "/apple-touch-icon.png": "image/png"}
APP = {"/tokens.css": "text/css", "/app.css": "text/css", "/gestures.js": "text/javascript", "/shell.js": "text/javascript",
       "/sidebar.js": "text/javascript", "/profiles.js": "text/javascript", "/views.js": "text/javascript", "/workbench.js": "text/javascript"}  # keep in step with SHELL in ui/pwa/sw.js


def _file_route(folder: str, path: str, mime: str) -> None:
    @app.get(path, include_in_schema=False)
    async def _serve(request: Request) -> Response:
        return _ui(request, mime, UI_DIR / folder / path[1:])


for _p, _m in PWA.items():
    _file_route("pwa", _p, _m)
for _p, _m in APP.items():
    _file_route("app", _p, _m)


@app.get("/favicon.ico")
async def favicon() -> Response:
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><rect width="24" height="24" rx="5.5" fill="#a84e30"/><g transform="translate(4 3.6) scale(.667)">'
           '<path fill="#ffe2a0" fill-opacity=".5" d="M5.5 11h13L22 20H2z"/><path stroke="#fff" stroke-width="2" stroke-linecap="round" d="M12 11v9M7 20h10"/>'
           '<path fill="#fff" d="M3.5 11.5a8.5 8 0 0 1 17 0 1 1 0 0 1-1 .9h-15a1 1 0 0 1-1-.9z"/></g></svg>')
    return Response(svg, media_type="image/svg+xml")
