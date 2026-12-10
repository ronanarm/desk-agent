"""A permanent home for projects, and the scratch folders tasks leave behind.

Tasks without a project run in a scratch folder under WORKDIR_ROOT, one per task. Those used to pile up
forever, and real work done in one (a clone, a branch, generated files) was easy to lose track of. Now:
- new projects get a folder under one permanent root (~/Projects unless you choose another), git-tracked;
- scratch folders with work in them are listed so you can keep them as a project with one tap;
- empty scratch folders are removed automatically. Work is never deleted without you.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from . import config, settings_store

DEFAULT_ROOT = config.PROJECTS_ROOT
PRUNE_AFTER_DAYS = 3


def root() -> Path:
    return Path((settings_store.get().get("projects_root") or DEFAULT_ROOT)).expanduser()


def scratch_root() -> Path:
    return Path(config.WORKDIR_ROOT).expanduser()


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip("-.")
    return s[:60] or "project"


def _unique(base: Path) -> Path:
    path, n = base, 2
    while path.exists():
        path, n = base.with_name(f"{base.name}-{n}"), n + 1
    return path


def _git(args: list[str], cwd: Path) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=20)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def new_folder(name: str) -> Path:
    """A fresh, git-tracked folder under the projects root."""
    path = _unique(root() / slug(name))
    path.mkdir(parents=True)
    if shutil.which("git"):
        _git(["init", "-q"], path)
    return path


def _files(d: Path, cap: int = 20000) -> tuple[int, int, float]:
    """(files, bytes, newest mtime), not counting .git internals."""
    n = size = 0
    newest = d.stat().st_mtime
    for dirpath, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x != ".git"]
        for f in files:
            try:
                st = os.stat(os.path.join(dirpath, f))
            except OSError:
                continue
            n, size, newest = n + 1, size + st.st_size, max(newest, st.st_mtime)
            if n >= cap:
                return n, size, newest
    return n, size, newest


def _repos(d: Path) -> list[dict]:
    """Git repos with history in this folder or one or two levels down (an agent's clone)."""
    out = []
    cands = [d] + [p for p in d.iterdir() if p.is_dir() and not p.name.startswith(".")]
    cands += [q for p in cands[1:] for q in p.iterdir() if q.is_dir() and not q.name.startswith(".")][:200]
    for p in cands:
        if not (p / ".git").exists():
            continue
        last = _git(["log", "-1", "--format=%s|%ct"], p)
        if not last:
            continue
        subject, _, when = last.rpartition("|")
        out.append({"path": str(p), "branch": _git(["rev-parse", "--abbrev-ref", "HEAD"], p), "last": subject[:120],
                    "when": float(when or 0), "dirty": len([x for x in _git(["status", "--porcelain"], p).splitlines() if x]),
                    "remote": _git(["remote", "get-url", "origin"], p)})
    return out


def info(d: Path) -> dict:
    files, size, newest = _files(d)
    repos = _repos(d)
    return {"id": d.name, "path": str(d), "files": files, "bytes": size, "mtime": newest, "repos": repos,
            "has_work": bool(files or repos)}


def scratch(only_work: bool = True) -> list[dict]:
    base = scratch_root()
    if not base.is_dir():
        return []
    out = [info(d) for d in base.iterdir() if d.is_dir()]
    return sorted((x for x in out if x["has_work"] or not only_work), key=lambda x: -x["mtime"])


def scratch_dir_path(ident: str) -> Path:
    return scratch_root().resolve() / ident


def scratch_dir(ident: str) -> Path:
    d = (scratch_root() / ident).resolve()
    if d.parent != scratch_root().resolve() or not d.is_dir():
        raise KeyError(f"no scratch folder {ident}")
    return d


def keep(ident: str, name: str = "") -> tuple[Path, Path]:
    """Move a scratch folder's work under the projects root. Returns (moved-from, moved-to).

    If the folder holds a single repo (an agent's clone), that repo becomes the project."""
    d = scratch_dir(ident)
    top = [p for p in d.iterdir() if not p.name.startswith(".")]
    src = top[0] if len(top) == 1 and top[0].is_dir() and (top[0] / ".git").exists() else d
    dest = _unique(root() / slug(name or (src.name if src != d else ident)))
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    if src != d and not _files(d)[0] and not _repos(d):  # only the scratch scaffolding was left behind
        shutil.rmtree(d, ignore_errors=True)
    return src, dest


def discard(ident: str) -> None:
    shutil.rmtree(scratch_dir(ident))


def prune(active: set[str], days: float = PRUNE_AFTER_DAYS) -> int:
    """Remove scratch folders that hold nothing: no files and no commits. Never anything with work in it."""
    base, cutoff, n = scratch_root(), time.time() - days * 86400, 0
    if not base.is_dir():
        return 0
    for d in base.iterdir():
        if not d.is_dir() or d.name in active:
            continue
        try:
            if d.stat().st_mtime > cutoff:
                continue
            i = info(d)
            if not i["has_work"] and i["mtime"] < cutoff:
                shutil.rmtree(d)
                n += 1
        except OSError as exc:
            logger.warning(f"scratch prune skipped {d}: {exc}")
    return n


async def loop(db: Any, every: float = 6 * 3600) -> None:
    await asyncio.sleep(60)
    while True:
        try:
            active = {t["id"] for t in await db.unfinished()}
            n = await asyncio.to_thread(prune, active)
            if n:
                logger.info(f"removed {n} empty scratch folders")
            from . import worktrees  # noqa: PLC0415 — it imports this module
            n = await asyncio.to_thread(worktrees.prune, await worktrees.busy_paths(db), settings_store.get().get("projects", []))
            if n:
                logger.info(f"removed {n} merged task worktrees")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"scratch cleanup failed: {exc}")
        await asyncio.sleep(every)


def describe(item: dict, task: Optional[dict], goal: Optional[dict]) -> dict:
    """What the UI shows for one scratch folder."""
    return {**item, "task": {"id": task["id"], "title": task["title"], "status": task["status"]} if task else None,
            "goal": {"id": goal["id"], "title": goal["title"], "workspace": goal["workspace"]} if goal else None}
