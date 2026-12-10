"""Tasks: named groups of threads inside a project, sorted automatically and editable by hand.

A thread is a root task (no parent, no goal) or a goal; its group is `meta.group`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import settings_store, spaces

STOP = set("""a an and are as at be but by can could do does for from get give go have help how i if in into is it its
just let lets me make more my need new now of on or our out please so some that the their then there these this to
up us use want was we what when where which while who why will with would you your yes no all any also about
should after again build run check fix add update make sure work working next steps step thing things""".split())
MIN_SHARED = 2


def words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z][a-z0-9-]{2,}", text.lower()) if w not in STOP}


def label(text: str) -> str:
    """A short task name from the first thread's text."""
    first = re.split(r"[\n.?!]", text.strip(), maxsplit=1)[0]
    ws = [w for w in re.findall(r"[A-Za-z][\w-]*", first) if w.lower() not in STOP][:4]
    return (" ".join(ws) or first[:40] or "Untitled").capitalize()[:48]


def pick(text: str, groups: dict[str, list[str]]) -> str:
    """The existing group sharing the most words with this text (name counts double), else a new name."""
    mine, best, score = words(text), "", 0
    for name, titles in groups.items():
        pool = words(" ".join(titles))
        s = 2 * len(mine & words(name)) + len(mine & pool)
        if s > score:
            best, score = name, s
    return best if score >= MIN_SHARED else label(text)


def scope(folder: str) -> str:
    """The project a folder belongs to ('' for General/scratch)."""
    if not folder:
        return ""
    f = str(Path(folder).expanduser())
    roots = [str(Path(p).expanduser()) for p in settings_store.get().get("projects", [])] + [str(spaces.personal_dir())]
    hits = [r for r in roots if f == r or f.startswith(r.rstrip("/") + "/")]
    return max(hits, key=len) if hits else ""


async def threads(db: Any, project: str) -> list[tuple[str, dict]]:
    """(kind, row) for every thread in a project, oldest first."""
    out = [("task", t) for t in await db.list_tasks(1000, light=True)
           if not t.get("goal_id") and not (t["meta"] or {}).get("parent") and scope(t["cwd"]) == project]
    out += [("goal", g) for g in await db.list_goals(500) if scope(g["workspace"]) == project]
    return sorted(out, key=lambda x: x[1]["created_at"])


def _title(kind: str, row: dict) -> str:
    return row["title"] or (row["objective"] if kind == "goal" else row["goal"])


async def existing(db: Any, project: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for kind, row in await threads(db, project):
        if g := (row["meta"] or {}).get("group"):
            out.setdefault(g, []).append(_title(kind, row))
    return out


async def assign(db: Any, kind: str, row: dict, group: str = "") -> str:
    """Put a new thread into a group: the one asked for, else the best match in its project."""
    folder = row["workspace"] if kind == "goal" else row["cwd"]
    group = group.strip() or pick(_title(kind, row), await existing(db, scope(folder)))
    meta = {**(row["meta"] or {}), "group": group}
    await (db.update_goal if kind == "goal" else db.update_task)(row["id"], meta=meta)
    return group


async def backfill(db: Any) -> int:
    """Sort threads from before groups existed, oldest first so later ones join earlier groups."""
    n, seen = 0, set()
    for t in await db.list_tasks(1000, light=True):
        seen.add(scope(t["cwd"]))
    for g in await db.list_goals(500):
        seen.add(scope(g["workspace"]))
    for project in seen:
        known = await existing(db, project)
        for kind, row in await threads(db, project):
            if (row["meta"] or {}).get("group"):
                continue
            name = pick(_title(kind, row), known)
            known.setdefault(name, []).append(_title(kind, row))
            await (db.update_goal if kind == "goal" else db.update_task)(row["id"], meta={**(row["meta"] or {}), "group": name})
            n += 1
    return n


async def rename(db: Any, project: str, old: str, new: str) -> int:
    new, n = new.strip()[:60], 0
    if not new:
        raise ValueError("name the task")
    for kind, row in await threads(db, project):
        if (row["meta"] or {}).get("group") == old:
            await (db.update_goal if kind == "goal" else db.update_task)(row["id"], meta={**row["meta"], "group": new})
            n += 1
    return n
