"""Profiles: separate desks (work, personal, a client) behind one address.

A profile is a second desk process with its own home folder and data folder, so everything a login touches is its own:
Claude Code, Codex, gh, git, the vault, browser cookies, mail, MCP servers, chats, memory and settings. Nothing in the
rest of the code has to know. The desk you open (the "main" profile) starts those processes when needed, puts idle ones
to sleep, and forwards /p/<id>/… to them.

This separates accounts, not trust: every profile runs as the same system user.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException
from loguru import logger
from pydantic import BaseModel
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, RedirectResponse

from . import config

MAIN = "main"
HUES = (215, 150, 280, 35, 340, 185)
IDLE_SECS = 900  # a profile with nothing to do and nobody looking stops after this long
TICK_SECS = 20
START_SECS = 60
# Settings of the desk as a whole, answered by the main process whichever profile asks.
SHARED = re.compile(r"/api/(auth|login|logout|account|update|profiles|setup/remote)(/|$)")
# What must not leak from the main desk's environment (or its .env) into a profile.
PRIVATE = re.compile(r"API_?KEY|TOKEN|SECRET|PASSW|CREDENTIAL|^(ANTHROPIC|CLAUDE|OPENAI|CODEX|GEMINI|GOOGLE|GCLOUD|CLOUDSDK|AWS|AZURE|"
                     r"GH|GITHUB|GITLAB|GIT|SSH|KUBECONFIG|DOCKER_CONFIG|NPM_CONFIG|ANTIGRAVITY|XDG_(CONFIG|DATA|CACHE|STATE)_)")
CLIS = {"claude": "CLAUDE_CLI_PATH", "codex": "CODEX_CLI_PATH", "gemini": "GEMINI_CLI_PATH", "antigravity": "ANTIGRAVITY_CLI_PATH"}
HOP = {b"connection", b"keep-alive", b"transfer-encoding", b"upgrade", b"proxy-connection", b"te", b"trailer"}


# ---- the list -------------------------------------------------------------
def _root() -> Path:
    return config.PARENT_DATA / "profiles"


def _load() -> dict:
    try:
        d = json.loads((config.PARENT_DATA / "profiles.json").read_text())
    except (OSError, ValueError):
        d = {}
    return {"main": {"name": "Main", "hue": 18, **(d.get("main") or {})}, "items": d.get("items") or []}


def _save(d: dict) -> None:
    path = config.PARENT_DATA / "profiles.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2))
    tmp.chmod(0o600)
    tmp.replace(path)


def items() -> list[dict]:
    return _load()["items"]


def find(ident: str) -> Optional[dict]:
    return next((p for p in items() if ident and ident in (p["id"], p["name"])), None)


def current_name() -> str:
    """This process's profile name, or '' in the main desk."""
    return (find(config.PROFILE) or {"name": config.PROFILE})["name"] if config.PROFILE else ""


def _dir(p: dict) -> Path:
    return _root() / p["id"]


def _claude_dir(p: dict) -> Path:
    return Path(p["claude_dir"]) if p.get("claude_dir") else _dir(p) / "home" / ".claude"


def create(name: str, hue: Optional[int] = None, projects_root: str = "", claude_dir: str = "") -> dict:
    from . import projects_home, settings_store

    name = " ".join(name.split())[:40]
    d = _load()
    if not name:
        raise ValueError("Give the profile a name")
    if name.lower() in {x["name"].lower() for x in [d["main"], *d["items"]]}:
        raise ValueError(f"There is already a profile called {name}")
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "profile"
    ident, n = base, 2
    while ident == MAIN or any(x["id"] == ident for x in d["items"]) or (_root() / ident).exists():
        ident, n = f"{base}-{n}", n + 1
    claude = Path(claude_dir.strip()).expanduser() if claude_dir.strip() else None
    if claude and not claude.is_dir():
        raise ValueError(f"No such folder: {claude}")
    root = projects_home.root()
    where = Path(projects_root.strip()).expanduser() if projects_root.strip() else root.with_name(f"{root.name}-{ident}")
    if not where.is_absolute():
        raise ValueError("The projects folder must be a full path")
    p = {"id": ident, "name": name, "hue": HUES[len(d["items"]) % len(HUES)] if hue is None else hue % 360,
         "projects_root": str(where), "claude_dir": str(claude.resolve()) if claude else "", "created_at": time.time()}
    where.mkdir(parents=True, exist_ok=True)
    home, data = _dir(p) / "home", _dir(p) / "data"
    for folder in (_root(), _dir(p), home, data, home / ".ssh"):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o700)
    # ssh finds its files through the system account, not $HOME, so git is pointed at this folder instead (GIT_SSH_COMMAND)
    ssh = home / ".ssh"
    (ssh / "config").write_text("".join(f'IdentityFile "{ssh / k}"\n' for k in ("id_ed25519", "id_rsa"))
                                + f'IdentitiesOnly yes\nUserKnownHostsFile "{ssh / "known_hosts"}"\n')
    (ssh / "config").chmod(0o600)
    mine = settings_store.get()
    (data / "config.json").write_text(json.dumps({
        "setup_complete": True, "operator": {"name": mine["operator"].get("name", "")}, "notify": mine["notify"],
        "briefing": {"enabled": False}, "update": {"mode": "off"}}, indent=2))
    (data / "config.json").chmod(0o600)
    d["items"].append(p)
    _save(d)
    return p


