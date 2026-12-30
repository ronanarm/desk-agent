"""More than one Claude or ChatGPT login.

The logins the CLIs already have are the executors `claude` and `codex`. Every further account is the same
CLI with a config folder of its own (`data/accounts/<id>`, passed as CLAUDE_CONFIG_DIR or CODEX_HOME) and
shows up as the executor `claude:<id>` or `codex:<id>`. Claude accounts share your CLAUDE.md, skills, plugins
and session transcripts with the main one, so a chat can move between them without losing its context.

Signing in runs the CLI's own login: Claude prints a link and takes the code the page shows; Codex prints a
link and a code to type there. Desk never sees a password, and tokens stay in the CLI's folder.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from server import config, settings_store

TYPES = {"claude": "Claude", "codex": "ChatGPT"}
LOGIN_SECS = 900
PENDING = ".desk-pending"  # marks a folder whose sign-in never finished, so it can be swept
SHARED = {
    "claude": ("CLAUDE.md", "settings.json", "skills", "agents", "commands", "plugins", "output-styles", "rules"),
    "codex": ("AGENTS.md", "config.toml", "skills", "prompts", "rules"),
}
URL_RE = re.compile(r"https://\S+")
COLOR_RE = re.compile(r"[1-8]|#[0-9a-fA-F]{6}")


def family(name: str) -> str:
    """`claude:ab12` -> `claude`. Other executors are their own family."""
    head = name.partition(":")[0]
    return head if head in TYPES else name


def is_extra(name: str) -> bool:
    return ":" in name and family(name) in TYPES


def share_sessions(a: str, b: str) -> bool:
    """Whether executor `b` can resume a session `a` started."""
    return a == b or family(a) == family(b) == "claude"


def listing() -> list[dict]:
    return list(settings_store.get().get("ai_accounts") or [])


def root() -> Path:
    return config.DATA_DIR / "accounts"


def home(name: str) -> Path:
    """The CLI config folder behind an executor name."""
    if is_extra(name):
        return root() / name.partition(":")[2]
    return config.CODEX_HOME if name == "codex" else config.CLAUDE_PROJECTS_DIR.parent


def env(name: str) -> dict[str, Optional[str]]:
    """Environment that points the CLI at this account (None removes a variable). Empty for the main logins."""
    if not is_extra(name):
        return {}
    if family(name) == "codex":
        return {"CODEX_HOME": str(home(name)), "CODEX_API_KEY": None, "OPENAI_API_KEY": None}
    # an API key or token in desk's own environment would win over the account's login
    return {"CLAUDE_CONFIG_DIR": str(home(name)), "ANTHROPIC_API_KEY": None, "ANTHROPIC_AUTH_TOKEN": None, "CLAUDE_CODE_OAUTH_TOKEN": None}


def prepare(name: str) -> None:
    """Create an account's folder and link in what it shares with the main login. Safe to repeat."""
    if not is_extra(name):
        return
    kind, dst = family(name), home(name)
    src = home(kind)
    dst.mkdir(parents=True, exist_ok=True)
    os.chmod(dst, 0o700)
    links = [(src / n, dst / n) for n in SHARED[kind]]
    if kind == "claude":
        config.CLAUDE_PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
        links.append((config.CLAUDE_PROJECTS_DIR, dst / "projects"))
    for a, b in links:
        if a.exists() and not b.exists() and not b.is_symlink():
            b.symlink_to(a)


# ---- signing in --------------------------------------------------------------------------------------------
_logins: dict[str, dict[str, Any]] = {}  # executor name -> the sign-in in progress (or how the last one ended)


def login_view(name: str) -> dict:
    s = _logins.get(name)
    return {k: s.get(k, "") for k in ("name", "type", "state", "url", "code", "error")} if s else {"name": name, "state": "none"}


