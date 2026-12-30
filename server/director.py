"""Long-horizon goals. A cheap "director" model plans in short steps, delegates tasks to the
right executor/tier, reads their summaries, and repeats until the goal is met, blocked, or
out of budget. It only ever sees compact summaries + working notes, so a goal that runs all
night costs a few thousand planning tokens per step, not a growing transcript.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from . import config, desk_context, plan_usage, projects_home, providers, settings_store, spaces, uploads
from .db import TERMINAL, Database
from .events import EventHub
from .orchestrator import TaskOrchestrator, add_qa, recall_block

def _folder_name(g: dict) -> str:
    """A short name for a goal's folder: a project it names, else its key words ("improve-performance-web-game")."""
    text = f"{g['title']} {uploads.plain(g['objective'])}"
    for p in desk_context.projects():
        if Path(p).name.lower() in text.lower():
            return Path(p).name
    skip = desk_context.FILLER | {"you", "the", "and", "for", "can", "get", "our", "my", "need", "want", "should", "would", "make", "them", "they", "able", "into", "times", "drastically", "really"}
    words = [w for w in re.findall(r"[A-Za-z0-9]+", g["title"]) if len(w) > 2 and w.lower() not in skip]
    return "-".join(words[:4]) or "goal"


def _spend_note(g: dict) -> str:
    sp = (g.get("meta") or {}).get("spend") or {}
    note = f"API ${sp.get('api', 0):.2f}, plan runs at list price ${sp.get('plan', 0):.2f}"
    s = plan_usage.summary()
    week = (s["windows"].get(plan_usage.WEEK) or {}).get("utilization")
    if week is not None:
        note += f"; Claude weekly limit {week * 100:.0f}% used"
        if s["day_limit"] and s["used_last_day"] is not None:
            note += f", {s['used_last_day'] * 100:.0f}% of it in the last 24 h (cap {s['day_limit'] * 100:.0f}%)"
    return note


SYSTEM = """You are the DIRECTOR of an autonomous desk agent pursuing a goal for the operator over
hours or days. Each step you see the goal, your working notes, recent task results and memory,
then decide what happens next. You never do the work yourself: you delegate to executors.

Task kinds: ask (quick answer, no tools) · research (web search + reading, cited report) ·
code (agent with shell + files in the workspace) · web (drives a real browser: log in, click, fill forms).
Tiers: fast (simple lookups/extraction) · standard (most work) · deep (hard reasoning, architecture,
tricky code). Pick the cheapest tier that will succeed.

Rules:
- {max_parallel} independent tasks per step. Each prompt must be self-contained: executors
  cannot see your notes or other tasks, so include every fact, path and constraint they need.
- Prefer few, broad tasks over many narrow ones (fold verification into the research task itself).
- Never repeat work already done; build on results. Retry a failed task once at most, changed.
- Watch the budget: when results are good enough, or only one or two tasks remain, finish with
  "done" and the best report you can, stating caveats, rather than polishing.
- Mark "done" only when the success criteria are met, with a final_report for the operator. If they
  are not met and you cannot get further, use "blocked" with a question saying exactly what the
  operator must change; never "done" with the objective unmet.
- The goal's code lives in its workspace (shown in the prompt). If earlier work sits elsewhere (a scratch
  clone, a temp folder), have a task move or copy it into the workspace first; never leave results only in
  a temp folder, which gets wiped.
- Environment trouble (a tool needs a writable temp or output folder, a package is missing, a path is
  read-only, a sandbox refuses something) is work, not a blocker: send a code task to fix or work
  around it (other temp/output dir, install the tool, work in the project folder) before giving up.
- The operator delegated this goal to you and is usually away: the goal is their authorization for every
  step it needs. Never ask permission or confirmation, including for commits, pushes, deploys, installs,
  publishing or messages the objective calls for: decide, and say in the task prompt that the step is
  authorized. Where a choice is open (naming, approach, tools, a default), make it and note the assumption.
- Use "blocked" only when you cannot get any further without input that only the operator has: a
  password, 2FA code or account access you lack, a fact you cannot find out, money beyond the budget, or
  an objective too ambiguous to pursue in any reasonable reading. Ask one precise question.
- PROBLEMS lists tasks that could not even start last step, with the reason. Fix the cause (change
  kind, executor or prompt) or use "blocked" to ask the operator; never re-send the same task.
- Use "wait" with wait_minutes when time must pass (monitoring, periodic checks, rate limits).
- Recurring objectives ("every morning", "keep", "monitor") are never "done": after each cycle put
  the result in notes (and final_report as the latest digest) and "wait" until the next cycle.
- Keep notes as a compact plan + progress log; drop stale detail.
- OPERATOR MESSAGES, when present, are what the operator is waiting for right now. They extend or replace
  the objective and outrank it and your notes. An earlier limit ("don't push", "don't deploy") gives way only
  to a message that asks for that very step; otherwise it still holds. The original objective being met is no reason to finish: judge "done" by whether the messages are dealt
  with. A message that asks for work (change, fix, merge, publish, build, check, find out) needs a task now,
  even if it is unrelated to the objective. A message that asks a question needs the actual answer in "reply":
  from the facts shown here if they fully answer it, else send a task to find out first. If it tells you to
  stop, stop.
- "reply" is your chat message to the operator, in plain words, addressing what they wrote: the answer, or what
  was done about it and the result. With new tasks, one sentence on what you are starting. Never just "done",
  never a repeat of the old report. Leave it empty when there are no operator messages.

Respond with JSON only, no prose:
{{"thought":"<=40 words","status":"continue|wait|done|blocked","notes":"<=1200 chars",
"tasks":[{{"title":"short","kind":"ask|research|code|web","tier":"fast|standard|deep","prompt":"...","executor":""}}],
"wait_minutes":0,"question":"","reply":"","remember":["durable facts worth keeping"],"final_report":""}}"""

