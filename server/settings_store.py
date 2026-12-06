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
    "operator": {"name": "", "wake_word": "jarvis"},
    "mail": [],
    "calendar": [],
    "ssh": [],
    "claude": {"mode": "subscription", "has_api_key": False},
    "search": {"provider": "searxng", "url": "http://127.0.0.1:8888", "enabled": False},
    "notify": {"browser": True, "ntfy_url": "", "ntfy_topic": ""},
    "voice": {"tts_mode": "clone", "clone_url": "", "kokoro_voice": "bm_george"},
}

_cache: Optional[dict] = None


def _read() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    if CONFIG_PATH.exists():
        try:
            _cache = {**DEFAULTS, **json.loads(CONFIG_PATH.read_text())}
            return _cache
        except Exception:
            pass
    _cache = json.loads(json.dumps(DEFAULTS))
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
    return data


def update(patch: dict[str, Any]) -> dict:
    data = _read()
    for key, value in (patch or {}).items():
        if key in ("mail", "calendar", "ssh"):
            continue  # collections go through the add/update helpers
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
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
