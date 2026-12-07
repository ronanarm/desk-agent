"""Long-horizon goals. A cheap "director" model plans in short steps, delegates tasks to the
right executor/tier, reads their summaries, and repeats until the goal is met, blocked, or
out of budget. It only ever sees compact summaries + working notes, so a goal that runs all
night costs a few thousand planning tokens per step, not a growing transcript.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from loguru import logger

from . import config, providers, settings_store
from .db import TERMINAL, Database
from .events import EventHub
from .orchestrator import TaskOrchestrator, recall_block

SYSTEM = """You are the DIRECTOR of an autonomous desk agent pursuing a goal for the operator over
hours or days. Each step you see the goal, your working notes, recent task results and memory,
then decide what happens next. You never do the work yourself: you delegate to executors.

Task kinds: ask (quick answer, no tools) · research (web search + reading, cited report) ·
code (agent with shell + files in the workspace) · web (drives a real browser: log in, click, fill forms).
Tiers: fast (simple lookups/extraction) · standard (most work) · deep (hard reasoning, architecture,
tricky code). Pick the cheapest tier that will succeed.

Rules:
- At most {max_parallel} independent tasks per step. Each prompt must be self-contained: executors
  cannot see your notes or other tasks, so include every fact, path and constraint they need.
- Prefer few, broad tasks over many narrow ones (fold verification into the research task itself).
- Never repeat work already done; build on results. Retry a failed task once at most, changed.
- Watch the budget: when results are good enough, or only one or two tasks remain, finish with
  "done" and the best report you can, stating caveats, rather than polishing.
- Mark "done" only when the success criteria are met, with a final_report for the operator.
- Use "blocked" with a question only for what you truly cannot decide (credentials, preferences,
  money, irreversible or outward-facing actions).
- Use "wait" with wait_minutes when time must pass (monitoring, periodic checks, rate limits).
- Recurring objectives ("every morning", "keep", "monitor") are never "done": after each cycle put
  the result in notes (and final_report as the latest digest) and "wait" until the next cycle.
- Keep notes as a compact plan + progress log; drop stale detail.

