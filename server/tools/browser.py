"""The shared headless Chromium every desk agent drives (web worker tasks and the `browser` MCP tool).

One persistent profile (browser_profile/), so a login made once — by an agent from the vault, or by you
through the live view — carries over to every later session. Each page gets a virtual passkey
authenticator backed by the vault (passkeys.py) and can be recorded to video (recorder.py).
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
import os
import re
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from credentials.broker import broker
from server import config

from . import passkeys
from .recorder import PageRecorder, out_path

VIEWPORTS = {"mobile": (375, 812), "tablet": (768, 1024), "desktop": (1280, 800)}

SESSIONS: dict[str, "BrowserSession"] = {}  # web tasks by task id, agent sessions by "b<n>"
_browser: dict[str, Any] = {}
_browser_lock = asyncio.Lock()
_ids = itertools.count(1)

MAX_NODES = 110
MAX_SNAPSHOT_CHARS = 6000

ARIA_LINE = re.compile(
    r'^(?P<indent> *)- (?P<role>[a-zA-Z_]+)(?: "(?P<name>[^"]*)")?'
    r'(?P<attrs>(?: \[[^\]]*\])*)?(?::\s*(?P<text>.*))?$'
)
USER_SEL = ("input[autocomplete~=username], input[autocomplete~=email], input[type=email], input[name*=user i], "
            "input[name*=email i], input[name*=login i], input[id*=user i], input[id*=email i], input[id*=login i]")
OTP_SEL = ("input[autocomplete=one-time-code], input[name*=otp i], input[name*=totp i], input[name*=code i], "
           "input[id*=otp i], input[id*=code i], input[inputmode=numeric]")


async def context() -> Any:
    """One persistent Chromium profile shared by all sessions (a profile dir can only be opened once)."""
    async with _browser_lock:
        ctx = _browser.get("context")
        if ctx is not None:
            return ctx
        from playwright.async_api import async_playwright

        pw = await async_playwright().start()
        launch = lambda: pw.chromium.launch_persistent_context(  # noqa: E731
            user_data_dir=str(config.BROWSER_PROFILE),
            headless=config.WEB_HEADLESS,
            viewport={"width": config.BROWSER_VIEWPORT[0], "height": config.BROWSER_VIEWPORT[1]},
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
        )
        try:
            try:
                ctx = await launch()
            except Exception as exc:  # noqa: BLE001
                if "Executable doesn't exist" not in str(exc):
                    raise
                # Playwright was upgraded without its matching browser build (e.g. by an update): fetch it and retry.
                await install_chromium()
                ctx = await launch()
        except Exception:
            await pw.stop()
            raise
        ctx.on("close", lambda *_: _browser.clear())
        ctx.on("page", lambda p: asyncio.ensure_future(passkeys.attach(p)))
        for p in ctx.pages:
            await passkeys.attach(p)
        _browser.update(pw=pw, context=ctx)
        return ctx


async def install_chromium() -> str:
    """`playwright install chromium` for this Python (with system libraries when running as root on Linux)."""
    cmd = [sys.executable, "-m", "playwright", "install", *(["--with-deps"] if sys.platform.startswith("linux") and os.geteuid() == 0 else []), "chromium"]
    logger.info("browser: Chromium for this Playwright version is missing; installing it")
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out = (await asyncio.wait_for(p.communicate(), 900))[0].decode(errors="replace")
    except asyncio.TimeoutError:
        p.kill()
        raise RuntimeError("installing Chromium took more than 15 minutes; run: .venv/bin/python -m playwright install chromium")
    if p.returncode:
        raise RuntimeError(f"couldn't install Chromium ({out.strip()[-300:]}); run: .venv/bin/python -m playwright install chromium")
    logger.info("browser: Chromium installed")
    return out


async def shutdown() -> None:
    for s in list(SESSIONS.values()):
        await s.stop()
    ctx, pw = _browser.get("context"), _browser.get("pw")
    _browser.clear()
    try:
        if ctx:
            await passkeys.sync()
            await ctx.close()
    finally:
        if pw:
            await pw.stop()


class BrowserSession:
    """A page in the shared profile. Follows popups (OAuth windows) and returns to the opener when they close."""

    def __init__(self, task_id: str):
        self.task_id = task_id
        self.page: Any = None
        self._stack: list[Any] = []
        self._refs: dict[str, tuple[str, str]] = {}
        self.recorder: Optional[PageRecorder] = None
        self.used = time.time()
        self.error = ""  # the last background navigation failure, shown in the live view
        self.console: deque = deque(maxlen=200)  # console messages and uncaught errors, newest last

    async def start(self, url: str = "") -> None:
        self._use(await (await context()).new_page())
        if url:
            await self.goto(url)

    def _use(self, page: Any) -> None:
        page.set_default_timeout(20000)
        page.on("popup", self._popup)
        page.on("close", lambda p: self._closed(p))
        page.on("console", lambda m: self.console.append(f"[{m.type}] {m.text}"[:500]))
        page.on("pageerror", lambda e: self.console.append(f"[exception] {e}"[:500]))
        self.page = page

    def _popup(self, popup: Any) -> None:
        self._stack.append(self.page)
        self._use(popup)

    def _closed(self, page: Any) -> None:
        if page is self.page and self._stack:
            self.page = self._stack.pop()
        elif page in self._stack:
            self._stack.remove(page)

    async def stop(self) -> None:
        if self.recorder:
            try:
                await self.record_stop()
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"recording for {self.task_id} lost: {exc}")
        for p in [*self._stack, self.page]:
            if p:
                try:
                    await p.close()
                except Exception:
                    pass
        SESSIONS.pop(self.task_id, None)

    # ---- inspection -----------------------------------------------------
    async def snapshot(self) -> str:
        """Compact ARIA snapshot (Playwright's ariaSnapshot) with refs for click/type."""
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
        return f"{await self.where()}\n{body or '(empty page)'}"

    async def where(self) -> str:
        try:
            return f"URL: {self.page.url}\nTITLE: {(await self.page.title())[:120]}"
        except Exception:
            return "URL: ?"

    def _locator(self, ref: str):
        role, name = self._refs.get(ref, ("", ""))
        if not role:
            raise ValueError(f"unknown ref {ref} (take a new snapshot)")
        if name:
            return self.page.get_by_role(role, name=name, exact=True).or_(self.page.get_by_text(name, exact=True)).first
        return self.page.get_by_role(role).first

    async def screenshot(self, quality: int = 55) -> bytes:
        return await self.page.screenshot(type="jpeg", quality=quality, timeout=8000)

    async def screenshot_b64(self) -> str:
        return base64.b64encode(await self.screenshot(75)).decode()

    async def read(self) -> str:
        text = await self.page.locator("body").inner_text(timeout=10000)
        return " ".join(text.split())

    # ---- actions --------------------------------------------------------
    async def goto(self, url: str) -> str:
        if url and "://" not in url and not url.startswith(("about:", "data:")):
            url = "https://" + url
        await self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        return f"navigated to {self.page.url}"

    async def click_xy(self, x: float, y: float, button: str = "left", count: int = 1) -> str:
        await self.page.mouse.click(x, y, button=button, click_count=count)
        await self.page.wait_for_timeout(700)
        return f"clicked {x:.0f},{y:.0f}"

    async def _type_into(self, loc: Any, value: str, delay: int = 15) -> None:
        await loc.fill("")
        await loc.type(value, delay=delay)

    async def act(self, step: dict[str, Any]) -> str:
        self.used = time.time()
        action = str(step.get("action", "")).lower()
        if action == "goto":
            return await self.goto(str(step.get("url", "")))
        if action == "click":
            if step.get("ref"):
                await self._locator(str(step["ref"])).click(timeout=20000, button=step.get("button") or "left",
                                                            click_count=2 if step.get("double") else 1)
                await self.page.wait_for_timeout(700)
                return "clicked"
            return await self.click_xy(float(step["x"]), float(step["y"]), step.get("button") or "left", 2 if step.get("double") else 1)
        if action == "type":
            text = str(step.get("text", ""))[:5000]
            if step.get("ref"):
                loc = self._locator(str(step["ref"]))
                await self._type_into(loc, text, 20)
                if step.get("submit"):
                    await loc.press("Enter")
            else:
                if step.get("x") is not None and step.get("y") is not None:
                    await self.page.mouse.click(float(step["x"]), float(step["y"]))
                await self.page.keyboard.type(text, delay=20)
                if step.get("submit"):
                    await self.page.keyboard.press("Enter")
            if step.get("submit"):
                await self.page.wait_for_timeout(900)
            return "typed"
        if action == "scroll":
            amount = int(step.get("amount") or 700)
            await self.page.mouse.wheel(0, -amount if step.get("direction") == "up" else amount)
            await self.page.wait_for_timeout(400)
            return "scrolled"
        if action == "back":
            await self.page.go_back(wait_until="domcontentloaded")
            return f"back at {self.page.url}"
        if action == "read":
            return "page text: " + (await self.read())[:3000]
        if action == "eval":
            out = await self.page.evaluate(str(step.get("text", "")))
            return "result: " + json.dumps(out, default=str)[:4000]
        if action == "console":
            rows = [r for r in self.console if not step.get("errors") or r.startswith(("[error]", "[exception]"))]
            return "\n".join(rows[-50:]) or "no console messages"
        if action == "resize":
            w, h = VIEWPORTS.get(str(step.get("text") or ""), (int(step.get("x") or 1280), int(step.get("y") or 800)))
            await self.page.set_viewport_size({"width": w, "height": h})
            return f"viewport {w}x{h}"
        if action == "press":
            await self.page.keyboard.press(str(step.get("key", "Enter")))
            await self.page.wait_for_timeout(600)
            return "pressed"
        if action == "login":
            return await self.login(str(step.get("service") or ""))
        if action == "credential":  # the web worker's ref-based login
            service = str(step.get("service", ""))
            for ref_key, kind in (("username_ref", "username"), ("password_ref", "password")):
                value = broker.get(service, kind)
                if step.get(ref_key) and value:
                    await self._type_into(self._locator(str(step[ref_key])), value)
            if step.get("submit_ref"):
                await self._locator(str(step["submit_ref"])).click(timeout=15000)
                await self.page.wait_for_timeout(1200)
            stored = bool(broker.get(service, "username") or broker.get(service, "password"))
            return f"credential {'filled' if stored else 'MISSING for ' + service}"
        if action == "totp":
            code = broker.totp(str(step.get("service", "")))
            if not code:
                return "no totp secret stored"
            await self._type_into(self._locator(str(step.get("ref", ""))), code, 25)
            return "totp filled"
        return f"unknown action {action}"

    # ---- vault-backed sign-in (values never leave this process) ----------
    async def _visible(self, selector: str, scope: Any = None) -> Any:
        loc = (scope or self.page).locator(selector)
        for i in range(min(await loc.count(), 8)):
            el = loc.nth(i)
            if await el.is_visible() and await el.is_editable():
                return el
        return None

    async def login(self, service: str = "") -> str:
        names = [e["service"] for e in broker.entries()]
        service = service.strip().lower()
        if service not in names:  # models often pass the host instead of the login's name
            service = broker.find_for_url(self.page.url) or ""
        if not service:
            return f"no vault login matches {self.page.url}; stored logins: {', '.join(names) or 'none'}"
        user, pw = broker.get(service, "username"), broker.get(service, "password")
        if not (user or pw):
            return f"vault has no username or password for {service}"
        done: list[str] = []
        pw_field = await self._visible("input[type=password]")
        form = pw_field.locator("xpath=ancestor::form").first if pw_field else None
        scope = form if form and await form.count() else None
        user_field = await self._visible(USER_SEL, scope) or await self._visible("input[type=text], input:not([type])", scope)
        if user and user_field:
            await self._type_into(user_field, user)
            done.append("username")
            if not pw_field:  # two-step sign-in: submit the username and wait for the password page
                await user_field.press("Enter")
                for _ in range(20):
                    await self.page.wait_for_timeout(500)
                    if pw_field := await self._visible("input[type=password]"):
                        break
        if pw and pw_field:
            await self._type_into(pw_field, pw)
            done.append("password")
            await pw_field.press("Enter")
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:
                pass
            await self.page.wait_for_timeout(1500)
        if broker.get(service, "totp") and (otp := await self._visible(OTP_SEL)):
            await self._type_into(otp, broker.totp(service) or "", 25)
            await otp.press("Enter")
            done.append("2FA code")
            await self.page.wait_for_timeout(1500)
        if not done:
            return f"found no sign-in fields for {service} on {self.page.url}; open the sign-in page first, or use fill_secret with a ref"
        return f"signed in to {service}: filled {', '.join(done)} and submitted; now at {self.page.url}"

    async def fill_secret(self, ref: str, service: str, kind: str) -> str:
        value = broker.totp(service) if kind == "totp" else broker.get(service, kind)
        if not value:
            return f"vault has no {kind} for {service}"
        await self._type_into(self._locator(ref), value)
        return f"filled {kind} for {service}"

    # ---- recording ------------------------------------------------------
    async def record_start(self) -> str:
        if self.recorder:
            return "already recording"
        rec = PageRecorder(self.page)
        try:
            await rec.start()
        except BaseException:
            rec.discard()
            raise
        self.recorder = rec
        return "recording"

    async def record_stop(self, path: str = "") -> dict:
        if not self.recorder:
            raise RuntimeError("not recording")
        rec, self.recorder = self.recorder, None
        return await rec.stop(out_path(path, f"browser-{self.task_id}"))


def get_session(task_id: str) -> Optional[BrowserSession]:
    return SESSIONS.get(task_id)


async def open_session(url: str = "") -> BrowserSession:
    """A new agent session; idle ones are closed first so a forgotten session doesn't hold a tab forever."""
    for s in [s for k, s in SESSIONS.items() if k.startswith("b") and time.time() - s.used > config.BROWSER_IDLE_SECS]:
        await s.stop()
    s = BrowserSession(f"b{next(_ids)}")
    SESSIONS[s.task_id] = s
    try:
        await s.start(url)
    except Exception:
        if not s.page:
            SESSIONS.pop(s.task_id, None)
        raise
    return s


def recordings() -> list[dict]:
    d = config.RECORDINGS_DIR
    if not d.is_dir():
        return []
    files = sorted((p for p in d.iterdir() if p.suffix in (".mp4", ".webm")), key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "bytes": p.stat().st_size, "at": p.stat().st_mtime} for p in files]


def recording_file(name: str) -> Optional[Path]:
    p = (config.RECORDINGS_DIR / Path(name).name)
    return p if p.is_file() else None


def _trash_dir() -> Path:
    return config.RECORDINGS_DIR / ".trash"


def trash_recording(f: Path) -> None:
    _trash_dir().mkdir(parents=True, exist_ok=True)
    f.replace(_trash_dir() / f.name)
    os.utime(_trash_dir() / f.name)  # the purge clock starts at deletion


def trashed_recordings() -> list[str]:
    if not _trash_dir().is_dir():
        return []
    out = []
    for p in _trash_dir().iterdir():
        if time.time() - p.stat().st_mtime > 7 * 86400:
            p.unlink(missing_ok=True)
        else:
            out.append(p.name)
    return sorted(out)


def restore_recording(name: str) -> bool:
    p = _trash_dir() / Path(name).name
    if not p.is_file():
        return False
    p.replace(config.RECORDINGS_DIR / p.name)
    return True
