"""The `browser`, `computer` and `vault` MCP tools desk gives its agents (and any MCP client with the token)."""
from __future__ import annotations

import json
import secrets
import shutil
import string
import time
from pathlib import Path
from typing import Any

from credentials.broker import broker
from server import config, settings_store

from . import browser, computer

BROWSER_ACTIONS = ("open", "goto", "snapshot", "screenshot", "click", "type", "press", "scroll", "back", "read", "wait", "eval", "console", "resize",
                   "login", "fill_secret", "record_start", "record_stop", "list", "close", "close_all")

TOOLS = [
    {"name": "browser", "description":
     "A real headless Chromium shared by all of desk's agents. Its profile keeps logins (cookies) across sessions, "
     "`login` signs in from the shared vault without you seeing the password (2FA codes included), passkeys work and are saved "
     "to the vault, and `record_start`/`record_stop` save a video. `open` starts a session and returns its id; other actions "
     "use the latest session when `session` is omitted. Look with `snapshot` (accessibility outline with refs like e12, cheapest) "
     "or `screenshot` (image; click by x,y in its pixels). Popups such as OAuth windows are followed automatically. "
     "To check web work like a developer: `eval` runs JavaScript in the page (text) and returns the result, `console` lists console "
     "messages and uncaught errors (errors:true for errors only), `resize` sets the viewport (text mobile/tablet/desktop, or x and y). "
     "It reaches this machine's localhost, so preview dev servers here; the operator watches the session live in desk. "
     "Never buy, pay, send messages or submit irreversible forms unless the task explicitly says so.",
     "inputSchema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": list(BROWSER_ACTIONS)},
         "session": {"type": "string", "description": "Session id from open (default: the latest)"},
         "url": {"type": "string", "description": "open / goto"},
         "ref": {"type": "string", "description": "Element ref from the latest snapshot (click, type, fill_secret)"},
         "x": {"type": "number"}, "y": {"type": "number"},
         "text": {"type": "string", "description": "type: the text; eval: a JavaScript expression; resize: mobile, tablet or desktop"},
         "errors": {"type": "boolean", "description": "console: errors only"},
         "submit": {"type": "boolean", "description": "type: press Enter afterwards"},
         "key": {"type": "string", "description": "press: e.g. Enter, Tab, Escape, Control+A"},
         "button": {"type": "string", "enum": ["left", "right", "middle"]}, "double": {"type": "boolean"},
         "direction": {"type": "string", "enum": ["up", "down"]}, "amount": {"type": "integer"},
         "service": {"type": "string", "description": "Vault login name (login, fill_secret). login matches the site when omitted"},
         "kind": {"type": "string", "enum": ["username", "password", "totp"], "description": "fill_secret: which secret to type"},
         "seconds": {"type": "number", "description": "wait"},
         "path": {"type": "string", "description": "record_stop: where to save the video (e.g. in your working folder)"}}}},
    {"name": "computer", "description":
     "Control the desktop of the machine desk runs on: screenshots, mouse and keyboard. Start with `screenshot`; every "
     "coordinate is [x, y] in the latest screenshot's pixels. Actions that change the screen return a fresh screenshot "
     "(pass screenshot:false to skip it). `key` takes xdotool-style combos separated by spaces (\"cmd+c\", \"Return\", "
     "\"ctrl+shift+t\"); `type` types text. Use `zoom` to read small text, `open_app` to launch an app by name, and "
     "`record_start`/`record_stop` to save a screen video. Prefer the browser tool for websites.",
     "inputSchema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": list(computer.ACTIONS)},
         "coordinate": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
         "start_coordinate": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
         "text": {"type": "string", "description": "type: text; key/hold_key: combo; clicks: modifiers to hold (e.g. shift); open_app: app name"},
         "scroll_direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
         "scroll_amount": {"type": "integer"},
         "duration": {"type": "number", "description": "wait / hold_key seconds"},
         "region": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4, "description": "zoom: [x0, y0, x1, y1]"},
         "screenshot": {"type": "boolean", "default": True},
         "path": {"type": "string", "description": "record_start: where to save the video"}}}},
    {"name": "vault", "description":
     "The operator's shared bank of logins, 2FA seeds and passkeys. `list` shows logins (names, usernames, URLs, which secrets "
     "exist), passkeys (site, user, id) and recently deleted items, never secret values. To sign in on a website use the browser "
     "tool's `login` or `fill_secret`, which type secrets without showing them to you. `get` returns a value (password, totp "
     "code, note) only for logins the operator marked readable by agents. `save` creates or updates a login (only the fields "
     "you pass change; a replaced password is kept as the previous one): use it after signing up, changing a password, or "
     "turning on 2FA (pass the setup key as totp). `generate:true` makes a strong password you never see; type it into the "
     "form with browser fill_secret. `delete` and `delete_passkey` move things to recently deleted for 30 days; `restore` "
     "brings them back by the id `list` shows.",
     "inputSchema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["list", "get", "save", "delete", "delete_passkey", "restore"]},
         "service": {"type": "string", "description": "Login name"},
         "kind": {"type": "string", "enum": ["username", "password", "totp", "note"], "description": "get: which value"},
         "username": {"type": "string"}, "password": {"type": "string"}, "url": {"type": "string"}, "note": {"type": "string"},
         "totp": {"type": "string", "description": "save: the base32 2FA setup key"},
         "generate": {"type": "boolean", "description": "save: generate the password instead of passing one"},
         "site": {"type": "string", "description": "delete_passkey: the passkey's site (rpId)"},
         "id": {"type": "string", "description": "delete_passkey: credential id; restore: the recently-deleted id"}}}},
    {"name": "recordings", "description":
     "Videos recorded by the browser, the desktop and web tasks (saved in desk's recordings folder unless a path was given). "
     "`list` shows them newest first; `copy` puts one at a path you choose (e.g. your working folder, so the operator sees it "
     "beside your work); `delete` moves one to recently deleted (kept 7 days, `restore` by name).",
     "inputSchema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["list", "copy", "delete", "restore"]},
         "name": {"type": "string"}, "path": {"type": "string", "description": "copy: destination file or folder"}}}},
    {"name": "web_task", "description":
     "Desk's own web worker: a cheap model that drives the shared browser on its own, signs in from the vault, asks the "
     "operator when stuck on a login, and records a video of the run. `start` hands it an objective and returns a task id; "
     "`list` shows recent web tasks; `status` gives one's state, question, result and recording; `answer` replies to its "
     "question; `cancel` stops it. While it runs, its live browser is session <task id> in the browser tool (screenshot or "
     "snapshot it to watch). Use it for self-contained web chores you can run in parallel; drive the browser yourself when "
     "the steps need your judgement.",
     "inputSchema": {"type": "object", "required": ["action"], "properties": {
         "action": {"type": "string", "enum": ["start", "list", "status", "answer", "cancel"]},
         "objective": {"type": "string", "description": "start: what to do, with every detail it needs"},
         "tier": {"type": "string", "enum": ["fast", "standard", "deep"], "default": "fast"},
         "id": {"type": "string"}, "text": {"type": "string", "description": "answer: the reply"}}}},
]
NAMES = tuple(t["name"] for t in TOOLS)


