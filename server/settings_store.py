"""Persistent, human-editable settings for the desk agent.

Secrets never live in this file: password/token/key fields are extracted to the vault
(`credentials/broker.py`) under `<kind>:<id>:<field>` and only a boolean `has_*` marker is
stored here. Everything else is plain JSON at data/config.json (0600).
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from credentials.broker import broker
from server import config

CONFIG_PATH = config.DATA_DIR / "config.json"

SECRET_FIELDS = ("password", "api_key", "private_key", "passphrase", "token", "secret")

DEFAULTS: dict[str, Any] = {
    "setup_complete": False,
    "operator": {"name": "", "wake_word": "jarvis", "about": ""},
    # Which executors to use, in preference order, and the model behind each tier.
    "routing": {
        "preference": ["claude", "codex", "gemini", "antigravity", "api"],
        "disabled": [],
        "kinds": {"code": "", "research": "", "ask": "", "web": "", "plan": ""},
        "models": {
            "claude": {"fast": "haiku", "standard": "sonnet", "deep": "opus"},
            "codex": {"fast": "", "standard": "", "deep": ""},
            "gemini": {"fast": "gemini-2.5-flash", "standard": "gemini-2.5-pro", "deep": "gemini-2.5-pro"},
            "antigravity": {"fast": "flash", "standard": "pro", "deep": "pro"},
        },
    },
    # OpenAI-compatible endpoints (OpenAI, Anthropic, Gemini, OpenRouter, Ollama...).
    "apis": [],
    # Claude and ChatGPT logins beyond the CLIs' own (server/accounts.py): {id: "claude:ab12", type, label}
    "ai_accounts": [],
    "ai_labels": {},  # your names for the main logins
    "ai_colors": {},  # executor -> its colour in the usage bar: "1".."8" (theme colours) or "#rrggbb"
    # daily_usd caps real metered API spend; sub_daily_usd caps the list-price value of flat-rate
    # subscription usage (Claude plan, Codex…) per rolling 24 h, 0 = no cap. goal_usd is real money only.
    # weekly_usd / sub_weekly_usd: the same two caps over a rolling 7 days (0 = no cap).
    # weekly_stop_pct: stop Claude once its weekly limit is this % used (0 = never); with readings, Claude ignores the $ plan caps
    # weekly_day_pct: the most of Claude's weekly plan limit runs may use in any 24 hours (0 = no limit)
    "budget": {"daily_usd": 25.0, "sub_daily_usd": 0.0, "weekly_usd": 0.0, "sub_weekly_usd": 0.0, "goal_usd": 5.0, "goal_max_tasks": 40, "weekly_day_pct": 20.0, "weekly_stop_pct": 90.0},
    "previews": {"subtext": False},  # chat lists: a line under each title saying what it is working on
    "projects": [],
    "projects_root": "",  # empty: DESK_PROJECTS_ROOT, ~/Projects by default
    "worktrees": True,  # code work in a git project runs in a worktree per project task (.desk-worktrees/<task>)
    "cloud_sessions": [],
    "mail": [],
    "calendar": [],
    "ssh": [],
    # access: "full" runs your tasks with everything Claude Code has (your MCP servers, skills, plugins,
    # CLAUDE.md, hooks, every tool, no permission prompts except the destructive deny-list);
    # "lean" keeps quick answers tool-free and research web-only to save tokens.
    "claude": {"mode": "subscription", "has_api_key": False, "access": "full"},
    "search": {"provider": "auto", "url": "", "enabled": True, "has_api_key": False},
    "remote": {"public_url": ""},
    "update": {"mode": "notify"},  # off | notify | auto (apply when idle)
    "briefing": {"enabled": True, "time": "07:30", "push": True, "speak": True, "last": ""},
    # Autonomous tasks (goal steps, schedules): off | risky (send/deploy/delete/pay...) | all. Off by default:
    # a goal is the operator's authorization for its steps, and the director answers its tasks' questions.
    "approvals": {"mode": "off", "v": 2},
    "mcp": {"allow": [], "servers": []},  # allow: Claude Code's own MCP servers (by `claude mcp list` name, lean mode); servers: desk-managed remote ones
    "notify": {"browser": True, "ntfy_url": "", "ntfy_topic": ""},
    # Hands-free loop: "hey jarvis" wakes it; after a reply it listens briefly without the wake word.
    "voice": {"voice": "bm_george", "speed": 1.0, "address": "sir", "wake": True, "threshold": 0.5,
              "followup": True, "listen_secs": 7, "end_silence": 0.8, "announce": True, "autostart": False, "ptt_key": "Space",
              "tts": {"provider": "auto", "base_url": "", "model": "", "voice": "", "has_api_key": False}},
}


def _merge(base: dict, over: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out

_cache: Optional[dict] = None


def _read() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    stored: dict = {}
    if CONFIG_PATH.exists():
        try:
            stored = json.loads(CONFIG_PATH.read_text())
        except Exception:
            pass
    _cache = _merge(DEFAULTS, stored)
    if int((stored.get("approvals") or {}).get("v") or 0) < 2:  # older installs saved the old "risky" default
        _cache["approvals"] = {**_cache["approvals"], "mode": "off", "v": 2}
    return _cache


def save() -> None:
    global _cache
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(_cache, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_PATH)


def get() -> dict:
    return _read()


def public() -> dict:
    """Redacted view for the UI: no secret values, only presence markers."""
    data = json.loads(json.dumps(_read()))
    data["vault_services"] = broker.services()
    from server import spaces  # imports this module

    data["personal_dir"] = str(spaces.personal_dir())
    from server import projects_home

    data["projects_root_path"] = str(projects_home.root())
    return data


def update(patch: dict[str, Any]) -> dict:
    data = _read()
    for key, value in (patch or {}).items():
        if key in ("mail", "calendar", "ssh", "apis", "ai_accounts"):
            continue  # collections go through the add/update helpers
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key] = _merge(data[key], value)
        else:
            data[key] = value
    save()
    return data


# ---- secrets ------------------------------------------------------------
def _secret_name(kind: str, item_id: str) -> str:
    return f"{kind}:{item_id}"


def put_secret(kind: str, item_id: str, field: str, value: str) -> None:
    broker.put(_secret_name(kind, item_id), field, value)


def get_secret(kind: str, item_id: str, field: str) -> Optional[str]:
    return broker.get(_secret_name(kind, item_id), field)


def drop_secrets(kind: str, item_id: str) -> None:
    broker.delete_service(_secret_name(kind, item_id))


# ---- collections (mail / calendar / ssh) --------------------------------
def _strip_secrets(kind: str, item: dict) -> dict:
    clean = dict(item)
    for field in SECRET_FIELDS:
        value = clean.pop(field, None)
        if value not in (None, ""):
            put_secret(kind, clean["id"], field, value)
        if field in ("password", "api_key", "private_key"):
            clean[f"has_{field}"] = bool(get_secret(kind, clean["id"], field))
    return clean


def add_account(kind: str, item: dict[str, Any]) -> dict:
    data = _read()
    item = dict(item)
    item.setdefault("id", f"{kind[:2]}{uuid.uuid4().hex[:6]}")
    item["created_at"] = time.time()
    clean = _strip_secrets(kind, item)
    lst = data.setdefault(kind, [])
    for i, existing in enumerate(lst):
        if existing["id"] == clean["id"]:
            lst[i] = clean
            save()
            return clean
    lst.append(clean)
    save()
    return clean


def remove_account(kind: str, item_id: str) -> bool:
    data = _read()
    lst = data.get(kind, [])
    before = len(lst)
    data[kind] = [i for i in lst if i.get("id") != item_id]
    drop_secrets(kind, item_id)
    save()
    return len(data[kind]) != before
