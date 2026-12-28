"""Backlog: a queue of cards that agents pull work from. Each card becomes a normal desk session (own worktree for
code work) once a slot is free, and follows that session: todo → running → review (you glance, one click → done) / failed."""
from __future__ import annotations

import asyncio
import math
import time
from types import SimpleNamespace
from typing import Optional

from fastapi import FastAPI, HTTPException
from loguru import logger
from pydantic import BaseModel

from .. import settings_store
from ..db import new_id

INTERVAL = 3.0  # seconds between dispatcher passes (tests lower it)
# 0 = no limit
DEFAULTS = {"max_parallel": 0, "per_project": 0, "paused": False, "auto_retry": True}
STATUSES = ("todo", "running", "review", "done", "failed", "paused")
FIELDS = ("project", "title", "prompt", "priority", "depends_on", "model", "provider", "tier", "access", "autopilot", "status")
SCHEMA = """CREATE TABLE IF NOT EXISTS backlog (
    id TEXT PRIMARY KEY, project TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', prompt TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'todo', session_id TEXT NOT NULL DEFAULT '',
    depends_on TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT '', access TEXT NOT NULL DEFAULT '', autopilot INTEGER NOT NULL DEFAULT 0,
    needs_you INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL, started_at REAL NOT NULL DEFAULT 0, finished_at REAL NOT NULL DEFAULT 0)"""

_ctx: Optional[SimpleNamespace] = None
_loop: Optional[asyncio.Task] = None
_wake: asyncio.Event  # made in start(): they belong to the server's event loop
_lock: asyncio.Lock


class CardIn(BaseModel):
    title: str = ""
    prompt: str = ""
    prompts: str = ""  # one card per line
    project: str = ""
    priority: int = 1
    depends_on: str = ""
    model: str = ""
    provider: str = ""
    tier: str = ""
    access: str = ""
    autopilot: bool = False


class CardPatch(BaseModel):
    title: Optional[str] = None
    prompt: Optional[str] = None
    project: Optional[str] = None
    priority: Optional[int] = None
    depends_on: Optional[str] = None
    model: Optional[str] = None
    provider: Optional[str] = None
    tier: Optional[str] = None
    access: Optional[str] = None
    autopilot: Optional[bool] = None
    status: Optional[str] = None


def settings() -> dict:
    return {**DEFAULTS, **(settings_store.get().get("backlog") or {})}


def _row(r) -> dict:
    d = dict(r)
    d["autopilot"], d["needs_you"] = bool(d["autopilot"]), bool(d["needs_you"])
    return d


async def _cards(where: str = "", args: tuple = ()) -> list[dict]:
    cur = await _ctx.db.conn.execute(f"SELECT * FROM backlog {where}", args)
    return [_row(r) for r in await cur.fetchall()]


async def _card(cid: str) -> dict:
    if rows := await _cards("WHERE id=?", (cid,)):
        return rows[0]
    raise HTTPException(404, "no such card")


