"""Self-update. Git checkouts fast-forward from origin; other installs follow GitHub releases.

`check()` is cheap and cached; `apply()` pulls and reinstalls dependencies, then the caller restarts
the process. Docker images are updated with `docker compose pull && docker compose up -d`.
"""
from __future__ import annotations

import asyncio
import importlib.util
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from . import __version__, config, settings_store

ROOT = config.BASE_DIR
_cache: dict[str, Any] = {"at": 0.0, "data": None}


def install_kind() -> str:
    if Path("/.dockerenv").exists() or config.DATA_DIR == Path("/data"):
        return "docker"
    return "git" if (ROOT / ".git").exists() and shutil.which("git") else "pip"


def _ver(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v.split("-")[0])[:3])


def _git(*args: str, timeout: int = 60) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:])
    return r.stdout.strip()


def _check_sync() -> dict:
    kind = install_kind()
    out: dict[str, Any] = {"current": __version__, "kind": kind, "latest": __version__, "available": False, "notes": ""}
    try:
        if kind == "git":  # what is installed comes first: it is known even when offline
            rows = [r.split("\t", 2) for r in _git("log", "--no-merges", "--format=%h%x09%ct%x09%s", "-n", "6").splitlines()]
            out.update(build=_git("rev-parse", "--short", "HEAD"), recent=[{"at": int(at), "text": s} for _, at, s in rows])
            _git("fetch", "--quiet", timeout=30)
            behind = int(_git("rev-list", "--count", "HEAD..@{u}"))
            out.update(available=behind > 0, behind=behind, dirty=bool(_git("status", "--porcelain", "--untracked-files=no")))
            if behind:
                out["notes"] = _git("log", "--no-merges", "--format=%s", "-n", "5", "HEAD..@{u}")
                try:
                    out["latest"] = _git("show", "@{u}:server/__init__.py").split('"')[1]
                except Exception:  # noqa: BLE001
                    pass
        else:
            r = httpx.get(f"https://api.github.com/repos/{config.UPDATE_REPO}/releases/latest", timeout=10,
                          headers={"Accept": "application/vnd.github+json"})
            if r.status_code == 200:
                rel = r.json()
                out.update(latest=rel["tag_name"].lstrip("v"), notes=(rel.get("body") or "")[:600], url=rel.get("html_url", ""))
                out["available"] = _ver(out["latest"]) > _ver(__version__)
    except Exception as exc:  # noqa: BLE001 — offline, no upstream yet, private repo: not an error worth surfacing
        out["error"] = str(exc)[:160]
    return out


async def check(force: bool = False) -> dict:
    if force or not _cache["data"] or time.time() - _cache["at"] > 6 * 3600:
        _cache.update(at=time.time(), data=await asyncio.to_thread(_check_sync))
    return _cache["data"]


def apply() -> dict:
    """Update the code and its dependencies. Returns {ok, output}; the caller restarts."""
    kind = install_kind()
    if kind == "docker":
        return {"ok": False, "output": "Run on the host: docker compose pull && docker compose up -d"}
    log: list[str] = []
    try:
        if kind == "git":
            if _git("status", "--porcelain", "--untracked-files=no"):
                return {"ok": False, "output": "You have local changes; commit or stash them, then update."}
            log.append(_git("pull", "--ff-only", timeout=120))
            extras = ",".join(x for x, mod in (("browser", "playwright"), ("computer", "PIL"), ("voice", "faster_whisper")) if importlib.util.find_spec(mod))
            target = f".[{extras}]" if extras else "."
            cmd = (["uv", "pip", "install", "-q", "--python", sys.executable, "-e", target] if shutil.which("uv")
                   else [sys.executable, "-m", "pip", "install", "-q", "-e", target])
        else:
            cmd = [sys.executable, "-m", "pip", "install", "-q", "-U", "desk-agent"]
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
        if r.returncode:
            return {"ok": False, "output": "\n".join(log + [(r.stderr or r.stdout)[-400:]])}
        if importlib.util.find_spec("playwright"):  # a newer Playwright needs its own Chromium build
            b = subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], cwd=ROOT, capture_output=True, text=True, timeout=900)
            log.append("browser: up to date" if not b.returncode else f"browser install failed: {(b.stderr or b.stdout)[-200:]}")
        _cache["data"] = None
        return {"ok": True, "output": "\n".join(log) or "updated"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "output": str(exc)[:300]}


def restart() -> None:
    """Replace this process (same arguments). Under systemd or a supervisor an exit would also do."""
    import os

    logger.info("restarting to finish the update")
    os.execv(sys.executable, [sys.executable, *sys.argv])


async def loop(db: Any, hub: Any) -> None:
    """Every 6 h: tell you once per version; in 'auto' mode apply it when nothing is running."""
    announced = ""
    await asyncio.sleep(120)
    while True:
        try:
            mode = (settings_store.get().get("update") or {}).get("mode", "notify")
            info = await check(force=True) if mode != "off" else {}
            if info.get("available") and not info.get("dirty"):
                idle = not await db.tasks_with_status("running", "queued", "waiting_for_human")
                if mode == "auto" and idle and info["kind"] != "docker" and (await asyncio.to_thread(apply))["ok"]:
                    restart()
                elif info["latest"] != announced:
                    from .notify import push

                    announced = info["latest"]
                    await push(hub, "Update available", f"desk-agent {info['latest']} is ready. Settings → Updates.")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("update check failed")
        await asyncio.sleep(6 * 3600)
