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

import json
import time
from typing import Any, Optional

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
        st["history"] = [h for h in st["history"] if h[0] > reading["at"] - 8 * 86400] + [[reading["at"], util, reading["resets_at"]]]
    _save()
    return reading


def used_last_day(now: Optional[float] = None) -> Optional[float]:
    """How much of the weekly limit the last 24 hours used (0 to 1), from the readings; None if unknown."""
    now = now or time.time()
    hist = _load()["history"]
    if not hist:
        return None
    cur_at, cur, cur_reset = hist[-1]
    if now - cur_at > 86400:
        return None
    # the earliest reading in the last 24 h of the same weekly window is the baseline; a window that
    # reset inside the last day started from zero
    same = [h for h in hist if h[0] >= now - 86400 and h[2] == cur_reset]
    if any(h[0] >= now - 86400 and h[2] != cur_reset for h in hist):
        return max(0.0, cur)
    base = same[0][1] if same else cur
    return max(0.0, cur - base)


def day_share_limit() -> float:
    """budget.weekly_day_pct as a fraction (0 = no limit)."""
    pct = _num((settings_store.get().get("budget") or {}).get("weekly_day_pct")) or 0.0
    return max(0.0, min(100.0, pct)) / 100.0


def blocked(now: Optional[float] = None) -> tuple[bool, str, float]:
    """(hold Claude back?, why, until when)."""
    now = now or time.time()
    for kind, w in _load()["windows"].items():
        if w.get("status") == "rejected" and (w.get("resets_at") or 0) > now:
            return True, f"Claude's {label(kind)} limit is used up", w["resets_at"]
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
            "blocked": hold, "why": why, "until": until, "known": any(w.get("utilization") is not None for w in st["windows"].values())}


def reset_for_tests() -> None:
    global _state
    _state = {"windows": {}, "history": []}
    _save()