Respond with JSON only, no prose:
{{"thought":"<=40 words","status":"continue|wait|done|blocked","notes":"<=1200 chars",
"tasks":[{{"title":"short","kind":"ask|research|code|web","tier":"fast|standard|deep","prompt":"...","executor":""}}],
"wait_minutes":0,"question":"","remember":["durable facts worth keeping"],"final_report":""}}"""

ACTIVE = ("queued", "running", "waiting_for_human")


def parse_json(text: str) -> dict:
    """First complete JSON object in a reply (models wrap JSON in prose or fences)."""
    text = text or ""
    i = text.find("{")
    while i != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[i:])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        i = text.find("{", i + 1)
    raise ValueError("no JSON object in director reply")


class Director:
    def __init__(self, db: Database, hub: EventHub, orch: TaskOrchestrator):
        self.db = db
        self.hub = hub
        self.orch = orch
        self._locks: dict[str, asyncio.Lock] = {}
        self._loop: Optional[asyncio.Task] = None
        self._pending: set[asyncio.Task] = set()
        self._again: set[str] = set()
        orch.on_done.append(self._on_task_done)

    # ---- lifecycle ------------------------------------------------------
    async def start(self) -> None:
        # After a restart, re-evaluate every active goal now instead of at its old safety-net time.
        for g in await self.db.list_goals():
            if g["status"] == "active":
                await self.db.update_goal(g["id"], next_run_at=0)
        self._loop = asyncio.create_task(self._scheduler(), name="director")

    async def shutdown(self) -> None:
        for t in [self._loop, *self._pending]:
            if t and not t.done():
                t.cancel()

    async def _scheduler(self) -> None:
        while True:
            try:
                for g in await self.db.due_goals(time.time()):
                    self.kick(g["id"])
            except Exception:  # noqa: BLE001
                logger.exception("director tick failed")
            await asyncio.sleep(config.SCHEDULER_TICK_SECS)

    def kick(self, goal_id: str) -> None:
        if self.orch.stopping:
            return
        t = asyncio.create_task(self.step(goal_id), name=f"goal-{goal_id}")
        self._pending.add(t)
        t.add_done_callback(self._pending.discard)

    async def _on_task_done(self, task: dict) -> None:
        gid = task.get("goal_id")
        if not gid:
            return
        active = [t for t in await self.db.list_tasks(50, goal_id=gid, light=True) if t["status"] in ACTIVE]
        if not active:
            self.kick(gid)

    # ---- public API -----------------------------------------------------
    async def create(self, objective: str, title: str = "", criteria: str = "", workspace: str = "",
                     max_usd: Optional[float] = None, max_tasks: Optional[int] = None) -> dict:
        objective = (objective or "").strip()
        if not objective:
            raise ValueError("empty goal")
        b = settings_store.get().get("budget", {})
        goal = await self.db.create_goal(
            (title or objective.split("\n")[0])[:100], objective, criteria=criteria, workspace=workspace,
            max_usd=float(max_usd if max_usd is not None else b.get("goal_usd", 5)),
            max_tasks=int(max_tasks if max_tasks is not None else b.get("goal_max_tasks", 40)),
        )
        await self._publish(goal["id"])
        self.kick(goal["id"])
        return goal

    async def answer(self, goal_id: str, reply: str) -> dict:
        g = await self._get(goal_id)
        notes = f"{g['notes']}\nOperator answered \"{g['question'][:200]}\": {reply[:600]}".strip()
        await self.db.update_goal(goal_id, notes=notes[-3000:], question="", status="active", next_run_at=0)
        await self.db.log_event(goal_id, "operator", {"reply": reply[:500]})
        await self._publish(goal_id)
        self.kick(goal_id)
        return await self._get(goal_id)

    async def set_status(self, goal_id: str, status: str) -> dict:
        g = await self._get(goal_id)
        if status == "active":
            extra = {"next_run_at": 0, "question": ""}
            if g["spent_usd"] >= g["max_usd"] or g["task_count"] >= g["max_tasks"]:
                extra.update(max_usd=max(g["max_usd"] * 2, g["spent_usd"] + 1), max_tasks=g["max_tasks"] + 20)
            await self.db.update_goal(goal_id, status="active", **extra)
            self.kick(goal_id)
        else:
            await self.db.update_goal(goal_id, status=status)
            if status in ("paused", "cancelled"):
                for t in await self.db.list_tasks(100, goal_id=goal_id, light=True):
                    if t["status"] in ACTIVE and status == "cancelled":
                        await self.orch.cancel(t["id"])
        await self._publish(goal_id)
        return await self._get(goal_id)

    async def update(self, goal_id: str, **fields: Any) -> dict:
        allowed = {k: v for k, v in fields.items() if k in ("title", "objective", "criteria", "workspace", "max_usd", "max_tasks", "notes") and v is not None}
        await self.db.update_goal(goal_id, **allowed)
        await self._publish(goal_id)
        return await self._get(goal_id)

    # ---- the step -------------------------------------------------------
    async def step(self, goal_id: str) -> None:
        lock = self._locks.setdefault(goal_id, asyncio.Lock())
        if lock.locked():
            self._again.add(goal_id)  # a task finished mid-step; look again once this step ends
            return
        async with lock:
            await self._step(goal_id)
        if goal_id in self._again:
            self._again.discard(goal_id)
            self.kick(goal_id)

    async def _step(self, goal_id: str) -> None:
        g = await self.db.get_goal(goal_id)
        if not g or g["status"] != "active":
            return
        tasks = await self.db.list_tasks(200, goal_id=goal_id, light=True)
        if any(t["status"] in ACTIVE for t in tasks):
            await self.db.update_goal(goal_id, next_run_at=time.time() + 3600)
            return
        task_usd, count = await self.db.goal_totals(goal_id)
        spent = round(task_usd + float((g["meta"] or {}).get("director_usd", 0)), 4)
        await self.db.update_goal(goal_id, spent_usd=spent, task_count=count)
        if spent >= g["max_usd"] or count >= g["max_tasks"]:
            await self._wrap_up(g, tasks, spent)
            return
        try:
            decision, cost = await self._decide(g, tasks, spent)
            await self._apply(g, decision, cost)
        except Exception as exc:  # noqa: BLE001 — bad planner output backs off instead of re-running every tick
            errors = int((g["meta"] or {}).get("errors", 0)) + 1
            logger.warning(f"goal {goal_id} director error #{errors}: {exc}")
            await self.db.log_event(goal_id, "director_error", {"error": str(exc)[:300]})
            meta = {**g["meta"], "errors": errors}
            if errors >= 5:
                await self.db.update_goal(goal_id, meta=meta)
                await self._pause(await self._get(goal_id), f"Planner keeps failing: {str(exc)[:200]}")
            else:
                await self.db.update_goal(goal_id, meta=meta, next_run_at=time.time() + 60 * 2 ** errors)
                await self._publish(goal_id)

    async def _wrap_up(self, g: dict, tasks: list[dict], spent: float) -> None:
        """Out of budget: one last planner call writes the best report it can from what exists."""
        why = f"Budget reached (${spent:.2f} of ${g['max_usd']:.2f}, {len(tasks)} of {g['max_tasks']} tasks). Resume to extend it."
        try:
            d, cost = await self._decide(g, tasks, spent, final=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"goal {g['id']} wrap-up failed: {exc}")
            await self._pause(g, why)
            return
        meta = {**g["meta"], "director_usd": round(float(g["meta"].get("director_usd", 0)) + cost, 5)}
        report = str(d.get("final_report") or "")[:50_000]
        if str(d.get("status")).lower() == "done" and report:
            await self._apply({**g, "meta": meta}, {**d, "status": "done", "tasks": []}, 0.0)
            return
        await self.db.update_goal(g["id"], meta=meta, report=report, notes=str(d.get("notes") or g["notes"])[:3000])
        await self._pause(await self._get(g["id"]), why)

    async def _decide(self, g: dict, tasks: list[dict], spent: float, final: bool = False) -> tuple[dict, float]:
        recent = sorted([t for t in tasks if t["status"] in TERMINAL], key=lambda t: t["created_at"])[-10:]
        lines = [
            f"[{t['status']}] {t['title']} ({t['kind']}/{t['tier']} via {t['provider'] or '?'}): {t['summary'][:450]}"
            for t in recent
        ]
        execs = ", ".join(f"{p['name']}({'/'.join(p['modes'])})" for p in providers.status() if p["available"] and p["enabled"])
        mem = await recall_block(self.db, f"{g['title']} {g['objective']}", g["id"], limit=6)
        prompt = "\n".join([
            f"GOAL: {g['title']}\n{g['objective']}",
            f"SUCCESS CRITERIA: {g['criteria'] or 'use judgement: the objective is clearly achieved'}",
            f"WORKSPACE: {g['workspace'] or '(none — code tasks get a scratch directory)'}",
            f"STEP: {g['steps'] + 1} · BUDGET: ${spent:.2f}/${g['max_usd']:.2f}, tasks {len(tasks)}/{g['max_tasks']}",
            f"TIME NOW: {time.strftime('%Y-%m-%d %H:%M %Z')}",
            f"EXECUTORS: {execs}",
            f"NOTES:\n{g['notes'] or '(none yet — this is the first step: make a plan)'}",
            "COMPLETED TASKS (oldest first):\n" + ("\n".join(lines) if lines else "(none)"),
            f"MEMORY:\n{mem or '(empty)'}",
        ] + (["BUDGET EXHAUSTED: you cannot delegate any more tasks. Write final_report now from the results"
              " above — what was achieved, the answer, and what is missing. Use status \"done\" if the success"
              " criteria are met, otherwise \"blocked\"."] if final else []))
        system = SYSTEM.format(max_parallel=config.MAX_PARALLEL) + "\nRespond with JSON only."
        tier = (g["meta"] or {}).get("director_tier") or "fast"
        res = await providers.complete(prompt, system=system, tier=tier, kind="plan")
        if res.error and not res.text:
            raise RuntimeError(res.error)
        return parse_json(res.text), res.cost_usd

    async def _apply(self, g: dict, d: dict, cost: float) -> None:
        gid = g["id"]
        status = str(d.get("status") or "continue").lower()
        meta = {**g["meta"], "errors": 0, "director_usd": round(float(g["meta"].get("director_usd", 0)) + cost, 5),
                "last_thought": str(d.get("thought") or "")[:300]}
        fields: dict[str, Any] = {"steps": g["steps"] + 1, "meta": meta}
        if d.get("notes"):
            fields["notes"] = str(d["notes"])[:3000]
        for fact in (d.get("remember") or [])[:5]:
            await self.db.remember(str(fact)[:600], kind="learning", source=f"goal:{gid}", goal_id=gid)
        raw_tasks = d.get("tasks") if isinstance(d.get("tasks"), list) else []
        new_tasks = [t for t in raw_tasks if isinstance(t, dict) and t.get("prompt")][: config.MAX_PARALLEL]
        await self.db.log_event(gid, "director", {"thought": meta["last_thought"], "status": status,
                                                  "tasks": [str(t.get("title") or "")[:80] for t in new_tasks]})

        if status == "done":
            fields.update(status="done", report=str(d.get("final_report") or d.get("notes") or "")[:50_000], question="")
            await self.db.update_goal(gid, **fields)
            await self.db.remember(f"Goal achieved — {g['title']}: {str(d.get('final_report') or '')[:500]}",
                                   kind="outcome", source=f"goal:{gid}", goal_id=gid)
            await self._publish(gid)
            await self.orch._attention(f"Goal complete: {g['title'][:100]}", {"goal_id": gid, "status": "done"})
            return
        if status == "blocked":
            fields.update(status="blocked", question=str(d.get("question") or "The director needs your input.")[:800])
            await self.db.update_goal(gid, **fields)
            await self._publish(gid)
            await self.orch._attention(f"Goal needs you: {fields['question'][:140]}", {"goal_id": gid, "status": "blocked"})
            return
        if d.get("final_report"):
            fields["report"] = str(d["final_report"])[:50_000]  # latest digest for recurring goals
        if status == "wait" or not new_tasks:
            try:
                mins = max(1.0, float(d.get("wait_minutes") or (30 if status == "wait" else 5)))
            except (TypeError, ValueError):
                mins = 30.0
            fields["next_run_at"] = time.time() + mins * 60
            await self.db.update_goal(gid, **fields)
            await self._publish(gid)
            return

        fields["next_run_at"] = time.time() + 3600  # safety net; completions kick the next step
        await self.db.update_goal(gid, **fields)
        submitted = 0
        for t in new_tasks:
            try:
                await self.orch.submit(
                    str(t["prompt"]), kind=str(t.get("kind") or "auto"), tier=str(t.get("tier") or "standard"),
                    provider=str(t.get("executor") or ""), title=str(t.get("title") or ""), goal_id=gid,
                    cwd=g["workspace"] if t.get("kind") == "code" else "",
                )
                submitted += 1
            except ValueError as exc:
                await self.db.log_event(gid, "director_error", {"error": f"bad task: {exc}"})
        if not submitted:  # nothing will complete to wake us; retry soon instead of in an hour
            await self.db.update_goal(gid, next_run_at=time.time() + 120)
        await self._publish(gid)

    async def _pause(self, g: dict, why: str) -> None:
        await self.db.update_goal(g["id"], status="paused", question=why)
        await self._publish(g["id"])
        await self.orch._attention(f"Goal paused: {why[:140]}", {"goal_id": g["id"], "status": "paused"})

    async def _get(self, goal_id: str) -> dict:
        g = await self.db.get_goal(goal_id)
        if not g:
            raise KeyError("no such goal")
        return g

    async def _publish(self, goal_id: str) -> None:
        g = await self.db.get_goal(goal_id)
        if g:
            await self.hub.broadcast({"type": "goal", "goal": g})
