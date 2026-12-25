"""OpenAI Codex CLI (`codex exec`) — uses the ChatGPT subscription login. Also found inside ChatGPT.app."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from server import config

from .base import Provider, ProgressCb, RunResult, RunSpec, clip, find_binary, parse_json_line, stream_lines

TOOL_ITEMS = {"command_execution": "Bash", "web_search": "WebSearch", "file_change": "Edit", "mcp_tool_call": "MCP"}

APP_PATHS = [
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    "/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex",
    "~/.local/bin/codex",
]


class CodexCLI(Provider):
    name = "codex"
    label = "OpenAI Codex"
    modes = ("none", "research", "agent")
    resumable = True

    def binary(self) -> str:
        return find_binary(config.CODEX_CLI, ["codex"], APP_PATHS)

    def available(self) -> tuple[bool, str]:
        b = self.binary()
        if not b:
            return False, "install Codex CLI (npm i -g @openai/codex) or the ChatGPT desktop app"
        if not (config.CODEX_HOME / "auth.json").exists():
            return False, f"run `{b} login`"
        return True, b

    def command(self, spec: RunSpec) -> list[str]:
        cmd = [self.binary(), "exec"]
        if spec.resume:
            cmd.append("resume")
        cmd += ["--json", "--skip-git-repo-check"]
        if spec.tools in ("research", "agent"):
            cmd += ["-c", 'web_search="live"']  # `--search` is a TUI-only flag
        if not spec.resume:
            write = spec.tools == "agent" and spec.access != "plan"
            cmd += ["-s", "danger-full-access" if write and spec.access == "full" else "workspace-write" if write else "read-only"]
            if write:  # unattended: never stop for an approval nobody can give
                cmd += ["-c", 'approval_policy="never"', "-c", "sandbox_workspace_write.network_access=true",
                        "-c", f"sandbox_workspace_write.writable_roots={json.dumps([*spec.dirs, '/tmp', str(Path.home())])}"]
            if spec.cwd:
                cmd += ["-C", spec.cwd]
            if not spec.persist:
                cmd.append("--ephemeral")
        if spec.model:
            cmd += ["-m", spec.model]
        prompt = f"{spec.system}\n\n{spec.prompt}" if spec.system else spec.prompt
        if spec.resume:
            cmd.append(spec.resume)
        return cmd + ["--", prompt]

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        res = RunResult(model=spec.model or "codex-default")
        lines = stream_lines(self.command(spec), spec.cwd, spec.timeout, stall=spec.stall)
        try:
            await self._read(lines, res, progress)
        finally:
            await lines.aclose()
        return res

    async def _read(self, lines: Any, res: RunResult, progress: Optional[ProgressCb]) -> None:
        started: dict = {}
        async for line in lines:
            ev = parse_json_line(line)
            if not ev:
                continue
            t = ev.get("type")
            if t == "thread.started":
                res.session_id = ev.get("thread_id", "")
                if progress and res.session_id:
                    await progress({"t": "session", "id": res.session_id})
            elif t in ("item.completed", "item.started"):
                item = ev.get("item") or {}
                it = item.get("type")
                if it == "agent_message" and t == "item.completed":
                    res.text = item.get("text") or res.text
                    if progress:
                        await progress({"t": "text", "text": clip(res.text, 8000)})
                elif progress and it in TOOL_ITEMS:
                    if t == "item.started" or not started.get(item.get("id")):
                        started[item.get("id")] = True
                        detail = item.get("command") or item.get("query") or it
                        await progress(f"{it}: {str(detail)[:120]}")
                        inp = {k: item[k] for k in ("command", "query", "changes", "server", "tool", "arguments") if item.get(k)}
                        await progress({"t": "tool", "id": item.get("id", ""), "name": TOOL_ITEMS[it], "input": clip(inp)})
                    if t == "item.completed":
                        out = item.get("aggregated_output") or item.get("result") or item.get("error") or ""
                        await progress({"t": "result", "id": item.get("id", ""), "out": clip(out),
                                        "err": item.get("status") == "failed" or bool(item.get("exit_code"))})
            elif t == "turn.completed":
                u = ev.get("usage") or {}
                res.tokens_in += int(u.get("input_tokens", 0))
                res.tokens_out += int(u.get("output_tokens", 0)) + int(u.get("reasoning_output_tokens", 0))
                break  # don't wait for EOF: a background process the agent started can hold stdout open
            elif t in ("turn.failed", "error"):
                res.error = str((ev.get("error") or {}).get("message") or ev.get("message") or "codex error")[:400]
