"""SQLite persistence: tasks + a compact event log. No raw logs, no DOM, no transcripts."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Optional

import aiosqlite

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    goal        TEXT NOT NULL,
    worker_type TEXT NOT NULL,
    status      TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    question    TEXT NOT NULL DEFAULT '',
    answer      TEXT NOT NULL DEFAULT '',
    meta        TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, id);
"""

TERMINAL = ("completed", "failed", "cancelled")


def new_id() -> str:
    return uuid.uuid4().hex[:8]


class Database:
    def __init__(self, path: Optional[str] = None):
        self.path = path or str(config.DB_PATH)
        self._conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        config.ensure_dirs()
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None, "database not connected"
        return self._conn

    # ---- tasks ----------------------------------------------------------
    async def create_task(self, goal: str, worker_type: str, meta: dict[str, Any] | None = None) -> dict:
        tid = new_id()
        now = time.time()
        await self.conn.execute(
            "INSERT INTO tasks (id, goal, worker_type, status, meta, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (tid, goal, worker_type, "queued", json.dumps(meta or {}), now, now),
        )
        await self.conn.commit()
        return await self.get_task(tid)  # type: ignore[return-value]

    async def update_task(self, task_id: str, **fields: Any) -> Optional[dict]:
        if not fields:
            return await self.get_task(task_id)
        if "meta" in fields and isinstance(fields["meta"], dict):
            fields["meta"] = json.dumps(fields["meta"])
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        await self.conn.execute(
            f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id)
        )
        await self.conn.commit()
        return await self.get_task(task_id)

    async def get_task(self, task_id: str) -> Optional[dict]:
        cur = await self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,))
        row = await cur.fetchone()
        return _row(row) if row else None

    async def list_tasks(self, limit: int = 50) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
        )
        return [_row(r) for r in await cur.fetchall()]

    async def unfinished(self) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT * FROM tasks WHERE status NOT IN (?,?,?)", TERMINAL
        )
        return [_row(r) for r in await cur.fetchall()]

    async def status_counts(self) -> dict[str, int]:
        cur = await self.conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")
        return {r["status"]: r["n"] for r in await cur.fetchall()}

    # ---- events ---------------------------------------------------------
    async def log_event(self, task_id: str, kind: str, payload: dict[str, Any] | None = None) -> None:
        await self.conn.execute(
            "INSERT INTO events (task_id, kind, payload, created_at) VALUES (?,?,?,?)",
            (task_id, kind, json.dumps(payload or {}), time.time()),
        )
        await self.conn.commit()

    async def events_for(self, task_id: str, limit: int = 100) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT kind, payload, created_at FROM events WHERE task_id=? ORDER BY id DESC LIMIT ?",
            (task_id, limit),
        )
        out = []
        for r in await cur.fetchall():
            out.append(
                {"kind": r["kind"], "payload": json.loads(r["payload"]), "at": r["created_at"]}
            )
        return list(reversed(out))


def _row(row: aiosqlite.Row) -> dict:
    d = dict(row)
    d["meta"] = json.loads(d.get("meta") or "{}")
    return d
