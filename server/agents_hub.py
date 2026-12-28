"""Every agent session on this machine in one list: Claude Code, Codex (CLI + ChatGPT desktop),
and Antigravity — each can be continued from the desk (resumed headlessly in its own CLI).
Parsed lazily and cached by file mtime, so the Agents view is cheap to refresh.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Collection

from server import claude_sessions, config

_cache: dict[str, tuple[float, list[dict]]] = {}


def _claude(days: float, limit: int, skip: Collection[str] = ()) -> list[dict]:
    out = []
    for s in claude_sessions.scan(days=days, limit=limit, skip=skip):
        out.append({
            "source": "claude", "id": s.session_id, "title": s.first_prompt or "(untitled)", "cwd": s.cwd,
            "project": s.project, "updated_at": s.ended, "turns": s.turns, "last": s.last_reply,
        })
    return out


def _codex(days: float, limit: int) -> list[dict]:
    db = config.CODEX_HOME / "state_5.sqlite"
    if not db.exists():
        cands = sorted(config.CODEX_HOME.glob("state_*.sqlite"))
        if not cands:
            return []
        db = cands[-1]
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT id, title, cwd, updated_at, first_user_message, tokens_used, source, model FROM threads"
            " WHERE archived=0 AND updated_at>=? ORDER BY updated_at DESC LIMIT ?",
            (int(time.time() - days * 86400), limit),
        ).fetchall()
        con.close()
    except sqlite3.Error:
        return []
    return [{
        "source": "codex", "id": r["id"], "title": (r["title"] or r["first_user_message"] or "(untitled)")[:150],
        "cwd": r["cwd"], "project": Path(r["cwd"] or "").name, "updated_at": float(r["updated_at"]),
        "turns": None, "last": f"{r['tokens_used']:,} tokens · {r['model'] or ''} · {r['source']}",
    } for r in rows]


def _antigravity(days: float, limit: int) -> list[dict]:
    d = config.ANTIGRAVITY_HOME / "conversations"
    if not d.exists():
        return []
    cutoff = time.time() - days * 86400
    items = sorted(((p.stat().st_mtime, p) for p in d.glob("*.db")), reverse=True)
    return [{
        "source": "antigravity", "id": p.stem, "title": f"Antigravity conversation {p.stem[:8]}", "cwd": "",
        "project": "", "updated_at": m, "turns": None, "last": "",
    } for m, p in items[:limit] if m >= cutoff]


def _cloud(days: float, limit: int) -> list[dict]:
    from server import settings_store

    return [{"source": "claude-cloud", "id": c["id"], "title": c.get("label") or f"Cloud session {c['id'][:10]}",
             "cwd": "", "project": "claude.ai/code", "updated_at": c.get("added_at", 0), "turns": None,
             "last": "Claude Code on the web"} for c in settings_store.get().get("cloud_sessions", [])]


def list_agents(days: float = 14, limit: int = 40, skip: Collection[str] = ()) -> list[dict]:
    """The newest `limit` sessions, without the ids in `skip` (desk's own runs)."""
    key, now = f"{days}:{limit}:{len(skip)}", time.time()
    for k in [k for k, v in _cache.items() if now - v[0] >= 20]:
        _cache.pop(k, None)
    if hit := _cache.get(key):
        return hit[1]
    out: list[dict] = []
    more = limit + len(skip)  # these sources can't filter, so ask for enough to have `limit` left
    for fn in (_cloud, lambda d, _: _claude(d, limit, skip), _codex, _antigravity):
        try:
            out += [a for a in fn(days, more) if a["id"] not in skip]
        except Exception:  # noqa: BLE001 — one broken source must not hide the others
            pass
    out.sort(key=lambda a: a["updated_at"] or 0, reverse=True)
    _cache[key] = (time.time(), out)
    return out


def find(source: str, agent_id: str) -> dict | None:
    return next((a for a in list_agents(60, 200) if a["source"] == source and a["id"] == agent_id), None)
