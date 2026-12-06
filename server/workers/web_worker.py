"""Web worker: Playwright with a persistent profile, compact accessibility snapshots only.

No screenshots and no HTML ever reach the LLM. Screenshots exist for the human
"take over the browser" pane in the dashboard, nothing else.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Optional

from loguru import logger

from credentials.broker import broker
from server import config

SESSIONS: dict[str, "BrowserSession"] = {}

MAX_NODES = 110
MAX_SNAPSHOT_CHARS = 6000

ARIA_LINE = re.compile(
    r'^(?P<indent> *)- (?P<role>[a-zA-Z_]+)(?: "(?P<name>[^"]*)")?'
    r'(?P<attrs>(?: \[[^\]]*\])*)?(?::\s*(?P<text>.*))?$'
)

SYSTEM = """You drive a real browser for an operator. You see a compact accessibility
snapshot, never screenshots or HTML.

Reply with exactly one JSON object and nothing else. Actions:
{"action":"goto","url":"https://..."}
{"action":"click","ref":"e12"}
{"action":"type","ref":"e12","text":"...","submit":true|false}
{"action":"press","key":"Enter"}
{"action":"credential","service":"example","username_ref":"e3","password_ref":"e5","submit_ref":"e6"}
{"action":"totp","service":"example","ref":"e9"}
{"action":"ask_human","question":"...","kind":"question"|"login"}
{"action":"done","summary":"what happened, max 60 words"}

Rules: prefer credential over typing secrets. If you hit a login/2FA wall you cannot
solve with stored credentials, use ask_human with kind "login". Be economical: one
action per step, and stop with done as soon as the objective is satisfied or clearly
impossible.
"""


def _uid() -> str:
    return "e"


class BrowserSession:
    """One persistent Chromium profile per task, kept alive for human takeover."""

    def __init__(self, task_id: str):
        self.task_id = task_id
        self._pw = None
        self.context = None
        self.page = None
        self._refs: dict[str, tuple[str, str]] = {}
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self.context = await self._pw.chromium.launch_persistent_context(
            user_data_dir=str(config.BROWSER_PROFILE),
            headless=config.WEB_HEADLESS,
            viewport={"width": config.BROWSER_VIEWPORT[0], "height": config.BROWSER_VIEWPORT[1]},
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
            ignore_https_errors=True,
        )
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        self.page.set_default_timeout(20000)

    async def stop(self) -> None:
        try:
            if self.context:
                await self.context.close()
        finally:
            if self._pw:
                await self._pw.stop()

    # ---- inspection (the only channel to the LLM) -----------------------
    async def snapshot(self) -> str:
        """Compact ARIA snapshot (Playwright's ariaSnapshot), never HTML or pixels."""
        if not self.page:
            return "no page"
        try:
            raw = await self.page.locator("body").aria_snapshot(timeout=10000)
        except Exception as exc:  # noqa: BLE001
            return f"snapshot error: {exc}"
        lines: list[str] = []
        self._refs = {}
        n = 0
        for line in (raw or "").splitlines():
            if n >= MAX_NODES:
                break
            m = ARIA_LINE.match(line)
            if not m:
                continue
            role = (m.group("role") or "").lower()
            name = (m.group("name") or "").strip()[:120]
            tail = (m.group("text") or "").strip()[:120]
            if role in ("generic", "none", "presentation", "img") and not name:
                continue
            if not name:
                name = tail
            if not name and role not in ("textbox", "button", "link", "checkbox", "combobox"):
                continue
            n += 1
            ref = f"e{n}"
            self._refs[ref] = (role, name)
            extra = f": {tail}" if tail and tail != name else ""
            lines.append(f"{ref} {'  ' * min(len(m.group('indent') or '') // 2, 4)}{role}: {name}{extra}")
        body = "\n".join(lines)[:MAX_SNAPSHOT_CHARS]
        try:
            title = await self.page.title()
            url = self.page.url
        except Exception:
            title, url = "", ""
        return f"URL: {url}\nTITLE: {title[:120]}\n{body or '(empty page)'}"

    def _locator(self, ref: str):
        role, name = self._refs.get(ref, ("", ""))
        if not role:
            raise ValueError(f"unknown ref {ref} (take a new look at the page)")
        if name:
            try:
                return self.page.get_by_role(role, name=name, exact=True).first
            except Exception:
                return self.page.get_by_text(name, exact=True).first
        return self.page.get_by_role(role).first

    async def screenshot(self) -> bytes:
        return await self.page.screenshot(type="jpeg", quality=55, timeout=8000)

    # ---- actions --------------------------------------------------------
    async def act(self, step: dict[str, Any]) -> str:
        action = str(step.get("action", "")).lower()
        if action == "goto":
            await self.page.goto(str(step.get("url", "")), wait_until="domcontentloaded", timeout=45000)
            return f"navigated to {self.page.url}"
        if action == "click":
            loc = self._locator(str(step.get("ref", "")))
            await loc.click(timeout=20000)
            await self.page.wait_for_timeout(700)
            return "clicked"
        if action == "type":
            loc = self._locator(str(step.get("ref", "")))
            await loc.fill("")
            await loc.type(str(step.get("text", ""))[:2000], delay=20)
            if step.get("submit"):
                await loc.press("Enter")
                await self.page.wait_for_timeout(900)
            return "typed"
        if action == "press":
            await self.page.keyboard.press(str(step.get("key", "Enter")))
            await self.page.wait_for_timeout(600)
            return "pressed"
        if action == "credential":
            service = str(step.get("service", ""))
            u_ref, p_ref, s_ref = step.get("username_ref"), step.get("password_ref"), step.get("submit_ref")
            if u_ref:
                user = broker.get(service, "username")
                if user:
                    loc = self._locator(str(u_ref))
                    await loc.fill("")
                    await loc.type(user, delay=15)
            if p_ref:
                pw = broker.get(service, "password")
                if pw:
                    loc = self._locator(str(p_ref))
                    await loc.fill("")
                    await loc.type(pw, delay=15)
            if s_ref:
                await self._locator(str(s_ref)).click(timeout=15000)
                await self.page.wait_for_timeout(1200)
            stored = bool(broker.get(service, "username") or broker.get(service, "password"))
            return f"credential {'filled' if stored else 'MISSING for ' + service}"
        if action == "totp":
            code = broker.totp(str(step.get("service", "")))
            if not code:
                return "no totp secret stored"
            loc = self._locator(str(step.get("ref", "")))
            await loc.fill("")
            await loc.type(code, delay=25)
            return "totp filled"
        return f"unknown action {action}"


def get_session(task_id: str) -> Optional[BrowserSession]:
    return SESSIONS.get(task_id)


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


async def _decide(objective: str, snap: str, history: list[str], client: Any) -> dict[str, Any]:
    hist = "\n".join(f"- {h}" for h in history[-6:]) or "- (nothing yet)"
    messages = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": (
                f"OBJECTIVE: {objective}\n\nPREVIOUS STEPS:\n{hist}\n\nPAGE:\n{snap}\n\n"
                "If the page already shows what the objective asks for, reply immediately with "
                '{"action":"done","summary":"<the answer>"}. Reply with ONE JSON object only.'
            ),
        },
    ]
    resp = await client.chat.completions.create(
        model=config.WEB_MODEL, messages=messages, temperature=0.1, max_tokens=200
    )
    return _parse_action(resp.choices[0].message.content or "")


