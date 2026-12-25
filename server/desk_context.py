"""What a task needs to know about desk itself, and the tools to look further.

A question typed in General ("how is the arcasia speedup going?") is about desk's own goals, tasks and
projects, which an executor can't see on its own. Every operator task therefore gets a compact live
snapshot in its prompt, with extra detail on whatever the question names, and full-harness Claude runs
get desk's own MCP server (read-only tools) to dig further.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import config, settings_store

TOKEN = ""  # set by main.refresh_auth(): the API token, if desk requires one
ACTIVE = ("queued", "running", "waiting_for_human")
OPEN_GOALS = ("active", "blocked", "paused")


def _ago(ts: float) -> str:
    s = max(0, time.time() - (ts or 0))
    return f"{int(s // 60)} min ago" if s < 3600 else f"{s / 3600:.1f} h ago" if s < 86400 else f"{s / 86400:.0f} d ago"


# Words that frame a question rather than name something in it.
FILLER = set("""what when where which while with that this these those there their them then than have from about
into over does done doing going goes status update updates latest tell show give make need want please could would
should will just like know your some been being were also much more most very work working thing things stuff
happening progress today currently right still again here help""".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) >= 4 and w not in FILLER}


def _score(query: set[str], text: str) -> int:
    """How many words of the question name this item, allowing typos ("acrasia" for "arcasia")."""
    have = _words(text)
    return sum(1 for q in query if q in have or difflib.get_close_matches(q, have, n=1, cutoff=0.8))


def _best(query: set[str], items: list[dict], text: Any, limit: int) -> list[dict]:
    """The items the question names most clearly: only those with the top score."""
    scored = [(_score(query, text(i)), i) for i in items] if query else []
    top = max((sc for sc, _ in scored), default=0)
    return [i for sc, i in scored if top and sc == top][:limit]


def projects() -> list[str]:
    out = []
    for p in settings_store.get().get("projects", []):
        path = Path(p).expanduser()
        if path.is_dir():
            out.append(str(path))
    return out


def _one(text: str, n: int) -> str:
    return " ".join((text or "").split())[:n]


async def snapshot(db: Any, question: str, budget: int = 5000) -> str:
    """Goals, tasks and projects, with the ones the question names in detail."""
    q = _words(question)
    goals = await db.list_goals(60)
    tasks = await db.list_tasks(80, light=True)
    lines: list[str] = []

    named = _best(q, goals, lambda g: f"{g['title']} {g['objective']} {Path(g['workspace'] or '').name}", 3)
    for g in named:
        meta = g.get("meta") or {}
        lines.append(f"\nGOAL {g['id']} \"{g['title']}\": {g['status']}, step {g['steps']}, ${g['spent_usd']:.2f} of ${g['max_usd']:.2f}, updated {_ago(g['updated_at'])}")
        lines.append(f"  objective: {_one(g['objective'], 400)}")
        if g["workspace"]:
            lines.append(f"  project folder: {g['workspace']}")
        if g["question"]:
            lines.append(f"  waiting on the operator: {_one(g['question'], 300)}")
        if meta.get("last_thought"):
            lines.append(f"  director's latest thought: {_one(meta['last_thought'], 300)}")
        if g["notes"]:
            lines.append(f"  director's notes: {_one(g['notes'], 900)}")
        if g["report"]:
            lines.append(f"  final report: {_one(g['report'], 1500)}")
        gt = await db.list_tasks(8, goal_id=g["id"], light=True)
        running = [t for t in await db.list_tasks(50, goal_id=g["id"], light=True) if t["status"] in ACTIVE]
        now = ", ".join(f"{t['id']} {_one(t['title'], 60)} [{t['status']}]" for t in running) or "no tasks"
        nxt = f"; next director check {time.strftime('%H:%M', time.localtime(g['next_run_at']))}" if g["status"] == "active" and g["next_run_at"] > time.time() else ""
        lines.append(f"  RUNNING NOW: {now}{nxt}")
        for t in gt:
            lines.append(f"  - task {t['id']} [{t['status']}] {_one(t['title'], 80)}: {_one(t['summary'], 220)}")

    rest = [g for g in goals if g not in named and (g["status"] in OPEN_GOALS or time.time() - g["updated_at"] < 3 * 86400)][:10]
    if rest:
        lines.append("\nOTHER GOALS:")
        lines += [f"- {g['id']} [{g['status']}] {_one(g['title'], 90)} (updated {_ago(g['updated_at'])})" for g in rest]

    named_t = _best(q, [t for t in tasks if not t["goal_id"]], lambda t: f"{t['title']} {Path(t['cwd'] or '').name}", 4)
    live = [t for t in tasks if t["status"] in ACTIVE and t not in named_t][:8]
    done = [t for t in tasks if t["status"] not in ACTIVE and not t["goal_id"] and t not in named_t][:8]
    if named_t:
        lines.append("\nTASKS THE QUESTION MENTIONS:")
        lines += [f"- {t['id']} [{t['status']}] {_one(t['title'], 90)} in {t['cwd'] or 'scratch'}: {_one(t['summary'], 400)}" for t in named_t]
    if live:
        lines.append("\nIN PROGRESS / WAITING:")
        lines += [f"- {t['id']} [{t['status']}] {_one(t['title'], 90)}" for t in live]
    if done:
        lines.append("\nRECENTLY FINISHED:")
        lines += [f"- {t['id']} [{t['status']}] {_one(t['title'], 80)}: {_one(t['summary'], 160)}" for t in done]
    pj = projects()
    if pj:
        lines.append("\nPROJECT FOLDERS: " + ", ".join(pj[:20]))
    if not lines:
        return ""
    body = "\n".join(lines).strip()
    if len(body) > budget:
        body = body[:budget].rsplit("\n", 1)[0] + "\n…"
    return ("\n\nDESK STATE (live, from the desk agent you are working inside; ids work with the desk MCP tools):\n" + body)


def mcp_url(task_id: str = "") -> str:
    host = config.HOST
    if host in ("", "0.0.0.0", "::", "localhost") or host.startswith("127."):
        host = "127.0.0.1"
    elif ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{config.PORT}/mcp?scope=agent" + (f"&task={task_id}" if task_id else "")


def mcp_config(task_id: str = "") -> str:
    """Path to an MCP config giving a run desk's status tools plus browser, computer and vault (written 0600: it holds the token).
    With a task id the connection is that run's own, so ask_user and show_file reach its chat."""
    server: dict[str, Any] = {"type": "http", "url": mcp_url(task_id), "timeout": 900_000}
    if TOKEN:
        server["headers"] = {"Authorization": f"Bearer {TOKEN}"}
    path = config.DATA_DIR / (f"mcp/{task_id}.json" if task_id else "desk-mcp.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps({"mcpServers": {"desk": server}})
    try:
        if not path.exists() or path.read_text() != data:
            path.write_text(data)
            os.chmod(path, 0o600)
    except OSError:
        return ""
    return str(path)
