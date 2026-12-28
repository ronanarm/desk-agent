"""Profiles end to end: a real desk that starts a real second desk for each profile. Fake CLIs stand in for claude and gh."""
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from server import config, profiles
from server.ext import guard

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "main-token"
FAKE_CLAUDE = """#!/bin/sh
F="$CLAUDE_CONFIG_DIR/login"; [ -n "$CLAUDE_CONFIG_DIR" ] || F="$HOME/.claude/login"
if [ "$2" = status ]; then
  [ -f "$F" ] && echo "{\\"loggedIn\\":true,\\"email\\":\\"$(cat "$F")\\"}" || echo '{"loggedIn":false}'; exit 0; fi
if [ "$2" = login ]; then
  echo "Opening browser"; echo "https://claude.example/authorize?x=1"; printf 'Paste code here if prompted > '
  while read code; do case "$code" in *#*) mkdir -p "$(dirname "$F")"; echo "$code" > "$F"; echo; echo "Login successful."; exit 0;; *) echo "That doesn't look like the full code.";; esac; done; fi
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def desk(tmp_path_factory):
    d, port = tmp_path_factory.mktemp("profiles"), free_port()
    for x in ("home", "bin"):
        (d / x).mkdir()
    (d / "bin/claude").write_text(FAKE_CLAUDE)
    (d / "bin/claude").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DESK_", "CLAUDE", "CODEX", "ANTI"))}
    env.update({"HOME": str(d / "home"), "DESK_ENABLE_MOCK": "1", "DESK_DATA_DIR": str(d / "data"), "DESK_WORKDIR_ROOT": str(d / "work"),
                "DESK_PROJECTS_ROOT": str(d / "home/Projects"), "DESK_BROWSER_PROFILE": str(d / "b"), "DESK_SCHEDULER_TICK_SECS": "0.2",
                "DESK_HOST": "127.0.0.1", "DESK_TOKEN": TOKEN, "DESK_ARTIFACT_PORT": str(free_port()), "CLAUDE_CLI_PATH": str(d / "bin/claude"),
                "ANTHROPIC_API_KEY": "sk-main-secret", "GH_TOKEN": "gh-main-secret", "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin"})
    proc = subprocess.Popen([sys.executable, "-m", "server", "serve", "--port", str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with httpx.Client(base_url=f"http://localhost:{port}", timeout=40, headers={"Authorization": f"Bearer {TOKEN}"}) as c:
            for _ in range(100):
                try:
                    c.get("/api/health").raise_for_status()
                    break
                except httpx.HTTPError:
                    time.sleep(.1)
            c.dir, c.port, c.proc = d, port, proc
            c.post("/api/profiles", json={"name": "Work"}).raise_for_status()
            yield c
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(30)


def ok(r):
    r.raise_for_status()
    return r.json()


def test_chats_logins_and_memory_stay_in_their_profile(desk):
    ok(desk.post("/api/command", json={"text": "personal errand", "mode": "task", "provider": "mock"}))
    ok(desk.post("/p/work/api/command", json={"text": "quarterly plan", "mode": "task", "provider": "mock"}))
    ok(desk.post("/p/work/api/memory", json={"text": "The client is Acme"}))
    ok(desk.post("/api/vault", json={"service": "bank", "username": "me", "password": "pw"}))
    mine, work = (json.dumps(ok(desk.get(f"{p}/api/tasks"))) for p in ("", "/p/work"))
    assert "personal errand" in mine and "quarterly plan" not in mine
    assert "quarterly plan" in work and "personal errand" not in work
    assert "Acme" not in desk.get("/api/memory").text and "Acme" in desk.get("/p/work/api/memory").text
    assert "bank" in desk.get("/api/devices").text and "bank" not in desk.get("/p/work/api/devices").text


def test_signing_in_is_per_profile(desk):
    who = lambda p: next(a for a in ok(desk.get(f"{p}/api/signin"))["items"] if a["tool"] == "claude")  # noqa: E731
    assert not who("/p/work")["signed_in"]
    s = ok(desk.post("/p/work/api/signin/claude"))
    assert s["url"] == "https://claude.example/authorize?x=1" and s["paste"] and s["state"] == "waiting"
    s = ok(desk.post("/p/work/api/signin/claude/code", json={"code": "half"}))
    assert s["state"] == "waiting" and "full code" in s["message"]
    assert ok(desk.post("/p/work/api/signin/claude/code", json={"code": "me@work#1"}))["state"] == "done"
    assert who("/p/work")["who"] == "me@work#1" and not who("")["signed_in"]


def test_only_the_signed_in_operator_gets_through(desk):
    url = f"http://localhost:{desk.port}/p/work"
    assert httpx.get(url + "/api/tasks").status_code == 401
    assert httpx.get(url + "/api/tasks", cookies={"desk_token": "nope"}).status_code == 401
    r = httpx.get(url + "/api/tasks", cookies={"desk_token": TOKEN})
    assert r.status_code == 200 and "set-cookie" not in r.headers
    assert httpx.post(url + "/api/memory", json={"text": "x"}, cookies={"desk_token": TOKEN}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert httpx.get(f"http://localhost:{desk.port}/api/profiles").status_code == 401
    own = (desk.dir / "data/profiles/work/data/token").read_text()  # an MCP client set up for this profile only
    assert httpx.get(url + "/api/tasks", headers={"Authorization": f"Bearer {own}"}).status_code == 200
    assert httpx.get(f"http://localhost:{desk.port}/api/tasks", headers={"Authorization": f"Bearer {own}"}).status_code == 401
    assert desk.get("/p/nobody/api/tasks").status_code == 404


def test_live_updates_uploads_and_pages_pass_through(desk):
    from websockets.sync.client import connect

    with connect(f"ws://localhost:{desk.port}/p/work/ws/events?token={TOKEN}") as ws:
        assert json.loads(ws.recv(10))["type"] == "snapshot"
        ws.send("ping")
        assert json.loads(ws.recv(10))["type"] == "pong"
    blob = os.urandom(3_000_000)
    up = ok(desk.post("/p/work/api/uploads?name=a b.bin", content=blob, headers={"Content-Type": "application/octet-stream"}))
    path = next(v for v in up.values() if isinstance(v, str) and "/" in v)
    assert str(desk.dir / "data/profiles/work") in path and Path(path).read_bytes() == blob
    r = desk.get("/p/work/")
    assert r.status_code == 303 and r.headers["location"] == "/?profile=work"
    folder = ok(desk.post("/p/work/api/projects/new", json={"name": "site"}))["path"]
    assert folder.startswith(str(desk.dir / "home/Projects-work"))
    Path(folder, "index.html").write_text("<h1>hello</h1>")
    page = ok(desk.post("/p/work/api/artifact-url", json={"root": folder, "path": "index.html"}))["url"]
    assert httpx.get(page).text == "<h1>hello</h1>"


def test_the_environment_carries_no_other_login(desk):
    pid = next(int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit() and _env(p).get("DESK_PROFILE") == "work") if Path("/proc").exists() else None
    if pid is None:
        pytest.skip("needs /proc")
    env = _env(Path(f"/proc/{pid}"))
    assert not {"ANTHROPIC_API_KEY", "GH_TOKEN", "DESK_TOKEN"} & set(env) and "secret" not in " ".join(env.values())
    home = desk.dir / "data/profiles/work/home"
    assert env["HOME"] == str(home) and env["CLAUDE_CONFIG_DIR"] == str(home / ".claude")


def _env(p):
    try:
        return dict(x.split("=", 1) for x in (p / "environ").read_text().split("\0") if "=" in x)
    except OSError:
        return {}


def test_names_and_removal(desk):
    assert desk.post("/api/profiles", json={"name": "work"}).status_code == 400
    assert desk.post("/api/profiles", json={"name": " "}).status_code == 400
    p = ok(desk.post("/api/profiles", json={"name": "Client: Zoë & co"}))
    assert re.fullmatch(r"[a-z0-9-]+", p["id"])
    ok(desk.get(f"/p/{p['id']}/api/health"))
    ok(desk.patch("/p/work/api/profiles/main", json={"name": "Personal"}))  # the list is shared, whichever profile asks
    assert [x["name"] for x in ok(desk.get("/api/profiles"))["items"]] == ["Personal", "Work", "Client: Zoë & co"]
    kept = Path(ok(desk.delete(f"/api/profiles/{p['id']}"))["kept"])
    assert (kept / "data/config.json").exists() and desk.get(f"/p/{p['id']}/api/health").status_code == 404
    assert desk.delete("/api/profiles/main").status_code == 404


def test_a_crashed_profile_comes_back_and_none_outlives_the_desk(desk):  # last: it kills the desk
    def pids():
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout.split("\n")
        return [int(a) for a, b in (x.split() for x in out if x.strip()) if int(b) == desk.proc.pid]
    ok(desk.get("/p/work/api/health"))
    before = pids()
    assert before
    for p in before:
        os.kill(p, signal.SIGKILL)
    assert "quarterly plan" in desk.get("/p/work/api/tasks").text
    kids = pids()
    desk.proc.kill()
    desk.proc.wait()
    for _ in range(100):
        if not any(Path(f"/proc/{p}/cmdline").exists() if Path("/proc").exists() else False for p in kids):
            return
        time.sleep(.1)
    raise AssertionError("a profile kept running without its desk")


def test_what_keeps_a_profile_awake(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.setattr(config, "PARENT_DATA", tmp_path)
    data = tmp_path / "profiles/x/data"
    data.mkdir(parents=True)
    (data / "config.json").write_text('{"briefing":{"enabled":false}}')
    assert profiles.peek({"id": "x"}) == {"attn": 0, "busy": 0, "work": False}
    con = sqlite3.connect(data / "desk.db")
    con.executescript("CREATE TABLE tasks(status);CREATE TABLE goals(status);CREATE TABLE schedules(enabled);INSERT INTO goals VALUES('blocked')")
    assert profiles.peek({"id": "x"}) == {"attn": 1, "busy": 0, "work": False}
    con.executescript("INSERT INTO schedules VALUES(1)")
    assert profiles.peek({"id": "x"})["work"]


def test_guard_keeps_agents_out_of_other_profiles(tmp_path, monkeypatch):
    main, real = tmp_path / "data", tmp_path / "real"
    work = main / "profiles/work/data"
    was = guard._data, guard._managed
    monkeypatch.setattr(guard, "_roots", lambda cwd, wt: [str(main), "/nowhere"])  # tmp_path is under /tmp, which is always writable
    write = lambda p: guard._write(str(p), "/nowhere", guard._roots("", None))[0]  # noqa: E731
    try:
        guard.configure([str(main)])
        assert write(work / "vault.enc") == "block" and write(main / "uploads/x") == "allow"
        monkeypatch.setenv("DESK_PROFILE", "work")
        monkeypatch.setenv("DESK_REAL_HOME", str(real))
        guard.configure([str(work)])
        assert write(main / "profiles/client/home/.claude/x") == "block" and write(main / "vault.enc") == "block"
        assert write(real / ".ssh/id_rsa") == "block" and write(work / "uploads/x") == "allow"
    finally:
        guard._data, guard._managed = was