async def _set(cid: str, **f) -> None:
    f = {k: int(v) if isinstance(v, bool) else v for k, v in f.items()}
    await _ctx.db.conn.execute(f"UPDATE backlog SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), cid))
    await _ctx.db.conn.commit()


async def _changed() -> None:
    _wake.set()
    await _ctx.hub.broadcast({"type": "ext", "name": "backlog"})


async def _start_card(c: dict) -> None:
    """Claim the card first so a concurrent pass can't start it twice, then hand it to desk like any other message."""
    await _set(c["id"], status="running", started_at=time.time(), finished_at=0, attempts=c["attempts"] + 1, needs_you=False, session_id="", note="")
    try:
        r = await _ctx.run_command(c["prompt"] or c["title"], mode="goal" if c["autopilot"] else "task", cwd=c["project"], route=not c["project"],
                                   access=c["access"], provider=c["provider"], tier=c["tier"] or "auto", model=c["model"])
        await _set(c["id"], session_id=(r.get("goal") or r.get("task"))["id"])
    except Exception as exc:  # noqa: BLE001 — HTTPException from desk, bad folder…
        await _set(c["id"], status="failed", finished_at=time.time(), note=str(getattr(exc, "detail", exc))[:300])
        logger.warning(f"backlog card {c['id']} could not start: {exc}")


async def _state(c: dict) -> tuple[str, bool, str]:
    """(status, needs_you, note) of the session behind a running card."""
    if c["autopilot"]:
        g = await _ctx.db.get_goal(c["session_id"])
        if not g:
            return "failed", False, "autopilot goal was deleted"
        s = g["status"]
        if s == "done":
            return "review", False, (g.get("report") or "")[:300]
        if s == "cancelled":
            return "failed", False, "autopilot goal cancelled"
        return "running", s in ("blocked", "paused"), g.get("question") or ""
    turns = await _ctx.orch.session_turns(c["session_id"])
    if not turns:
        return "failed", False, "session was deleted"
    last = turns[-1]
    s, note = last["status"], (last.get("summary") or "")[:300]
    if s == "completed":
        return "review", False, note
    if s in ("failed", "cancelled"):
        return "failed", False, note or s
    return "running", s == "waiting_for_human", last.get("question") or ""


async def _sync() -> bool:
    changed = False
    for c in await _cards("WHERE status='running' AND session_id!=''"):
        status, needs, note = await _state(c)
        if status == "running":
            if (needs, note) != (c["needs_you"], c["note"]):
                await _set(c["id"], needs_you=needs, note=note)
                changed = True
            continue
        changed = True
        if status == "failed" and settings()["auto_retry"] and c["attempts"] < 2:
            await _set(c["id"], status="todo", session_id="", needs_you=False, note=f"retrying after: {note}"[:300])
        else:
            await _set(c["id"], status=status, needs_you=False, note=note, finished_at=time.time())
    return changed


async def _dispatch() -> bool:
    cfg = settings()
    if cfg["paused"]:
        return False
    cards = await _cards()
    done = {c["id"] for c in cards if c["status"] == "done"}
    ids = {c["id"] for c in cards}
    running = [c for c in cards if c["status"] == "running"]
    per = {}
    for c in running:
        per[c["project"]] = per.get(c["project"], 0) + 1
    free, started = (cfg["max_parallel"] or math.inf) - len(running), False
    for c in sorted((c for c in cards if c["status"] == "todo"), key=lambda c: (-c["priority"], c["created_at"])):
        if free <= 0:
            break
        if c["depends_on"] in ids and c["depends_on"] not in done:
            continue  # a deleted dependency no longer blocks
        if c["project"] and per.get(c["project"], 0) >= (cfg["per_project"] or math.inf):
            continue
        free, started = free - 1, True
        per[c["project"]] = per.get(c["project"], 0) + 1
        await _start_card(c)
    return started


async def _run() -> None:
    while True:
        try:
            async with _lock:
                moved = await _sync()
                if await _dispatch() or moved:
                    await _changed()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("backlog pass failed")
        try:
            await asyncio.wait_for(_wake.wait(), INTERVAL)
        except asyncio.TimeoutError:
            pass
        _wake.clear()


async def _on_done(task: dict) -> None:
    _wake.set()


def _title(prompt: str) -> str:
    first = prompt.strip().splitlines()[0] if prompt.strip() else ""
    return first[:80]


def setup(app: FastAPI, ctx: SimpleNamespace) -> None:
    global _ctx
    _ctx = ctx

    @app.get("/api/backlog")
    async def list_cards() -> dict:
        return {"cards": sorted(await _cards(), key=lambda c: (-c["priority"], c["created_at"])), "settings": settings()}

    @app.post("/api/backlog")
    async def create(body: CardIn) -> dict:
        texts = [t.strip() for t in body.prompts.splitlines() if t.strip()] or [body.prompt.strip() or body.title.strip()]
        if not texts[0]:
            raise HTTPException(400, "say what to do")
        if body.access not in ("", "plan", "edit", "full"):
            raise HTTPException(400, "access is plan, edit or full")
        made, now = [], time.time()
        for i, t in enumerate(texts):
            cid = new_id()
            await _ctx.db.conn.execute(
                "INSERT INTO backlog (id, project, title, prompt, priority, depends_on, model, provider, tier, access, autopilot, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, body.project, (body.title if len(texts) == 1 and body.title else "") or _title(t), t, max(0, min(2, body.priority)),
                 body.depends_on, body.model, body.provider, body.tier, body.access, int(body.autopilot), now + i / 1000))
            made.append(cid)
        await _ctx.db.conn.commit()
        await _changed()
        return {"cards": [await _card(i) for i in made]}

    @app.patch("/api/backlog/{cid}")
    async def patch(cid: str, body: CardPatch) -> dict:
        await _card(cid)
        f = {k: v for k, v in body.model_dump().items() if v is not None and k in FIELDS}
        if "priority" in f:
            f["priority"] = max(0, min(2, f["priority"]))
        if "status" in f and (f["status"] not in ("todo", "paused") or (await _card(cid))["status"] == "running"):
            raise HTTPException(400, "only a waiting card can be set to todo or paused; /start and /done move it on")
        if f:
            await _set(cid, **f)
            await _changed()
        return await _card(cid)

    @app.delete("/api/backlog/{cid}")
    async def delete(cid: str) -> dict:
        await _card(cid)
        await _ctx.db.conn.execute("DELETE FROM backlog WHERE id=?", (cid,))
        await _ctx.db.conn.commit()
        await _changed()
        return {"deleted": cid}

    @app.post("/api/backlog/{cid}/start")
    async def start_now(cid: str) -> dict:
        async with _lock:
            c = await _card(cid)
            if c["status"] == "running":
                raise HTTPException(409, "already running")
            await _start_card({**c, "attempts": 0})
        await _changed()
        return await _card(cid)

    @app.post("/api/backlog/{cid}/done")
    async def mark_done(cid: str) -> dict:
        await _card(cid)
        await _set(cid, status="done", needs_you=False, finished_at=time.time())
        await _changed()
        return await _card(cid)

    @app.post("/api/backlog/pause")
    async def pause() -> dict:
        settings_store.update({"backlog": {"paused": True}})
        await _changed()
        return settings()

    @app.post("/api/backlog/resume")
    async def resume() -> dict:
        settings_store.update({"backlog": {"paused": False}})
        await _changed()
        return settings()


async def start(ctx: SimpleNamespace) -> None:
    global _ctx, _loop, _wake, _lock
    _ctx = ctx
    await stop()
    _wake, _lock = asyncio.Event(), asyncio.Lock()
    await ctx.db.conn.execute(SCHEMA)
    # a card claimed but never given a session was interrupted mid-start: queue it again
    await ctx.db.conn.execute("UPDATE backlog SET status='todo' WHERE status='running' AND session_id=''")
    await ctx.db.conn.commit()
    ctx.orch.on_done.append(_on_done)
    _loop = asyncio.create_task(_run())


async def stop() -> None:
    global _loop
    if _ctx and _on_done in _ctx.orch.on_done:
        _ctx.orch.on_done.remove(_on_done)
    if _loop:
        _loop.cancel()
        await asyncio.gather(_loop, return_exceptions=True)
        _loop = None
