"""Claude Code CLI (`claude -p`). Uses the operator's subscription login or ANTHROPIC_API_KEY.

Internal calls (planning, routing, voice) replace Claude Code's system prompt and disable tools,
so they cost ~1k tokens instead of ~15k. Operator tasks get the full harness by default: the
same Claude Code you run yourself, with your MCP servers, skills, plugins, CLAUDE.md, hooks and
every tool, minus prompts (nobody is there to answer them) and minus destructive shell patterns,
which stay denied outright. Settings → Executors → Claude Code → Access "lean" restores the
token-saving modes for tasks too.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Optional

from server import config, mcp_oauth, plan_usage, settings_store

from .base import Provider, ProgressCb, RunResult, RunSpec, find_binary, parse_json_line, short_tool, stream_lines

DENY: list[str] = []  # the operator chose no blocked commands (sudo, rm -rf, force-push all run); add `Bash(...)` patterns to restrict
RESEARCH_TOOLS = ["WebSearch", "WebFetch", "Read", "Glob", "Grep"]
AGENT_TOOLS = ["Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "Bash", "TodoWrite", "WebSearch", "WebFetch", "Task"]
# Headless: desk asks the operator itself (the QUESTION: contract), so the interactive question tool stays off.
HEADLESS_DENY = ["AskUserQuestion"]
LIST_RE = re.compile(r"^(.+?): (.+) - (\S)\s+(.+)$")


def mcp_rules() -> list[str]:
    """Permission rules for the MCP servers the operator enabled (lean mode). Everything else stays off:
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


def access() -> str:
    return "lean" if (settings_store.get().get("claude") or {}).get("access") == "lean" else "full"


def can_bypass() -> bool:
    """Claude Code refuses to skip permission checks as root outside a sandbox."""
    return os.name != "posix" or os.geteuid() != 0 or bool(os.environ.get("IS_SANDBOX"))


class ClaudeCLI(Provider):
    name = "claude"
    label = "Claude Code"
    modes = ("none", "research", "agent")
    resumable = True

    def binary(self) -> str:
        return find_binary(config.CLAUDE_CLI, ["claude"], ["~/.local/bin/claude", "~/.claude/local/claude"])

    def available(self) -> tuple[bool, str]:
        b = self.binary()
        if not b:
            return False, "install Claude Code: npm i -g @anthropic-ai/claude-code"
        if access() == "lean":
            return True, f"{b} · lean access"
        if not can_bypass():
            return True, f"{b} · full access, but running as root: tools outside the core set need a normal user"
        return True, f"{b} · full Claude Code access"

    def command(self, spec: RunSpec, mcp_config: str = "") -> list[str]:
        if spec.cloud:
            return [self.binary(), "-p", "--output-format", "stream-json", "--verbose", "--cloud", spec.cloud, "--", spec.prompt]
        if spec.task and access() == "full":
            return self._full(spec, mcp_config)
        cmd = [self.binary(), "-p", "--output-format", "stream-json", "--verbose", "--max-turns", str(spec.max_turns or 200)]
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
            cmd += ["--allowedTools", *AGENT_TOOLS, *mcp,
                    "--permission-mode", "acceptEdits", "--setting-sources", "project,local"]
            for d in spec.dirs:
                cmd += ["--add-dir", d]
            if spec.system:
                cmd += ["--append-system-prompt", spec.system]
        if spec.resume:
            cmd += ["--resume", spec.resume]
        # "--" so a prompt starting with "-" is never parsed as a flag.
        return cmd + ["--", spec.prompt]

    def _full(self, spec: RunSpec, mcp_config: str = "") -> list[str]:
        """Everything `claude` has in a terminal: default system prompt, all setting sources (user
        settings, CLAUDE.md, skills, plugins, hooks), your MCP servers and every tool, unattended."""
        cmd = [self.binary(), "-p", "--output-format", "stream-json", "--verbose"]
        if spec.max_turns:
            cmd += ["--max-turns", str(spec.max_turns)]
        if spec.model:
            cmd += ["--model", spec.model]
        if can_bypass():
            cmd += ["--permission-mode", "bypassPermissions"]
        else:  # root: Claude Code won't bypass, so pre-approve the core tools instead
            cmd += ["--permission-mode", "acceptEdits", "--allowedTools", *AGENT_TOOLS, "NotebookEdit", "Skill", "BashOutput", "KillShell"]
        cmd += ["--disallowedTools", *DENY, *HEADLESS_DENY]
        # If the operator turned on Claude Code's sandbox, it only lets Bash write in the working folder. Desk
        # work also needs the operator's projects, home (~/.dotnet, caches, toolchains) and /tmp (build tools such as Godot's web export hardcode it).
        # These add to the operator's own sandbox lists; nothing they set is removed.
        for d in spec.dirs:
            cmd += ["--add-dir", d]
        if os.name == "posix":
            cmd += ["--settings", json.dumps({"sandbox": {"filesystem": {"allowWrite": ["/tmp", str(Path.home())]}}})]
        if spec.mcp_config or mcp_config:
            cmd += ["--mcp-config", *filter(None, [spec.mcp_config, mcp_config])]
        if spec.system:
            cmd += ["--append-system-prompt", spec.system]
        if spec.resume:
            cmd += ["--resume", spec.resume]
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
                if t == "rate_limit_event":
                    plan_usage.record(ev)
                    continue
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
        except RuntimeError as exc:
            # claude reports its real failure as a stream-json result on stdout, then exits 1 with empty stderr
            if not (res.error or texts):
                raise
            res.error = res.error or f"{exc}: {texts[-1][:300]}"
        finally:
            if cfg:
                os.unlink(cfg)
        if not res.text:
            res.text = texts[-1] if texts else ""
        return res
