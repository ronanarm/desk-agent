"""Claude Code CLI (`claude -p`). Uses the operator's subscription login or ANTHROPIC_API_KEY.

Internal calls (planning, routing, voice) replace Claude Code's system prompt and disable tools,
so they cost ~1k tokens instead of ~15k. Operator tasks get the full harness by default: the
same Claude Code you run yourself, with your MCP servers, skills, plugins, CLAUDE.md, hooks and
every tool, minus prompts (nobody is there to answer them). The guard (server/ext/guard.py, a PreToolUse
hook) blocks the few dangerous actions: sudo, rm -rf outside the working folder, force-push, curl | sh. Settings → Executors → Claude Code → Access "lean" restores the
token-saving modes for tasks too.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Optional

from server import accounts, config, mcp_oauth, plan_usage, settings_store
from server.ext import guard

from .base import Provider, ProgressCb, RunResult, RunSpec, clip, converse, find_binary, parse_json_line, short_tool, stream_lines

DENY: list[str] = []  # static `Bash(...)` deny patterns; the dangerous-command policy lives in the guard hook (settings → guard)
RESEARCH_TOOLS = ["WebSearch", "WebFetch", "Read", "Glob", "Grep"]
AGENT_TOOLS = ["Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "Bash", "TodoWrite", "WebSearch", "WebFetch", "Task"]
# Headless: desk asks the operator itself (the QUESTION: contract), so the interactive question tool stays off.
HEADLESS_DENY = ["AskUserQuestion"]
STATUS = {"pending": "pending", "in_progress": "in_progress", "completed": "completed"}


def plan_step(name: str, args: dict, tasks: dict[str, dict]) -> dict | None:
    """The agent's task list after a TodoWrite / TaskCreate / TaskUpdate call (Claude numbers created tasks 1, 2, …)."""
    if name == "TodoWrite":
        items = [{"content": str(t.get("content", ""))[:120], "status": STATUS.get(t.get("status"), "pending")}
                 for t in args.get("todos") or [] if isinstance(t, dict)]
        return {"t": "plan", "items": items}
    if name == "TaskCreate":
        tasks[str(len(tasks) + 1)] = {"content": str(args.get("subject") or args.get("description") or "")[:120], "status": "pending"}
    elif name == "TaskUpdate" and (t := tasks.get(str(args.get("taskId", "")))):
        if args.get("status") == "deleted":
            tasks.pop(str(args["taskId"]))
        else:
            t["status"] = STATUS.get(args.get("status"), t["status"])
            t["content"] = str(args.get("subject") or t["content"])[:120]
    else:
        return None
    return {"t": "plan", "items": [dict(t) for t in tasks.values()]}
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


def managed_mcp(spec: RunSpec) -> bool:
    """Whether the run gets desk's own MCP servers (Settings → MCP servers). A full-access task has every tool
    whatever its kind, so a quick "ask" task needs them as much as a code task does."""
    return not spec.cloud and (spec.tools != "none" or (spec.task and access() == "full"))


def resume_args(spec: RunSpec) -> list[str]:
    return ["--resume", spec.resume, *(["--fork-session"] if spec.fork else [])] if spec.resume else []