# A goal's task asked a question mid-run: answer it for the operator when the goal's context allows.
DELEGATE = """You answer questions from a worker executing one step of a goal the operator delegated to an
autonomous desk agent. The operator is away and has authorized every step the goal needs, so answer for
them: permission or confirmation questions get a clear yes (or a no, with what to do instead, when the
step does not serve the goal); open choices get a sensible decision with a short reason. Use the goal,
notes and memory below. Set need_operator to true ONLY when the answer is input that only the operator has:
a password, 2FA code or login you don't have, a personal fact or preference that nothing here settles,
or paying money the goal does not cover.
Respond with JSON only: {"answer":"<what to tell the worker, <=80 words>","need_operator":false,"why":"<=20 words"}"""

RECHECK = ("YOU JUST CHOSE \"blocked\" TO ASK THE OPERATOR: {q}\nThe operator is away and wants you to finish without"
           " them. Before this reaches them, check: is it a permission or confirmation (then you have it)? A choice"
           " with a sensible default? Something a task could find out, install, create or work around? If so, return"
           " \"continue\" with the tasks that move on and note the assumption. Keep \"blocked\" only for input that"
           " only the operator has.")

UNANSWERED = ("YOU JUST CHOSE \"{status}\" WITH NO NEW TASK, while the operator is waiting on the messages above. Your"
              " reply was: {reply}\nCheck each message again. If any asks for work that no completed task has done, return"
              " \"continue\" with the task that does it: the operator has authorized it, so don't hand the decision back or"
              " call it a separate goal. If it asks something the facts here don't fully answer, send a task to find out."
              " Otherwise finish, with a \"reply\" that really answers it.")

ACTIVE = ("queued", "running", "waiting_for_human")
MAX_SUBMIT_FAILURES = 3  # consecutive steps where no task could start before the goal pauses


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


def _limits_now() -> str:
    held, why, until = plan_usage.blocked()
    bits = ([f"Claude is held: {why}, until {time.strftime('%H:%M %Z', time.localtime(until))}"] if held else []) \
        + [f"{c} executors are over their spend cap" for c in sorted(providers._capped) if not (c == "subscription" and providers.plan_known())] \
        + [f"{n} is rate-limited for {int(t - time.time()) // 60} more min" for n, t in providers.cooling().items()]
    return "; ".join(bits) or "none. No rate limit, cap or hold is active; executors accept tasks now, so retry failed work instead of waiting"