def edit(ident: str, name: Optional[str], hue: Optional[int]) -> dict:
    d = _load()
    p = d["main"] if ident == MAIN else next((x for x in d["items"] if x["id"] == ident), None)
    if p is None:
        raise KeyError(ident)
    if name is not None:
        name = " ".join(name.split())[:40]
        if not name or any(x is not p and x["name"].lower() == name.lower() for x in [d["main"], *d["items"]]):
            raise ValueError("Pick a name no other profile has")
        p["name"] = name
    if hue is not None:
        p["hue"] = hue % 360
    _save(d)
    return p


async def remove(ident: str) -> Path:
    """Take a profile off the list. Its folder is set aside, never deleted: it may hold the only copy of a login."""
    d = _load()
    p = next((x for x in d["items"] if x["id"] == ident), None)
    if not p:
        raise KeyError(ident)
    d["items"].remove(p)
    _save(d)  # first, so nothing starts it again
    async with _lock(ident):
        await _stop(ident)
    aside = _root() / ".removed" / f"{ident}-{int(time.time())}"
    aside.parent.mkdir(exist_ok=True)
    if _dir(p).exists():
        shutil.move(str(_dir(p)), str(aside))
    return aside


# ---- a profile's environment ------------------------------------------------
def env_for(p: dict, port: int = 0) -> dict[str, str]:
    """The environment a profile's desk, its agents and `desk-agent profile <name> -- cmd` run in."""
    from . import providers

    real, home, data = Path.home(), _dir(p) / "home", _dir(p) / "data"
    env = {k: v for k, v in os.environ.items() if not PRIVATE.search(k)}
    for name, var in CLIS.items():  # found here: under the profile's home the usual places are empty
        if path := providers._builtin[name].binary() or os.environ.get(var, ""):
            env[var] = path
    if not env.get("PLAYWRIGHT_BROWSERS_PATH"):
        for shots in (real / ".cache/ms-playwright", real / "Library/Caches/ms-playwright"):
            if shots.is_dir():
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(shots)
    env.update({
        "HOME": str(home), "PATH": f"{real / '.local/bin'}{os.pathsep}{env.get('PATH', os.defpath)}", "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CONFIG_DIR": str(_claude_dir(p)), "CLAUDE_PROJECTS_DIR": str(_claude_dir(p) / "projects"),
        "GIT_SSH_COMMAND": f"ssh -F {shlex.quote(str(home / '.ssh/config'))}",
        "DESK_PROFILE": p["id"], "DESK_PARENT_DATA": str(config.PARENT_DATA), "DESK_REAL_HOME": str(real),
        "DESK_PARENT_HOST": config.HOST, "DESK_PARENT_PORT": str(config.PORT), "DESK_HOST": "127.0.0.1", "DESK_PORT": str(port or config.PORT),
        "DESK_ARTIFACT_PORT": str(config.ARTIFACT_PORT), "DESK_DATA_DIR": str(data), "DESK_WORKDIR_ROOT": str(_dir(p) / "workdirs"),
        "DESK_BROWSER_PROFILE": str(_dir(p) / "browser"), "DESK_PROJECTS_ROOT": p["projects_root"], "DESK_RECORDINGS_DIR": "",
        "DESK_VAULT_PATH": "", "DESK_VAULT_KEY": "", "DESK_MODELS_DIR": str(config.MODELS_DIR),
        "KEYRING_SERVICE": f"{config.KEYRING_SERVICE}-{p['id']}"})
    return env


# ---- what a profile is doing, read from its database so a sleeping one can stay asleep -------------------------
def _count(db: Path, *queries: str) -> int:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
    try:
        n = 0
        for q in queries:
            try:
                n += con.execute(q).fetchone()[0]
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc):
                    raise
        return n
    finally:
        con.close()


