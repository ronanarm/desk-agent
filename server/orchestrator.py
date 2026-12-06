"""Async task runner.

Owns worker lifecycles, the human-in-the-loop pause gate (asyncio.Event) and the
attention callback that makes the desk speak. Workers only ever hand back a short
summary string, never a transcript.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from loguru import logger

from . import config
from .db import Database
from .events import EventHub

AttentionCb = Callable[[str, dict], Awaitable[None]]

WEB_HINTS = (
    "browser", "website", "web ", "login", "log in", "sign in", "portal", "dashboard",
    "order", "book ", "check the site", "download", "upload", "form", "invoice online",
)
CODE_HINTS = (
    "code", "repo", "repository", "implement", "refactor", "bug", "fix", "test",
    "script", "function", "commit", "deploy", "compile", "python", "javascript",
)


def choose_worker(goal: str, worker_type: str = "auto") -> str:
    if worker_type in ("code", "web"):
        return worker_type
    g = goal.lower()
    web = sum(1 for h in WEB_HINTS if h in g)
    code = sum(1 for h in CODE_HINTS if h in g)
    return "web" if web > code else "code"


@dataclass
class TaskRuntime:
    id: str
    goal: str
    worker_type: str
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    reply_event: Optional[asyncio.Event] = None
    reply_value: str = ""
    question: str = ""
    question_kind: str = "question"
    handle: Optional[asyncio.Task] = None
    progress: str = ""
    started_at: float = 0.0

    def waiter(self) -> asyncio.Event:
        if self.reply_event is None:
            self.reply_event = asyncio.Event()
        self.reply_event.clear()
        return self.reply_event


class TaskOrchestrator:
    def __init__(self, db: Database, hub: EventHub, on_attention: Optional[AttentionCb] = None):
        self.db = db
        self.hub = hub
        self.on_attention = on_attention
        self._runtimes: dict[str, TaskRuntime] = {}
        self._lock = asyncio.Lock()

    # ---- lifecycle ------------------------------------------------------
    async def start(self) -> None:
        for row in await self.db.unfinished():
            # Anything left mid-flight by a crash/restart is marked failed; no silent resume.
            await self.db.update_task(
                row["id"], status="failed", summary="interrupted by agent restart"
            )
        logger.info("orchestrator ready")

    async def shutdown(self) -> None:
        for rt in list(self._runtimes.values()):
            if rt.handle and not rt.handle.done():
                rt.handle.cancel()

    # ---- public API -----------------------------------------------------
    async def dispatch(self, goal: str, worker_type: str = "auto") -> dict:
        goal = (goal or "").strip()
        if not goal:
            raise ValueError("empty objective")
        wtype = choose_worker(goal, worker_type)
        task = await self.db.create_task(goal, wtype, meta={"selected_by": worker_type})
        rt = TaskRuntime(id=task["id"], goal=goal, worker_type=wtype)
        async with self._lock:
            self._runtimes[task["id"]] = rt
        rt.handle = asyncio.create_task(self._run(rt), name=f"task-{task['id']}")
        await self._publish(task["id"])
        await self.db.log_event(task["id"], "queued", {"worker": wtype})
        logger.info(f"dispatched {task['id']} [{wtype}] {goal[:80]}")
        return await self.db.get_task(task["id"])  # type: ignore[return-value]

    async def answer(self, task_id: str, reply: str) -> dict:
        rt = self._runtimes.get(task_id)
        if not rt or rt.reply_event is None:
            raise KeyError("task is not waiting for a human")
        rt.reply_value = reply
        rt.reply_event.set()
        await self.db.log_event(task_id, "human_reply", {"reply": reply[:500]})
        await self.db.update_task(task_id, answer=reply, question="")
        return await self.db.get_task(task_id)  # type: ignore[return-value]

    async def cancel(self, task_id: str) -> dict:
        rt = self._runtimes.get(task_id)
        if rt:
            rt.cancel_event.set()
            if rt.reply_event:
                rt.reply_event.set()
            if rt.handle and not rt.handle.done():
                rt.handle.cancel()
        await self.db.update_task(task_id, status="cancelled", summary="cancelled by human")
        await self._publish(task_id)
        await self.db.log_event(task_id, "cancelled", {})
        return await self.db.get_task(task_id)  # type: ignore[return-value]

    async def get(self, task_id: str) -> Optional[dict]:
        return await self.db.get_task(task_id)

    async def list(self, limit: int = 50) -> list[dict]:
        return await self.db.list_tasks(limit)

    # ---- worker plumbing ------------------------------------------------
    async def _run(self, rt: TaskRuntime) -> None:
        from .workers import code_worker, web_worker

        rt.started_at = time.time()
        await self.db.update_task(rt.id, status="running", summary="working")
        await self._publish(rt.id)

        module = code_worker if rt.worker_type == "code" else web_worker
        ctx = WorkerContext(self, rt)
        try:
            result = await asyncio.wait_for(module.run(ctx), timeout=config.CODE_TIMEOUT_SECS)
            summary = str(result.get("summary", "done")).strip()[:1200]
            meta = dict(result.get("meta") or {})
            await self.db.update_task(
                rt.id, status="completed", summary=summary, question="", meta={**meta, "duration_s": round(time.time() - rt.started_at, 1)}
            )
            await self.db.log_event(rt.id, "completed", {"summary": summary[:400]})
            await self._publish(rt.id)
            spoken = summary.split("\n")[0].split("FILES:")[0].strip()[:140]
            await self._attention(f"Task finished. {spoken}", await self.db.get_task(rt.id))
        except asyncio.CancelledError:
            await self.db.update_task(rt.id, status="cancelled", summary="cancelled")
            await self._publish(rt.id)
            raise
        except asyncio.TimeoutError:
            await self.db.update_task(rt.id, status="failed", summary="timed out")
            await self.db.log_event(rt.id, "timeout", {})
            await self._publish(rt.id)
            await self._attention("A task timed out.", await self.db.get_task(rt.id))
        except Exception as exc:  # noqa: BLE001 - surface one line, keep the stack in the log
            logger.exception(f"task {rt.id} failed")
            await self.db.update_task(rt.id, status="failed", summary=f"{type(exc).__name__}: {exc}"[:600])
            await self.db.log_event(rt.id, "failed", {"error": str(exc)[:400]})
            await self._publish(rt.id)
            await self._attention("A task failed.", await self.db.get_task(rt.id))
        finally:
            rt.reply_event = None

    async def _publish(self, task_id: str) -> None:
        task = await self.db.get_task(task_id)
        if task:
            await self.hub.broadcast({"type": "task", "task": _public(task)})

    async def _attention(self, spoken: str, task: Optional[dict]) -> None:
        if not self.on_attention:
            return
        try:
            await self.on_attention(spoken, task or {})
        except Exception:  # noqa: BLE001
            logger.exception("attention callback failed")


class WorkerContext:
    """What a worker is allowed to know and do."""

    def __init__(self, orch: TaskOrchestrator, rt: TaskRuntime):
        self._orch = orch
        self.rt = rt

    @property
    def task_id(self) -> str:
        return self.rt.id

    @property
    def goal(self) -> str:
        return self.rt.goal

    @property
    def cancelled(self) -> bool:
        return self.rt.cancel_event.is_set()

    async def progress(self, text: str) -> None:
        text = text.strip()[:300]
        if not text or text == self.rt.progress:
            return
        self.rt.progress = text
        await self._orch.db.update_task(self.rt.id, summary=text)
        await self._orch._publish(self.rt.id)

    async def ask_human(self, question: str, kind: str = "question") -> str:
        """Pause the worker until a human answers (voice, dashboard, or API)."""
        question = question.strip()[:400]
        self.rt.question = question
        self.rt.question_kind = kind
        waiter = self.rt.waiter()
        await self._orch.db.update_task(
            self.rt.id, status="waiting_for_human", question=question, meta={**{}, "question_kind": kind}
        )
        await self._orch.db.log_event(self.rt.id, "waiting_for_human", {"q": question, "kind": kind})
        await self._orch._publish(self.rt.id)
        if kind == "approval":
            await self._orch._attention(
                f"A task needs your approval. {question[:120]}",
                await self._orch.db.get_task(self.rt.id),
            )
        else:
            await self._orch._attention(
                f"A task has a question for you. {question[:120]}",
                await self._orch.db.get_task(self.rt.id),
            )

        done, _ = await asyncio.wait(
            {asyncio.create_task(waiter.wait()), asyncio.create_task(self.rt.cancel_event.wait())},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if self.rt.cancel_event.is_set():
            raise asyncio.CancelledError()
        reply = self.rt.reply_value
        self.rt.reply_value = ""
        await self._orch.db.update_task(self.rt.id, status="running", question="")
        await self._orch._publish(self.rt.id)
        return reply


def _public(task: dict) -> dict:
    """Compact task shape for UI/voice. Never includes worker logs or page data."""
    return {
        "id": task["id"],
        "goal": task["goal"],
        "worker_type": task["worker_type"],
        "status": task["status"],
        "summary": task["summary"],
        "question": task["question"],
        "answer": task["answer"],
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "meta": task.get("meta", {}),
    }
