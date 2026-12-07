"""Morning briefing: what finished while you were away, what needs you, what's on today.

Built from the database and calendar with no model call, so it costs nothing. Delivered at a set
time as a push + spoken on open voice sessions, on demand from the dashboard, or by voice
("good morning", "catch me up").
"""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
from typing import Any

from loguru import logger

from . import settings_store
from .connectors import calendar

ASKED = re.compile(r"\b(good morning|morning briefing|brief me|briefing|catch me up|what did i miss|what happened (overnight|while))\b", re.I)


def _first_sentence(text: str, limit: int = 160) -> str:
    text = re.sub(r"[#*`>_\[\]]", "", text or "").strip().replace("\n", " ")
    m = re.match(r"(.{20,%d}?[.!?])(\s|$)" % limit, text)
    return (m.group(1) if m else text[:limit]).strip()


async def build(db: Any, hours: float = 14) -> dict:
    now = time.time()
    since = now - hours * 3600
    address = (settings_store.get()["voice"].get("address") or "sir")
    hour = dt.datetime.now().hour
    parts = [f"Good {'morning' if hour < 12 else 'afternoon' if hour < 18 else 'evening'}, {address}."]

    tasks = [t for t in await db.list_tasks(300, light=True) if t["finished_at"] and t["finished_at"] >= since]
    ok = [t for t in tasks if t["status"] == "completed"]
    failed = [t for t in tasks if t["status"] == "failed"]
    goals = await db.list_goals(50)
    done_g = [g for g in goals if g["status"] == "done" and g["updated_at"] >= since]
    needs = [g for g in goals if g["status"] in ("blocked", "paused") and g["question"]]
    needs_t = await db.tasks_with_status("waiting_for_human")
    active_g = [g for g in goals if g["status"] == "active"]

    if ok or failed:
        line = f"{len(ok)} task{'s' if len(ok) != 1 else ''} finished"
        parts.append(line + (f" and {len(failed)} failed." if failed else "."))
    for g in done_g[:3]:
        parts.append(f"Goal complete: {g['title']}. {_first_sentence(g['report'])}".strip())
    for t in [t for t in ok if not t["goal_id"]][:3]:
        parts.append(f"{t['title']}: {_first_sentence(t['summary'])}")
    if active_g:
        names = ", ".join(g["title"][:50] for g in active_g[:3])
        parts.append(f"{len(active_g)} goal{'s' if len(active_g) != 1 else ''} still running: {names}.")
    for item in (needs + needs_t)[:3]:
        parts.append(f"Needs you, {item['title'][:50]}: {item['question'][:200]}")
    if len(needs) + len(needs_t) > 3:
        parts.append(f"{len(needs) + len(needs_t) - 3} more need your input.")
    if not (ok or failed or done_g or active_g or needs or needs_t):
        parts.append("It was quiet. Nothing finished and nothing needs you.")

    spent = await db.spent_today()
    if spent["api"] >= 0.01:
        parts.append(f"API spend in the last day is ${spent['api']:.2f}.")

    if settings_store.get().get("calendar"):
        today = dt.date.today()
        events = [e for e in await asyncio.to_thread(calendar.upcoming, 1, 6)
                  if not e.get("error") and e["start"].date() == today]
        if events:
            parts.append("On the calendar today: " + ", ".join(f"{e['start']:%H:%M} {e['summary']}" for e in events) + ".")
        else:
            parts.append("Nothing on the calendar today.")
    return {"parts": parts, "spoken": " ".join(parts), "needs_you": len(needs) + len(needs_t),
            "finished": len(ok), "failed": len(failed), "spent": spent}


async def deliver(db: Any, hub: Any, voice: Any) -> dict:
    from .notify import push

    cfg = settings_store.get()["briefing"]
    b = await build(db)
    if cfg.get("push", True):
        await push(hub, "Morning briefing", b["spoken"][:600])
    if cfg.get("speak", True):
        await voice.alert(b["spoken"], limit=900)
    return b


async def loop(db: Any, hub: Any, voice: Any) -> None:
    """Once a day at the configured time (within six hours of it, so a late start still delivers)."""
    while True:
        await asyncio.sleep(60)
        try:
            cfg = settings_store.get()["briefing"]
            if not cfg.get("enabled"):
                continue
            hh, mm = (int(x) for x in cfg["time"].split(":"))
            now = dt.datetime.now()
            due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if due <= now < due + dt.timedelta(hours=6) and cfg.get("last") != now.date().isoformat():
                settings_store.update({"briefing": {"last": now.date().isoformat()}})
                await deliver(db, hub, voice)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("morning briefing failed")