class ClaudeCLI(Provider):
    name = "claude"
    label = "Claude Code"
    modes = ("none", "research", "agent")
    resumable = True
    lists_models = True

    def __init__(self, name: str = "claude"):
        self.name = name  # `claude:<id>` is another account with its own config folder

    def key(self) -> str:
        """The API key the main executor bills to, if it uses one. Added accounts always use their own login."""
        if self.name != "claude":
            return ""
        if not config.ANTHROPIC_API_KEY and (settings_store.get().get("claude") or {}).get("mode") == "api":
            return settings_store.get_secret("claude", "primary", "api_key") or ""
        return config.ANTHROPIC_API_KEY

    def env(self) -> dict:
        key = self.key()
        return {**accounts.env(self.name), **({"ANTHROPIC_API_KEY": key} if key else {})}

    async def list_models(self) -> dict:
        """Claude Code's own model menu, from its start-up handshake: no prompt is sent, so it costs nothing."""
        got: dict = {}

        def answer(ev: dict) -> bool:
            if ev.get("type") != "control_response":
                return False
            r = ev.get("response") or {}
            if r.get("subtype") == "error":
                raise RuntimeError(r.get("error") or "Claude Code refused to list models")
            got.update(r.get("response") or {})
            return True

        await converse([self.binary(), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                        "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence"],
                       [{"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}}], answer, self.env())
        acc = got.get("account") or {}
        return {"models": [{"id": m["value"], "label": m.get("displayName") or m["value"], "desc": m.get("description") or ""}
                           for m in got.get("models") or [] if m.get("value") and m["value"] != "default"],
                "email": acc.get("email") or "", "plan": acc.get("subscriptionType") or "", "org": acc.get("organization") or ""}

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
            cmd += ["--allowedTools", *AGENT_TOOLS, *mcp, "--permission-mode", "plan" if spec.access == "plan" else "acceptEdits",
                    "--setting-sources", "project,local"]
            for d in spec.dirs:
                cmd += ["--add-dir", d]
            if hooks := guard.hook_settings():
                cmd += ["--settings", json.dumps(hooks)]
            if spec.system:
                cmd += ["--append-system-prompt", spec.system]
        cmd += resume_args(spec)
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
        if spec.access == "plan":  # read-only: it researches and proposes, nothing is changed
            cmd += ["--permission-mode", "plan"]
        elif can_bypass() and spec.access != "edit":
            cmd += ["--permission-mode", "bypassPermissions"]
        else:  # edit access, or root (Claude Code won't bypass there): pre-approve the core tools instead
            cmd += ["--permission-mode", "acceptEdits", "--allowedTools", *AGENT_TOOLS, "NotebookEdit", "Skill", "BashOutput", "KillShell"]
        cmd += ["--disallowedTools", *DENY, *HEADLESS_DENY]
        # If the operator turned on Claude Code's sandbox, it only lets Bash write in the working folder. Desk
        # work also needs the operator's projects, home (~/.dotnet, caches, toolchains) and /tmp (build tools such as Godot's web export hardcode it).
        # These add to the operator's own sandbox lists; nothing they set is removed.
        for d in spec.dirs:
            cmd += ["--add-dir", d]
        settings = guard.hook_settings()
        if os.name == "posix":
            settings["sandbox"] = {"filesystem": {"allowWrite": ["/tmp", str(Path.home())]}}
        if settings:
            cmd += ["--settings", json.dumps(settings)]
        if spec.mcp_config or mcp_config:
            cmd += ["--mcp-config", *filter(None, [spec.mcp_config, mcp_config])]
        if spec.system:
            cmd += ["--append-system-prompt", spec.system]
        return cmd + resume_args(spec) + ["--", spec.prompt]

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        accounts.prepare(self.name)
        env = self.env()
        env["MCP_TOOL_TIMEOUT"] = os.environ.get("MCP_TOOL_TIMEOUT", "900000")  # ask_user waits up to 10 min for the operator
        res = RunResult(model=spec.model)
        texts: list[str] = []
        todo: dict[str, dict] = {}
        cfg = await mcp_oauth.config_file() if managed_mcp(spec) else None
        lines = stream_lines(self.command(spec, cfg or ""), spec.cwd, spec.timeout, env, spec.stall)
        try:
            async for line in lines:
                ev = parse_json_line(line)
                if not ev:
                    if line.strip():
                        texts.append(line)
                    continue
                t = ev.get("type")
                if t == "rate_limit_event":
                    plan_usage.record(ev, name=self.name)  # the plan guard follows the main account only
                    continue
                if t == "system" and ev.get("session_id"):
                    if progress and ev["session_id"] != res.session_id:
                        await progress({"t": "session", "id": ev["session_id"]})
                    res.session_id = ev["session_id"]
                    res.model = ev.get("model") or res.model
                elif t == "assistant":
                    for block in (ev.get("message") or {}).get("content") or []:
                        if block.get("type") == "text" and block.get("text"):
                            texts.append(block["text"])
                            if progress:
                                await progress({"t": "text", "text": clip(block["text"], 8000)})
                        elif block.get("type") == "tool_use" and progress:
                            await progress(short_tool(block.get("name", "tool"), block.get("input")))
                            await progress({"t": "tool", "id": block.get("id", ""), "name": block.get("name", "tool"),
                                            "input": clip(block.get("input") or {})})
                            if (plan := plan_step(block.get("name", ""), block.get("input") or {}, todo)):
                                await progress(plan)
                elif t == "user" and progress:
                    for block in (ev.get("message") or {}).get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "tool_result":
                            out = block.get("content")
                            if isinstance(out, list):
                                out = "\n".join(x.get("text", "") for x in out if isinstance(x, dict))
                            await progress({"t": "result", "id": block.get("tool_use_id", ""), "out": clip(out or ""),
                                            "err": bool(block.get("is_error"))})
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
                    # the run is over: don't wait for EOF, which a background process the agent started (dev server,
                    # watcher) can hold off until the timeout, leaving the turn "running" after its final reply
                    break
        except RuntimeError as exc:
            # claude reports its real failure as a stream-json result on stdout, then exits 1 with empty stderr
            if not (res.error or texts):
                raise
            res.error = res.error or f"{exc}: {texts[-1][:300]}"
        finally:
            await lines.aclose()
            if cfg:
                os.unlink(cfg)
        if not res.text:
            res.text = texts[-1] if texts else ""
        return res