async def run(ctx: Any) -> dict[str, Any]:
    from openai import AsyncOpenAI

    client = AsyncOpenAI(base_url=config.WEB_BASE_URL, api_key=config.WEB_API_KEY, timeout=120)

    session = BrowserSession(ctx.task_id)
    SESSIONS[ctx.task_id] = session
    await ctx.progress("opening browser")
    await session.start()
    history: list[str] = []

    try:
        for step_no in range(1, config.WEB_MAX_STEPS + 1):
            if ctx.cancelled:
                raise asyncio.CancelledError()
            snap = await session.snapshot()
            step = await _decide(ctx.goal, snap, history, client)
            action = str(step.get("action", "")).lower()
            await ctx.progress(f"step {step_no}: {action}")

            if action == "done":
                return {
                    "summary": str(step.get("summary", "done"))[:400],
                    "meta": {"url": session.page.url if session.page else "", "steps": step_no},
                }
            if action == "_invalid":
                history.append("invalid reply (output exactly one JSON object)")
                await ctx.progress(f"step {step_no}: model reply was not one valid action")
                continue
            if action == "ask_human":
                kind = str(step.get("kind", "question"))
                reply = await ctx.ask_human(str(step.get("question", "Need input")), kind=kind if kind in ("question", "login") else "question")
                history.append(f"asked human, reply: {reply[:160]}")
                continue
            try:
                outcome = await session.act(step)
            except Exception as exc:  # noqa: BLE001
                outcome = f"error: {str(exc)[:160]}"
            history.append(f"{action} -> {outcome}")
            await asyncio.sleep(0.2)

        snap = await session.snapshot()
        return {
            "summary": f"stopped after {config.WEB_MAX_STEPS} steps at {session.page.url if session.page else '?'}",
            "meta": {"url": session.page.url if session.page else "", "steps": config.WEB_MAX_STEPS},
        }
    finally:
        # Keep the profile on disk (cookies persist); close the browser itself.
        await session.stop()
        SESSIONS.pop(ctx.task_id, None)
