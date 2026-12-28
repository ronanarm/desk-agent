"""Sign the command-line tools in from the browser: Claude Code, Codex and GitHub.

Each has a login that prints a link and then either waits for a code you paste back (Claude) or shows a code to type on
the site (Codex, GitHub). Desk runs it, shows the link, and the tool stores its own login in this profile's home folder.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import subprocess
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import config, providers

router = APIRouter(prefix="/api/signin", tags=["signin"])
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
URL = re.compile(r"https://\S+")
PROMPT = re.compile(r"Paste code[^>\n]*> ?")
DEVICE_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b")
LABEL = {"claude": "Claude Code", "codex": "Codex", "gh": "GitHub"}


def _binary(tool: str) -> str:
    return shutil.which("gh") or "" if tool == "gh" else providers._builtin[tool].binary()


def _command(tool: str, binary: str) -> list[str]:
    return [binary, *{"claude": ["auth", "login"], "codex": ["login", "--device-auth"],
                      "gh": ["auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web"]}[tool]]


class _Login:
    def __init__(self, tool: str, proc: asyncio.subprocess.Process):
        self.tool, self.proc, self.out = tool, proc, ""
        self.changed = asyncio.Event()
        self.reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        assert self.proc.stdout
        try:
            async with asyncio.timeout(900) if hasattr(asyncio, "timeout") else _forever():
                while chunk := await self.proc.stdout.read(4096):
                    self.out = (self.out + ANSI.sub("", chunk.decode(errors="replace")))[-8000:]
                    self.changed.set()
                await self.proc.wait()
        except TimeoutError:
            self.kill()
        if self.proc.returncode == 0 and self.tool == "gh":  # so `git push` over https uses this login
            p = await asyncio.create_subprocess_exec(_binary("gh"), "auth", "setup-git", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await p.wait()
        providers.invalidate()
        self.changed.set()

    def kill(self) -> None:
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def view(self) -> dict:
        url, code = URL.search(self.out), DEVICE_CODE.search(self.out) if self.tool != "claude" else None
        done = self.reader.done()
        state = "waiting" if not done else "done" if self.proc.returncode == 0 else "failed"
        last = next((ln.strip() for ln in reversed(PROMPT.sub("\n", self.out).splitlines()) if ln.strip()), "")
        return {"tool": self.tool, "state": state, "url": url[0] if url else "", "code": code[0] if code else "", "paste": self.tool == "claude",
                "message": "" if state == "done" or url and last.endswith(url[0]) else last[:300]}


class _forever:
    async def __aenter__(self) -> None: ...
    async def __aexit__(self, *_: object) -> None: ...


_logins: dict[str, _Login] = {}


def _run(*argv: str) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=20)
        return r.returncode, r.stdout + r.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def _who(tool: str) -> dict:
    from .setup_api import _claude_status

    binary = _binary(tool)
    out = {"tool": tool, "label": LABEL[tool], "installed": bool(binary), "signed_in": False, "who": ""}
    if not binary:
        return out
    if tool == "claude":
        s = _claude_status()
        out.update(signed_in=bool(s.get("logged_in")), who=" · ".join(x for x in (s.get("email"), s.get("plan")) if x))
    elif tool == "codex":
        out["signed_in"] = (config.CODEX_HOME / "auth.json").exists()
    else:
        rc, text = _run(binary, "auth", "status", "--hostname", "github.com")
        m = re.search(r"account (\S+)", text)
        out.update(signed_in=rc == 0, who=m[1] if m and rc == 0 else "")
    return out


@router.get("")
async def accounts() -> dict:
    return {"items": await asyncio.gather(*(asyncio.to_thread(_who, t) for t in LABEL))}


@router.post("/{tool}")
async def begin(tool: str) -> dict:
    if tool not in LABEL or not (binary := _binary(tool)):
        raise HTTPException(404, f"{LABEL.get(tool, tool)} isn't installed on this machine")
    cancel(tool)
    # no browser on this machine: whoever is signing in is probably on another one
    proc = await asyncio.create_subprocess_exec(*_command(tool, binary), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, env={**os.environ, "BROWSER": "true"}, start_new_session=True)
    if tool != "claude" and proc.stdin:
        proc.stdin.close()  # "press Enter to open the browser"
    login = _logins[tool] = _Login(tool, proc)
    for _ in range(100):
        v = login.view()
        if v["state"] != "waiting" or v["url"] and (v["code"] or v["paste"]):
            break
        await asyncio.sleep(.2)
    return login.view()


def _get(tool: str) -> _Login:
    if tool not in _logins:
        raise HTTPException(404, "no sign-in in progress")
    return _logins[tool]


@router.get("/{tool}")
async def progress(tool: str) -> dict:
    return _get(tool).view()


class CodeIn(BaseModel):
    code: str


@router.post("/{tool}/code")
async def paste(tool: str, body: CodeIn) -> dict:
    login = _get(tool)
    code = body.code.strip()
    if not code or "\n" in code:
        raise HTTPException(400, "Paste the code from the sign-in page")
    if login.proc.returncode is not None or not login.proc.stdin:
        raise HTTPException(409, "That sign-in has ended. Start again.")
    login.changed.clear()
    try:
        login.proc.stdin.write(code.encode() + b"\n")
        await login.proc.stdin.drain()
    except ConnectionError:
        raise HTTPException(409, "That sign-in has ended. Start again.")
    try:
        await asyncio.wait_for(login.changed.wait(), 30)
        await asyncio.wait_for(asyncio.shield(login.reader), 5)  # a good code ends the login right after its last message
    except asyncio.TimeoutError:
        pass
    return login.view()


@router.delete("/{tool}")
async def stop(tool: str) -> dict:
    cancel(tool)
    return {"ok": True}


def cancel(tool: Optional[str] = None) -> None:
    for t in [tool] if tool else list(_logins):
        if login := _logins.pop(t, None):
            login.kill()