async def start_login(kind: str, name: str = "", label: str = "") -> dict:
    """Begin a sign-in for a new account, or again for `name`. Returns the link (and code) to show."""
    from server import providers

    if kind not in TYPES:
        raise ValueError("unknown account type")
    main = providers.registry()[kind]
    if not main.binary():
        raise ValueError(main.available()[1])
    if not name:
        # the first ChatGPT account takes the CLI's own slot, like running `codex login` in a terminal
        name = kind if not await asyncio.to_thread(signed_in, kind) else f"{kind}:{uuid.uuid4().hex[:6]}"
    await cancel_login(name)
    known = not is_extra(name) or any(a["id"] == name for a in listing())
    await asyncio.to_thread(prepare, name)
    if not known:
        (home(name) / PENDING).touch()
    s: dict[str, Any] = {"name": name, "type": kind, "label": label.strip()[:40], "state": "starting", "known": known, "proc": None,
                         "ready": asyncio.Event()}
    _logins[name] = s
    s["task"] = asyncio.create_task(_login(s, main.binary()))
    try:
        await asyncio.wait_for(s["ready"].wait(), 30)
    except asyncio.TimeoutError:
        await cancel_login(name)
        raise ValueError("the sign-in didn't start; try again") from None
    return login_view(name)


async def _login(s: dict, binary: str) -> None:
    try:
        await asyncio.wait_for((_claude_login if s["type"] == "claude" else _codex_login)(s, binary), LOGIN_SECS)
        s["state"] = "checking"
        await _finish(s)
        s["state"] = "done"
    except asyncio.CancelledError:
        s.update(state="cancelled")
    except asyncio.TimeoutError:
        s.update(state="error", error="The sign-in expired. Start again.")
    except Exception as exc:  # noqa: BLE001 — shown to the operator
        s.update(state="error", error=str(exc)[:300])
    finally:
        s["ready"].set()
        proc = s.get("proc")
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
        if s["state"] != "done" and not s["known"]:
            await asyncio.to_thread(_forget, s["name"])


async def _spawn(s: dict, cmd: list[str], **extra: Any) -> asyncio.subprocess.Process:
    from server.providers.base import child_env

    more = {} if sys.platform == "darwin" else {"BROWSER": "true"}  # nobody sits at a headless machine: only the link matters
    s["proc"] = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                     cwd=str(Path.home()), env=child_env({**env(s["name"]), **more}),
                                                     limit=4 * 1024 * 1024, **extra)
    return s["proc"]


async def _claude_login(s: dict, binary: str) -> None:
    proc = await _spawn(s, [binary, "auth", "login", "--claudeai"], stderr=asyncio.subprocess.STDOUT)
    out = ""
    while chunk := await proc.stdout.read(4096):  # not line by line: the code prompt has no newline
        out += chunk.decode(errors="replace")
        # the link counts once something follows it, so a half-read chunk is never shown
        if s["state"] == "starting" and (m := re.search(r"(https://\S+)\s", out)):
            s.update(state="waiting", url=m[1])
            s["ready"].set()
    if await proc.wait():
        tail = URL_RE.sub("", out).split("Paste code here if prompted >")[-1].strip()
        raise RuntimeError(tail[-300:] or "Claude Code couldn't sign in")


async def _codex_login(s: dict, binary: str) -> None:
    from server.providers.base import parse_json_line
    from server.providers.codex_cli import HELLO

    proc = await _spawn(s, [binary, "app-server"], stderr=asyncio.subprocess.DEVNULL)
    for msg in (*HELLO, {"id": 1, "method": "account/login/start", "params": {"type": "chatgptDeviceCode"}}):
        proc.stdin.write((json.dumps(msg) + "\n").encode())
    await proc.stdin.drain()
    while line := await proc.stdout.readline():
        ev = parse_json_line(line.decode(errors="replace")) or {}
        if ev.get("id") == 1:
            if "error" in ev:
                raise RuntimeError((ev["error"] or {}).get("message") or "Codex refused the sign-in")
            s.update(state="waiting", url=ev["result"]["verificationUrl"], code=ev["result"]["userCode"])
            s["ready"].set()
        elif ev.get("method") == "account/login/completed":
            p = ev.get("params") or {}
            if not p.get("success"):
                raise RuntimeError(p.get("error") or "ChatGPT didn't complete the sign-in")
            return
    raise RuntimeError("Codex stopped before the sign-in finished")


async def submit_code(name: str, code: str) -> dict:
    """The code Claude's sign-in page shows. Waits for the outcome."""
    s = _logins.get(name)
    if not s or s["state"] != "waiting" or s["type"] != "claude":
        raise ValueError("this sign-in is no longer waiting for a code; start again")
    s["proc"].stdin.write((re.sub(r"\s+", "", code) + "\n").encode())
    await s["proc"].stdin.drain()
    await asyncio.wait({s["task"]}, timeout=60)
    return login_view(name)


