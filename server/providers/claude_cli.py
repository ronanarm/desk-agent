"""Claude Code CLI (`claude -p`). Uses the operator's subscription login or ANTHROPIC_API_KEY.

Plain completions replace Claude Code's system prompt and disable tools, so a planning call
costs ~1k tokens instead of ~15k. Agent runs keep the default prompt (it is what makes
Claude Code good at code) and deny destructive shell patterns outright.
"""
from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Optional

from server import config, mcp_oauth, settings_store

from .base import Provider, ProgressCb, RunResult, RunSpec, find_binary, parse_json_line, short_tool, stream_lines

DENY = [
    "Bash(sudo:*)", "Bash(rm -rf /:*)", "Bash(rm -rf ~:*)", "Bash(git push --force:*)", "Bash(git push -f:*)",
    "Bash(git reset --hard:*)", "Bash(mkfs:*)", "Bash(dd:*)", "Bash(shutdown:*)", "Bash(reboot:*)",
    "Bash(docker system prune:*)", "Bash(curl * | sh:*)", "Bash(curl * | bash:*)",
]
RESEARCH_TOOLS = ["WebSearch", "WebFetch", "Read", "Glob", "Grep"]
AGENT_TOOLS = ["Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "Bash", "TodoWrite", "WebSearch", "WebFetch", "Task"]
LIST_RE = re.compile(r"^(.+?): (.+) - (\S)\s+(.+)$")


def mcp_rules() -> list[str]:
    """Permission rules for the MCP servers the operator enabled. Everything else stays off:
    headless runs can't prompt, so an allowed server's tools run without asking."""
    allow = (settings_store.get().get("mcp") or {}).get("allow") or []
    return ["mcp__" + mcp_oauth.tool_name(n) for n in [*allow, *(s["id"] for s in mcp_oauth.enabled())]]


async def list_servers(binary: str) -> list[dict]:
    """`claude mcp list`: every server Claude Code knows (user, project and claude.ai connectors)."""
    proc = await asyncio.create_subprocess_exec(binary, "mcp", "list", cwd=str(Path.home()),
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 60)
    except asyncio.TimeoutError:
        proc.kill()
        raise
    servers = []
    for line in out.decode(errors="replace").splitlines():
        m = LIST_RE.match(line.strip())
        if m:
            servers.append({"name": m[1], "target": m[2], "ok": m[3] == "✔", "status": m[4]})
    return servers


class ClaudeCLI(Provider):
    name = "claude"
    label = "Claude Code"
    modes = ("none", "research", "agent")
    resumable = True

    def binary(self) -> str:
        return find_binary(config.CLAUDE_CLI, ["claude"], ["~/.local/bin/claude", "~/.claude/local/claude"])

    def available(self) -> tuple[bool, str]:
        b = self.binary()
        return (True, b) if b else (False, "install Claude Code: npm i -g @anthropic-ai/claude-code")

    def command(self, spec: RunSpec, mcp_config: str = "") -> list[str]:
        if spec.cloud:
            return [self.binary(), "-p", "--output-format", "stream-json", "--verbose", "--cloud", spec.cloud, "--", spec.prompt]
        cmd = [self.binary(), "-p", "--output-format", "stream-json", "--verbose", "--max-turns", str(spec.max_turns)]
        mcp = mcp_rules() if spec.tools != "none" else []
        own = bool((settings_store.get().get("mcp") or {}).get("allow")) and spec.tools != "none"  # claude's own servers opted in
        if not own:
            cmd.append("--strict-mcp-config")  # only desk-managed servers (via --mcp-config) unless claude's own are opted in
        if mcp_config and spec.tools != "none":
            cmd += ["--mcp-config", mcp_config]
        if spec.model:
            cmd += ["--model", spec.model]
        if spec.tools == "none":
            cmd += ["--tools", "", "--setting-sources", ""]
            if not spec.persist:
                cmd.append("--no-session-persistence")
            if spec.system:
                cmd += ["--system-prompt", spec.system]
        elif spec.tools == "research":
            cmd += ["--tools", ",".join(RESEARCH_TOOLS), "--allowedTools", *RESEARCH_TOOLS, *mcp,
                    "--setting-sources", "user" if own else "", "--permission-mode", "default"]
            if spec.system:
                cmd += ["--system-prompt", spec.system]
        else:
            cmd += ["--allowedTools", *AGENT_TOOLS, *mcp, "--disallowedTools", *DENY,
                    "--permission-mode", "acceptEdits", "--setting-sources", "project,local"]
            if spec.system:
                cmd += ["--append-system-prompt", spec.system]
        if spec.resume:
            cmd += ["--resume", spec.resume]
        # "--" so a prompt starting with "-" is never parsed as a flag.
        return cmd + ["--", spec.prompt]

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        key = config.ANTHROPIC_API_KEY
        if not key and (settings_store.get().get("claude") or {}).get("mode") == "api":
            key = settings_store.get_secret("claude", "primary", "api_key") or ""
        env = {"ANTHROPIC_API_KEY": key} if key else {}
        res = RunResult(model=spec.model)
        texts: list[str] = []
        cfg = await mcp_oauth.config_file() if spec.tools != "none" and not spec.cloud else None
        try:
            async for line in stream_lines(self.command(spec, cfg or ""), spec.cwd, spec.timeout, env):
                ev = parse_json_line(line)
                if not ev:
                    if line.strip():
                        texts.append(line)
                    continue
                t = ev.get("type")
                if t == "system" and ev.get("session_id"):
                    res.session_id = ev["session_id"]
                    res.model = ev.get("model") or res.model
                elif t == "assistant":
                    for block in (ev.get("message") or {}).get("content") or []:
                        if block.get("type") == "text" and block.get("text"):
                            texts.append(block["text"])
                        elif block.get("type") == "tool_use" and progress:
                            await progress(short_tool(block.get("name", "tool"), block.get("input")))
                elif t == "result":
                    res.session_id = ev.get("session_id") or res.session_id
                    res.cost_usd = float(ev.get("total_cost_usd") or 0)
                    u = ev.get("usage") or {}
                    res.tokens_in = int(u.get("input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0))
                    res.tokens_out = int(u.get("output_tokens", 0))
                    res.meta["turns"] = ev.get("num_turns")
                    usage = ev.get("modelUsage") or {}
                    if usage:  # Claude Code also uses a small model internally (web fetch); report the main one
                        named = [m for m in usage if spec.model and spec.model.lower() in m.lower()]
                        res.model = named[0] if named else max(usage, key=lambda m: usage[m].get("costUSD", 0))
                    if ev.get("is_error") or ev.get("subtype", "success") != "success":
                        res.error = str(ev.get("result") or ev.get("subtype") or "error")[:400]
                    res.text = ev.get("result") or ""
        finally:
            if cfg:
                os.unlink(cfg)
        if not res.text:
            res.text = texts[-1] if texts else ""
        return res