def _tasks_of(d: dict) -> list[dict]:
    raw = d.get("tasks") if isinstance(d.get("tasks"), list) else []
    return [t for t in raw if isinstance(t, dict) and t.get("prompt")][: config.MAX_PARALLEL]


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
        orch.on_unblocked.append(self._wake_waiting)
        orch.auto_answer = self.answer_for_task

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

    async def _wake_waiting(self) -> None:
        """A cap, rate limit or plan hold ended: goals that were waiting for it resume now, not at their guessed time."""
        for g in await self.db.list_goals():
            if g["status"] != "active" or g["next_run_at"] <= time.time() + 60:
                continue
            recent = await self.db.list_tasks(3, goal_id=g["id"], light=True)
            if any(t["status"] == "failed" for t in recent) or (g["meta"] or {}).get("held_until"):
                note = f"{g['notes']}\nUPDATE {time.strftime('%H:%M', time.localtime())}: the limit or cap that was blocking work has been lifted. Retry blocked tasks now; do not keep waiting for the old reset time.".strip()
                await self.db.update_goal(g["id"], next_run_at=0, notes=note[-3000:])
                await self.db.log_event(g["id"], "waiting", {"thought": "A limit that was blocking work has been lifted; resuming now."})
                self.kick(g["id"])

    async def _scheduler(self) -> None:
        while True:
            try:
                await self.orch.refresh_caps()
                await self.orch.reap()
                for g in await self.db.due_goals(time.time()):
                    if not self._locks.get(g["id"], asyncio.Lock()).locked():  # mid-step: that step sets the next run
                        self.kick(g["id"], news=False)
            except Exception:  # noqa: BLE001
                logger.exception("director tick failed")
            await asyncio.sleep(config.SCHEDULER_TICK_SECS)

    def kick(self, goal_id: str, news: bool = True) -> None:
        """Run a step. `news`: something changed, so a step already under way must be followed by another."""
        if self.orch.stopping:
            return
        t = asyncio.create_task(self.step(goal_id, news), name=f"goal-{goal_id}")
        self._pending.add(t)
        t.add_done_callback(self._pending.discard)

    async def _on_task_done(self, task: dict) -> None:
        gid = task.get("goal_id")
        if not gid:
            return
        active = [t for t in await self.db.list_tasks(50, goal_id=gid, light=True) if t["status"] in ACTIVE]
        if not active:
            self.kick(gid)

    async def answer_for_task(self, task: dict, question: str, kind: str) -> str:
        """A goal task asked something: answer from the goal's context, or "" to pass it to the operator."""
        g = await self.db.get_goal(task.get("goal_id") or "")
        if not g or g["status"] in ("cancelled", "done"):
            return ""
        if plan_usage.blocked()[0]:
            return ""  # the director plans on Claude: don't strand the question while it's held
        mem = await recall_block(self.db, f"{g['objective']} {question}", g["id"], limit=6)
        prompt = "\n".join([
            f"GOAL: {g['title']}\n{g['objective']}",
            f"SUCCESS CRITERIA: {g['criteria'] or 'the objective is clearly achieved'}",
            f"WORKSPACE: {g['workspace'] or '(scratch)'}",
            f"NOTES:\n{g['notes'] or '(none)'}",
            f"MEMORY:\n{mem or '(empty)'}",
            f"THE WORKER'S TASK ({task.get('kind')}): {task.get('title')}\n{(task.get('goal') or '')[:2500]}",
            f"ITS QUESTION ({'approval request' if kind == 'approval' else 'question'}): {question}",
        ])
        res = await providers.complete(prompt, system=DELEGATE, tier=(g["meta"] or {}).get("director_tier") or "fast", kind="plan")
        cost = res.cost_usd
        if cost:
            await self.db.update_goal(g["id"], meta=lambda m: {**m, "director_usd": round(float(m.get("director_usd", 0)) + cost, 5)})
        if res.error and not res.text:
            return ""
        d = parse_json(res.text)
        answer = str(d.get("answer") or "").strip()
        if d.get("need_operator") or not answer:
            return ""
        await self.db.log_event(g["id"], "auto_answered", {"thought": f"Answered a task's question for you: {question[:160]} → {answer[:240]}"})
        return f"{answer} (answered by the desk director on the operator's behalf)"

    # ---- public API -----------------------------------------------------
    async def create(self, objective: str, title: str = "", criteria: str = "", workspace: str = "",
                     max_usd: Optional[float] = None, max_tasks: Optional[int] = None, meta: Optional[dict] = None) -> dict:
        objective = (objective or "").strip()
        if not objective:
            raise ValueError("empty goal")
        b = settings_store.get().get("budget", {})
        goal = await self.db.create_goal(
            (title or uploads.plain(objective).split("\n")[0])[:100], objective, criteria=criteria, workspace=workspace,
            max_usd=float(max_usd if max_usd is not None else b.get("goal_usd", 5)),
            max_tasks=int(max_tasks if max_tasks is not None else b.get("goal_max_tasks", 40)),
            **({"meta": meta} if meta else {}),
        )
        await self._publish(goal["id"])
        self.kick(goal["id"], news=False)  # the scheduler may have started it already
        return goal

    async def answer(self, goal_id: str, reply: str) -> dict:
        g = await self._get(goal_id)
        extra: dict[str, Any] = {}
        cands = (g["meta"] or {}).get("workspace_candidates")
        if cands is not None:  # blocked on a missing workspace: the reply names the folder
            r = reply.strip().strip("'\"")
            if r.isdigit() and 1 <= int(r) <= len(cands):
                extra["workspace"] = cands[int(r) - 1]
            elif r.lower() in ("none", "no", "scratch", "no workspace"):
                extra["workspace"] = ""
            elif r.startswith(("/", "~")) or "/" in r:
                folder, more = await asyncio.to_thread(spaces.resolve_folder, r)
                if not folder:
                    raise ValueError(f"{r} isn't a folder on this machine" + (f"; did you mean {more[0]}?" if more else ""))
                extra["workspace"] = folder

        def answered(m: dict) -> dict:
            if "workspace" in extra:
                m = {k: v for k, v in m.items() if k not in ("workspace_candidates", "last_problems")} | {"submit_failures": 0}
            return add_qa(m, g["question"] or "", reply, "you")

        notes = f"{g['notes']}\nOperator answered \"{g['question'][:200]}\": {reply[:600]}".strip()
        await self.db.update_goal(goal_id, notes=notes[-3000:], question="", status="active", next_run_at=0, meta=answered, **extra)
        # A folder that answered "where is the workspace?" is used above; anything else waits for the director.
        await self.db.log_event(goal_id, "operator", {"reply": reply[:6000], "q": (g["question"] or "")[:500], "open": "workspace" not in extra})
        await self.orch.reap()
        busy = [t for t in await self.db.list_tasks(50, goal_id=goal_id, light=True) if t["status"] in ACTIVE]
        if busy:  # the director only plans between tasks: say so, or the message looks ignored
            now = "; ".join(f"{t['title'][:60]} ({t['status']}, {(time.time() - t['created_at']) / 60:.0f} min)" for t in busy)
            await self.db.log_event(goal_id, "director", {"thought": f"Noted. Still working on: {now}. I'll act on your message when that finishes."})
        await self._publish(goal_id)
        self.kick(goal_id)
        return await self._get(goal_id)

    async def set_status(self, goal_id: str, status: str) -> dict:
        g = await self._get(goal_id)
        if status == "active":
            extra = {"next_run_at": 0, "question": "", "meta": lambda m: {**m, "errors": 0, "submit_failures": 0}}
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
        if allowed.get("workspace"):
            folder, cands = await asyncio.to_thread(spaces.resolve_folder, allowed["workspace"])
            if not folder:
                raise ValueError(f"{allowed['workspace']} isn't a folder on this machine" + (f"; did you mean {cands[0]}?" if cands else ""))
            allowed["workspace"] = folder
        await self.db.update_goal(goal_id, **allowed)
        await self._publish(goal_id)
        return await self._get(goal_id)

    # ---- the step -------------------------------------------------------
    async def step(self, goal_id: str, news: bool = True) -> None:
        lock = self._locks.setdefault(goal_id, asyncio.Lock())
        if lock.locked():
            if news:
                self._again.add(goal_id)  # a task finished (or the operator acted) mid-step; look again once it ends
            return
        async with lock:
            try:  # a wedged step would hold the goal's lock, and the goal, for ever
                await asyncio.wait_for(self._step(goal_id), config.DIRECTOR_STEP_TIMEOUT_SECS)
            except asyncio.TimeoutError:
                logger.warning(f"goal {goal_id} step timed out")
                await self.db.log_event(goal_id, "director_error", {"error": "planning step timed out; trying again"})
                await self.db.update_goal(goal_id, next_run_at=time.time() + 60)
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
        api_usd, plan_usd, count = await self.db.goal_spend(goal_id)
        director_usd = float((g["meta"] or {}).get("director_usd", 0))
        spent = round(api_usd + plan_usd + director_usd, 4)
        spend = {"api": round(api_usd, 4), "plan": round(plan_usd, 4), "director": round(director_usd, 4)}
        g["meta"] = (await self.db.update_goal(goal_id, spent_usd=spent, task_count=count, meta=lambda m: {**m, "spend": spend}))["meta"]
        held, why, until = plan_usage.blocked()
        if held:  # the director plans on Claude too: wait for the limit instead of failing tasks
            if (g["meta"] or {}).get("held_until") != until:
                await self.db.update_goal(goal_id, meta=lambda m: {**m, "held_until": until})
                await self.db.log_event(goal_id, "waiting", {"thought": f"{why}; waiting until {time.strftime('%a %H:%M', time.localtime(until))}"})
            await self.db.update_goal(goal_id, next_run_at=until)
            await self._publish(goal_id)
            return
        if spent >= g["max_usd"] or count >= g["max_tasks"]:
            await self._wrap_up(g, tasks, spent)
            return
        if g["workspace"] and not await self._check_workspace(g):
            return
        msgs = await self.db.open_messages(goal_id, int(g["meta"].get("handled_to", 0)))
        # Claim the step so the scheduler can't start a second planner call while this one thinks.
        await self.db.update_goal(goal_id, next_run_at=time.time() + 3600)
        try:
            decision, cost = await self._decide(g, tasks, spent, msgs)
            if str(decision.get("status") or "").lower() == "blocked":
                # One second look before interrupting the operator: most "blockers" are decisions or snags.
                again, more = await self._decide(g, tasks, spent, msgs, recheck=RECHECK.format(q=str(decision.get("question") or "")[:600]))
                cost += more
                if str(again.get("status") or "").lower() != "blocked":
                    await self.db.log_event(goal_id, "director", {"thought": f"Didn't ask you: {str(decision.get('question') or '')[:200]}"
                                                                         f" — decided to carry on. {str(again.get('thought') or '')[:160]}"})
                decision = again
            if self._ignores(g, decision, msgs):
                again = UNANSWERED.format(status=decision.get("status"), reply=str(decision.get("reply") or "").strip()[:600] or "(empty)")
                decision, more = await self._decide(g, tasks, spent, msgs, recheck=again)
                cost += more
                if not str(decision.get("reply") or "").strip() and self._ignores(g, decision, msgs):
                    decision = self._insist(g, decision, tasks, msgs)
            await self._apply(g, decision, cost, msgs)
        except Exception as exc:  # noqa: BLE001 — bad planner output backs off instead of re-running every tick
            why = str(exc) or type(exc).__name__
            if providers.LIMIT_RE.search(why):  # a limit or an overloaded API passes by itself: wait, don't pause the goal
                await self.db.log_event(goal_id, "waiting", {"thought": f"Planner hit a limit ({why[:160]}); trying again in 15 min"})
                await self.db.update_goal(goal_id, next_run_at=time.time() + 900)
                await self._publish(goal_id)
                return
            errors = int((g["meta"] or {}).get("errors", 0)) + 1
            logger.warning(f"goal {goal_id} director error #{errors}: {why}")
            await self.db.log_event(goal_id, "director_error", {"error": why[:300]})
            meta = lambda m: {**m, "errors": errors}  # noqa: E731
            if errors >= 5:
                await self.db.update_goal(goal_id, meta=meta)
                await self._pause(await self._get(goal_id), f"Planner keeps failing: {why[:200]}")
            else:
                await self.db.update_goal(goal_id, meta=meta, next_run_at=time.time() + 60 * 2 ** errors)
                await self._publish(goal_id)

    @staticmethod
    def _ignores(g: dict, d: dict, msgs: list[dict]) -> bool:
        """Does this decision stop without dealing with what the operator wrote?"""
        status = str(d.get("status") or "continue").lower()
        if not msgs or status == "blocked" or (status != "done" and _tasks_of(d)):
            return False
        if msgs[-1]["id"] > int(g["meta"].get("acted_to", 0)):
            return True  # nothing has been started for it: worth a second look, whatever the reply says
        return status == "done" and not str(d.get("reply") or "").strip()

    @staticmethod
    def _insist(g: dict, d: dict, tasks: list[dict], msgs: list[dict]) -> dict:
        """The planner dropped the operator's message twice: pass on the result, or give the message to an agent as it is."""
        fresh = [m for m in msgs if m["id"] > int(g["meta"].get("acted_to", 0))]
        if not fresh:
            last = max((t for t in tasks if t["status"] in TERMINAL and t["summary"]), key=lambda t: t["updated_at"], default=None)
            return {**d, "reply": last["summary"] if last else "The work for your message ended without a result to show."}
        text = "\n\n".join(m["reply"] for m in fresh)
        prompt = (f"The operator sent this follow-up to a goal you are continuing. Do what it asks, or answer it:\n\n{text}\n\n"
                  f"THE GOAL SO FAR: {g['objective'][:2000]}\n\nNOTES: {g['notes'][:2000]}\n\nLAST REPORT: {g['report'][:3000]}")
        return {**d, "status": "continue", "thought": "Passing your message straight to an agent.",
                "tasks": [{"title": " ".join(text.split())[:80], "kind": "code", "tier": "standard", "prompt": prompt}]}

    async def _home_for(self, g: dict) -> str:
        """A goal about to write code gets one permanent, git-tracked project folder, so every task builds
        on the same files instead of each starting over in its own scratch folder."""
        try:
            folder = str(await asyncio.to_thread(projects_home.new_folder, _folder_name(g)))
        except OSError as exc:
            await self.db.log_event(g["id"], "director_error", {"error": f"couldn't create a project folder: {exc}"})
            return ""
        have = settings_store.get().get("projects", [])
        settings_store.update({"projects": [*have, folder]})
        await self.db.update_goal(g["id"], workspace=folder)
        await self.db.log_event(g["id"], "workspace", {"thought": f"created the project folder {folder}"})
        return folder

    async def _check_workspace(self, g: dict) -> bool:
        """A missing workspace makes every code task fail to start; fix it up or ask, without a planner call."""
        folder, cands = await asyncio.to_thread(spaces.resolve_folder, g["workspace"])
        if folder:
            if "workspace_candidates" in g["meta"]:
                g["meta"] = (await self.db.update_goal(
                    g["id"], meta=lambda m: {k: v for k, v in m.items() if k != "workspace_candidates"}))["meta"]
            if folder != g["workspace"] and str(Path(g["workspace"]).expanduser()) != folder:
                await self.db.update_goal(g["id"], workspace=folder)
                await self.db.log_event(g["id"], "workspace", {"thought": f"{g['workspace']} not found; using {folder}"})
                g["workspace"] = folder
            return True
        where = str(Path(g["workspace"]).expanduser())
        q = f"The workspace folder {where} doesn't exist on this machine, so code tasks can't start. "
        if cands:
            q += "Reply with its number or path: " + "; ".join(f"{i}. {c}" for i, c in enumerate(cands[:6], 1))
        else:
            q += "Reply with the project's folder path, or \"none\" to work in a scratch folder."
        await self.db.update_goal(g["id"], status="blocked", question=q[:800], meta=lambda m: {**m, "workspace_candidates": cands[:6]})
        await self.db.log_event(g["id"], "director_error", {"error": f"workspace missing: {where}"})
        await self._publish(g["id"])
        await self.orch._attention(f"Goal needs you: {q[:140]}", {"goal_id": g["id"], "status": "blocked"})
        return False

    async def _wrap_up(self, g: dict, tasks: list[dict], spent: float) -> None:
        """Out of budget: one last planner call writes the best report it can from what exists."""
        msgs = await self.db.open_messages(g["id"], int(g["meta"].get("handled_to", 0)))
        why = f"Budget reached (${spent:.2f} of ${g['max_usd']:.2f}, {len(tasks)} of {g['max_tasks']} tasks). " + (
            "Your message hasn't been dealt with yet: resume to extend the budget and carry on." if msgs else "Resume to extend it.")
        try:
            d, cost = await self._decide(g, tasks, spent, msgs, final=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"goal {g['id']} wrap-up failed: {exc}")
            await self._pause(g, why)
            return
        report = str(d.get("final_report") or "")[:50_000]
        if str(d.get("status")).lower() == "done" and (str(d.get("reply") or "").strip() if msgs else report):
            await self._apply(g, {**d, "status": "done", "tasks": []}, cost, msgs)
            return
        await self.db.update_goal(g["id"], meta=lambda m: {**m, "director_usd": round(float(m.get("director_usd", 0)) + cost, 5)},
                                  report=report or g["report"], notes=str(d.get("notes") or g["notes"])[:3000])
        await self._pause(await self._get(g["id"]), why)

    async def _decide(self, g: dict, tasks: list[dict], spent: float, msgs: list[dict], final: bool = False, recheck: str = "") -> tuple[dict, float]:
        recent = sorted([t for t in tasks if t["status"] in TERMINAL], key=lambda t: t["created_at"])[-10:]
        lines = [
            f"[{t['status']}] {t['title']} ({t['kind']}/{t['tier']} via {t['provider'] or '?'}): {t['summary'][:450]}"
            for t in recent
        ]
        execs = ", ".join(f"{p['name']}({'/'.join(p['modes'])})" for p in providers.status() if p["available"] and p["enabled"] and not p["extra"])
        mem = await recall_block(self.db, f"{g['title']} {g['objective']}", g["id"], limit=6)
        prompt = "\n".join([
            f"GOAL: {g['title']}\n{g['objective']}",
            f"SUCCESS CRITERIA: {g['criteria'] or 'use judgement: the objective is clearly achieved'}",
            f"WORKSPACE: {g['workspace'] or '(none — code tasks get a scratch directory)'}",
            f"STEP: {g['steps'] + 1} · BUDGET: ${spent:.2f}/${g['max_usd']:.2f} ({_spend_note(g)}), tasks {len(tasks)}/{g['max_tasks']}",
            f"TIME NOW: {time.strftime('%Y-%m-%d %H:%M %Z')}",
            f"EXECUTORS: {execs}",
            f"LIMITS RIGHT NOW (live, overrides any older note about a limit or reset time): {_limits_now()}",
            f"NOTES:\n{g['notes'] or '(none yet — this is the first step: make a plan)'}",
            "COMPLETED TASKS (oldest first):\n" + ("\n".join(lines) if lines else "(none)"),
            f"MEMORY:\n{mem or '(empty)'}",
        ] + ([f"PROBLEMS (last step, nothing started for these):\n" + "\n".join(f"- {p}" for p in problems)]
             if (problems := (g["meta"] or {}).get("last_problems")) else []) + (["BUDGET EXHAUSTED: you cannot delegate any more tasks. Write final_report now from the results"
              " above — what was achieved, the answer, and what is missing. Use status \"done\" if the success"
              " criteria are met, otherwise \"blocked\"." + (" An operator message that still needs work means \"blocked\";"
              " one that only needs an answer gets it in \"reply\"." if msgs else "")] if final else [])
            + (self._messages_block(g, msgs) if msgs else []) + ([recheck] if recheck else []))
        system = SYSTEM.format(max_parallel="Any number of" if config.MAX_PARALLEL == sys.maxsize else f"At most {config.MAX_PARALLEL}") + "\nRespond with JSON only."
        # Reading what a person means takes more judgement than ticking off the next step of a plan.
        unread = bool(msgs) and msgs[-1]["id"] > int(g["meta"].get("acted_to", 0))
        tier = (g["meta"] or {}).get("director_tier") or ("standard" if unread else "fast")
        res = await providers.complete(prompt, system=system, tier=tier, kind="plan")
        if res.error and not res.text:
            raise RuntimeError(res.error)
        return parse_json(res.text), res.cost_usd

    @staticmethod
    def _messages_block(g: dict, msgs: list[dict]) -> list[str]:
        acted = int(g["meta"].get("acted_to", 0))
        lines = [f"- [{time.strftime('%Y-%m-%d %H:%M', time.localtime(m['at']))}; "
                 + ("tasks were started after this one: check above whether they covered it" if m["id"] <= acted else "NOTHING DONE ABOUT IT YET")
                 + (f"; answers your question \"{m['q'][:300]}\"" if m.get("q") else "") + f"] {m['reply']}" for m in msgs[-10:]]
        open_ = {m["reply"][:800] for m in msgs}
        chat = [f"{'You' if x['by'] == 'reply' else 'Operator'}: {x['a'][:800]}" for x in g["meta"].get("qa") or [] if x["a"] not in open_][-6:]
        return (["EARLIER CONVERSATION (dealt with; for what the messages refer to):\n" + "\n".join(chat)] if chat else []) \
            + ([f"LAST REPORT (the operator has read it):\n{g['report'][:3000]}"] if g["report"] else []) \
            + ["OPERATOR MESSAGES (still open, oldest first; deal with every one):\n" + "\n".join(lines)]

    async def _apply(self, g: dict, d: dict, cost: float, msgs: list[dict]) -> None:
        gid = g["id"]
        status = str(d.get("status") or "continue").lower()
        now = (await self._get(gid))["meta"]  # the operator may have written while the planner was thinking
        thought = str(d.get("thought") or "")[:300]
        new_tasks = _tasks_of(d)
        seen = msgs[-1]["id"] if msgs else int(now.get("handled_to", 0))
        reply = str(d.get("reply") or "").strip() if msgs else ""
        handled = False

        def meta(m: dict) -> dict:
            m = {**m, "errors": 0, "director_usd": round(float(m.get("director_usd", 0)) + cost, 5), "last_thought": thought}
            if reply:
                m = add_qa(m, "", reply, "reply")
            if handled:
                m["handled_to"] = seen
            return m

        if (status == "done" or not new_tasks) and await self.db.open_messages(gid, seen):
            reply = ""  # this decision was made without that message: plan again with it
            await self.db.update_goal(gid, meta=meta, status="active", next_run_at=0)
            return
        handled = bool(msgs) and (status == "done" or bool(reply) and not new_tasks and status != "blocked")
        fields: dict[str, Any] = {"steps": g["steps"] + 1, "meta": meta}
        if d.get("notes"):
            fields["notes"] = str(d["notes"])[:3000]
        for fact in (d.get("remember") or [])[:5]:
            await self.db.remember(str(fact)[:600], kind="learning", source=f"goal:{gid}", goal_id=gid)
        await self.db.log_event(gid, "director", {"thought": thought, "status": status,
                                                  "tasks": [str(t.get("title") or "")[:80] for t in new_tasks]})

        if status == "done":
            fields.update(status="done", report=str(d.get("final_report") or (g["report"] if msgs else "") or d.get("notes") or "")[:50_000], question="")
            await self.db.update_goal(gid, **fields)
            await self.db.remember(f"Goal achieved — {g['title']}: {str(d.get('final_report') or '')[:500]}",
                                   kind="outcome", source=f"goal:{gid}", goal_id=gid)
            await self._publish(gid)
            await self.orch._attention(f"{g['title'][:50]}: {' '.join(reply.split())[:140]}" if reply else f"Goal complete: {g['title'][:100]}", {"goal_id": gid, "status": "done"})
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
            if _limits_now().startswith("none") and re.search(r"limit|cap\b|reset|UTC", str(d.get("thought") or ""), re.I):
                mins = min(mins, 5.0)  # it is waiting on a limit that is not there (any more)
            fields["next_run_at"] = time.time() + mins * 60
            await self.db.update_goal(gid, **fields)
            await self._publish(gid)
            return

        fields["next_run_at"] = time.time() + 3600  # safety net; completions kick the next step
        now_meta = (await self.db.update_goal(gid, **fields))["meta"]
        submitted, problems = 0, []
        if not g["workspace"] and any(t.get("kind") == "code" for t in new_tasks):
            g["workspace"] = await self._home_for(g)
        for t in new_tasks:
            try:
                await self.orch.submit(
                    str(t["prompt"]), kind=str(t.get("kind") or "auto"), tier=str(t.get("tier") or "standard"),
                    provider=str(t.get("executor") or ""), title=str(t.get("title") or ""), goal_id=gid,
                    cwd=g["workspace"] if t.get("kind") != "web" else "",  # research reads the project too
                )
                submitted += 1
            except ValueError as exc:
                problems.append(f"{str(t.get('title') or 'task')[:80]} ({t.get('kind') or 'auto'}): {exc}"[:300])
                await self.db.log_event(gid, "director_error", {"error": f"bad task: {exc}"})
        fails = 0 if submitted else int(now_meta.get("submit_failures", 0)) + 1
        acted = {"acted_to": seen} if submitted and msgs else {}
        meta = lambda m: {**m, "last_problems": problems, "submit_failures": fails, **acted}  # noqa: E731
        if fails >= MAX_SUBMIT_FAILURES:
            await self.db.update_goal(gid, meta=meta)
            await self._pause(await self._get(gid), f"No task could start for {fails} steps in a row: {problems[-1] if problems else 'unknown'}. "
                              "Fix the cause (workspace, executors), then Resume.")
            return
        # Nothing will complete to wake us: look again soon (the planner now sees why), backing off.
        await self.db.update_goal(gid, meta=meta, **({} if submitted else {"next_run_at": time.time() + 60 * 2 ** fails}))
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
