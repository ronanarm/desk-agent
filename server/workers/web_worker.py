"""Web worker: drives the shared browser (server/tools/browser.py) from compact accessibility snapshots.

No screenshots and no HTML ever reach its (cheap) model. Screenshots exist for the human
"take over the browser" pane in the dashboard, and each run is recorded to video for review.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from server import config, settings_store
from server.tools.browser import SESSIONS, BrowserSession, get_session, shutdown  # noqa: F401  (main.py uses these)

RECORDING_URL = "/api/recordings/"

SYSTEM = """You drive a real browser for an operator. You see a compact accessibility
snapshot, never screenshots or HTML.

Reply with exactly one JSON object and nothing else. Actions:
{"action":"goto","url":"https://..."}
{"action":"click","ref":"e12"}
{"action":"type","ref":"e12","text":"...","submit":true|false}
{"action":"press","key":"Enter"}
{"action":"login","service":"example"}   (signs in from the vault; service is optional when the site matches a stored login)
{"action":"credential","service":"example","username_ref":"e3","password_ref":"e5","submit_ref":"e6"}
{"action":"totp","service":"example","ref":"e9"}
{"action":"scroll","direction":"down"|"up"}
{"action":"back"}
{"action":"read"}   (returns the page's main text instead of the outline)
{"action":"ask_human","question":"...","kind":"question"|"login"|"approval"}
{"action":"done","summary":"the answer / what happened, max 120 words"}

Rules: prefer login (then credential) over typing secrets; sites with a stored passkey sign in by themselves when you pick the passkey option. If you hit a login/2FA wall you cannot
solve with stored credentials, use ask_human with kind "login". Never buy, pay, send
messages or submit irreversible forms unless the objective explicitly says so — ask_human
with kind "approval" first. Be economical: one action per step, and stop with done as soon as the objective is
satisfied or clearly impossible. Start with goto if the page is blank.
"""


def _parse_action(text: str) -> dict[str, Any]:
    """Take the FIRST complete JSON object in the reply; models like to emit several."""
    text = (text or "").strip()
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start : i + 1])
                        if isinstance(obj, dict) and obj.get("action"):
                            return obj
                    except Exception:
                        pass
                    break
        start = text.find("{", start + 1)
    return {"action": "_invalid"}


async def _decide(objective: str, snap: str, history: list[str], tier: str) -> tuple[dict[str, Any], float]:
    from server import providers

    hist = "\n".join(f"- {h}" for h in history[-8:]) or "- (nothing yet)"
    prompt = (
        f"OBJECTIVE: {objective}\n\nPREVIOUS STEPS:\n{hist}\n\nPAGE:\n{snap}\n\n"
        "If the page already shows what the objective asks for, reply with "
        '{"action":"done","summary":"<the answer>"}. Reply with ONE JSON object only.'
    )
    res = await providers.complete(prompt, system=SYSTEM, tier=tier, kind="web", timeout=120)
    return _parse_action(res.text), res.cost_usd


def recording_on() -> bool:
    return (settings_store.get().get("devices") or {}).get("record_web", True) is not False


async def run(ctx: Any) -> dict[str, Any]:
    session = BrowserSession(ctx.task_id)
    SESSIONS[ctx.task_id] = session
    await ctx.progress("opening browser")
    try:
        await session.start()
        if recording_on():
            try:
                await session.record_start()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"web task {ctx.task_id} not recorded: {exc}")
        out = await _steps(ctx, session)
        if session.recorder:
            try:
                rec = await session.record_stop()
                name = Path(rec["path"]).name
                out["meta"] = {**(out.get("meta") or {}), "recording": name}
                out["report"] = f"{out.get('report', out['summary'])}\n\n[Recording of this run]({RECORDING_URL}{name}) ({rec['seconds']} s)"
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"web task {ctx.task_id} recording failed: {exc}")
        return out
    finally:
        await session.stop()


async def _steps(ctx: Any, session: BrowserSession) -> dict[str, Any]:
    history: list[str] = []
    cost = 0.0
    tier = ctx.task.get("tier") or "fast"
    for step_no in range(1, config.WEB_MAX_STEPS + 1):
        if ctx.cancelled:
            raise asyncio.CancelledError()
        async with ctx.slot:
            snap = await session.snapshot()
            step, c = await _decide(ctx.goal, snap, history, tier)
        cost += c
        action = str(step.get("action", "")).lower()
        await ctx.progress(f"step {step_no}: {action} {step.get('url') or step.get('ref') or ''}".strip())

        if action == "done":
            summary = str(step.get("summary", "done"))[:1200]
            return {"summary": summary, "report": f"{summary}\n\nFinal page: {session.page.url}",
                    "cost_usd": cost, "meta": {"url": session.page.url, "steps": step_no}}
        if action == "_invalid":
            history.append("invalid reply (output exactly one JSON object)")
            continue
        if action == "ask_human":
            kind = str(step.get("kind", "question"))
            reply = await ctx.ask_human(str(step.get("question", "Need input")), kind=kind if kind in ("question", "login", "approval") else "question")
            history.append(f"asked human, reply: {reply[:160]}")
            continue
        try:
            async with ctx.slot:
                outcome = await session.act(step)
        except Exception as exc:  # noqa: BLE001
            outcome = f"error: {str(exc)[:160]}"
        history.append(f"{json.dumps(step)[:160]} -> {outcome[:1200] if action == 'read' else outcome}")

    url = session.page.url if session.page else "?"
    return {"summary": f"Stopped after {config.WEB_MAX_STEPS} steps at {url} without finishing.",
            "cost_usd": cost, "meta": {"url": url, "steps": config.WEB_MAX_STEPS}}