def enabled() -> list[str]:
    d = settings_store.get().get("devices") or {}
    return [n for n in NAMES if d.get(n, True) is not False]


def _text(s: str, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": s}], "isError": error}


def _image(text: str, b64: str) -> dict:
    return {"content": [{"type": "text", "text": text}, {"type": "image", "data": b64, "mimeType": "image/jpeg"}], "isError": False}


async def call(name: str, a: dict[str, Any], api: Any = None) -> dict:
    if name not in enabled():
        return _text(f"the {name} tool is turned off in desk (Settings → Devices)", True)
    if name == "computer":
        out = await computer.run(a)
        return _image(out["text"], out["image"]) if out.get("image") else _text(out["text"])
    if name == "vault":
        return _vault(a)
    if name == "recordings":
        return _recordings(a)
    if name == "web_task":
        return await _web_task(a, api)
    return await _browser(a)


def _latest() -> browser.BrowserSession | None:
    agent = [s for k, s in browser.SESSIONS.items() if k.startswith("b")]
    return max(agent, key=lambda s: s.used) if agent else None


async def _browser(a: dict[str, Any]) -> dict:
    action = str(a.get("action", ""))
    if action not in BROWSER_ACTIONS:
        return _text(f"action must be one of {', '.join(BROWSER_ACTIONS)}", True)
    if action == "list":
        rows = [f"{k} ({'agent' if k.startswith('b') else 'web task'}, idle {int(time.time() - s.used)}s): {s.page.url if s.page else '(closed)'}"
                f"{' (recording)' if s.recorder else ''}" for k, s in browser.SESSIONS.items()]
        return _text("\n".join(rows) or "no browser sessions; use open")
    if action == "close_all":
        agent = [s for k, s in browser.SESSIONS.items() if k.startswith("b")]
        for s in agent:
            await s.stop()
        return _text(f"closed {len(agent)} session(s)")
    if action == "open":
        s = await browser.open_session(str(a.get("url") or ""))
        return _text(f"session {s.task_id} open.\n{await s.snapshot() if a.get('url') else await s.where()}")
    sid = str(a.get("session") or "")
    s = browser.SESSIONS.get(sid) if sid else _latest()
    if not s or not s.page:
        return _text(f"no browser session {sid or 'open'}; use action open first", True)
    s.used = time.time()
    if action == "close":
        if not s.task_id.startswith("b"):
            return _text(f"{s.task_id} belongs to a running web task; stop it with web_task cancel", True)
        await s.stop()
        return _text(f"closed {s.task_id}")
    if action == "snapshot":
        return _text(await s.snapshot())
    if action == "screenshot":
        vs = s.page.viewport_size or {}
        w, h = vs.get("width") or config.BROWSER_VIEWPORT[0], vs.get("height") or config.BROWSER_VIEWPORT[1]
        return _image(f"{await s.where()}\nScreenshot {w}x{h}; click with x,y in these pixels.", await s.screenshot_b64())
    if action == "wait":
        await s.page.wait_for_timeout(min(float(a.get("seconds") or 1), 30) * 1000)
        return _text(await s.where())
    if action == "login":
        return _text(await s.login(str(a.get("service") or "")))
    if action == "fill_secret":
        if not a.get("ref") or not a.get("service"):
            return _text("fill_secret needs ref, service and kind", True)
        return _text(await s.fill_secret(str(a["ref"]), str(a["service"]), str(a.get("kind") or "password")))
    if action == "record_start":
        return _text(await s.record_start())
    if action == "record_stop":
        rec = await s.record_stop(str(a.get("path") or ""))
        return _text(f"saved video: {rec['path']} ({rec['seconds']} s, {rec['frames']} frames)")
    if action == "click" and not a.get("ref") and (a.get("x") is None or a.get("y") is None):
        return _text("click needs a ref (from snapshot) or x and y (from screenshot)", True)
    out = await s.act(a)
    if action in ("goto", "back"):
        return _text(f"{out}\n{await s.snapshot()}")
    return _text(f"{out}\n{await s.where()}")


def _vault(a: dict[str, Any]) -> dict:
    action, service = str(a.get("action", "")), str(a.get("service") or "").strip().lower()
    entry = next((e for e in broker.entries() if e["service"] == service), None)
    if action == "list":
        rows = ["Logins:"] if broker.entries() else []
        for e in broker.entries():
            has = [k for k in ("password", "totp", "note") if e[f"has_{k}"]]
            rows.append(f"- {e['service']}: user {e['username'] or '—'}, url {e['url'] or '—'}, stores {', '.join(has) or 'nothing secret'}"
                        f"{', readable by agents' if e['reveal'] else ''}")
        if keys := broker.passkeys():
            rows.append("Passkeys (the browser uses them automatically):")
            rows += [f"- site {p.get('rpId')}, user {p.get('userName') or '—'}, id {p.get('credentialId')}, used {p.get('signCount', 0)}x" for p in keys]
        if gone := broker.trashed():
            rows.append("Recently deleted (restore by id):")
            rows += [f"- {g['id']}: {g['what']} {g['service']}, {time.strftime('%Y-%m-%d %H:%M', time.localtime(g['at']))}" for g in gone]
        return _text("\n".join(rows) or "The vault is empty. Save logins with action save, or the operator adds them in Settings → Devices.")
    if action == "restore":
        restored = broker.restore(str(a.get("id") or ""))
        return _text(f"restored {restored}") if restored else _text("no such recently-deleted id (see list)", True)
    if action == "delete_passkey":
        site, cid = str(a.get("site") or "").strip().lower(), str(a.get("id") or "")
        if not broker.trash(f"passkey:{site}", cid):
            return _text(f"no passkey {cid} for {site} (see list)", True)
        return _text(f"moved the {site} passkey to recently deleted. Open browser pages keep it until they close.")
    if not service or ":" in service:
        return _text("service is required (a login name without ':')", True)
    if action == "get":
        kind = str(a.get("kind") or "password")
        if not entry:
            return _text(f"no vault entry {service}", True)
        if kind == "username":
            return _text(entry["username"] or "(no username stored)")
        if not entry["reveal"]:
            return _text(f"{service} is not readable by agents. Use the browser tool's login or fill_secret to use it on a website, "
                         "or ask the operator to allow agents to read it (Settings → Devices).", True)
        value = broker.totp(service) if kind == "totp" else broker.get(service, kind)
        return _text(value or f"(no {kind} stored for {service})")
    if action == "delete":
        if not broker.trash(service):
            return _text(f"no vault entry {service}", True)
        return _text(f"moved {service} to recently deleted (restore within 30 days)")
    if action == "save":
        pw = str(a.get("password") or "")
        if a.get("generate"):
            alphabet = string.ascii_letters + string.digits + "!@#$%^&*-_=+"
            pw = "".join(secrets.choice(alphabet) for _ in range(24))
        totp = str(a.get("totp") or "").replace(" ", "").upper()
        if totp:
            try:
                broker.totp_of(totp)
            except Exception:  # noqa: BLE001
                return _text("totp must be the base32 setup key (letters A-Z and digits 2-7)", True)
        old = broker.get(service, "password")
        if pw and old and pw != old:
            broker.put(service, "password_prev", old)
        changed = []
        for kind, value in (("username", a.get("username")), ("password", pw), ("url", a.get("url")), ("note", a.get("note")), ("totp", totp)):
            if value:
                broker.put(service, kind, str(value))
                changed.append(kind)
        if not changed:
            return _text("nothing to save: pass username, password (or generate), url, note or totp", True)
        if not entry:
            broker.put(service, "by_agent", "1")
        return _text(f"{'updated' if entry else 'saved'} {service}: {', '.join(changed)}"
                     + (". Generated password stored; type it with browser fill_secret kind=password" if a.get("generate") else ""))
    return _text("action must be list, get, save, delete, delete_passkey or restore", True)


def _recordings(a: dict[str, Any]) -> dict:
    action, name = str(a.get("action", "")), str(a.get("name") or "")
    if action == "list":
        rows = [f"- {r['name']}: {r['bytes'] / 1e6:.1f} MB, {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['at']))}" for r in browser.recordings()]
        gone = browser.trashed_recordings()
        if gone:
            rows.append("Recently deleted: " + ", ".join(gone))
        return _text(f"In {config.RECORDINGS_DIR.resolve()}:\n" + "\n".join(rows) if rows else "No recordings yet.")
    if action == "restore":
        return _text(f"restored {name}") if browser.restore_recording(name) else _text(f"{name} is not in recently deleted", True)
    f = browser.recording_file(name)
    if not f:
        return _text(f"no recording {name!r} (see list)", True)
    if action == "delete":
        browser.trash_recording(f)
        return _text(f"moved {name} to recently deleted (kept 7 days)")
    if action == "copy":
        dest = Path(str(a.get("path") or "")).expanduser()
        if not str(a.get("path") or ""):
            return _text("copy needs a path", True)
        if dest.is_dir() or str(a["path"]).endswith("/"):
            dest = dest / f.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)
        return _text(f"copied to {dest.resolve()}")
    return _text("action must be list, copy, delete or restore", True)


