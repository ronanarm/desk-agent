"""The models each executor offers, asked from the executor itself so nobody types model names.

Claude Code, Codex and OpenAI-compatible APIs all report what the signed-in account may use. Answers are
kept in data/models.json and refreshed in the background every few hours, and after a sign-in.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from loguru import logger

from server import config

MAX_AGE = 6 * 3600
RETRY = 600
_data: Optional[dict[str, dict]] = None
_running: dict[str, asyncio.Task] = {}


def _path():
    return config.DATA_DIR / "models.json"


def _load() -> dict[str, dict]:
    global _data
    if _data is None:
        try:
            _data = json.loads(_path().read_text())
        except (OSError, ValueError):
            _data = {}
    return _data


def _save() -> None:
    try:
        tmp = _path().with_suffix(".tmp")
        tmp.write_text(json.dumps(_load(), indent=1))
        tmp.chmod(0o600)
        tmp.replace(_path())
    except OSError as exc:
        logger.warning(f"couldn't save the model list: {exc}")


def get(name: str) -> dict[str, Any]:
    return _load().get(name) or {}


def drop(name: str) -> None:
    if _load().pop(name, None) is not None:
        _save()


async def refresh(p: Any) -> dict:
    """Ask one executor now. A failure keeps the models known so far and is reported in `error`."""
    try:
        got = await p.list_models()
        entry = {**got, "at": time.time(), "error": ""}
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a CLI or API that doesn't answer must not break the app
        entry = {**get(p.name), "tried": time.time(), "error": str(exc)[:200] or type(exc).__name__}
    _load()[p.name] = entry
    _save()
    return entry


def stale(name: str) -> bool:
    e, now = get(name), time.time()
    return now - max(e.get("at", 0), e.get("tried", 0) - MAX_AGE + RETRY) > MAX_AGE


def refresh_soon(ps: list[Any]) -> None:
    """Refresh outdated lists in the background, one request per executor at a time."""
    for p in ps:
        if p.lists_models and p.name not in _running and stale(p.name):
            t = _running[p.name] = asyncio.create_task(refresh(p))
            t.add_done_callback(lambda _, n=p.name: _running.pop(n, None))
