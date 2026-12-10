"""Deterministic offline provider for tests and demos (DESK_ENABLE_MOCK=1)."""
from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Optional

from .base import Provider, ProgressCb, RunResult, RunSpec

SEEN: list[RunSpec] = []  # the last runs, so tests can check what a task was given


class MockProvider(Provider):
    name = "mock"
    label = "Mock (offline)"
    modes = ("none", "research", "agent")
    resumable = True

    def available(self) -> tuple[bool, str]:
        return True, "offline test provider"

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        SEEN.append(dataclasses.replace(spec))  # a copy: the caller may change the spec after the run
        del SEEN[:-50]
        await asyncio.sleep(0.05)
        p = spec.prompt.split("\n\nDESK STATE")[0]
        if progress:
            await progress("thinking")
            if spec.task:
                await progress({"t": "session", "id": "mock-1"})
                await progress({"t": "tool", "id": "m1", "name": "Read", "input": json.dumps({"file_path": "README.md"})})
                await progress({"t": "result", "id": "m1", "out": "# Demo\nmock file contents", "err": False})
        if "SLOW_ME" in p:
            await asyncio.sleep(1.5)  # trigger words count in the task itself, not in desk's snapshot of other tasks
        if "answer questions from a worker" in (spec.system or ""):  # the director answering a goal task's question
            if "OPERATOR_ONLY" in p:
                return RunResult(text=json.dumps({"answer": "", "need_operator": True, "why": "needs a password"}), model="mock")
            return RunResult(text=json.dumps({"answer": "Use blue.", "need_operator": False, "why": "goal says so"}), model="mock", cost_usd=0.001)
        if "ASK_ME" in p and not spec.resume:
            return RunResult(text="QUESTION: Which colour should I use?", session_id="mock-1", model="mock")
        if "FAIL_ME" in p:
            raise RuntimeError("mock failure")
        if "Respond with JSON" in (spec.system or "") or spec.json_schema:
            if "DIRECTOR" in (spec.system or ""):
                done = "COMPLETED TASKS" in p and "completed" in p
                if "BAD_TASK" in p:  # a task the orchestrator refuses, to exercise the no-start path
                    return RunResult(text=json.dumps({"thought": "try", "status": "continue", "notes": "n",
                                                      "tasks": [{"title": "teleport", "kind": "teleport", "prompt": "go"}]}),
                                     model="mock", cost_usd=0.001)
                if "BLOCK_ME" in p and not done:  # blocks once; the second look (recheck) carries on
                    if "YOU JUST CHOSE" not in p:
                        return RunResult(text=json.dumps({"thought": "stuck", "status": "blocked", "question": "May I proceed?",
                                                          "notes": "n", "tasks": []}), model="mock", cost_usd=0.001)
                extra = (" ASK_ME" if "ASK_TASK" in p else "") + (" OPERATOR_ONLY" if "OPERATOR_ONLY" in p else "")
                return RunResult(text=json.dumps({
                    "thought": "plan", "status": "done" if done else "continue",
                    "notes": "step notes", "remember": ["mock learned fact"] if done else [],
                    "final_report": "All done." if done else "",
                    "tasks": [] if done else [{"title": "research it", "kind": "code" if "CODE_TASK" in p else "research", "tier": "fast", "prompt": "find facts" + extra}],
                }), model="mock", cost_usd=0.001)
            return RunResult(text=json.dumps({"ok": True}), model="mock")
        answer = ("Plan: " if spec.access == "plan" else "") + f"Mock answer to: {p.splitlines()[0][:80]}" + (f" (reply: {p[:40]})" if spec.resume else "")
        return RunResult(text=f"{answer}\n\nSUMMARY: {answer}", session_id="mock-1", model=spec.model or "mock",
                         cost_usd=0.002, tokens_in=100, tokens_out=20)
