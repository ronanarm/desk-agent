"""One git worktree per code session, so parallel sessions in the same repo never collide.

Worktrees live inside the project at .desk-worktrees/<task> (hidden from git via .git/info/exclude),
on branch desk/<session>. A session's follow-up turns share it. Merged, idle ones are removed.
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any

from loguru import logger

from . import settings_store
from .projects_home import slug

DIR = ".desk-worktrees"
IDLE_DAYS = 2


def _git(args: list[str], cwd: Path | str, timeout: int = 60) -> tuple[bool, str]:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def enabled() -> bool:
    return bool(settings_store.get().get("worktrees", True))


def is_worktree(folder: str) -> bool:
    return f"/{DIR}/" in f"{folder}/"


def repo_of(project: str) -> Path | None:
    """The project's own repo (its top level, with at least one commit), else None."""
    p = Path(project).expanduser()
    if not project or not p.is_dir() or is_worktree(str(p)):
        return None
    ok, top = _git(["rev-parse", "--show-toplevel"], p)
    if not ok or Path(top).resolve() != p.resolve() or not _git(["rev-parse", "--verify", "HEAD"], p)[0]:
        return None
    return p


def ensure(project: str, group: str, base: str = "HEAD") -> dict:
    """{path, branch, repo} for this task's worktree, created on first use (new branches start at base); {} when not applicable."""
    repo = repo_of(project)
    if not repo:
        return {}
    name = slug(group).lower()
    path, branch = repo / DIR / name, f"desk/{name}"
    if not (path / ".git").exists():
        exclude = repo / ".git" / "info" / "exclude"
        if exclude.parent.is_dir() and f"/{DIR}/" not in (exclude.read_text() if exclude.exists() else ""):
            with exclude.open("a") as f:
                f.write(f"\n/{DIR}/\n")
        has_branch = _git(["rev-parse", "--verify", f"refs/heads/{branch}"], repo)[0]
        ok, err = _git(["worktree", "add", str(path), branch] if has_branch else ["worktree", "add", "-b", branch, str(path), base], repo)
        if not ok:
            logger.warning(f"worktree for {group} in {repo} failed: {err}")
            return {}
    return {"path": str(path), "branch": branch, "repo": str(repo)}


def note(cwd: str) -> str:
    """What a task working in a worktree needs to know."""
    if not is_worktree(cwd):
        return ""
    repo, name = cwd.split(f"/{DIR}/")[0], cwd.split(f"/{DIR}/")[1].split("/")[0]
    return (f"\nGIT WORKTREE: you are in a worktree of {repo} on branch desk/{name}, private to this session so parallel work"
            f" in the same repo doesn't collide. Commit your work here. The main checkout is {repo}; to land this work on"
            f" main, staging or any other branch, merge from there (git -C {repo} merge desk/{name}) and push as needed."
            " Dependencies (node_modules, venvs, build output) are not shared: install them here if you need them.")


def prune(busy: set[str], projects: list[str]) -> int:
    """Remove worktrees whose branch is fully merged, with no uncommitted changes, idle for IDLE_DAYS, not in use."""
    n, cutoff = 0, time.time() - IDLE_DAYS * 86400
    for proj in projects:
        repo = repo_of(proj)
        if not repo or not (repo / DIR).is_dir():
            continue
        ok, head = _git(["rev-parse", "HEAD"], repo)
        for wt in (repo / DIR).iterdir():
            if str(wt) in busy or not (wt / ".git").exists() or wt.stat().st_mtime > cutoff:
                continue
            branch = f"desk/{wt.name}"
            if _git(["status", "--porcelain"], wt)[1] or not ok or not _git(["merge-base", "--is-ancestor", branch, head], repo)[0]:
                continue
            if _git(["worktree", "remove", str(wt)], repo)[0]:
                _git(["branch", "-d", branch], repo)
                n += 1
    return n


async def busy_paths(db: Any) -> set[str]:
    recent = time.time() - IDLE_DAYS * 86400
    out = {t["cwd"] for t in await db.list_tasks(1000, light=True) if t["updated_at"] > recent or t["status"] in ("queued", "running", "waiting_for_human")}
    out |= {g["workspace"] for g in await db.list_goals(500) if g["status"] in ("active", "blocked", "paused") or g["updated_at"] > recent}
    return {p for p in out if p and is_worktree(p)}
