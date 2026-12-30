"""Executor interface. A provider turns (prompt, model, tool mode) into a RunResult.

Tool modes:
  none      plain completion — planning, triage, quick answers
  research  web search + fetch, read-only
  agent     full tools in a working directory (code, files, shell)
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

# Called with a one-line status string, or a step dict for the live transcript:
# {"t": "text", "text"} · {"t": "tool", "id", "name", "input"} · {"t": "result", "id", "out", "err"} · {"t": "session", "id"}
ProgressCb = Callable[[Any], Awaitable[None]]


@dataclass
class RunResult:
    text: str = ""
    session_id: str = ""
    model: str = ""
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunSpec:
    prompt: str
    model: str = ""
    system: str = ""
    tools: str = "none"
    cwd: str = ""
    resume: str = ""
    timeout: float = 1800
    stall: float = 0  # kill the run after this long without output (0 = only the timeout)
    max_turns: int = 60
    json_schema: Optional[dict] = None
    persist: bool = True  # keep the session so it can be resumed (follow-ups, answers)
    cloud: str = ""  # Claude Code cloud session id to message instead of running locally
    task: bool = False  # an operator's task (may get the executor's full harness), not an internal planning call
    dirs: list[str] = field(default_factory=list)  # more folders the run may read and write (projects, the goal's folder)
    mcp_config: str = ""  # an MCP config file to load in addition to the operator's own servers
    access: str = ""  # plan (read-only, proposes) | edit (file edits, core tools) | full (everything); "" = executor default
    fork: bool = False  # with resume: branch off a copy of the session instead of continuing it


class Provider:
    name = "base"
    label = "Base"
    modes: tuple[str, ...] = ("none",)
    # Whether `resume` continues a prior session (human-in-the-loop answers, follow-ups).
    resumable = False
    # Whether list_models() can ask the executor what it offers (server/catalog.py keeps the answer).
    lists_models = False

    async def list_models(self) -> dict:
        """{"models": [{"id", "label", "desc"}], "email", "plan", "org"}"""
        raise NotImplementedError

    def available(self) -> tuple[bool, str]:
        return False, "not implemented"

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        raise NotImplementedError

    def info(self) -> dict:
        ok, why = self.available()
        return {"name": self.name, "label": self.label, "available": ok, "detail": why,
                "modes": list(self.modes), "resumable": self.resumable}


def find_binary(explicit: str, names: list[str], extra: list[str] = ()) -> str:
    if explicit and Path(explicit).expanduser().exists():
        return str(Path(explicit).expanduser())
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    for cand in extra:
        p = Path(cand).expanduser()
        if p.exists():
            return str(p)
    return ""


def child_env(extra: Optional[dict] = None) -> dict[str, str]:
    """Desk's environment plus `extra`; a None value removes the variable."""
    return {k: v for k, v in {**os.environ, **(extra or {})}.items() if v is not None}


async def converse(cmd: list[str], send: list[dict], answer: Callable[[dict], Any], env: Optional[dict] = None, timeout: float = 45) -> None:
    """Exchange JSON lines with a CLI: send messages, pass every reply to `answer`, which returns True when
    done or a message to send next. The process is stopped afterwards."""
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, cwd=str(Path.home()), env=child_env(env),
                                                limit=16 * 1024 * 1024, start_new_session=True)

    async def talk() -> None:
        assert proc.stdin and proc.stdout
        for m in send:
            proc.stdin.write((json.dumps(m) + "\n").encode())
        await proc.stdin.drain()
        while line := await proc.stdout.readline():
            if (obj := parse_json_line(line.decode(errors="replace"))) is None:
                continue
            nxt = answer(obj)
            if nxt is True:
                return
            if nxt:
                proc.stdin.write((json.dumps(nxt) + "\n").encode())
                await proc.stdin.drain()
        raise RuntimeError("it exited without answering")

    try:
        await asyncio.wait_for(talk(), timeout)
    except asyncio.TimeoutError:
        raise RuntimeError("no answer in time") from None
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        await proc.wait()


class Stalled(asyncio.TimeoutError):
    """The CLI stopped printing anything: wedged, not slow."""


async def _reap(proc: asyncio.subprocess.Process, secs: float = 10) -> None:
    """Wait for a killed CLI. wait() also waits for its pipes to close, which a process the agent detached into
    another session can hold open for ever: then drop the pipes instead of hanging the run."""
    try:
        await asyncio.wait_for(proc.wait(), secs)
    except asyncio.TimeoutError:
        proc._transport.close()  # type: ignore[attr-defined]


async def stream_lines(cmd: list[str], cwd: str, timeout: float, env: Optional[dict] = None,
                       stall: float = 0) -> AsyncIterator[str]:
    """Run a CLI and yield stdout lines; stderr tail is raised on non-zero exit."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd or None, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=child_env(env), limit=16 * 1024 * 1024,
        start_new_session=True,  # own process group, so kill reaches the CLI's shells and tests too
    )
    err_chunks: list[bytes] = []

    async def drain_err() -> None:
        assert proc.stderr
        while chunk := await proc.stderr.read(8192):
            err_chunks.append(chunk)
            if len(err_chunks) > 64:
                err_chunks.pop(0)

    err_task = asyncio.create_task(drain_err())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        assert proc.stdout
        while True:
            left = deadline - loop.time()
            if left <= 0:
                raise asyncio.TimeoutError()
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=min(left, stall) if stall else left)
            except asyncio.TimeoutError:
                if stall and stall < left:
                    raise Stalled() from None
                raise
            if not line:
                break
            yield line.decode(errors="replace").rstrip("\n")
        await _reap(proc, 30)
        try:
            await asyncio.wait_for(asyncio.shield(err_task), timeout=5)
        except asyncio.TimeoutError:
            pass  # a grandchild still holds stderr open
        if proc.returncode:
            tail = b"".join(err_chunks).decode(errors="replace").strip()[-600:]
            raise RuntimeError(f"exit {proc.returncode}: {tail or 'no stderr'}")
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # whole group, also after a normal exit (stray children)
        except (ProcessLookupError, PermissionError):
            pass
        await _reap(proc)
        err_task.cancel()


def parse_json_line(line: str) -> Optional[dict]:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def clip(v: Any, n: int = 2000) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + f"… [{len(s) - n} more chars]"


def short_tool(name: str, args: Any) -> str:
    """One-line progress text for a tool call — never the full payload."""
    if isinstance(args, dict):
        for key in ("command", "url", "query", "file_path", "path", "pattern", "description"):
            if args.get(key):
                return f"{name}: {str(args[key])[:120]}"
    return name