def peek(p: dict) -> dict:
    """{attn: things waiting on you, busy: runs in progress, work: whether it must stay awake}"""
    data = _dir(p) / "data"
    try:
        briefing = bool(json.loads((data / "config.json").read_text()).get("briefing", {}).get("enabled", True))
    except (OSError, ValueError):
        briefing = False
    if not (db := data / "desk.db").exists():
        return {"attn": 0, "busy": 0, "work": briefing}
    try:
        waiting = _count(db, "SELECT COUNT(*) FROM tasks WHERE status='waiting_for_human'")
        busy = _count(db, "SELECT COUNT(*) FROM tasks WHERE status IN ('queued','running')")
        later = _count(db, "SELECT COUNT(*) FROM goals WHERE status='active'", "SELECT COUNT(*) FROM schedules WHERE enabled=1",
                       "SELECT COUNT(*) FROM backlog WHERE status IN ('todo','running')")
        attn = waiting + _count(db, "SELECT COUNT(*) FROM goals WHERE status='blocked'")
        return {"attn": attn, "busy": busy, "work": briefing or bool(waiting or busy or later)}
    except sqlite3.Error as exc:
        logger.warning(f"profile {p['id']}: can't read its database: {exc}")
        return {"attn": 0, "busy": 0, "work": True}


async def busy() -> bool:
    """Whether any other profile is in the middle of something a restart would interrupt."""
    for p in items():
        if (await asyncio.to_thread(peek, p))["busy"]:
            return True
    return False


# ---- processes --------------------------------------------------------------
class _Desk:
    def __init__(self, proc: asyncio.subprocess.Process, port: int):
        self.proc, self.port, self.token, self.used, self.open = proc, port, "", time.time(), 0


_desks: dict[str, _Desk] = {}
_locks: dict[str, asyncio.Lock] = {}
_client: Optional[httpx.AsyncClient] = None
_task: Optional[asyncio.Task] = None


def _lock(ident: str) -> asyncio.Lock:
    return _locks.setdefault(ident, asyncio.Lock())


def _alive(ident: str) -> Optional[_Desk]:
    d = _desks.get(ident)
    return d if d and d.proc.returncode is None and d.token else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def ensure(p: dict) -> _Desk:
    """The profile's running desk, started if it is asleep."""
    if d := _alive(p["id"]):
        d.used = time.time()
        return d
    async with _lock(p["id"]):
        if d := _alive(p["id"]):
            return d
        if not find(p["id"]) or _task is None:
            raise RuntimeError("the profile was removed or desk is shutting down")
        from . import artifact_site

        data, port = _dir(p) / "data", _free_port()
        data.mkdir(parents=True, exist_ok=True)
        key = data / "artifact.key"  # this process serves everyone's artifact pages, so both must sign links alike
        key.touch(0o600)
        key.write_bytes(artifact_site._KEY)
        began = time.time()
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "server", "serve", cwd=config.BASE_DIR, env=env_for(p, port),
                                                    stdin=asyncio.subprocess.DEVNULL)
        d = _desks[p["id"]] = _Desk(proc, port)
        try:
            while True:
                if proc.returncode is not None:
                    raise RuntimeError(f"it exited with code {proc.returncode}; see desk's log")
                try:
                    r = await _http().get(f"http://127.0.0.1:{port}/api/auth", timeout=5)
                    if r.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if time.time() - began > START_SECS:
                    raise RuntimeError("it took too long to start")
                await asyncio.sleep(.1)
            d.token = (data / "token").read_text().strip()
        except BaseException:
            await _stop(p["id"])
            raise
        logger.info(f"profile {p['id']} started in {time.time() - began:.1f}s on port {port}")
        d.used = time.time()
        return d


async def _stop(ident: str) -> None:
    d = _desks.pop(ident, None)
    if not d or d.proc.returncode is not None:
        return
    try:
        d.proc.terminate()
        await asyncio.wait_for(d.proc.wait(), 20)
    except asyncio.TimeoutError:
        d.proc.kill()
        await d.proc.wait()
    except ProcessLookupError:
        pass


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=10), trust_env=False, follow_redirects=False,
                                    limits=httpx.Limits(max_connections=None, max_keepalive_connections=20))
    return _client


