"""Take over: continue a desk session in the real agent CLI (same executor session), or open it on a phone."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import shlex
import shutil
import socket
import sys
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from server import config, links
from . import qr

# provider -> argv that resumes a session id; the id is appended. Providers without a session id (gemini) can't resume.
RESUME = {"claude": ["claude", "--resume"], "codex": ["codex", "resume"]}
PHONE_TTL = 900


async def run(argv: list[str]) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await p.communicate()
    return p.returncode or 0, out.decode(errors="replace").strip()


which = shutil.which


def platform() -> str:
    return sys.platform


def is_local(request: Request) -> bool:
    if "x-forwarded-for" in request.headers:  # a proxy on this machine makes every client look local
        return False
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent; this picks the outbound interface
            return s.getsockname()[0]
    except OSError:
        return ""


def build_command(provider: str, session_id: str, cwd: str) -> str:
    cmd = shlex.join([*RESUME[provider], session_id])
    if config.PROFILE:  # your own terminal is signed in to the main profile's accounts
        cmd = shlex.join(["env", *(f"{k}={os.environ[k]}" for k in ("HOME", "CLAUDE_CONFIG_DIR") if k in os.environ)]) + " " + cmd
    return f"cd {shlex.quote(cwd)} && {cmd}" if cwd else cmd


def _osa(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def terminal_script(app: str, command: str) -> str:
    c = _osa(command)
    if app == "iterm":
        return ('tell application "iTerm"\nactivate\ncreate window with default profile\n'
                f'tell current session of current window to write text "{c}"\nend tell')
    return f'tell application "Terminal"\nactivate\ndo script "{c}"\nend tell'


class OpenIn(BaseModel):
    app: str = "terminal"


async def _info(ctx, root_id: str) -> dict:
    turns = await ctx.orch.session_turns(root_id)
    if not turns:
        if await ctx.db.get_goal(root_id):
            raise HTTPException(400, "Autopilot goals run several agents; there is no single session to take over")
        raise HTTPException(404, "no such session")
    root = await ctx.db.get_task(root_id) or turns[0]
    base = next((t for t in reversed(turns) if t["session_id"]), turns[-1])
    prov, sid = base["provider"], base["session_id"]
    cwd = ((root["meta"] or {}).get("worktree") or {}).get("path") or base["cwd"] or ""
    reason = (f"{prov} sessions can't be resumed in a terminal" if prov and prov not in RESUME
              else "" if sid and prov else "This session hasn't started an executor session yet")
    return {"cwd": cwd, "provider": prov, "session_id": sid, "resumable": not reason, "reason": reason,
            "command": build_command(prov, sid, cwd) if not reason else "", "taken": (root["meta"] or {}).get("takeover")}


def _blocked(request: Request) -> str:
    if not is_local(request):
        return "Opening a terminal only works from the machine desk runs on"
    if platform() != "darwin":
        return "Opening a terminal is only supported on macOS"
    return ""


async def _mark(ctx, root_id: str, **kw) -> None:
    root = await ctx.db.get_task(root_id)
    if root:
        await ctx.db.update_task(root_id, meta=lambda m: {**m, "takeover": {**(m.get("takeover") or {}), **kw}})
        await ctx.orch._publish(root_id)


def setup(app, ctx) -> None:
    @app.get("/api/sessions/{root_id}/takeover")
    async def takeover(root_id: str, request: Request) -> dict:
        info = await _info(ctx, root_id)
        why = _blocked(request)
        apps = [] if why else ["terminal", *(["iterm"] if Path("/Applications/iTerm.app").exists() else []), *(["tmux"] if which("tmux") else [])]
        return {**info, "can_open": bool(apps) and info["resumable"], "apps": apps, "why_not": why}

    @app.post("/api/sessions/{root_id}/takeover/open")
    async def takeover_open(root_id: str, request: Request, body: OpenIn | None = None) -> dict:
        info = await _info(ctx, root_id)
        kind = (body or OpenIn()).app
        refuse = info["reason"] or _blocked(request) or ("tmux isn't installed" if kind == "tmux" and not which("tmux") else "")
        if refuse or kind not in ("terminal", "iterm", "tmux"):
            return {"opened": False, "reason": refuse or f"unknown app {kind!r}", "command": info["command"]}
        ctx.orch.held.add(root_id)  # …and a queued message must not start a turn beside the terminal
        stopped = await ctx.orch.stop(root_id)  # two processes must never write one session
        if kind == "tmux":
            name = "desk-" + re.sub(r"[^\w-]", "", root_id)
            if (await run(["tmux", "has-session", "-t", name]))[0]:
                rc, out = await run(["tmux", "new-session", "-d", "-s", name, *(["-c", info["cwd"]] if info["cwd"] else []),
                                     shlex.join([*RESUME[info["provider"]], info["session_id"]])])
                if rc:
                    ctx.orch.held.discard(root_id)  # nothing opened, so nobody will hand it back
                    return {"opened": False, "reason": out or "tmux failed", "command": info["command"], "stopped": stopped}
            command = f"tmux attach -t {name}"
        else:
            command = info["command"]
        rc, out = await run(["osascript", "-e", terminal_script("iterm" if kind == "iterm" else "terminal", command)])
        if rc:
            ctx.orch.held.discard(root_id)
            return {"opened": False, "reason": out or "osascript failed", "command": info["command"], "stopped": stopped}
        await _mark(ctx, root_id, at=time.time(), app=kind, back=None)
        return {"opened": True, "app": kind, "command": command, "stopped": stopped}

    @app.post("/api/sessions/{root_id}/handback")
    async def handback(root_id: str) -> dict:
        await _info(ctx, root_id)
        ctx.orch.held.discard(root_id)
        await _mark(ctx, root_id, back=time.time())
        return {"ok": True}

    @app.get("/api/sessions/{root_id}/phone")
    async def phone(root_id: str, request: Request) -> dict:
        from server import main  # late: main imports this module while loading

        if not (await ctx.orch.session_turns(root_id) or await ctx.db.get_goal(root_id)):
            raise HTTPException(404, "no such session")
        base, note = main.public_url().rstrip("/"), ""
        if not base:
            if not (ip := lan_ip()):
                raise HTTPException(409, "Couldn't find this machine's network address; set a public URL in Settings")
            base = f"http://{ip}:{config.WEB_PORT or config.PORT}{config.WEB_PREFIX}"
            if main._loopback(config.WEB_HOST or config.HOST):
                note = "desk only listens on this machine; start it with DESK_HOST=0.0.0.0 (or set a public URL) so your phone can reach it"
        if main.TOKEN:  # the phone has no sign-in yet: a short-lived signed link sets the cookie, like the reply links do
            exp = int(time.time()) + PHONE_TTL
            sig = f"{exp}.{links._mac('phone', root_id, 'open', exp)}"
            url = f"{base}/s/{root_id}?sig={quote(sig)}"
        else:
            url = f"{base}/#s/{root_id}"  # never in a profile: those always have a token
        return {"url": url, "qr_svg": qr.svg(url), "note": note, "expires_in": PHONE_TTL if main.TOKEN else 0}

    @app.get("/s/{root_id}")
    async def phone_open(root_id: str, request: Request, sig: str = ""):
        from server import main

        if not links.verify("phone", root_id, "open", sig):
            return HTMLResponse("<p style='font:16px system-ui;padding:2em'>This link is invalid or has expired. Make a new QR code from the desk.</p>", 403)
        resp = RedirectResponse(f"/#s/{quote(root_id)}", 303)
        if main.TOKEN:
            secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
            resp.set_cookie("desk_token", main.TOKEN, httponly=True, samesite="lax", secure=secure, max_age=90 * 86400)
        return resp