async def _web_task(a: dict[str, Any], api: Any) -> dict:
    action, tid = str(a.get("action", "")), str(a.get("id") or "")
    if api is None:
        return _text("web tasks need desk's server", True)
    if action == "start":
        objective = str(a.get("objective") or "").strip()
        if not objective:
            return _text("start needs an objective", True)
        t = await api.web(objective, str(a.get("tier") or "fast"))
        return _text(f"started web task {t['id']}. Check it with web_task status; watch it with browser screenshot session={t['id']}.")
    if action == "list":
        tasks = [t for t in await api.db.list_tasks(200, light=True) if t["kind"] == "web"][:15]
        return _text("\n".join(f"- {t['id']} [{t['status']}] {t['title'] or t['goal'][:80]}"
                               f"{' — ' + (t['summary'] or '')[:160] if t['summary'] else ''}" for t in tasks) or "No web tasks yet.")
    t = await api.db.get_task(tid)
    if not t or t["kind"] != "web":
        return _text(f"no web task {tid}", True)
    if action == "status":
        meta = t["meta"] or {}
        live = tid in browser.SESSIONS
        return _text(json.dumps({"id": tid, "status": t["status"], "objective": t["goal"][:500], "question": t["question"],
                                 "summary": t["summary"], "result": (t["result"] or "")[:3000], "recording": meta.get("recording", ""),
                                 "live_browser_session": tid if live else ""}))
    if action == "answer":
        if t["status"] != "waiting_for_human":
            return _text(f"{tid} is {t['status']}, not waiting for an answer", True)
        await api.orch.answer(tid, str(a.get("text") or "").strip() or "continue")
        return _text("sent")
    if action == "cancel":
        t = await api.orch.cancel(tid)
        return _text(f"{tid} is {t['status']}")
    return _text("action must be start, list, status, answer or cancel", True)