async def _supervise() -> None:
    """Wake profiles that have something to do (a schedule, a goal, a crash mid-run) and let idle ones sleep."""
    while True:
        for p in items():
            try:
                d, state = _alive(p["id"]), await asyncio.to_thread(peek, p)
                if not d and state["work"]:
                    await ensure(p)
                elif d and not state["work"] and not d.open and time.time() - d.used > IDLE_SECS:
                    async with _lock(p["id"]):
                        if not d.open and time.time() - d.used > IDLE_SECS:
                            await _stop(p["id"])
                            logger.info(f"profile {p['id']} is idle: stopped until it is opened")
            except Exception as exc:  # noqa: BLE001 — one broken profile must not stop the others
                logger.warning(f"profile {p['id']}: {exc}")
        await asyncio.sleep(TICK_SECS)


async def start() -> None:
    global _task
    _locks.clear()  # a restart may run on a new event loop
    _task = asyncio.create_task(_supervise())


async def stop() -> None:
    global _task, _client
    if _task:
        _task.cancel()
        _task = None
    await asyncio.gather(*(_stop(i) for i in list(_desks)))
    if _client:
        await _client.aclose()
        _client = None


async def follow_parent() -> None:
    """In a profile's process: stop when the main desk is gone, however it went."""
    import signal

    parent = os.getppid()
    while os.getppid() == parent:
        await asyncio.sleep(2)
    os.kill(os.getpid(), signal.SIGTERM)


