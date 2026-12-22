"""MCP server (JSON-RPC 2.0 over Streamable HTTP at /mcp, or stdio via `desk-agent mcp`).

Lets Claude Code, Claude Desktop and any other MCP client hand work to desk and check on it.
"""
from __future__ import annotations

import json
from typing import Any

from server.tools import devices

PROTOCOL = "2025-03-26"
SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")

TOOLS = [
    {"name": "delegate", "description": "Hand work to desk, which runs it on the right executor and model in the background. "
     "Use mode 'goal' for long, multi-step objectives that may take hours; 'task' for a single job; 'ask' for a quick question. "
     "Returns an id to check with `status`.",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string", "description": "What to do, with all the context needed"},
         "mode": {"type": "string", "enum": ["auto", "ask", "task", "goal"], "default": "auto"},
         "cwd": {"type": "string", "description": "Project folder for code work"}}}},
    {"name": "status", "description": "State and result of a task or goal by id; without an id, a summary of what desk is doing.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}}},
    {"name": "needs_you", "description": "Tasks and goals that are paused waiting for a human answer or approval.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "answer", "description": "Answer a question (or reply 'approve' / 'reject') for a waiting task or blocked goal.",
     "inputSchema": {"type": "object", "required": ["id", "text"], "properties": {"id": {"type": "string"}, "text": {"type": "string"}}}},
    {"name": "follow_up", "description": "Continue a finished task's conversation in the same executor session, like replying in a chat. "
     "Returns the id of the new turn to check with `status`.",
     "inputSchema": {"type": "object", "required": ["id", "text"], "properties": {"id": {"type": "string", "description": "A completed task id"},
                                                                                  "text": {"type": "string"}}}},
    {"name": "cancel", "description": "Stop a queued or running task, or cancel a goal.",
     "inputSchema": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}},
    {"name": "manage_goal", "description": "Control a goal: resume it (also reopens a finished goal), pause it, run its next director step now, "
     "or raise its budget (max_usd) or task limit (max_tasks). Use it when the operator asks to continue, restart or give a goal more budget.",
     "inputSchema": {"type": "object", "required": ["id", "action"], "properties": {
         "id": {"type": "string"}, "action": {"type": "string", "enum": ["resume", "pause", "step", "set_budget"]},
         "max_usd": {"type": "number"}, "max_tasks": {"type": "integer"}}}},
    {"name": "start_goal", "description": "Start a goal: a long, multi-step objective the desk director works through unattended, "
     "task by task, until done or out of budget. Use it when the operator asks you to set up, create or start a goal. Write the "
     "objective so it stands alone: what done looks like, the source files and branch, and how to verify.",
     "inputSchema": {"type": "object", "required": ["objective"], "properties": {
         "objective": {"type": "string"}, "cwd": {"type": "string", "description": "Project folder the goal works in"}}}},
    {"name": "ask_user", "description": "Ask the operator a question and wait for the answer, like AskUserQuestion in the Claude app: "
     "desk shows it in the chat with a button per option (they can also type their own answer). Use it only when you are blocked "
     "on a decision that is genuinely theirs, not for choices with a sensible default. Put your recommendation first and mark it "
     "'(Recommended)'. Returns their answer; if they don't answer within a few minutes it says so, and you end your turn as told.",
     "inputSchema": {"type": "object", "required": ["question"], "properties": {
         "question": {"type": "string", "description": "One complete question that stands on its own"},
         "options": {"type": "array", "items": {"type": "string"}, "maxItems": 4, "description": "2-4 short answers (1-5 words each)"}}}},
    {"name": "update_plan", "description": "Keep the task list desk pins under your message, like the Claude app's task list: the "
     "operator follows your progress on it instead of reading every step. For any request with more than one step, send the whole "
     "plan first (short imperative items, the first in_progress, the rest pending), then `advance: true` as each step finishes "
     "(completes the current step and starts the next). Send `items` again whenever the plan changes. "
     "List only your own work, never a step that waits on the operator.",
     "inputSchema": {"type": "object", "properties": {
         "items": {"type": "array", "maxItems": 12, "items": {"type": "object", "required": ["content", "status"], "properties": {
             "content": {"type": "string"}, "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}}}},
         "advance": {"type": "boolean"}}}},
    {"name": "show_file", "description": "Put files in front of the operator as artifact cards in the chat, right now, like SendUserFile "
     "in the Claude app: HTML pages run interactively, images, markdown, PDFs and videos render. Use it for deliverables as soon as "
     "they're ready (a report, a built page, a screenshot that proves a fix), not for scratch files. Paths must be inside your "
     "working folder.",
     "inputSchema": {"type": "object", "required": ["paths"], "properties": {
         "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "description": "Relative to the working folder, or absolute inside it"},
         "caption": {"type": "string", "description": "Why to look, under 12 words"}}}},
    {"name": "recent", "description": "The latest finished results (title, status, short summary), newest first.",
     "inputSchema": {"type": "object", "properties": {"limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 50}}}},
]


READ_ONLY = ("status", "needs_you", "recent", "manage_goal")
AGENT_ONLY = ("start_goal",)  # desk's own runs, when the operator asks them to set up a goal
TASK_ONLY = ("ask_user", "show_file", "update_plan")  # a run's link to its own chat: only on its task-scoped connection
SCOPES = ("read", "agent")  # read: desk status only; agent (desk's own runs): status plus the device tools


def tools(scope: str = "", task: str = "") -> list[dict]:
    allowed = [*devices.TOOLS] if scope != "read" else []
    allowed = [t for t in allowed if t["name"] in devices.enabled()]
    agent = scope == "agent"
    return [t for t in TOOLS if (not scope and t["name"] not in TASK_ONLY) or t["name"] in READ_ONLY
            or agent and t["name"] in AGENT_ONLY or agent and task and t["name"] in TASK_ONLY] + allowed


def _text(s: str, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": s}], "isError": error}


async def _call(name: str, a: dict, api: Any) -> dict:
    db = api.db
    if name == "delegate":
        r = await api.command(str(a.get("text", "")), str(a.get("mode", "auto")), str(a.get("cwd", "")))
        item = r.get("goal") or r["task"]
        return _text(f"Started {r['type']} {item['id']}: {item.get('title') or item.get('objective', '')[:100]}. Check it with status.")
    if name == "ask_user":
        opts = [str(o).strip()[:80] for o in a.get("options") or [] if str(o).strip()][:4]
        return _text(await api.orch.ask_from_tool(api.task_id, str(a.get("question", "")).strip(), opts))
    if name == "update_plan":
        items = await api.orch.set_plan(api.task_id, a.get("items"), bool(a.get("advance")))
        return _text(f"Task list: {sum(i['status'] == 'completed' for i in items)} of {len(items)} done." if items else "No task list yet; send items.")
    if name == "show_file":
        paths = a.get("paths") or []
        shown = await api.orch.show_files(api.task_id, [str(x) for x in (paths if isinstance(paths, list) else [paths])], str(a.get("caption", "")))
        return _text("Shown in the chat: " + ", ".join(shown) if shown else "None of those files are inside your working folder.", not shown)
    if name == "start_goal":
        r = await api.command(str(a.get("objective", "")), "goal", str(a.get("cwd", "")))
        g = r["goal"]
        return _text(f"Started goal {g['id']}: {g['title']}" + (f" in {g['workspace']}" if g.get("workspace") else "")
                     + f", budget ${g['max_usd']:.2f}. Tell the operator it's running; check it with status.")
    if name == "status":
        ident = str(a.get("id", ""))
        if ident:
            if t := await db.get_task(ident):
                return _text(json.dumps({"type": "task", "id": t["id"], "status": t["status"], "title": t["title"], "summary": t["summary"],
                                         "question": t["question"], "result": (t["result"] or "")[:4000]}))
            if g := await db.get_goal(ident):
                tasks = await db.list_tasks(12, goal_id=g["id"], light=True)
                return _text(json.dumps({"type": "goal", "id": g["id"], "status": g["status"], "title": g["title"], "objective": g["objective"][:1000],
                                         "workspace": g["workspace"], "question": g["question"], "steps": g["steps"],
                                         "spent_usd": round(g["spent_usd"], 2), "max_usd": g["max_usd"],
                                         "last_thought": (g["meta"] or {}).get("last_thought", ""), "notes": g["notes"][:2000],
                                         "report": g["report"][:4000],
                                         "tasks": [{"id": t["id"], "status": t["status"], "title": t["title"], "summary": (t["summary"] or "")[:300]} for t in tasks]}))
            return _text(f"No task or goal {ident}", True)
        goals = [g for g in await db.list_goals() if g["status"] in ("active", "blocked", "paused")]
        tasks = await db.tasks_with_status("queued", "running", "waiting_for_human")
        return _text(json.dumps({"goals": [{"id": g["id"], "title": g["title"], "status": g["status"]} for g in goals],
                                 "tasks": [{"id": t["id"], "title": t["title"], "status": t["status"]} for t in tasks]}))
    if name == "needs_you":
        items = [{"type": "task", "id": t["id"], "question": t["question"], "approval": (t["meta"] or {}).get("question_kind") == "approval"}
                 for t in await db.tasks_with_status("waiting_for_human")]
        items += [{"type": "goal", "id": g["id"], "question": g["question"]} for g in await db.list_goals()
                  if g["status"] in ("blocked", "paused") and g["question"]]
        return _text(json.dumps(items) if items else "Nothing is waiting on you.")
    if name == "answer":
        ident, reply = str(a.get("id", "")), str(a.get("text", "")).strip()
        if not reply:
            return _text("empty answer", True)
        try:
            if await db.get_task(ident):
                await api.orch.answer(ident, reply)
            elif await db.get_goal(ident):
                await api.director.answer(ident, reply)
            else:
                return _text(f"No task or goal {ident}", True)
        except KeyError as exc:
            return _text(str(exc), True)
        return _text("Sent.")
    if name == "follow_up":
        ident, text = str(a.get("id", "")), str(a.get("text", "")).strip()
        t = await db.get_task(ident)
        if not t:
            return _text(f"No task {ident}", True)
        if not text:
            return _text("empty message", True)
        if t["status"] != "completed" or not t["session_id"]:
            return _text(f"Task {ident} is {t['status']} and has no session to continue; use delegate instead.", True)
        nt = await api.orch.followup(ident, text)
        return _text(f"Started task {nt['id']}: continuing {t['title'][:80]}. Check it with status.")
    if name == "cancel":
        ident = str(a.get("id", ""))
        if await db.get_task(ident):
            t = await api.orch.cancel(ident)
            return _text(f"Task {ident} is {t['status']}.")
        if await db.get_goal(ident):
            g = await api.director.set_status(ident, "cancelled")
            return _text(f"Goal {ident} is {g['status']}.")
        return _text(f"No task or goal {ident}", True)
    if name == "manage_goal":
        gid, act = str(a.get("id", "")), str(a.get("action", ""))
        if not await db.get_goal(gid):
            return _text(f"No goal {gid}", True)
        if act == "set_budget":
            g = await api.director.update(gid, max_usd=a.get("max_usd"), max_tasks=a.get("max_tasks"))
            return _text(f"Goal {gid} budget is now ${g['max_usd']:.2f}, {g['max_tasks']} tasks (spent ${g['spent_usd']:.2f}). Resume it if it is not active.")
        if act == "step":
            api.director.kick(gid)
            return _text(f"Goal {gid}: running its next step now.")
        if act in ("resume", "pause"):
            g = await api.director.set_status(gid, "active" if act == "resume" else "paused")
            if act == "resume":
                api.director.kick(gid)
            return _text(f"Goal {gid} is {g['status']}.")
        return _text("action must be resume, pause, step or set_budget", True)
    if name == "recent":
        try:
            limit = max(1, min(50, int(a.get("limit", 10))))
        except (TypeError, ValueError):
            limit = 10
        done = [t for t in await db.list_tasks(100, light=True) if t["status"] in ("completed", "failed", "cancelled")][:limit]
        return _text(json.dumps([{"id": t["id"], "title": t["title"], "status": t["status"], "summary": (t["summary"] or "")[:400]}
                                 for t in done]) if done else "Nothing has finished yet.")
    return _text(f"unknown tool {name}", True)


async def handle(msg: dict, api: Any, scope: str = "") -> dict | None:
    """One JSON-RPC message in, one response out (None for notifications)."""
    mid, method = msg.get("id"), msg.get("method", "")
    if mid is None:
        return None
    ok = lambda result: {"jsonrpc": "2.0", "id": mid, "result": result}  # noqa: E731
    if method == "initialize":
        asked = str((msg.get("params") or {}).get("protocolVersion", ""))
        return ok({"protocolVersion": asked if asked in SUPPORTED else PROTOCOL, "capabilities": {"tools": {}}, "serverInfo": {"name": "desk-agent", "version": api.version}})
    if method == "ping":
        return ok({})
    task = getattr(api, "task_id", "")
    if method == "tools/list":
        return ok({"tools": tools(scope, task)})
    if method == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name", "")
        if name not in {t["name"] for t in tools(scope, task)}:
            return ok(_text(f"{name} is not available on this connection", True))
        try:
            if name in devices.NAMES:
                return ok(await devices.call(name, p.get("arguments") or {}, api))
            return ok(await _call(name, p.get("arguments") or {}, api))
        except ValueError as exc:
            return ok(_text(str(exc), True))
        except Exception as exc:  # noqa: BLE001
            return ok(_text(f"{type(exc).__name__}: {exc}", True))
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
