"""SQLite persistence: goals, tasks, a compact event log and FTS5 memory. WAL, one connection."""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
import zlib
from typing import Any, Optional

import aiosqlite

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS goals (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    objective    TEXT NOT NULL,
    criteria     TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL,
    workspace    TEXT NOT NULL DEFAULT '',
    notes        TEXT NOT NULL DEFAULT '',
    question     TEXT NOT NULL DEFAULT '',
    report       TEXT NOT NULL DEFAULT '',
    max_usd      REAL NOT NULL DEFAULT 5,
    max_tasks    INTEGER NOT NULL DEFAULT 40,
    spent_usd    REAL NOT NULL DEFAULT 0,
    task_count   INTEGER NOT NULL DEFAULT 0,
    steps        INTEGER NOT NULL DEFAULT 0,
    next_run_at  REAL NOT NULL DEFAULT 0,
    meta         TEXT NOT NULL DEFAULT '{}',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_goals_status ON goals(status);

CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    goal_id     TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    goal        TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'ask',
    tier        TEXT NOT NULL DEFAULT 'standard',
    worker_type TEXT NOT NULL DEFAULT '',
    provider    TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    result      TEXT NOT NULL DEFAULT '',
    question    TEXT NOT NULL DEFAULT '',
    answer      TEXT NOT NULL DEFAULT '',
    session_id  TEXT NOT NULL DEFAULT '',
    cwd         TEXT NOT NULL DEFAULT '',
    cost_usd    REAL NOT NULL DEFAULT 0,
    tokens_in   INTEGER NOT NULL DEFAULT 0,
    tokens_out  INTEGER NOT NULL DEFAULT 0,
    meta        TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    started_at  REAL NOT NULL DEFAULT 0,
    finished_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_goal ON tasks(goal_id, created_at);
-- a session's turns are found through meta.parent (see session_turns)
CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(CASE WHEN json_valid(meta) THEN json_extract(meta, '$.parent') END);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL DEFAULT 'fact',
    text       TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT '',
    goal_id    TEXT NOT NULL DEFAULT '',
    pinned     INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules (
    id         TEXT PRIMARY KEY,
    prompt     TEXT NOT NULL,
    cron       TEXT NOT NULL,
    mode       TEXT NOT NULL DEFAULT 'task',
    cwd        TEXT NOT NULL DEFAULT '',
    enabled    INTEGER NOT NULL DEFAULT 1,
    next_run   REAL NOT NULL DEFAULT 0,
    last_run   REAL NOT NULL DEFAULT 0,
    last_id    TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
-- How far each chat or goal has been read, shared by every device. The '_base' row is when tracking
-- began: anything older counts as read.
CREATE TABLE IF NOT EXISTS seen (
    id TEXT PRIMARY KEY,
    at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text, content='memories', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES('delete', old.id, old.text);
  INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
"""

# Columns added after the first release; ALTERed in on connect so old DBs keep working.
MIGRATIONS = {
    "tasks": {
        "goal_id": "TEXT NOT NULL DEFAULT ''", "title": "TEXT NOT NULL DEFAULT ''",
        "kind": "TEXT NOT NULL DEFAULT 'ask'", "tier": "TEXT NOT NULL DEFAULT 'standard'",
        "provider": "TEXT NOT NULL DEFAULT ''", "model": "TEXT NOT NULL DEFAULT ''",
        "result": "TEXT NOT NULL DEFAULT ''", "session_id": "TEXT NOT NULL DEFAULT ''",
        "cwd": "TEXT NOT NULL DEFAULT ''", "cost_usd": "REAL NOT NULL DEFAULT 0",
        "tokens_in": "INTEGER NOT NULL DEFAULT 0", "tokens_out": "INTEGER NOT NULL DEFAULT 0",
        "started_at": "REAL NOT NULL DEFAULT 0", "finished_at": "REAL NOT NULL DEFAULT 0",
        "billing": "TEXT NOT NULL DEFAULT ''",  # api | subscription | free: who pays for cost_usd
    },
}

PARENT = "CASE WHEN json_valid(t.meta) THEN json_extract(t.meta, '$.parent') END"  # must match idx_tasks_parent to use it
LIVE = ("queued", "running", "waiting_for_human")
TERMINAL = ("completed", "failed", "cancelled")
PACK_OVER = 1024  # event payloads longer than this are stored compressed; most of the log is tool output
STOP_WORDS = set("a an and are as at be by for from has have how i in is it of on or that the this to was what when where which who why will with you your me my".split())


def _pack(text: str) -> str | bytes:
    return zlib.compress(text.encode()) if len(text) > PACK_OVER else text


def _unpack(payload: str | bytes) -> Any:
    return json.loads(zlib.decompress(payload) if isinstance(payload, bytes) else payload)


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def fts_query(text: str) -> str:
    words = [w for w in re.findall(r"[a-zA-Z0-9_]{2,}", (text or "").lower()) if w not in STOP_WORDS]
    return " OR ".join(f'"{w}"' for w in dict.fromkeys(words[:24]))


class Database:
    def __init__(self, path: Optional[str] = None):
        self.path = path or str(config.DB_PATH)
        self._conn: Optional[aiosqlite.Connection] = None
        self._meta_lock = asyncio.Lock()

    async def connect(self) -> None:
        config.ensure_dirs()
        self._meta_lock = asyncio.Lock()  # a restart may run on a new event loop
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r["name"] for r in await (await self._conn.execute(f"PRAGMA table_info({table})")).fetchall()}
            for col, ddl in cols.items():
                if col not in have:
                    await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        # rows from before billing was tracked: plan-based CLIs are subscription, API endpoints metered
        await self._conn.execute("UPDATE tasks SET billing=CASE WHEN provider='mock' THEN 'free' WHEN provider LIKE 'api:%' THEN 'api'"
                                 " ELSE 'subscription' END WHERE billing='' AND provider!=''")
        await self._conn.execute("INSERT OR IGNORE INTO seen (id, at) VALUES ('_base', ?)", (time.time(),))
        # spend totals run on every scheduler tick and dashboard poll; this answers them without reading whole task rows
        # (after the migrations, because old databases gain `billing` there)
        await self._conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_spend ON tasks(created_at, billing, cost_usd)")
        await self._conn.commit()
        await self._pack_old_events()

    async def _pack_old_events(self) -> None:
        """Compress the step log written before payloads were packed, once, and give the space back to the disk."""
        if (await (await self.conn.execute("PRAGMA user_version")).fetchone())[0] >= 1:
            return
        last, packed = 0, 0
        while True:
            rows = await (await self.conn.execute(
                "SELECT id, payload FROM events WHERE id>? AND typeof(payload)='text' AND length(payload)>? ORDER BY id LIMIT 500",
                (last, PACK_OVER))).fetchall()
            if not rows:
                break
            await self.conn.executemany("UPDATE events SET payload=? WHERE id=?", [(_pack(r["payload"]), r["id"]) for r in rows])
            await self.conn.commit()
            last, packed = rows[-1]["id"], packed + len(rows)
        await self.conn.execute("PRAGMA user_version=1")
        await self.conn.commit()
        if packed:
            try:
                await self.conn.execute("VACUUM")
            except aiosqlite.OperationalError:  # another process has the file open: the free pages get reused instead
                pass

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None, "database not connected"
        return self._conn

    async def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        return [_row(r) for r in await (await self.conn.execute(sql, args)).fetchall()]

    async def _one(self, sql: str, args: tuple = ()) -> Optional[dict]:
        r = await (await self.conn.execute(sql, args)).fetchone()
        return _row(r) if r else None

    async def _update(self, table: str, row_id: str, fields: dict[str, Any]) -> None:
        """`meta` may be a function of the current meta. Use that to change it: the read and the write then happen
        together, so two changes made at once can't overwrite each other."""
        if callable(fields.get("meta")):
            async with self._meta_lock:
                row = await self._one(f"SELECT meta FROM {table} WHERE id=?", (row_id,))
                await self._update(table, row_id, {**fields, "meta": fields["meta"](dict(row["meta"] or {}) if row else {})})
            return
        if "meta" in fields and isinstance(fields["meta"], dict):
            fields["meta"] = json.dumps(fields["meta"])
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        await self.conn.execute(f"UPDATE {table} SET {cols} WHERE id=?", (*fields.values(), row_id))
        await self.conn.commit()

    # ---- tasks ----------------------------------------------------------
    async def create_task(self, goal: str, kind: str = "ask", **fields: Any) -> dict:
        tid = new_id()
        now = time.time()
        row = {"id": tid, "goal": goal, "kind": kind, "worker_type": kind, "status": "queued",
               "created_at": now, "updated_at": now, **fields}
        if isinstance(row.get("meta"), dict):
            row["meta"] = json.dumps(row["meta"])
        cols = ", ".join(row)
        await self.conn.execute(f"INSERT INTO tasks ({cols}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        await self.conn.commit()
        return await self.get_task(tid)  # type: ignore[return-value]

    async def update_task(self, task_id: str, **fields: Any) -> Optional[dict]:
        if fields:
            await self._update("tasks", task_id, fields)
        return await self.get_task(task_id)

    async def get_task(self, task_id: str) -> Optional[dict]:
        return await self._one("SELECT * FROM tasks WHERE id=?", (task_id,))

    async def list_tasks(self, limit: int = 50, goal_id: Optional[str] = None, light: bool = False) -> list[dict]:
        cols = "*" if not light else LIGHT_COLS
        if goal_id is not None:
            return await self._all(f"SELECT {cols} FROM tasks WHERE goal_id=? ORDER BY created_at DESC LIMIT ?", (goal_id, limit))
        return await self._all(f"SELECT {cols} FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,))

    async def tasks_with_status(self, *statuses: str) -> list[dict]:
        q = ",".join("?" * len(statuses))
        return await self._all(f"SELECT * FROM tasks WHERE status IN ({q}) ORDER BY created_at", statuses)

    async def unfinished(self) -> list[dict]:
        return await self._all("SELECT * FROM tasks WHERE status IN (?,?,?)", LIVE)

    async def session_turns(self, root_id: str) -> list[dict]:
        """A session's turns, oldest first: the root task and everything that follows from it through meta.parent."""
        rows = await self._all(
            f"WITH RECURSIVE s(id) AS (SELECT ? UNION SELECT t.id FROM s CROSS JOIN tasks t ON {PARENT}=s.id)"
            f" SELECT {LIGHT_COLS} FROM tasks WHERE id IN (SELECT id FROM s) AND goal_id='' ORDER BY created_at", (root_id,))
        if any(r["id"] == root_id and r["meta"].get("parent") for r in rows):
            return []  # a follow-up turn, not a session
        return rows

    async def results_for(self, task_ids: list[str]) -> dict[str, str]:
        q = ",".join("?" * len(task_ids))
        return {r["id"]: r["result"] for r in await self._all(f"SELECT id, result FROM tasks WHERE id IN ({q})", tuple(task_ids))}

    async def stats(self) -> dict:
        since = time.time() - 86400
        r = await self._one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(cost_usd),0) AS usd, COALESCE(SUM(tokens_in+tokens_out),0) AS tok"
            " FROM tasks WHERE created_at>=?", (since,))
        counts = {x["status"]: x["n"] for x in await self._all("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}
        return {"today_tasks": r["n"], "today_usd": round(r["usd"], 4), "today_tokens": r["tok"], "by_status": counts}

    async def provider_spend(self, secs: float) -> dict[str, dict]:
        """{executor: {'usd', 'tasks'}} over the last `secs`."""
        rows = await self._all("SELECT provider, COALESCE(SUM(cost_usd),0) AS usd, COUNT(*) AS n FROM tasks WHERE created_at>=? GROUP BY provider",
                               (time.time() - secs,))
        return {r["provider"]: {"usd": round(float(r["usd"]), 4), "tasks": int(r["n"])} for r in rows}

    async def usage(self, days: int = 14, tz_min: int = 0) -> dict:
        """Spend per local day (subscription = list-price value of flat-rate runs, api = metered) and a 7-day split by model."""
        import datetime

        now, off = time.time(), tz_min * 60
        today = int((now + off) // 86400)
        daily = {today - i: {"sub": 0.0, "api": 0.0, "tasks": 0, "tokens": 0} for i in range(days)}
        by: dict[tuple[str, str], dict] = {}
        rows = await self._all("SELECT billing, provider, model, cost_usd, tokens_in + tokens_out AS tok, created_at FROM tasks WHERE created_at>=?",
                               (now - days * 86400,))
        for r in rows:
            d = daily.get(int((r["created_at"] + off) // 86400))
            kind = "sub" if r["billing"] == "subscription" else None if r["billing"] == "free" else "api"
            cost = float(r["cost_usd"] or 0)
            if d is not None:
                d["tasks"] += 1
                d["tokens"] += int(r["tok"] or 0)
                if kind:
                    d[kind] += cost
            if r["created_at"] >= now - 7 * 86400:
                m = by.setdefault((r["provider"] or "?", r["model"] or ""), {"provider": r["provider"] or "?", "model": r["model"] or "", "usd": 0.0, "tasks": 0, "billing": r["billing"]})
                m["usd"] += cost
                m["tasks"] += 1
        out = [{"day": datetime.date.fromordinal(719163 + k).isoformat(), **{x: round(v, 4) if isinstance(v, float) else v for x, v in d.items()}}
               for k, d in sorted(daily.items())]
        week = out[-7:]
        return {"daily": out, "by_model": sorted((dict(m, usd=round(m["usd"], 4)) for m in by.values()), key=lambda m: -m["usd"]),
                "week": {"sub": round(sum(d["sub"] for d in week), 4), "api": round(sum(d["api"] for d in week), 4), "tasks": sum(d["tasks"] for d in week)}}

    async def session_ids(self) -> set[str]:
        rows = await (await self.conn.execute("SELECT DISTINCT session_id FROM tasks WHERE session_id != ''")).fetchall()
        return {r[0] for r in rows}

    async def goal_totals(self, goal_id: str) -> tuple[float, int]:
        """What a goal's tasks cost: metered API money plus the list-price value of plan runs, and the count."""
        api, plan, n = await self.goal_spend(goal_id)
        return api + plan, n

    async def goal_spend(self, goal_id: str) -> tuple[float, float, int]:
        """(metered API $, list-price $ of subscription runs, task count)."""
        r = await self._one("SELECT COALESCE(SUM(CASE WHEN billing IN ('subscription','free') THEN 0 ELSE cost_usd END),0) AS api,"
                            " COALESCE(SUM(CASE WHEN billing='subscription' THEN cost_usd ELSE 0 END),0) AS plan,"
                            " COUNT(*) AS n FROM tasks WHERE goal_id=?", (goal_id,))
        return float(r["api"]), float(r["plan"]), int(r["n"])

    async def spent_today(self, secs: float = 86400) -> dict:
        """Last 24 h (or `secs`): {'api': real $, 'subscription': list-price value of flat-rate usage}. Untagged old rows count as api."""
        rows = await self._all("SELECT billing, COALESCE(SUM(cost_usd),0) AS usd FROM tasks WHERE created_at>=? GROUP BY billing",
                               (time.time() - secs,))
        out = {"api": 0.0, "subscription": 0.0}
        for r in rows:
            if r["billing"] != "free":
                out["subscription" if r["billing"] == "subscription" else "api"] += float(r["usd"])
        return out

    # ---- goals ----------------------------------------------------------
    async def create_goal(self, title: str, objective: str, **fields: Any) -> dict:
        gid = new_id()
        now = time.time()
        row = {"id": gid, "title": title, "objective": objective, "status": "active",
               "created_at": now, "updated_at": now, **fields}
        if isinstance(row.get("meta"), dict):
            row["meta"] = json.dumps(row["meta"])
        cols = ", ".join(row)
        await self.conn.execute(f"INSERT INTO goals ({cols}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        await self.conn.commit()
        return await self.get_goal(gid)  # type: ignore[return-value]

    async def update_goal(self, goal_id: str, **fields: Any) -> Optional[dict]:
        if fields:
            await self._update("goals", goal_id, fields)
        return await self.get_goal(goal_id)

    async def get_goal(self, goal_id: str) -> Optional[dict]:
        return await self._one("SELECT * FROM goals WHERE id=?", (goal_id,))

    async def list_goals(self, limit: int = 100, light: bool = False) -> list[dict]:
        """`light` leaves out the report and the director's notes (long, and only shown once a goal is opened)."""
        cols = LIGHT_GOAL_COLS if light else "*"
        return await self._all(f"SELECT {cols} FROM goals ORDER BY (status='active') DESC, updated_at DESC LIMIT ?", (limit,))

    async def due_goals(self, now: float) -> list[dict]:
        return await self._all("SELECT * FROM goals WHERE status='active' AND next_run_at<=?", (now,))

    async def move_folder(self, old: str, new: str) -> None:
        """A project folder moved: point its chats, schedules and goals at the new place."""
        for table, col in (("tasks", "cwd"), ("goals", "workspace"), ("schedules", "cwd")):
            pre = old.rstrip("/") + "/"
            await self.conn.execute(f"UPDATE {table} SET {col}=? || substr({col}, ?) WHERE {col}=? OR substr({col}, 1, ?)=?",
                                    (new.rstrip("/"), len(old.rstrip("/")) + 1, old, len(pre), pre))
        await self.conn.commit()

    async def delete_goal(self, goal_id: str) -> None:
        await self.conn.execute("DELETE FROM goals WHERE id=?", (goal_id,))
        await self.conn.execute("DELETE FROM seen WHERE id=?", (goal_id,))
        await self.conn.commit()

    async def delete_tasks(self, ids: list[str]) -> None:
        q = ",".join("?" * len(ids))
        await self.conn.execute(f"DELETE FROM tasks WHERE id IN ({q})", ids)
        await self.conn.execute(f"DELETE FROM events WHERE task_id IN ({q})", ids)
        await self.conn.execute(f"DELETE FROM seen WHERE id IN ({q})", ids)
        await self.conn.commit()

    # ---- read state -----------------------------------------------------
    async def seen_state(self) -> dict:
        seen = {r["id"]: r["at"] for r in await self._all("SELECT id, at FROM seen")}
        return {"base": seen.pop("_base", 0), "seen": seen}

    async def mark_seen(self, thread_id: str, at: float) -> float:
        """Only ever moves forward, so a device that is behind can't mark something unread again."""
        await self.conn.execute("INSERT INTO seen (id, at) VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET at=max(at, excluded.at)",
                                (thread_id, at))
        await self.conn.commit()
        return (await self._one("SELECT at FROM seen WHERE id=?", (thread_id,)))["at"]  # type: ignore[index]

    # ---- schedules ------------------------------------------------------
    async def create_schedule(self, prompt: str, cron: str, next_run: float, mode: str = "task", cwd: str = "") -> dict:
        sid, now = new_id(), time.time()
        await self.conn.execute("INSERT INTO schedules (id,prompt,cron,mode,cwd,next_run,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                                (sid, prompt, cron, mode, cwd, next_run, now, now))
        await self.conn.commit()
        return await self.get_schedule(sid)  # type: ignore[return-value]

    async def get_schedule(self, sid: str) -> Optional[dict]:
        return await self._one("SELECT * FROM schedules WHERE id=?", (sid,))

    async def list_schedules(self) -> list[dict]:
        return await self._all("SELECT * FROM schedules ORDER BY created_at")

    async def update_schedule(self, sid: str, **fields: Any) -> Optional[dict]:
        if fields:
            await self._update("schedules", sid, fields)
        return await self.get_schedule(sid)

    async def delete_schedule(self, sid: str) -> None:
        await self.conn.execute("DELETE FROM schedules WHERE id=?", (sid,))
        await self.conn.commit()

    # ---- events ---------------------------------------------------------
    async def log_event(self, task_id: str, kind: str, payload: dict[str, Any] | None = None) -> None:
        await self.conn.execute(
            "INSERT INTO events (task_id, kind, payload, created_at) VALUES (?,?,?,?)",
            (task_id, kind, _pack(json.dumps(payload or {})), time.time()),
        )
        await self.conn.commit()

    async def events_for(self, task_id: str, limit: int = 100, after: int = 0) -> list[dict]:
        """The latest `limit` events, oldest first; `after` skips those up to an id the caller already has."""
        rows = await (await self.conn.execute(
            "SELECT id, kind, payload, created_at FROM events WHERE task_id=? AND id>? ORDER BY id DESC LIMIT ?", (task_id, after, limit)
        )).fetchall()
        return [{"id": r["id"], "kind": r["kind"], "payload": _unpack(r["payload"]), "at": r["created_at"]} for r in reversed(rows)]

    async def open_messages(self, goal_id: str, after: int = 0) -> list[dict]:
        """What the operator wrote to a goal that hasn't been dealt with yet, oldest first. Kept as events, so
        a planning step that is saving its own state at the same moment can't overwrite a message."""
        rows = await (await self.conn.execute(
            "SELECT id, payload, created_at FROM events WHERE task_id=? AND kind='operator' AND id>? ORDER BY id", (goal_id, after)
        )).fetchall()
        out = [{**_unpack(r["payload"]), "id": r["id"], "at": r["created_at"]} for r in rows]
        return [m for m in out if m.get("open")]

    async def steps_for(self, task_ids: list[str], limit: int = 400) -> dict[str, list[dict]]:
        """The live-transcript steps of these turns (the latest `limit` per turn)."""
        out: dict[str, list[dict]] = {}
        for tid in task_ids:
            rows = await self._all("SELECT payload FROM events WHERE task_id=? AND kind='step' ORDER BY id DESC LIMIT ?", (tid, limit))
            if rows:
                out[tid] = [_unpack(r["payload"]) for r in reversed(rows)]
        return out

    # ---- memory ---------------------------------------------------------
    async def remember(self, text: str, kind: str = "fact", source: str = "", goal_id: str = "", pinned: bool = False) -> int:
        text = (text or "").strip()[:4000]  # cut before the duplicate check, or a long text never matches its stored copy
        if not text:
            return 0
        dup = await self._one("SELECT id FROM memories WHERE text=?", (text,))
        if dup:
            return int(dup["id"])
        cur = await self.conn.execute(
            "INSERT INTO memories (kind, text, source, goal_id, pinned, created_at) VALUES (?,?,?,?,?,?)",
            (kind, text, source, goal_id, int(pinned), time.time()),
        )
        await self.conn.commit()
        return int(cur.lastrowid or 0)

    async def recall(self, query: str, limit: int = 5, goal_id: str = "") -> list[dict]:
        q = fts_query(query)
        if not q:
            return []
        # bm25 relevance, nudged towards this goal's own notes and recent items.
        return await self._all(
            "SELECT m.id, m.kind, m.text, m.source, m.goal_id, m.pinned, m.created_at FROM memories_fts f"
            " JOIN memories m ON m.id=f.rowid WHERE memories_fts MATCH ?"
            " ORDER BY bm25(memories_fts) - (m.goal_id=? AND m.goal_id!='') * 2 - m.pinned * 3 LIMIT ?",
            (q, goal_id, limit),
        )

    async def pinned_memories(self, limit: int = 12) -> list[dict]:
        return await self._all("SELECT * FROM memories WHERE pinned=1 ORDER BY id DESC LIMIT ?", (limit,))

    async def list_memories(self, query: str = "", limit: int = 200, kind: str = "") -> list[dict]:
        if query.strip():
            return [m for m in await self.recall(query, limit * 3) if not kind or m["kind"] == kind][:limit]
        if kind:
            return await self._all("SELECT * FROM memories WHERE kind=? ORDER BY pinned DESC, id DESC LIMIT ?", (kind, limit))
        return await self._all("SELECT * FROM memories ORDER BY pinned DESC, id DESC LIMIT ?", (limit,))

    async def memory_kinds(self) -> dict:
        return {r["kind"]: r["n"] for r in await self._all("SELECT kind, COUNT(*) AS n FROM memories GROUP BY kind")}

    async def prune_memories(self, kind: str, older_than_days: float) -> int:
        """Delete unpinned memories of a kind older than N days; returns how many."""
        cur = await self.conn.execute("DELETE FROM memories WHERE pinned=0 AND kind=? AND created_at<?",
                                      (kind, time.time() - older_than_days * 86400))
        await self.conn.commit()
        return cur.rowcount

    async def update_memory(self, mem_id: int, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in ("text", "kind", "pinned")}
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        await self.conn.execute(f"UPDATE memories SET {cols} WHERE id=?", (*fields.values(), mem_id))
        await self.conn.commit()

    async def forget(self, mem_id: int) -> None:
        await self.conn.execute("DELETE FROM memories WHERE id=?", (mem_id,))
        await self.conn.commit()


TASK_COLS = (
    "id", "goal_id", "title", "goal", "kind", "tier", "worker_type", "provider", "model", "status", "summary",
    "result", "question", "answer", "session_id", "cwd", "cost_usd", "billing", "tokens_in", "tokens_out", "meta",
    "created_at", "updated_at", "started_at", "finished_at",
)
LIGHT_COLS = ", ".join(c for c in TASK_COLS if c != "result") + ", (result != '') AS has_report"
LIGHT_GOAL_COLS = ("id, title, objective, criteria, status, workspace, question, max_usd, max_tasks, spent_usd, task_count,"
                   " steps, next_run_at, meta, created_at, updated_at, (report != '') AS has_report")


def _row(row: aiosqlite.Row) -> dict:
    d = dict(row)
    if "meta" in d:
        try:
            d["meta"] = json.loads(d.get("meta") or "{}")
        except Exception:
            d["meta"] = {}
    return d
