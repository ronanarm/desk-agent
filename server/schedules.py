"""Recurring tasks: a 5-field cron expression plus a prompt, run by a once-a-minute loop."""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Any, Awaitable, Callable

from loguru import logger

PRESETS = {"hourly": "0 * * * *", "daily": "0 9 * * *", "weekdays": "0 9 * * 1-5", "weekly": "0 9 * * 1"}
RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]  # weekday 0 and 7 are both Sunday


def _field(spec: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        rng, _, step = part.partition("/")
        step_n = int(step) if step else 1
        if rng in ("*", ""):
            a, b = lo, hi
        elif "-" in rng:
            a, b = (int(x) for x in rng.split("-", 1))
        else:
            a = int(rng)
            b = hi if step else a
        if step_n < 1 or a < lo or b > hi or a > b:
            raise ValueError(f"bad cron field {spec!r}")
        out.update(range(a, b + 1, step_n))
    return out


def parse(expr: str) -> list[set[int]]:
    expr = PRESETS.get(expr.strip().lower(), expr)
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError("cron needs 5 fields: minute hour day month weekday")
    fields = [_field(p, *RANGES[i]) for i, p in enumerate(parts)]
    fields[4] = {d % 7 for d in fields[4]}
    return fields


def next_after(expr: str, after: float) -> float:
    minute, hour, dom, mon, dow = parse(expr)
    spec = PRESETS.get(expr.strip().lower(), expr).split()
    either = not (spec[2].startswith("*") or spec[4].startswith("*"))  # as cron does: both restricted means either one
    first = dt.datetime.fromtimestamp(after).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    times = [dt.time(h, m) for h in sorted(hour) for m in sorted(minute)]
    for n in range(366 * 9):  # day by day; nine years, because 29 February can be eight years off (1896 to 1904, 2096 to 2104)
        day = first.date() + dt.timedelta(days=n)
        in_month, in_week = day.day in dom, (day.weekday() + 1) % 7 in dow
        if day.month in mon and ((in_month or in_week) if either else (in_month and in_week)):
            for t in times:
                if (at := dt.datetime.combine(day, t)) >= first:
                    return at.timestamp()
    raise ValueError("cron never fires")


async def run_due(db: Any, submit: Callable[[dict], Awaitable[dict]], now: float | None = None) -> int:
    now = now or time.time()
    n = 0
    for s in await db.list_schedules():
        if not s["enabled"] or s["next_run"] > now:
            continue
        try:
            nxt = next_after(s["cron"], now)
        except ValueError as exc:  # one bad row must not stop the schedules after it
            logger.warning(f"schedule {s['id']} has a cron that never fires ({s['cron']}): {exc}")
            await db.update_schedule(s["id"], enabled=0)
            continue
        if now - s["next_run"] > 3600:  # asleep for over an hour: skip the missed run rather than fire late
            await db.update_schedule(s["id"], next_run=nxt)
            continue
        try:
            res = await submit(s)
            last = (res.get("task") or res.get("goal") or {}).get("id", "")
            await db.update_schedule(s["id"], next_run=nxt, last_run=now, last_id=last)
            n += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"schedule {s['id']} failed: {exc}")
            await db.update_schedule(s["id"], next_run=nxt)
    return n


async def loop(db: Any, submit: Callable[[dict], Awaitable[dict]]) -> None:
    while True:
        await asyncio.sleep(30)
        try:
            await run_due(db, submit)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("schedule loop failed")