# ---- /p/<id>/… --------------------------------------------------------------
class Gateway:
    """Outermost ASGI layer of the main desk: forwards /p/<id>/… to that profile. Everything else passes untouched."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        m = re.match(r"/p/([a-z0-9-]+)(/.*)?$", scope.get("path", "")) if scope["type"] in ("http", "websocket") and not config.PROFILE else None
        if not m:
            return await self.app(scope, receive, send)
        ident, rest = m[1], m[2] or "/"
        if SHARED.match(rest):
            return await self.app({**scope, "path": rest, "raw_path": rest.encode()}, receive, send)
        p = next((x for x in items() if x["id"] == ident), None)
        ws = scope["type"] == "websocket"
        if not p:
            return await (_close(send, 4404) if ws else JSONResponse({"detail": "This profile no longer exists"}, 404)(scope, receive, send))
        if not ws and rest in ("/", "/setup"):
            return await RedirectResponse(f"{rest}?profile={ident}", 303)(scope, receive, send)
        from . import main

        conn = HTTPConnection(scope)
        # Signed in here means signed in there. Anyone else is judged by the profile itself: its own token (MCP clients)
        # or a signed link (answer buttons in notifications).
        known = main._authorized(conn.headers, conn.cookies, conn.query_params)
        try:
            d = await ensure(p)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"profile {ident} didn't start: {exc}")
            return await (_close(send, 1013) if ws else JSONResponse({"detail": f"{p['name']} didn't start: {exc}"}, 503)(scope, receive, send))
        d.open += 1
        try:
            await (_socket if ws else _forward)(scope, receive, send, d, rest, known, ident)
        finally:
            d.open -= 1
            d.used = time.time()


async def _close(send: Any, code: int) -> None:
    await send({"type": "websocket.close", "code": code})


async def _forward(scope: dict, receive: Any, send: Any, d: _Desk, rest: str, known: bool, ident: str) -> None:
    from . import main

    drop = HOP | {b"cookie"} | ({b"authorization", b"origin"} if known else set())
    headers = [(k, v) for k, v in scope["headers"] if k.lower() not in drop]
    names = {k.lower() for k, _ in headers}
    if known:
        headers.append((b"authorization", f"Bearer {d.token}".encode()))
    if b"x-forwarded-proto" not in names:
        headers.append((b"x-forwarded-proto", scope["scheme"].encode()))
    if b"x-forwarded-for" not in names and (scope.get("client") or ("127.0.0.1",))[0] not in ("127.0.0.1", "::1"):
        headers.append((b"x-forwarded-for", scope["client"][0].encode()))
    raw = (scope.get("raw_path") or b"").split(b"?")[0].decode("latin-1")
    path = raw[len(f"/p/{ident}"):] if raw.startswith(f"/p/{ident}/") else rest
    query = scope.get("query_string", b"").decode("latin-1")

    async def body():
        while True:
            m = await receive()
            if m["type"] != "http.request":
                raise httpx.ReadError("the browser went away")
            if m.get("body"):
                yield m["body"]
            if not m.get("more_body"):
                return
    has_body = b"content-length" in names or any(k.lower() == b"transfer-encoding" for k, _ in scope["headers"])
    def request(to: _Desk) -> httpx.Request:
        return _http().build_request(scope["method"], f"http://127.0.0.1:{to.port}{path}{'?' + query if query else ''}", headers=headers,
                                     content=body() if has_body else None)
    try:
        try:
            res = await _http().send(request(d), stream=True)
        except httpx.TransportError:
            await asyncio.sleep(.3)  # it may have just died: a read can safely be asked again of a fresh one
            if scope["method"] not in ("GET", "HEAD") or _alive(ident) or not (p := find(ident)):
                raise
            d = await ensure(p)
            headers = [(k, f"Bearer {d.token}".encode() if known and k == b"authorization" else v) for k, v in headers]
            res = await _http().send(request(d), stream=True)
    except httpx.HTTPError as exc:
        return await JSONResponse({"detail": f"The profile isn't answering: {type(exc).__name__}"}, 502)(scope, receive, send)
    try:
        out = []
        for k, v in res.headers.raw:
            low = k.lower()
            if low in HOP:
                continue
            if low == b"set-cookie":  # signing in is the main desk's business: a phone link it accepted signs you in here
                if not v.startswith(f"desk_token={d.token}".encode()) or not main.TOKEN:
                    continue
                v = v.replace(d.token.encode(), main.TOKEN.encode(), 1)
            elif low == b"location" and v.startswith(b"/") and not v.startswith(b"//"):
                target, _, frag = v.decode("latin-1").partition("#")
                v = f"{target}{'&' if '?' in target else '?'}profile={ident}{'#' + frag if frag else ''}".encode("latin-1")
            out.append((low, v))
        await send({"type": "http.response.start", "status": res.status_code, "headers": out})
        async for chunk in res.aiter_raw():
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b""})
    finally:
        await res.aclose()


async def _socket(scope: dict, receive: Any, send: Any, d: _Desk, rest: str, known: bool, ident: str) -> None:
    import websockets

    await receive()  # websocket.connect
    if not known:
        return await _close(send, 4401)
    try:
        up = await websockets.connect(f"ws://127.0.0.1:{d.port}{rest}?{urlencode({'token': d.token})}", max_size=None, ping_interval=30)
    except (OSError, asyncio.TimeoutError, websockets.WebSocketException):
        return await _close(send, 1013)
    await send({"type": "websocket.accept"})

    async def down() -> None:
        async for msg in up:
            await send({"type": "websocket.send", **({"text": msg} if isinstance(msg, str) else {"bytes": msg})})

    async def upward() -> None:
        while (m := await receive())["type"] == "websocket.receive":
            await up.send(m["text"] if m.get("text") is not None else m["bytes"])
    tasks = [asyncio.create_task(down()), asyncio.create_task(upward())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if not tasks[1].done():  # the profile hung up first: pass it on, and the page reconnects
            await _close(send, up.close_code if up.close_code and up.close_code >= 4000 else 1012)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await up.close()


# ---- API --------------------------------------------------------------------
router = APIRouter(prefix="/api/profiles", tags=["profiles"])


class ProfileIn(BaseModel):
    name: str
    hue: Optional[int] = None
    projects_root: str = ""
    claude_dir: str = ""


class ProfilePatch(BaseModel):
    name: Optional[str] = None
    hue: Optional[int] = None


@router.get("")
async def listing() -> dict:
    from . import main, projects_home

    d = _load()
    rows = await main.db._one("SELECT (SELECT COUNT(*) FROM tasks WHERE status='waiting_for_human')"
                              " + (SELECT COUNT(*) FROM goals WHERE status='blocked') AS attn,"
                              " (SELECT COUNT(*) FROM tasks WHERE status IN ('queued','running')) AS busy")
    states = await asyncio.gather(*(asyncio.to_thread(peek, p) for p in d["items"]))
    root = projects_home.root()
    return {"items": [{"id": MAIN, **d["main"], **rows, "awake": True}]
            + [{**p, "attn": s["attn"], "busy": s["busy"], "awake": bool(_alive(p["id"]))} for p, s in zip(d["items"], states)],
            "projects_base": str(root.with_name(root.name + "-"))}


@router.post("")
async def add(body: ProfileIn) -> dict:
    try:
        return await asyncio.to_thread(create, body.name, body.hue, body.projects_root, body.claude_dir)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@router.patch("/{ident}")
async def patch(ident: str, body: ProfilePatch) -> dict:
    try:
        return edit(ident, body.name, body.hue)
    except KeyError:
        raise HTTPException(404, "no such profile")
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/{ident}")
async def delete(ident: str) -> dict:
    p = next((x for x in items() if x["id"] == ident), None)
    if not p:
        raise HTTPException(404, "no such profile")
    if (await asyncio.to_thread(peek, p))["busy"]:
        raise HTTPException(409, "Something is running in this profile. Stop it first.")
    return {"ok": True, "kept": str(await remove(ident))}
