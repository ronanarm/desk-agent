"""Claude plan limits (the 5-hour and weekly windows), as Claude Code reports them.

Headless Claude Code emits `rate_limit_event` messages carrying the window type, its reset time and,
when known, how much of it is used (0 to 1). Desk keeps the latest reading per window and a short history
of the weekly one, so it can:
- show what is used and when it resets (Settings, top bar, /api/plan-usage);
- hold Claude back once today's runs have used more than your share of the weekly limit
  (budget.weekly_day_pct, e.g. 20 = at most a fifth of the week in any 24 hours);
- park Claude until the reset when a window is exhausted ("rejected").
Docs don't promise utilization on every event, so readings say how old they are and the guard only acts
on real numbers.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from . import config, settings_store

WEEK = "seven_day"
_path = lambda: config.DATA_DIR / "plan_usage.json"  # noqa: E731
_state: Optional[dict] = None


def _load() -> dict:
    global _state
    if _state is None:
        try:
            _state = json.loads(_path().read_text())
        except (OSError, ValueError):
            _state = {}
        _state.setdefault("windows", {})
        _state.setdefault("history", [])
    return _state


def _save() -> None:
    try:
        _path().write_text(json.dumps(_load()))
    except OSError:
        pass


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def record(event: dict, now: Optional[float] = None) -> Optional[dict]:
    """Take one stream-json `rate_limit_event` (either key style). Returns the reading kept, if any."""
    info = event.get("rate_limit_info") or event.get("rateLimitInfo") or {}
    if not isinstance(info, dict):
        return None
    wins = info.get("unifiedWindows")
    if isinstance(wins, dict) and wins:  # newer Claude Code: one event carries every window with its utilization
        out = None
        for k, w in wins.items():
            if isinstance(w, dict):
                out = record({"rate_limit_info": {**w, "rateLimitType": k}}, now) or out
        return out
    kind = info.get("rate_limit_type") or info.get("rateLimitType") or "unknown"
    util = _num(info.get("utilization"))
    if util is not None and util > 1.0:  # a percentage slipped through
        util /= 100.0
    reading = {"status": info.get("status") or "", "resets_at": _num(info.get("resets_at") or info.get("resetsAt")),
               "utilization": util, "at": now or time.time()}
    st = _load()
    prev = st["windows"].get(kind) or {}
    if util is None and prev.get("utilization") is not None and prev.get("resets_at") == reading["resets_at"]:
        reading["utilization"] = prev["utilization"]  # keep the last real number for this window
        reading["utilization_at"] = prev.get("utilization_at", prev["at"])
    elif util is not None:
        reading["utilization_at"] = reading["at"]
    st["windows"][kind] = reading
    if kind == WEEK and util is not None:
        hist = [h for h in st["history"] if h[0] > reading["at"] - 8 * 86400]
        # Every agent message can carry a reading. While the number stands still keep only the first and the latest
        # of the run, or a busy week piles up tens of thousands of rows that are rewritten on each event.
        same = lambda h: h[1] == util and round((h[2] or 0) / 3600) == round((reading["resets_at"] or 0) / 3600)  # noqa: E731
        if len(hist) > 1 and same(hist[-1]) and same(hist[-2]):
            hist.pop()
        st["history"] = hist + [[reading["at"], util, reading["resets_at"]]]
    _save()
    return reading


def used_last_day(now: Optional[float] = None) -> Optional[float]:
    """How much of the weekly limit the last 24 hours used (0 to 1), from the readings; None if unknown."""
    now = now or time.time()
    hist = _load()["history"]
    if not hist:
        return None
    cur_at, cur, _ = hist[-1]
    if now - cur_at > 86400:
        return None
    # baseline: the last reading from before the 24 h cutoff, else the earliest inside it. Only readings
    # of the same weekly window count (reset times jitter by seconds, so compare to the hour); a window
    # that reset inside the last day started from zero.
    win = lambda h: round((h[2] or 0) / 3600)  # noqa: E731
    mine = [h for h in hist if win(h) == win(hist[-1])]
    if len(mine) < len(hist) and mine[0][0] > now - 86400:
        return max(0.0, cur)
    old = [h for h in mine if h[0] < now - 86400]
    base = (old[-1] if old else mine[0])[1]
    return max(0.0, cur - base)


def day_share_limit() -> float:
    """budget.weekly_day_pct as a fraction (0 = no limit)."""
    pct = _num((settings_store.get().get("budget") or {}).get("weekly_day_pct")) or 0.0
    return max(0.0, min(100.0, pct)) / 100.0


def known() -> bool:
    return any(w.get("utilization") is not None for w in _load()["windows"].values())


def blocked(now: Optional[float] = None) -> tuple[bool, str, float]:
    """(hold Claude back?, why, until when)."""
    now = now or time.time()
    for kind, w in _load()["windows"].items():
        if w.get("status") == "rejected" and (w.get("resets_at") or 0) > now:
            return True, f"Claude's {label(kind)} limit is used up", w["resets_at"]
    stop = _num((settings_store.get().get("budget") or {}).get("weekly_stop_pct")) or 0.0
    wk = _load()["windows"].get("seven_day") or {}
    if stop and (wk.get("utilization") or 0) * 100 >= stop and (wk.get("resets_at") or 0) > now:
        return True, f"the weekly limit is {wk['utilization'] * 100:.0f}% used (you stop Claude at {stop:.0f}%)", wk["resets_at"]
    limit, used = day_share_limit(), used_last_day(now)
    if limit and used is not None and used >= limit:
        hist = _load()["history"]
        # free again once the readings from 24 h ago that set the baseline have aged out
        until = min((h[0] + 86400 for h in hist if h[0] >= now - 86400), default=now + 3600)
        return True, f"today's Claude runs used {used * 100:.0f}% of the weekly limit (your cap is {limit * 100:.0f}% a day)", max(until, now + 600)
    return False, "", 0.0


def history() -> list[list[float]]:
    """Weekly-window readings, [time, 0..1, resets_at], oldest first."""
    return list(_load()["history"])


def label(kind: str) -> str:
    return {"five_hour": "5-hour", "seven_day": "weekly", "seven_day_opus": "weekly Opus",
            "seven_day_sonnet": "weekly Sonnet", "overage": "extra usage"}.get(kind, kind)


def summary(now: Optional[float] = None) -> dict:
    now = now or time.time()
    st = _load()
    hold, why, until = blocked(now)
    return {"windows": {k: {**w, "label": label(k)} for k, w in st["windows"].items()},
            "used_last_day": used_last_day(now), "day_limit": day_share_limit(),
            "blocked": hold, "why": why, "until": until, "known": known()}


def reset_for_tests() -> None:
    global _state
    _state = {"windows": {}, "history": []}
    _save()


# ---- reading `claude /usage` when no run has reported lately -----------------------------------------------
_USAGE_RE = re.compile(r"Current (session|week \(all models\)): (\d+)% used(?: · resets ([A-Za-z]{3} \d{1,2}), (\d{1,2}(?::\d{2})?[ap]m) \(([^)]+)\))?")
_last_try = 0.0


def parse_usage_text(text: str, now: Optional[float] = None) -> list[dict]:
    """`claude -p /usage` prints "Current session: 45% used · resets Dec 10, 1:20am (UTC)"; turn it into rate-limit events."""
    now = now or time.time()
    out = []
    for kind, pct, day, clock, tz in _USAGE_RE.findall(text):
        resets = None
        if day:
            try:
                zone = ZoneInfo(tz) if tz != "UTC" else timezone.utc
                fmt = "%b %d %Y %I:%M%p" if ":" in clock else "%b %d %Y %I%p"
                local = datetime.strptime(f"{day} {datetime.now(zone).year} {clock.upper()}", fmt).replace(tzinfo=zone)
                resets = local.timestamp()
                if resets < now - 30 * 86400:  # a reset just after New Year, read in December
                    resets = local.replace(year=local.year + 1).timestamp()
            except (ValueError, KeyError):
                resets = None
        util = int(pct) / 100
        out.append({"rate_limit_info": {"rateLimitType": "five_hour" if kind == "session" else WEEK, "utilization": util, "resetsAt": resets,
                                        "status": "rejected" if util >= 1 else "allowed"}})
    return out


async def refresh(binary: str, max_age: float = 300) -> bool:
    """Ask Claude Code for /usage (a local lookup, no model call) when our readings are older than `max_age`. True if updated."""
    global _last_try
    now = time.time()
    ws = _load()["windows"].values()
    if now - _last_try < 60 or (ws and now - max(w.get("at", 0) for w in ws) < max_age):
        return False
    _last_try = now
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(binary, "-p", "/usage", cwd=os.path.expanduser("~"),
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 45)
    except (OSError, asyncio.TimeoutError):
        if proc and proc.returncode is None:
            proc.kill()  # or a hung CLI stays behind, one per try
            await proc.wait()
        return False
    events = parse_usage_text(out.decode(errors="replace"), now)
    for e in events:
        record(e, now)
    return bool(events)
