"""Coding worker: Claude Agent SDK, isolated workdir, human gate on destructive calls.

Only a short outcome (+ a file list) leaves this module.
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from loguru import logger

from server import config

DESTRUCTIVE = re.compile(
    r"(^|\s|;|&|\|)("
    r"rm\s+-[a-z]*[rf]|rm\s+/|rmdir\s+/|mkfs|dd\s+.*of=|shred|truncate\s+-s|"
    r"git\s+push\s+.*(--force|-f\b)|git\s+reset\s+--hard|git\s+clean\s+-[a-z]*f|"
    r"sudo\b|systemctl\b|service\s+\w+\s+(stop|restart)|shutdown|reboot|poweroff|"
    r"docker\s+(rm|rmi|system\s+prune)|kill\s+-9|pkill|"
    r"curl[^|]*\|\s*(ba)?sh|wget[^|]*\|\s*(ba)?sh|chmod\s+-R\s+777|"
    r"apt(-get)?\s+(install|remove|purge)|pip\s+install|npm\s+install\s+-g"
    r")",
    re.IGNORECASE,
)

SYSTEM_PROMPT = """You are the coding worker of a private desk agent.
Rules:
- Work only inside the current working directory.
- Be decisive; do not ask for confirmation on ordinary edits or test runs.
- Before a destructive or outward-facing action (deleting files, force-push, sudo,
  installing system packages, anything touching data outside the workdir) call the
  `ask_human` tool and wait. Never assume approval.
- Run the tests/command that proves the change works when a cheap one exists.
- Finish with: DONE: one paragraph (max 90 words) of what changed and how it was verified,
  then a line `FILES:` with the changed paths.
"""


def _workdir(task_id: str) -> Path:
    d = Path(config.WORKDIR_ROOT) / task_id
    d.mkdir(parents=True, exist_ok=True)
    if not (d / ".git").exists():
        try:
            subprocess.run(["git", "init", "-q"], cwd=d, check=False, timeout=30)
            subprocess.run(["git", "config", "user.email", "desk@local"], cwd=d, check=False, timeout=10)
            subprocess.run(["git", "config", "user.name", "desk-agent"], cwd=d, check=False, timeout=10)
        except Exception:
            logger.warning("git init failed in workdir")
    return d


def _summarise(text: str, limit: int = 900) -> str:
    text = (text or "").strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:limit]


async def run(ctx: Any) -> dict[str, Any]:
    from claude_agent_sdk import (
        ClaudeAgentOptions,
        ClaudeSDKClient,
        HookMatcher,
        create_sdk_mcp_server,
        tool,
    )

    workdir = _workdir(ctx.task_id)
    await ctx.progress("starting coding worker")

    @tool("ask_human", "Ask the operator a question or request approval before a risky action.",
          {"question": str, "kind": str})
    async def ask_human_tool(args: dict[str, Any]) -> dict[str, Any]:
        question = str(args.get("question", "")).strip()[:400]
        kind = str(args.get("kind", "question")).strip() or "question"
        reply = await ctx.ask_human(question, kind="approval" if kind == "approval" else "question")
        return {"content": [{"type": "text", "text": f"Human replied: {reply or '(no reply)'}"}]}

    desk_server = create_sdk_mcp_server(name="desk", version="1.0.0", tools=[ask_human_tool])

    async def pre_tool_use(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        if input_data.get("tool_name") != "Bash":
            return {"continue": True}
        cmd = str((input_data.get("tool_input") or {}).get("command", ""))
        if not DESTRUCTIVE.search(cmd):
            return {"continue": True}
        reply = await ctx.ask_human(
            f"Claude wants to run: {cmd[:220]} — allow?", kind="approval"
        )
        allowed = reply.strip().lower().startswith(("y", "ok", "yes", "allow", "go", "sure", "approve"))
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if allowed else "deny",
                "permissionDecisionReason": "operator allowed" if allowed else f"operator denied: {reply[:200]}",
            }
        }

    options = ClaudeAgentOptions(
        cwd=str(workdir),
        model=config.CODE_MODEL,
        system_prompt=SYSTEM_PROMPT,
        permission_mode="acceptEdits",
        max_turns=config.CODE_MAX_TURNS,
        allowed_tools=["Read", "Write", "Edit", "Glob", "Grep", "Bash", "TodoWrite", "mcp__desk__ask_human"],
        mcp_servers={"desk": desk_server},
        hooks={"PreToolUse": [HookMatcher(matcher="Bash", hooks=[pre_tool_use])]},
        cli_path=config.CLAUDE_CLI_PATH,
        add_dirs=[config.CLAUDE_PROJECTS_DIR],
        setting_sources=[],
        env={k: v for k, v in {
            "ANTHROPIC_API_KEY": config.ANTHROPIC_API_KEY or None,
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": os.environ.get("HOME", "/home/claude"),
        }.items() if v},
    )

    texts: list[str] = []
    result_text = ""
    cost = 0.0
    turns = 0

    await ctx.progress("claude is working")
    async with ClaudeSDKClient(options=options) as client:
        await client.query(
            f"Objective: {ctx.goal}\n\nWorking directory: {workdir}\n"
            "If anything is genuinely ambiguous, ask via ask_human instead of guessing."
        )
        async for message in client.receive_response():
            if ctx.cancelled:
                raise asyncio.CancelledError()
            name = type(message).__name__
            if name == "AssistantMessage":
                for block in getattr(message, "content", []) or []:
                    t = getattr(block, "text", None)
                    if t:
                        texts.append(t)
            elif name == "ResultMessage":
                result_text = getattr(message, "result", "") or ""
                cost = float(getattr(message, "total_cost_usd", 0.0) or 0.0)
                turns = int(getattr(message, "num_turns", 0) or 0)

    changed: list[str] = []
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain"], cwd=workdir, capture_output=True, text=True, timeout=30
        ).stdout
        changed = [ln[3:].strip() for ln in out.splitlines() if ln.strip()][:20]
    except Exception:
        pass

    combined = result_text or "\n".join(texts)
    if "DONE:" in combined:
        combined = combined.split("DONE:", 1)[1]
    summary = _summarise(combined) or "completed"
    await ctx.progress("coding finished")

    return {
        "summary": summary,
        "meta": {"files": changed, "turns": turns, "cost_usd": round(cost, 4), "workdir": str(workdir)},
    }