async def cancel_login(name: str) -> None:
    s = _logins.pop(name, None)
    if s and not s["task"].done():
        s["task"].cancel()
        await asyncio.gather(s["task"], return_exceptions=True)


async def _finish(s: dict) -> None:
    """Signed in: read who it is and which models it has, refuse a duplicate, and keep the account."""
    from server import catalog, providers

    name = s["name"]
    providers.invalidate()
    p = providers.registry().get(name) or providers.make(name)
    info = await catalog.refresh(p)
    if info.get("error"):
        raise RuntimeError(f"Signed in, but reading the account failed: {info['error']}")
    if not info.get("email"):
        raise RuntimeError("The sign-in didn't complete. Start again.")
    who = lambda d: (d.get("email"), d.get("org"), d.get("plan"))  # noqa: E731
    twin = next((n for n in [s["type"], *(a["id"] for a in listing())]
                 if n != name and family(n) == s["type"] and who(catalog.get(n)) == who(info)), "")
    if twin and not s["known"]:
        raise RuntimeError(f"That's {info['email']}, which desk already has. The page signs in whichever account your browser is"
                           " using: switch accounts there, or open the link in a private window.")
    if is_extra(name) and not s["known"]:
        settings_store.get().setdefault("ai_accounts", []).append(
            {"id": name, "type": s["type"], "label": s["label"], "created_at": time.time()})
        settings_store.save()
        (home(name) / PENDING).unlink(missing_ok=True)
    providers.invalidate()
    logger.info(f"account {name} signed in, {len(info.get('models') or [])} models")


def signed_in(name: str) -> bool:
    from server import catalog, providers

    if is_extra(name):
        return any(a["id"] == name for a in listing())
    ok = providers.registry()[name].available()[0]
    # Claude Code has no login file everywhere (macOS uses the keychain): trust the account it last reported
    return ok and (name != "claude" or not catalog.get(name) or bool(catalog.get(name).get("email")))


# ---- managing ----------------------------------------------------------------------------------------------
def rename(name: str, label: str) -> bool:
    label = label.strip()[:40]
    if name in TYPES:
        settings_store.update({"ai_labels": {name: label}})
        return True
    for a in settings_store.get().get("ai_accounts") or []:
        if a["id"] == name:
            a["label"] = label
            settings_store.save()
            return True
    return False


def label(name: str) -> str:
    if name in TYPES:
        return (settings_store.get().get("ai_labels") or {}).get(name, "")
    return next((a.get("label", "") for a in listing() if a["id"] == name), "")


def color(name: str) -> str:
    return (settings_store.get().get("ai_colors") or {}).get(name, "")


def set_color(name: str, value: str) -> bool:
    """`value` is "1".."8", "#rrggbb", or "" for the automatic colour."""
    if name not in TYPES and not any(a["id"] == name for a in listing()):
        return False
    if value and not COLOR_RE.fullmatch(value):
        raise ValueError("a colour is 1 to 8 or #rrggbb")
    settings_store.get().setdefault("ai_colors", {})[name] = value.lower()
    settings_store.save()
    return True


def _forget(name: str) -> None:
    from server import catalog, plan_usage

    catalog.drop(name)
    plan_usage.forget(name)
    if is_extra(name):
        shutil.rmtree(home(name), ignore_errors=True)  # links are unlinked, not followed


async def remove(name: str) -> bool:
    """Take an added account off desk and delete its saved login. The main logins stay with their CLI."""
    from server import providers

    if not is_extra(name) or not any(a["id"] == name for a in listing()):
        return False
    await cancel_login(name)
    data = settings_store.get()
    data["ai_accounts"] = [a for a in listing() if a["id"] != name]
    (data.get("ai_colors") or {}).pop(name, None)
    r = data["routing"]
    r["kinds"] = {k: "" if v == name else v for k, v in (r.get("kinds") or {}).items()}
    r["disabled"] = [n for n in r.get("disabled") or [] if n != name]
    settings_store.save()
    await asyncio.to_thread(_forget, name)
    providers.invalidate()
    return True


def sweep() -> None:
    """Delete folders of sign-ins that were never finished (desk restarted in between)."""
    if root().is_dir():
        for d in root().iterdir():
            if (d / PENDING).exists():
                shutil.rmtree(d, ignore_errors=True)
