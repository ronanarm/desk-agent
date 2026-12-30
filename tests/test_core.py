import asyncio
import base64
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import providers
from server.director import parse_json
from server.orchestrator import classify, extract_question, pick_tier, split_summary


def wait_for(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


@pytest.fixture(scope="module")
def client():
    from server.main import app

    with TestClient(app, base_url="http://localhost:8088") as c:
        yield c


def test_classify_and_tier():
    assert classify("fix the bug in my python script") == "code"
    assert classify("research the latest news on fusion") == "research"
    assert classify("log in to the portal and download my invoice") == "web"
    assert classify("log in to the portal and download my invoice", cwd="/proj") == "code"
    assert classify("each dungeon gets a unique entrance portal") == "ask"
    assert classify("what is 2+2") == "ask"
    assert pick_tier("what is 2+2", "ask") == "fast"
    assert pick_tier("design a comprehensive architecture", "code") == "deep"
    assert pick_tier("open it in the studio for me", "ask", "/projects/game") == "standard"


def test_summary_and_question_parsing():
    s, body = split_summary("Long report here.\n\nSUMMARY: Short version.")
    assert s == "Short version." and body == "Long report here."
    assert extract_question("QUESTION: which repo?") == "which repo?"
    assert extract_question("All good. SUMMARY: done") == ""
    assert parse_json('sure! ```json\n{"status":"done","tasks":[]}\n```')["status"] == "done"


def test_router_prefers_mock_and_respects_modes():
    p, _ = providers.route("code", "deep")
    assert p.name == "mock"
    p, _ = providers.route("code", "deep", prefer="claude")  # unavailable → falls through
    assert p.name == "mock"


def test_task_lifecycle(client):
    r = client.post("/api/command", json={"text": "what is the capital of France", "mode": "ask"})
    assert r.status_code == 200, r.text
    tid = r.json()["task"]["id"]
    t = wait_for(lambda: (x := client.get(f"/api/tasks/{tid}").json())["status"] == "completed" and x)
    assert t["provider"] == "mock" and t["summary"].startswith("Mock answer")
    assert t["cost_usd"] > 0
    f = client.post(f"/api/tasks/{tid}/followup", json={"text": "and Germany?"}).json()
    wait_for(lambda: client.get(f"/api/tasks/{f['id']}").json()["status"] == "completed")


def test_human_in_the_loop(client):
    tid = client.post("/api/tasks", json={"goal": "ASK_ME something", "kind": "ask"}).json()["id"]
    wait_for(lambda: client.get(f"/api/tasks/{tid}").json()["status"] == "waiting_for_human")
    assert "colour" in client.get(f"/api/tasks/{tid}").json()["question"]
    r = client.post(f"/api/tasks/{tid}/answer", json={"reply": "blue"})
    assert r.status_code == 200 and r.json()["status"] != "waiting_for_human" and not r.json()["question"]
    t = wait_for(lambda: (x := client.get(f"/api/tasks/{tid}").json())["status"] == "completed" and x)
    assert "reply" in t["summary"]
    assert [(x["q"], x["a"], x["by"]) for x in t["meta"]["qa"]] == [("Which colour should I use?", "blue", "you")]


def test_failure_and_retry(client):
    tid = client.post("/api/tasks", json={"goal": "FAIL_ME", "kind": "ask"}).json()["id"]
    t = wait_for(lambda: (x := client.get(f"/api/tasks/{tid}").json())["status"] == "failed" and x)
    assert "mock failure" in t["summary"]
    assert client.post(f"/api/tasks/{tid}/retry").json()["id"] != tid


def test_thread_rename_archive_delete(client):
    tid = client.post("/api/command", json={"text": "what is the capital of Spain", "mode": "ask"}).json()["task"]["id"]
    wait_for(lambda: client.get(f"/api/tasks/{tid}").json()["status"] == "completed")
    f = client.post(f"/api/tasks/{tid}/followup", json={"text": "and Portugal?"}).json()
    wait_for(lambda: client.get(f"/api/tasks/{f['id']}").json()["status"] == "completed")
    assert client.post(f"/api/threads/{tid}/rename", json={"text": "Capitals"}).json()["ok"]
    assert client.get(f"/api/tasks/{tid}").json()["title"] == "Capitals"
    client.post(f"/api/threads/{tid}/archive", json={"archived": True})
    assert client.get(f"/api/tasks/{tid}").json()["meta"]["archived"] is True
    client.post(f"/api/threads/{tid}/archive", json={"archived": False})
    assert "archived" not in client.get(f"/api/tasks/{tid}").json()["meta"]
    assert client.delete(f"/api/threads/{tid}").json()["deleted"] == 2
    assert client.get(f"/api/tasks/{tid}").status_code == 404
    assert client.get(f"/api/tasks/{f['id']}").status_code == 404


def test_goal_runs_to_completion(client):
    g = client.post("/api/goals", json={"objective": "learn about widgets", "max_usd": 1}).json()
    done = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["status"] == "done" and x, timeout=15)
    assert done["report"] == "All done."
    assert len(done["tasks"]) >= 1 and all(t["status"] == "completed" for t in done["tasks"])
    mems = client.get("/api/memory", params={"q": "mock learned"}).json()["memories"]
    assert any("mock learned fact" in m["text"] for m in mems)


def test_goal_budget_pauses(client):
    g = client.post("/api/goals", json={"objective": "expensive thing", "max_usd": 0}).json()
    p = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["status"] == "paused" and x)
    assert "Budget" in p["question"]
    assert client.post(f"/api/goals/{g['id']}/cancel").json()["status"] == "cancelled"


def test_goal_missing_workspace_asks_instead_of_looping(client, tmp_path):
    g = client.post("/api/goals", json={"objective": "CODE_TASK speed up the game", "workspace": "/nonexistent/arcasia", "max_usd": 1}).json()
    b = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["status"] == "blocked" and x)
    assert "doesn't exist" in b["question"] and b["steps"] == 0  # no planner call was spent
    assert client.post(f"/api/goals/{g['id']}/answer", json={"reply": "/still/not/here"}).status_code == 400
    proj = tmp_path / "arcasia"
    proj.mkdir()
    ans = client.post(f"/api/goals/{g['id']}/answer", json={"reply": str(proj)}).json()
    assert ans["status"] == "active" and not ans["question"]
    assert ans["meta"]["qa"][-1]["a"] == str(proj) and "doesn't exist" in ans["meta"]["qa"][-1]["q"]
    done = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["status"] == "done" and x, timeout=15)
    assert done["workspace"] == str(proj) and done["tasks"][0]["cwd"] == str(proj)


def test_goal_workspace_resolves_by_project_name(client, tmp_path):
    from server import spaces

    proj = tmp_path / "code" / "Arcasia"
    proj.mkdir(parents=True)
    old = client.get("/api/settings").json()["projects"]
    client.put("/api/settings", json={"projects": [str(proj)]})
    try:
        assert spaces.resolve_folder("/home/someone/arcasia") == (str(proj.resolve()), [str(proj.resolve())])
        assert spaces.resolve_folder(str(proj))[0] == str(proj)
        assert spaces.resolve_folder("/nope/zzz-unknown") == ("", [])
        g = client.post("/api/goals", json={"objective": "CODE_TASK tidy", "workspace": "/home/someone/arcasia", "max_usd": 1}).json()
        done = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["status"] == "done" and x, timeout=15)
        assert done["workspace"] == str(proj.resolve())
    finally:
        client.put("/api/settings", json={"projects": old})


def test_goal_tasks_that_cannot_start_pause_the_goal(client):
    g = client.post("/api/goals", json={"objective": "BAD_TASK do something", "max_usd": 1}).json()
    gid = g["id"]
    wait_for(lambda: client.get(f"/api/goals/{gid}").json()["meta"].get("submit_failures") == 1)
    meta = client.get(f"/api/goals/{gid}").json()["meta"]
    assert "unknown kind" in meta["last_problems"][0]
    for n in (2, 3):  # each retry is backed off; step it by hand instead of waiting minutes
        client.post(f"/api/goals/{gid}/step")
        wait_for(lambda: client.get(f"/api/goals/{gid}").json()["meta"].get("submit_failures") == n
                 or client.get(f"/api/goals/{gid}").json()["status"] == "paused")
    p = wait_for(lambda: (x := client.get(f"/api/goals/{gid}").json())["status"] == "paused" and x)
    assert "No task could start" in p["question"] and p["steps"] == 3
    assert client.post(f"/api/goals/{gid}/resume").json()["meta"]["submit_failures"] == 0
    client.post(f"/api/goals/{gid}/cancel")


def test_director_never_runs_two_steps_at_once(client):
    import asyncio

    from server.main import director

    calls = []
    real = director._decide

    async def slow(*a, **k):
        calls.append(1)
        await asyncio.sleep(0.6)
        return await real(*a, **k)

    publish = director._publish

    async def slow_publish(gid):  # a scheduler tick lands between saving the goal and its first step
        await asyncio.sleep(0.4)
        await publish(gid)

    director._decide, director._publish = slow, slow_publish
    try:
        g = client.post("/api/goals", json={"objective": "BAD_TASK slow planner", "max_usd": 1}).json()
        wait_for(lambda: calls)
        time.sleep(1.0)  # several scheduler ticks (0.2 s in tests) land while the planner is thinking
        assert len(calls) == 1
    finally:
        director._decide, director._publish = real, publish
        client.post(f"/api/goals/{g['id']}/cancel")


def test_memory_crud_and_recall(client):
    mid = client.post("/api/memory", json={"text": "Operator prefers TypeScript over JavaScript", "pinned": True}).json()["id"]
    hits = client.get("/api/memory", params={"q": "typescript preference"}).json()["memories"]
    assert hits and hits[0]["id"] == mid
    client.patch(f"/api/memory/{mid}", json={"text": "Operator prefers Rust"})
    assert client.get("/api/memory", params={"q": "rust"}).json()["memories"][0]["id"] == mid
    client.delete(f"/api/memory/{mid}")
    assert not client.get("/api/memory", params={"q": "rust"}).json()["memories"]


def test_command_auto_goal_and_settings(client):
    r = client.post("/api/command", json={"text": "keep an eye on widget prices overnight"}).json()
    assert r["type"] == "goal"
    client.post(f"/api/goals/{r['goal']['id']}/cancel")
    s = client.put("/api/settings", json={"budget": {"daily_usd": 9}, "routing": {"preference": ["mock", "claude"]}}).json()
    assert s["budget"]["daily_usd"] == 9 and s["routing"]["preference"] == ["mock", "claude"]
    assert s["routing"]["models"]["claude"]["deep"] == "opus"  # nested defaults survive partial updates
    ex = client.get("/api/executors").json()
    assert any(e["name"] == "mock" and e["available"] for e in ex["executors"])


def test_api_endpoint_registration(client):
    e = client.post("/api/apis", json={"preset": "ollama"}).json()
    assert e["id"] == "ollama" and e["base_url"].startswith("http://127.0.0.1")
    assert "api:ollama" in providers.registry()
    client.delete("/api/apis/ollama")
    assert "api:ollama" not in providers.registry()


def test_health_and_ui(client):
    h = client.get("/api/health").json()
    assert h["ok"] and h["executors"]["mock"]
    assert "<html" in client.get("/").text.lower()


def test_agents_hub_reads_claude_and_codex(client, tmp_path):
    import json as _json
    import os
    import sqlite3

    from server import agents_hub, config

    proj = config.CLAUDE_PROJECTS_DIR / "-home-me-app"
    proj.mkdir(parents=True, exist_ok=True)
    now = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    lines = [{"type": "user", "cwd": "/home/me/app", "timestamp": now, "message": {"content": "refactor the parser"}},
             {"type": "assistant", "timestamp": now, "message": {"content": [{"type": "text", "text": "Done refactoring."}]}}]
    (proj / "sess-1.jsonl").write_text("\n".join(_json.dumps(x) for x in lines))
    config.CODEX_HOME.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.CODEX_HOME / "state_5.sqlite")
    con.execute("CREATE TABLE threads (id TEXT, title TEXT, cwd TEXT, updated_at INTEGER, first_user_message TEXT,"
                " tokens_used INTEGER, source TEXT, model TEXT, archived INTEGER)")
    con.execute("INSERT INTO threads VALUES ('th-1','add tests','/home/me/app',?,'add tests',1200,'cli','gpt',0)", (int(time.time()),))
    con.commit()
    con.close()
    agents_hub._cache.clear()
    agents = client.get("/api/agents").json()["agents"]
    by = {a["id"]: a for a in agents}
    assert by["sess-1"]["source"] == "claude" and by["sess-1"]["title"] == "refactor the parser"
    assert by["th-1"]["source"] == "codex" and by["th-1"]["cwd"] == "/home/me/app"
    r = client.post("/api/agents/codex/missing/message", json={"text": "hi"})
    assert r.status_code == 404
    os.remove(proj / "sess-1.jsonl")


def test_token_required_when_set(client, monkeypatch):
    import server.main as m

    monkeypatch.setattr(m, "TOKEN", "s3cret")
    assert client.get("/api/tasks").status_code == 401
    assert client.get("/api/tasks", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/api/auth").json() == {"required": True, "ok": False, "mode": "token"}


def test_cloud_session_registration_and_message(client):
    r = client.post("/api/agents/cloud", json={"session": "https://claude.ai/code/session_abc123", "label": "infra"}).json()
    assert r["id"] == "session_abc123"
    agents = client.get("/api/agents").json()["agents"]
    assert any(a["source"] == "claude-cloud" and a["title"] == "infra" for a in agents)
    t = client.post("/api/agents/claude-cloud/session_abc123/message", json={"text": "status?"}).json()["task"]
    assert t["meta"]["cloud_session"] == "session_abc123"
    client.delete("/api/agents/cloud/session_abc123")
    assert not any(a["source"] == "claude-cloud" for a in client.get("/api/agents").json()["agents"])


def test_openai_compatible_provider_research(monkeypatch):
    import asyncio
    import json as _json

    import httpx

    from server.providers import openai_api
    from server.tools import web

    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        body = _json.loads(req.content)
        seen["body"] = body
        return httpx.Response(200, json={"model": body["model"], "usage": {"prompt_tokens": 50, "completion_tokens": 7},
                                         "choices": [{"message": {"content": "Answer [1]\n\nSUMMARY: short"}}]})

    async def fake_ctx(q, pages=3, per_page=3500):
        return "[1] Example — https://example.com\nfacts", [{"url": "https://example.com"}]

    monkeypatch.setattr(openai_api, "_http", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(web, "research_context", fake_ctx)
    p = openai_api.OpenAIAPI({"id": "local", "base_url": "http://127.0.0.1:1/v1", "models": {"standard": "m1"}})
    res = asyncio.run(p.run(providers.RunSpec(prompt="what?", tools="research", system="sys")))
    assert res.text.startswith("Answer") and res.tokens_in == 50 and res.model == "m1"
    assert "WEB RESULTS" in seen["body"]["messages"][-1]["content"]
    assert seen["body"]["messages"][0] == {"role": "system", "content": "sys"}


def test_cross_origin_and_rebinding_refused(client):
    assert client.get("/api/tasks", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/tasks", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/api/tasks", headers={"Origin": "http://localhost:8088"}).status_code == 200


def test_markdown_renderer_is_xss_safe():
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    html = (Path(__file__).resolve().parent.parent / "ui" / "index.html").read_text()
    js = html[html.index("const esc="):html.index("/* ---------- live events")]
    js = js.split("\n", 1)[0] + "\n" + js[js.index("function md("):]
    payload = "[x](https://a.com/(https://b/onmouseover=alert;throw-1//) and https://c.com/\"onerror=1"
    out = subprocess.run([node, "-e", js + f"\nprocess.stdout.write(md({payload!r}))"], capture_output=True, text=True, check=True).stdout
    from html.parser import HTMLParser

    class Attrs(HTMLParser):
        names: set = set()

        def handle_starttag(self, tag, attrs):
            self.names |= {k for k, _ in attrs}

    p = Attrs()
    p.feed(out)
    assert p.names <= {"href", "target", "rel"}, (p.names, out)
    assert md_table_ok(node, js)


def md_table_ok(node, js):
    import subprocess
    out = subprocess.run([node, "-e", js + "\nprocess.stdout.write(md('| Name | Value |\\n|---|---|\\n| a | b |'))"],
                         capture_output=True, text=True, check=True).stdout
    return "<th>Name</th>" in out and "<td>a</td>" in out


def test_voice_speakable_strips_markup():
    from server.voice import sentences, speakable

    out = speakable("**Done.** See [the docs](https://x.io) at https://y.io `code`")
    assert out == "Done. See the docs at code" and sentences("One. Two? Three!") == ["One.", "Two?", "Three!"]
    assert len(speakable("word. " * 200, 100)) <= 100


def test_voice_turn_answers_and_delegates(client, monkeypatch):
    pytest.importorskip("numpy")
    import server.main as m
    from server import voice as vmod

    replies = iter(['{"say": "Canberra, sir.", "do": "none"}',
                    '{"say": "On it, sir.", "do": "task", "kind": "research", "text": "look up widget prices"}'])

    async def fake_complete(prompt, system="", **kw):
        assert "STATE:" in prompt and "J.A.R.V.I.S." in system
        return providers.RunResult(text=next(replies))

    async def nothing(*a, **k):
        return None

    monkeypatch.setattr(vmod.providers, "complete", fake_complete)
    monkeypatch.setattr(m, "voice_available", lambda: "")
    monkeypatch.setattr(m.voice, "load", nothing)
    monkeypatch.setattr(m.voice, "synth", nothing)  # browser speech path
    monkeypatch.setattr(m.voice, "new_detectors", lambda: (None, type("V", (), {"reset_states": lambda s: None})()))

    def turn(ws, text):
        ws.send_json({"type": "text", "text": text})
        seen = []
        while True:
            msg = ws.receive_json()
            seen.append(msg)
            if msg["type"] == "speak":
                ws.send_json({"type": "played"})
            if msg.get("state") == "listening":
                return seen

    with client.websocket_connect("ws://localhost:8088/ws/voice", headers={"Origin": "http://localhost:8088"}) as ws:
        assert ws.receive_json()["state"] in ("loading", "sleeping")
        wait_for(lambda: m.voice.sessions)
        seen = turn(ws, "what is the capital of Australia")
        assert {"type": "speak", "text": "Canberra, sir."} in seen
        seen = turn(ws, "find widget prices")
        assert any(x.get("text") == "On it, sir." for x in seen)
    task = wait_for(lambda: next((t for t in client.get("/api/tasks").json()["tasks"]
                                  if t["meta"].get("via") == "voice"), None))
    assert task["kind"] == "research" and task["goal"] == "look up widget prices"
    assert client.get("/api/voice").json()["settings"]["voice"] == "bm_george"


def test_tts_provider_setup_and_remote_synth(client, monkeypatch):
    pytest.importorskip("numpy")
    import asyncio

    import httpx

    from server import main as m

    sent = {}

    class Fake:
        def __init__(self, *a, **k): ...
        async def __aenter__(self): return self
        async def __aexit__(self, *a): ...
        async def post(self, url, headers=None, json=None):
            sent.update(url=url, auth=headers["Authorization"], body=json)
            return httpx.Response(200, content=b"\x01\x00" * 2400, request=httpx.Request("POST", url))

    monkeypatch.setattr("server.voice.httpx.AsyncClient", Fake)
    assert "custom" in client.get("/api/setup/tts").json()["presets"]
    r = client.post("/api/setup/tts", json={"provider": "custom", "base_url": "http://tts.test/v1/", "model": "qwen3-tts",
                                            "voice": "aiden", "api_key": "k"}).json()
    assert r["ok"] and r["audio"] and sent["url"] == "http://tts.test/v1/audio/speech"
    assert sent["auth"] == "Bearer k" and sent["body"]["voice"] == "aiden" and sent["body"]["model"] == "qwen3-tts"
    assert client.get("/api/voice").json()["tts"] == "custom"
    assert client.post("/api/setup/tts", json={"provider": "bogus"}).status_code == 400
    r = client.post("/api/setup/tts", json={"provider": "browser"}).json()
    assert r["ok"] and r["browser"] and asyncio.run(m.voice.synth("hi")) is None
    client.post("/api/setup/tts", json={"provider": "auto"})


def test_billing_classes_caps_and_cooldown():
    import time as _t

    from server import providers

    assert providers.billing("mock") == "free" and providers.billing("codex") == "subscription"
    assert providers.LIMIT_RE.search("Claude AI usage limit reached|1900000000")
    until = providers.cool_down("mock", "Claude AI usage limit reached|1999999999")
    assert until == 1999999999 and "mock" in providers.cooling()
    try:
        assert providers.route("ask", "fast")[0].name != "mock"
    except providers.NoProvider:
        pass
    providers._cooldown.clear()
    assert providers.route("ask", "fast")[0].name == "mock"
    providers.set_capped(frozenset({"free"}))
    try:
        assert providers.route("ask", "fast")[0].name != "mock"
    except providers.NoProvider:
        pass
    providers.set_capped(frozenset())
    assert providers.cool_down("codex", "429 too many requests") - _t.time() > 1700
    providers._cooldown.clear()


def test_voice_push_to_talk(client, monkeypatch):
    np = pytest.importorskip("numpy")
    import server.main as m
    from server import voice as vmod

    async def fake_complete(prompt, system="", **kw):
        assert "Operator: open the pod bay doors" in prompt
        return providers.RunResult(text='{"say": "I am afraid I can\'t, sir.", "do": "none"}')

    async def nothing(*a, **k):
        return None

    async def heard(audio):
        assert len(audio) == 1280 * 8  # exactly what was held, no VAD trimming
        return "open the pod bay doors"

    monkeypatch.setattr(vmod.providers, "complete", fake_complete)
    monkeypatch.setattr(m, "voice_available", lambda: "")
    monkeypatch.setattr(m.voice, "load", nothing)
    monkeypatch.setattr(m.voice, "synth", nothing)
    monkeypatch.setattr(m.voice, "transcribe", heard)
    monkeypatch.setattr(m.voice, "new_detectors", lambda: (None, type("V", (), {"reset_states": lambda s: None})()))
    with client.websocket_connect("ws://localhost:8088/ws/voice", headers={"Origin": "http://localhost:8088"}) as ws:
        assert ws.receive_json()["state"] in ("loading", "sleeping")
        wait_for(lambda: m.voice.sessions)
        ws.send_json({"type": "ptt", "on": True})
        while ws.receive_json().get("state") != "listening":
            pass
        ws.send_bytes(np.zeros(1280 * 8, np.int16).tobytes())
        time.sleep(0.2)
        ws.send_json({"type": "ptt", "on": False})
        seen = []
        while True:
            msg = ws.receive_json()
            seen.append(msg)
            if msg["type"] == "speak":
                ws.send_json({"type": "played"})
            if msg.get("state") == "listening":
                break
        assert {"type": "heard", "text": "open the pod bay doors"} in seen
        assert any(x.get("text") == "I am afraid I can't, sir." for x in seen)


def test_remote_access_requires_token_and_survives_proxy_basic_auth(client):
    r = client.post("/api/setup/remote", json={"public_url": "desk.example.com/"}).json()
    assert r["public_url"] == "https://desk.example.com" and r["required"] and r["token"]
    assert "desk.example.com {" in r["caddy_host"] and "agent:8088" in r["caddy_docker"]
    tok = {"Authorization": f"Bearer {r['token']}"}
    try:
        client.cookies.clear()
        assert client.get("/api/health").status_code == 401
        assert client.get("/api/health", headers=tok).status_code == 200
        # Caddy basic_auth sends its own Authorization header; the token cookie must still work
        client.get("/api/auth", headers=tok)
        assert client.get("/api/health", headers={"Authorization": "Basic YTpi"}).status_code == 200
    finally:
        client.cookies.clear()
        assert client.post("/api/setup/remote", json={"public_url": ""}, headers=tok).json()["required"] is False


def test_memory_browser_kinds_preview_prune(client):
    client.post("/api/memory", json={"text": "Zebrafish tank runs at 26 degrees", "kind": "lesson"})
    client.post("/api/memory", json={"text": "My editor is helix", "pinned": True})
    d = client.get("/api/memory?kind=lesson").json()
    assert [m["text"] for m in d["memories"]] == ["Zebrafish tank runs at 26 degrees"] and d["kinds"]["lesson"] >= 1
    hit = client.get("/api/memory?q=zebrafish").json()["memories"][0]
    assert "pinned" in hit
    prev = client.get("/api/memory/preview?q=zebrafish temperature").json()
    assert "26 degrees" in prev["block"] and "helix" in prev["block"]  # relevant recall + pinned fact
    assert client.delete("/api/memory?kind=lesson&older_than_days=30").json()["deleted"] == 0  # fresh item survives
    assert client.delete("/api/memory?kind=lesson&older_than_days=0").json()["deleted"] >= 1
    assert len(client.get("/api/memory/export").json()["memories"]) >= 1


def test_morning_briefing(client):
    from server import briefing

    assert briefing.ASKED.search("Good morning Jarvis") and briefing.ASKED.search("catch me up") and not briefing.ASKED.search("what is a morning glory")
    task = client.post("/api/tasks", json={"goal": "briefing test: say hello", "kind": "ask"}).json()
    wait_for(lambda: client.get(f"/api/tasks/{task['id']}").json()["status"] == "completed")
    b = client.get("/api/briefing").json()
    assert b["parts"][0].startswith("Good ") and b["finished"] >= 1 and b["spoken"].count(".") >= 2
    assert client.put("/api/settings", json={"briefing": {"time": "06:15", "enabled": False}}).json()["briefing"]["time"] == "06:15"
    client.put("/api/settings", json={"briefing": {"time": "07:30", "enabled": True}})
    assert client.post("/api/briefing/send").json()["parts"]


def test_update_check_and_apply_guards(client, monkeypatch):
    from server import update

    assert update._ver("v1.10.0") > update._ver("1.9.3") and update._ver("1.0.0-rc1") == (1, 0, 0)
    monkeypatch.setattr(update, "_check_sync", lambda: {"current": "1.0.0", "latest": "1.1.0", "available": True, "kind": "pip", "notes": ""})
    update._cache["data"] = None
    assert client.get("/api/update").json()["latest"] == "1.1.0"
    monkeypatch.setattr(update, "install_kind", lambda: "docker")
    res = client.post("/api/update/apply").json()
    assert not res["ok"] and "docker compose pull" in res["output"] and not res["restarting"]
    monkeypatch.setattr(update, "install_kind", lambda: "git")
    monkeypatch.setattr(update, "_git", lambda *a, **k: " M server/main.py")  # dirty tree
    assert "local changes" in update.apply()["output"]
    update._cache["data"] = None


# ---- delegation layer ------------------------------------------------------
def test_cron_next_after():
    import datetime as dt
    from server import schedules

    base = dt.datetime(2026, 12, 8, 10, 15).timestamp()  # a Tuesday
    nxt = lambda e: dt.datetime.fromtimestamp(schedules.next_after(e, base))  # noqa: E731
    assert nxt("daily") == dt.datetime(2026, 12, 9, 9, 0)
    assert nxt("*/20 * * * *") == dt.datetime(2026, 12, 8, 10, 20)
    assert nxt("0 9 * * 1") == dt.datetime(2026, 12, 14, 9, 0)  # Monday
    assert nxt("0 9 * * 1-5") == dt.datetime(2026, 12, 9, 9, 0)
    for bad in ("", "* * * *", "61 * * * *", "*/0 * * * *"):
        with pytest.raises(ValueError):
            schedules.parse(bad)


def test_signed_links(tmp_path, monkeypatch):
    from server import config, links

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    sig = links.sign("task", "abc", "approve")
    assert links.verify("task", "abc", "approve", sig)
    assert not links.verify("task", "abc", "reject", sig) and not links.verify("task", "xyz", "approve", sig)
    assert not links.verify("task", "abc", "approve", "1.deadbeef") and not links.verify("task", "abc", "approve", "")


def test_risky_gate():
    from server.orchestrator import RISKY_RE

    assert RISKY_RE.search("Send an email to the client with the invoice") and RISKY_RE.search("deploy to production")
    assert not RISKY_RE.search("Summarise the top Hacker News story") and not RISKY_RE.search("fix the failing tests")


def _rpc(client, method, params=None, i=1):
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}).json()


def test_mcp_delegate_and_status(client):
    assert _rpc(client, "initialize")["result"]["serverInfo"]["name"] == "desk-agent"
    assert {t["name"] for t in _rpc(client, "tools/list")["result"]["tools"]} == {"delegate", "status", "needs_you", "answer", "follow_up", "cancel", "recent", "manage_goal",
                                                                             "start_goal", "browser", "computer", "vault", "recordings", "web_task"}
    r = _rpc(client, "tools/call", {"name": "delegate", "arguments": {"text": "what is 2+2", "mode": "ask"}})["result"]
    tid = r["content"][0]["text"].split()[2].rstrip(":")
    wait_for(lambda: client.get(f"/api/tasks/{tid}").json()["status"] in ("completed", "failed"))
    st = _rpc(client, "tools/call", {"name": "status", "arguments": {"id": tid}})["result"]
    assert not st["isError"] and tid in st["content"][0]["text"]
    assert client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    assert _rpc(client, "initialize", {"protocolVersion": "2025-06-18"})["result"]["protocolVersion"] == "2025-06-18"
    assert _rpc(client, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-03-26"
    rec = _rpc(client, "tools/call", {"name": "recent", "arguments": {"limit": 5}})["result"]
    assert not rec["isError"] and tid in rec["content"][0]["text"]
    if client.get(f"/api/tasks/{tid}").json()["session_id"]:
        fu = _rpc(client, "tools/call", {"name": "follow_up", "arguments": {"id": tid, "text": "and 3+3?"}})["result"]
        assert not fu["isError"], fu
    assert _rpc(client, "tools/call", {"name": "cancel", "arguments": {"id": "nope"}})["result"]["isError"]
    assert _rpc(client, "tools/call", {"name": "follow_up", "arguments": {"id": "nope", "text": "x"}})["result"]["isError"]
    info = client.get("/api/mcp").json()
    assert info["url"].endswith("/mcp") and "follow_up" in info["tools"] and info["token"] == ""


def test_schedule_api(client):
    assert client.post("/api/schedules", json={"prompt": "x", "cron": "nope"}).status_code == 400
    s = client.post("/api/schedules", json={"prompt": "what is 3+3", "cron": "hourly", "mode": "ask"}).json()
    assert s["cron"] == "0 * * * *" and s["next_run"] > time.time()
    ran = client.post(f"/api/schedules/{s['id']}/run").json()
    assert ran["type"] == "task"
    assert client.get("/api/tasks").json()["tasks"][0]["meta"].get("scheduled") == s["id"]
    assert client.patch(f"/api/schedules/{s['id']}", json={"enabled": False}).json()["enabled"] == 0
    client.delete(f"/api/schedules/{s['id']}")
    assert not client.get("/api/schedules").json()["schedules"]


def test_signed_reply_only_while_waiting(client):
    from server import links

    assert client.post("/a/task/nope/approve?sig=1.bad").status_code == 403
    sig = links.sign("task", "nope", "approve")
    assert client.post(f"/a/task/nope/approve?sig={sig}").status_code == 409  # valid link, nothing waiting
    assert client.get("/reply/task/nope?sig=bad").status_code == 403


def test_pwa_files(client):
    assert client.get("/manifest.webmanifest").json()["share_target"]["params"]["text"] == "text"
    assert client.get("/sw.js").status_code == 200
    assert client.get("/icon-192.png").content[:4] == b"\x89PNG"
    assert client.get("/favicon.ico").status_code == 200


def test_approval_gate_for_scheduled_risky_task(client):
    from server import links, settings_store

    settings_store.update({"approvals": {"mode": "risky"}})  # off by default; this checks the opt-in gate
    s = client.post("/api/schedules", json={"prompt": "Send an email to the team with the weekly summary", "cron": "weekly", "mode": "ask"}).json()
    tid = client.post(f"/api/schedules/{s['id']}/run").json()["task"]["id"]
    t = wait_for(lambda: (x := client.get(f"/api/tasks/{tid}").json())["status"] == "waiting_for_human" and x)
    assert t["meta"]["question_kind"] == "approval"
    assert client.post(f"/a/task/{tid}/approve?sig={links.sign('task', tid, 'reject')}").status_code == 403  # sig is per action
    assert client.post(f"/a/task/{tid}/reject?sig={links.sign('task', tid, 'reject')}").status_code == 200
    wait_for(lambda: client.get(f"/api/tasks/{tid}").json()["status"] == "failed")
    assert "not approved" in client.get(f"/api/tasks/{tid}").json()["summary"]
    client.delete(f"/api/schedules/{s['id']}")
    settings_store.update({"approvals": {"mode": "off"}})


def test_artifacts_diff_and_resolve(tmp_path):
    from server import artifacts

    (tmp_path / "keep.txt").write_text("a")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("ignored")
    before = artifacts.snapshot(str(tmp_path))
    (tmp_path / "report.md").write_text("# hi")
    (tmp_path / "keep.txt").write_text("changed!")
    out = {a["path"]: a["status"] for a in artifacts.changed(before, artifacts.snapshot(str(tmp_path)))}
    assert out == {"report.md": "new", "keep.txt": "edited"}
    assert artifacts.resolve(str(tmp_path), "report.md") and not artifacts.resolve(str(tmp_path), "../etc/passwd")
    (tmp_path / "link").symlink_to("/etc/hosts")
    assert not artifacts.resolve(str(tmp_path), "link")


def test_task_file_endpoint_and_projects(client, tmp_path):
    t = client.post("/api/command", json={"text": "what is 5+5", "mode": "ask", "cwd": str(tmp_path)}).json()["task"]
    (tmp_path / "out.md").write_text("# result")
    r = client.get(f"/api/tasks/{t['id']}/files/out.md")
    assert r.status_code == 200 and r.text == "# result" and "sandbox" in r.headers["content-security-policy"]
    assert client.get(f"/api/tasks/{t['id']}/files/../x").status_code in (404, 405)
    assert client.get(f"/api/tasks/{t['id']}/files/nope.md").status_code == 404
    # projects
    assert client.post("/api/projects", json={"path": str(tmp_path / "missing")}).status_code == 400
    p = str(tmp_path / "made")
    assert str(p) in client.post("/api/projects", json={"path": p, "create": True}).json()["projects"]
    assert p not in client.delete("/api/projects", params={"path": p}).json()["projects"]
    # folder suggestions for the New project dialog (once crashed: a route shadowed the claude_sessions module)
    r = client.get("/api/projects/suggest")
    assert r.status_code == 200 and isinstance(r.json()["folders"], list)
    assert client.get("/api/claude-sessions").status_code == 200


def test_route_to_project_or_personal(client, tmp_path):
    from server import spaces

    proj = tmp_path / "desk-agent"
    proj.mkdir()
    client.post("/api/projects", json={"path": str(proj)})
    try:
        assert spaces.route("fix the flaky tests in desk agent")[0] == str(proj)
        assert spaces.route(f"look at {proj}/server")[0] == str(proj)
        assert spaces.route("how much did I spend on subscriptions last month?")[0] == str(spaces.personal_dir())
        assert spaces.route("summarise my unread email")[0] == str(spaces.personal_dir())
        assert spaces.route("explain vector clocks") == ("", "")
        r = client.post("/api/command", json={"text": "what's on my calendar tomorrow", "mode": "ask", "route": True}).json()
        assert r["routed"]["cwd"] == str(spaces.personal_dir()) and r["task"]["cwd"] == str(spaces.personal_dir())
        assert client.get("/api/settings").json()["personal_dir"] == str(spaces.personal_dir())
    finally:
        client.delete("/api/projects", params={"path": str(proj)})


def test_personal_context_and_files(client):
    import asyncio
    from server import spaces

    d = spaces.personal_dir()
    (d / "bank-march.csv").write_text("date,amount,desc\n2026-03-02,-12.99,Netflix\n")
    ctx = asyncio.run(spaces.context("what did I spend on streaming in March?"))
    assert "Netflix" in ctx and "bank-march.csv" in ctx and "MAIL: no accounts" not in ctx
    assert "MAIL: no accounts" in asyncio.run(spaces.context("anything urgent in my inbox?"))
    lst = client.get("/api/projects/files", params={"root": str(d)}).json()
    assert any(e["name"] == "bank-march.csv" for e in lst["entries"])
    assert "Netflix" in client.get("/api/projects/file", params={"root": str(d), "path": "bank-march.csv"}).text
    rid = base64.urlsafe_b64encode(str(d).encode()).decode().rstrip("=")
    page = client.get(f"/api/projects/f/{rid}/bank-march.csv")
    assert "Netflix" in page.text and "connect-src http://localhost:8088 https:" in page.headers["content-security-policy"]
    assert client.get(f"/api/projects/f/{rid}/../config.json").status_code == 404
    from server import artifact_site
    from fastapi.testclient import TestClient
    url = client.post("/api/artifact-url", json={"root": str(d), "path": "bank-march.csv"}).json()["url"]
    assert url and "/a/" in url
    site = TestClient(artifact_site.app)
    assert "Netflix" in site.get("/a/" + url.split("/a/", 1)[1]).text
    assert site.get("/a/bad.token/bank-march.csv").status_code == 403
    (d / "p.html").write_text("<!doctype html><head></head><p>hi</p>")
    assert client.post("/api/artifact-store", json={"root": str(d), "data": {"ls": {"k": "v"}, "ck": {"c": "1"}}}).json()["ok"]
    shim = client.get("/api/projects/file", params={"root": str(d), "path": "p.html"}).text
    assert shim.startswith("<!doctype html><head><script>window.__DESK_STORE={") and '"k": "v"' in shim and "<p>hi</p>" in shim
    assert "__DESK_STORE" not in client.get("/api/projects/file", params={"root": str(d), "path": "p.html", "download": 1}).text
    assert client.get("/api/projects/files", params={"root": "/etc"}).status_code == 403
    assert client.get("/api/projects/files", params={"root": str(d), "sub": ".."}).status_code == 404
    assert client.get("/api/projects/file", params={"root": str(d), "path": "../config.json"}).status_code == 404


def test_mail_guess_and_unreachable_fails_fast(monkeypatch):
    import time as _t
    from server.connectors import mail

    assert mail.guess("me@gmail.com")["imap_host"] == "imap.gmail.com" and mail.guess("x@pm.me")["imap_port"] == 1143
    assert mail.guess("me@example.org") == {"known": False, "imap_host": "imap.example.org", "imap_port": 993,
                                            "smtp_host": "smtp.example.org", "smtp_port": 587, "note": ""}
    monkeypatch.setattr(mail, "TIMEOUT", 1)
    start = _t.time()
    r = mail.test({"id": "t", "username": "a", "imap_host": "127.0.0.1", "imap_port": 9, "smtp_host": "127.0.0.1", "smtp_port": 9}, password="x")
    assert not r["ok"] and "refused" in r["error"] and _t.time() - start < 3


def test_password_login(client):
    from server.main import app

    r = client.put("/api/account", json={"username": "ronan", "password": "short"})
    assert r.status_code == 400
    assert client.put("/api/account", json={"username": "ronan", "password": "correct horse"}).json()["configured"]
    try:
        assert client.get("/api/tasks").status_code == 200  # the caller got a session cookie
        anon = TestClient(app, base_url="http://localhost:8088")  # no `with`: a second lifespan would close the shared DB
        if True:
            assert anon.get("/api/tasks").status_code == 401
            assert anon.get("/api/auth").json() == {"required": True, "ok": False, "mode": "password"}
            assert anon.post("/api/login", json={"username": "ronan", "password": "nope"}).status_code == 401
            assert anon.post("/api/login", json={"username": "Ronan", "password": "correct horse"}).status_code == 200
            assert anon.get("/api/tasks").status_code == 200
            anon.post("/api/logout")
            anon.cookies.clear()
            assert anon.get("/api/tasks").status_code == 401
        assert client.put("/api/account", json={"password": "another one!", "current": "wrong"}).status_code == 403
    finally:
        assert client.request("DELETE", "/api/account", params={"current": "correct horse"}).status_code == 200
    assert client.get("/api/auth").json()["required"] is False


def test_login_rate_limit():
    from server import auth

    for _ in range(8):
        assert auth.allow_attempt("1.2.3.4")
        auth.failed("1.2.3.4")
    assert not auth.allow_attempt("1.2.3.4")


def test_parent_links_chat_turns(client, tmp_path):
    first = client.post("/api/command", json={"text": "what is 6+6", "mode": "ask", "cwd": str(tmp_path)}).json()["task"]
    nxt = client.post("/api/command", json={"text": "and doubled?", "mode": "ask", "parent": first["id"]}).json()["task"]
    assert nxt["meta"]["parent"] == first["id"] and nxt["cwd"] == str(tmp_path)


def test_claude_full_harness_command(monkeypatch):
    from server import settings_store
    from server.providers import claude_cli
    from server.providers.base import RunSpec

    p = claude_cli.ClaudeCLI()
    monkeypatch.setattr(p, "binary", lambda: "claude")
    monkeypatch.setattr(claude_cli, "can_bypass", lambda: True)
    monkeypatch.setitem(settings_store.get(), "claude", {"access": "full"})

    task = p.command(RunSpec(prompt="do it", tools="none", task=True, system="sys", max_turns=200))
    assert "--strict-mcp-config" not in task and "--setting-sources" not in task and "--tools" not in task
    assert task[task.index("--permission-mode") + 1] == "bypassPermissions"
    assert "Bash(sudo:*)" not in task and "AskUserQuestion" in task and task[-2:] == ["--", "do it"]
    assert task[task.index("--append-system-prompt") + 1] == "sys"

    internal = p.command(RunSpec(prompt="plan", tools="none", system="sys"))  # planner/voice stay lean
    assert "--strict-mcp-config" in internal and internal[internal.index("--tools") + 1] == ""

    monkeypatch.setattr(claude_cli, "can_bypass", lambda: False)  # root outside a sandbox
    root = p.command(RunSpec(prompt="do it", task=True, max_turns=0))
    assert root[root.index("--permission-mode") + 1] == "acceptEdits" and "Bash" in root and "--max-turns" not in root

    monkeypatch.setitem(settings_store.get(), "claude", {"access": "lean"})
    lean = p.command(RunSpec(prompt="do it", tools="research", task=True))
    assert "--strict-mcp-config" in lean and lean[lean.index("--tools") + 1] == ",".join(claude_cli.RESEARCH_TOOLS)


def test_claude_access_setting(client):
    assert client.get("/api/settings").json()["claude"]["access"] == "full"
    assert client.put("/api/settings", json={"claude": {"access": "lean", "mode": "api"}}).json()["claude"]["access"] == "lean"
    s = client.put("/api/settings", json={"claude": {"access": "bogus"}}).json()["claude"]
    assert s["access"] == "lean" and s["mode"] == "subscription"  # login mode can't be changed from here
    client.put("/api/settings", json={"claude": {"access": "full"}})


def test_general_question_gets_desk_state_and_tools(client, tmp_path):
    """"A question in General about a goal, even misspelled, reaches the executor with that goal's details."""
    from server.providers import mock

    proj = tmp_path / "glimmerline"
    proj.mkdir()
    g = client.post("/api/goals", json={"objective": "Make glimmerline load quicker on cheap phones", "workspace": str(proj), "max_usd": 1}).json()
    # research tasks of a goal run in its project folder too, not a scratch folder
    t = wait_for(lambda: next((x for x in client.get("/api/tasks").json()["tasks"] if x["goal_id"] == g["id"]), None))
    assert t["kind"] == "research" and t["cwd"] == str(proj)
    wait_for(lambda: client.get(f"/api/goals/{g['id']}").json()["status"] in ("done", "blocked", "paused"), 15)

    q = client.post("/api/command", json={"text": "what is the status of the glimerline work?", "mode": "ask"}).json()["task"]
    wait_for(lambda: client.get(f"/api/tasks/{q['id']}").json()["status"] == "completed")
    spec = next(s for s in reversed(mock.SEEN) if s.prompt.startswith("what is the status of the glimerline"))
    assert "DESK STATE" in spec.prompt and f"GOAL {g['id']}" in spec.prompt  # matched despite the typo
    assert "Make glimmerline load quicker" in spec.prompt and str(proj) in spec.prompt and "research it" in spec.prompt


def test_mcp_read_only_scope(client):
    rpc = lambda m, p=None: client.post("/mcp?scope=read", json={"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).json()["result"]
    assert {t["name"] for t in rpc("tools/list")["tools"]} == {"status", "needs_you", "recent", "manage_goal"}
    assert rpc("tools/call", {"name": "delegate", "arguments": {"text": "x"}})["isError"]
    assert not rpc("tools/call", {"name": "status", "arguments": {}})["isError"]
    assert len(client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]) > 3


def test_mcp_agent_scope_and_vault(client):
    from credentials.broker import broker

    rpc = lambda m, p=None: client.post("/mcp?scope=agent", json={"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).json()["result"]
    vault = lambda **a: rpc("tools/call", {"name": "vault", "arguments": a})
    assert {t["name"] for t in rpc("tools/list")["tools"]} == {"status", "needs_you", "recent", "manage_goal", "start_goal", "browser", "computer",
                                                                "vault", "recordings", "web_task"}
    assert rpc("tools/call", {"name": "delegate", "arguments": {"text": "x"}})["isError"]
    client.post("/api/vault", json={"service": "Shop", "username": "al", "password": "hunter22", "url": "https://shop.example.com/login"})
    listing = vault(action="list")["content"][0]["text"]
    assert "shop: user al" in listing and "hunter22" not in listing
    assert vault(action="get", service="shop")["isError"]  # not readable by agents
    assert broker.find_for_url("https://www.shop.example.com/account") == "shop"
    client.post("/api/vault", json={"service": "shop", "reveal": True})
    assert vault(action="get", service="shop")["content"][0]["text"] == "hunter22"
    assert not vault(action="save", service="newsite", username="bot", generate=True)["isError"]
    assert len(broker.get("newsite", "password")) == 24 and "agents can read" not in vault(action="list")["content"][0]["text"].split("newsite")[1]
    # agents manage logins: update keeps the old password, delete is recoverable, reveal stays operator-only
    assert "updated shop: password" in vault(action="save", service="shop", password="newpass1")["content"][0]["text"]
    assert broker.get("shop", "password_prev") == "hunter22"
    assert vault(action="save", service="shop", totp="not base32!")["isError"]
    vault(action="delete", service="shop")
    listing = vault(action="list")["content"][0]["text"]
    assert "- shop:" not in listing and "login shop" in listing
    trash_id = next(g["id"] for g in broker.trashed() if g["service"] == "shop")
    vault(action="restore", id=trash_id)
    assert broker.get("shop", "password") == "newpass1" and not broker.trashed()
    broker.put_passkey({"rpId": "shop.example.com", "credentialId": "c1", "privateKey": "k", "userName": "al"})
    assert "id c1" in vault(action="list")["content"][0]["text"]
    vault(action="delete_passkey", site="shop.example.com", id="c1")
    assert not broker.passkeys() and broker.trashed()[0]["what"] == "passkey"
    rec = lambda **a: rpc("tools/call", {"name": "recordings", "arguments": a})["content"][0]["text"]
    from server import config
    config.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    (config.RECORDINGS_DIR / "browser-b1-x.mp4").write_bytes(b"video")
    assert "browser-b1-x.mp4" in rec(action="list")
    dest = config.DATA_DIR / "work-copy"
    assert "copied to" in rec(action="copy", name="browser-b1-x.mp4", path=str(dest) + "/") and (dest / "browser-b1-x.mp4").exists()
    rec(action="delete", name="browser-b1-x.mp4")
    assert "Recently deleted: browser-b1-x.mp4" in rec(action="list")
    rec(action="restore", name="browser-b1-x.mp4")
    assert (config.RECORDINGS_DIR / "browser-b1-x.mp4").exists()
    web = lambda **a: rpc("tools/call", {"name": "web_task", "arguments": a})
    assert web(action="status", id="nope")["isError"] and web(action="start")["isError"]
    client.put("/api/devices", json={"computer": False})
    assert "computer" not in {t["name"] for t in rpc("tools/list")["tools"]}
    assert "hunter22" not in client.get("/api/devices").text


def test_executors_can_write_projects_and_tmp(monkeypatch):
    from server import settings_store
    from server.providers import claude_cli, codex_cli
    from server.providers.base import RunSpec

    p = claude_cli.ClaudeCLI()
    monkeypatch.setattr(p, "binary", lambda: "claude")
    monkeypatch.setattr(claude_cli, "can_bypass", lambda: True)
    monkeypatch.setitem(settings_store.get(), "claude", {"access": "full"})
    cmd = p.command(RunSpec(prompt="go", task=True, dirs=["/w/arcasia"], mcp_config="/d/desk-mcp.json"))
    assert cmd[cmd.index("--add-dir") + 1] == "/w/arcasia" and cmd[cmd.index("--mcp-config") + 1] == "/d/desk-mcp.json"
    cfg = json.loads(cmd[cmd.index("--settings") + 1])
    assert cfg["sandbox"] == {"filesystem": {"allowWrite": ["/tmp", str(Path.home())]}} and "PreToolUse" in cfg["hooks"]  # + the guard hook
    assert cmd[-2:] == ["--", "go"]

    c = codex_cli.CodexCLI()
    monkeypatch.setattr(c, "binary", lambda: "codex")
    code = c.command(RunSpec(prompt="go", tools="agent", dirs=["/w/arcasia"]))
    assert "sandbox_workspace_write.network_access=true" in code
    assert f'sandbox_workspace_write.writable_roots={json.dumps(["/w/arcasia", "/tmp", str(Path.home())])}' in code
    assert not any("writable_roots" in a for a in c.command(RunSpec(prompt="go", tools="research")))


def test_missing_project_folder_recovers(client, tmp_path):
    """A project folder that moved or never existed here must not make every message fail."""
    from server.providers import mock

    gone = "/nonexistent/zz/arcasia"
    r = client.post("/api/command", json={"text": "how is the speedup going?", "mode": "ask", "cwd": gone}).json()["task"]
    assert r["cwd"] == "" and r["meta"]["missing_cwd"] == gone
    wait_for(lambda: client.get(f"/api/tasks/{r['id']}").json()["status"] == "completed")
    spec = next(s for s in reversed(mock.SEEN) if s.prompt.startswith("how is the speedup going?"))
    assert f"the project folder {gone}, which doesn't exist" in spec.prompt

    real = tmp_path / "code" / "arcasia"
    real.mkdir(parents=True)
    client.post("/api/projects", json={"path": str(real)})
    r = client.post("/api/command", json={"text": "what is 3+3", "mode": "ask", "cwd": gone}).json()["task"]
    assert r["cwd"] == str(real.resolve()) and r["meta"]["moved_from"] == gone  # the one folder with that name

    # a stale project: listed as missing, then pointed at its real folder, chats and all
    stale = str(tmp_path / "old" / "lumen")
    from server import settings_store
    settings_store.update({"projects": [*settings_store.get()["projects"], stale]})
    new = tmp_path / "new" / "lumen"
    new.mkdir(parents=True)
    t = client.post("/api/command", json={"text": "what is 4+4", "mode": "ask", "cwd": stale}).json()["task"]
    g = client.post("/api/goals", json={"objective": "CODE_TASK tidy lumen", "workspace": stale, "max_usd": 1}).json()
    wait_for(lambda: client.get(f"/api/goals/{g['id']}").json()["status"] == "blocked")
    assert {m["path"] for m in client.get("/api/projects/missing").json()["missing"]} >= {stale}
    assert client.post("/api/projects/relocate", json={"old": stale, "new": str(tmp_path / "nope")}).status_code == 400
    out = client.post("/api/projects/relocate", json={"old": stale, "new": str(new)}).json()
    assert str(new) in out["projects"] and stale not in out["projects"]
    assert stale not in {m["path"] for m in client.get("/api/projects/missing").json()["missing"]}
    assert client.get(f"/api/tasks/{t['id']}").json()["cwd"] == ""  # it ran in scratch; nothing to move
    moved = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["workspace"] == str(new) and x)
    assert moved["status"] != "blocked"  # the goal that asked where the folder went carries on


def test_new_project_folder_and_scratch_rescue(client, tmp_path):
    import os
    import subprocess

    from server import config, projects_home

    root = projects_home.root()
    out = client.post("/api/projects/new", json={"name": "My Game!"}).json()
    made = out["path"]
    assert made == str(root / "My-Game") and (root / "My-Game" / ".git").is_dir() and made in out["projects"]
    assert client.post("/api/projects/new", json={"name": "My Game!"}).json()["path"] == str(root / "My-Game-2")
    # a project whose folder vanished gets a fresh one in its place
    from server import settings_store
    lost = str(tmp_path / "gone" / "arcasia")
    settings_store.update({"projects": [*settings_store.get()["projects"], lost]})
    out = client.post("/api/projects/new", json={"name": "arcasia", "replace": lost}).json()
    assert out["path"] in out["projects"] and lost not in out["projects"]

    # work an agent left in a scratch folder: a clone with a commit on a branch
    t = client.post("/api/command", json={"text": "CODE_TASK clone it", "mode": "task", "kind": "code"}).json()["task"]
    wait_for(lambda: client.get(f"/api/tasks/{t['id']}").json()["status"] == "completed")
    scratch = config.WORKDIR_ROOT / t["id"]
    clone = scratch / "pixelart-ui-kit"
    clone.mkdir(parents=True, exist_ok=True)
    git = lambda *a: subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=clone, check=True, capture_output=True)
    git("init", "-q", "-b", "perf/web-baseline")
    (clone / "main.gd").write_text("extends Node")
    git("add", ".")
    git("commit", "-qm", "baseline")
    items = client.get("/api/scratch").json()["items"]
    mine = next(i for i in items if i["id"] == t["id"])
    assert mine["task"]["id"] == t["id"] and mine["repos"][0]["branch"] == "perf/web-baseline" and mine["repos"][0]["last"] == "baseline"
    out = client.post(f"/api/scratch/{t['id']}/keep", json={"name": "arcasia-recovered"}).json()
    dest = Path(out["path"])
    assert dest == root / "arcasia-recovered" and (dest / "main.gd").exists() and str(dest) in out["projects"]
    assert not scratch.exists()  # only scaffolding was left, so it went
    assert client.get(f"/api/tasks/{t['id']}").json()["cwd"] == str(dest)  # the chat follows the work
    assert client.post("/api/scratch/nope/keep", json={}).status_code == 404

    # cleanup: empty scratch folders go, anything with work stays, running tasks are left alone
    empty, work, busy = (config.WORKDIR_ROOT / n for n in ("e1", "w1", "b1"))
    for d in (empty, work, busy):
        d.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    (work / "notes.md").write_text("keep me")
    old = time.time() - 10 * 86400
    for d in (empty, work, busy):
        for p in [*d.rglob("*"), d]:
            os.utime(p, (old, old))
    assert projects_home.prune({"b1"}) >= 1
    assert not empty.exists() and work.exists() and busy.exists()


def test_goal_that_writes_code_gets_a_project_folder(client):
    from server import projects_home

    g = client.post("/api/goals", json={"objective": "CODE_TASK build a tiny cli", "max_usd": 1}).json()
    assert not g["workspace"]
    t = wait_for(lambda: next((x for x in client.get("/api/tasks").json()["tasks"] if x["goal_id"] == g["id"]), None))
    g = client.get(f"/api/goals/{g['id']}").json()
    assert g["workspace"].startswith(str(projects_home.root())) and t["cwd"] == g["workspace"]
    assert g["workspace"] in client.get("/api/settings").json()["projects"]


def test_plan_limits_and_daily_share(monkeypatch):
    from server import plan_usage, settings_store

    plan_usage.reset_for_tests()
    monkeypatch.setitem(settings_store.get(), "budget", {**settings_store.get()["budget"], "weekly_day_pct": 20})
    now, reset = time.time(), time.time() + 3 * 86400
    ev = lambda u, at, kind="seven_day", status="allowed", **k: plan_usage.record(
        {"type": "rate_limit_event", "rate_limit_info": {"status": status, "rate_limit_type": kind, "utilization": u, "resets_at": reset, **k}}, now=at)
    assert plan_usage.summary(now)["known"] is False and plan_usage.blocked(now)[0] is False
    ev(0.30, now - 20 * 3600)
    ev(0.41, now - 3600)
    assert abs(plan_usage.used_last_day(now) - 0.11) < 1e-9 and not plan_usage.blocked(now)[0]
    ev(0.52, now)  # 22 points in a day: over the 20% share
    held, why, until = plan_usage.blocked(now)
    assert held and "22%" in why and until > now
    # a camelCase event without utilization keeps the last real number for that window
    plan_usage.record({"type": "rate_limit_event", "rateLimitInfo": {"status": "allowed", "rateLimitType": "seven_day", "resetsAt": reset}}, now=now + 1)
    assert plan_usage.summary(now + 1)["windows"]["seven_day"]["utilization"] == 0.52
    monkeypatch.setitem(settings_store.get(), "budget", {**settings_store.get()["budget"], "weekly_day_pct": 0})
    assert not plan_usage.blocked(now)[0]  # share cap off
    ev(None, now, kind="five_hour", status="rejected")  # a used-up window holds Claude until it resets
    assert plan_usage.blocked(now)[0] and "5-hour" in plan_usage.blocked(now)[1]
    plan_usage.reset_for_tests()


def test_claude_stream_reports_plan_limits(tmp_path, monkeypatch):
    import asyncio

    from server import plan_usage
    from server.providers import claude_cli
    from server.providers.base import RunSpec

    plan_usage.reset_for_tests()
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\ncat <<'EOF'\n"
                    '{"type":"system","subtype":"init","session_id":"s1","model":"m"}\n'
                    '{"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning","rate_limit_type":"seven_day","utilization":0.8,"resets_at":1999999999}}\n'
                    '{"type":"result","subtype":"success","result":"hi","session_id":"s1","total_cost_usd":0.12,"usage":{}}\n'
                    "EOF\n")
    fake.chmod(0o755)
    p = claude_cli.ClaudeCLI()
    monkeypatch.setattr(p, "binary", lambda: str(fake))
    res = asyncio.run(p.run(RunSpec(prompt="x", cwd=str(tmp_path))))
    assert res.text == "hi" and res.cost_usd == 0.12
    w = plan_usage.summary()["windows"]["seven_day"]
    assert w["utilization"] == 0.8 and w["status"] == "allowed_warning" and w["label"] == "weekly"
    plan_usage.reset_for_tests()


def test_goal_spend_counts_plan_runs_and_folder_names(tmp_path):
    import asyncio

    from server.db import Database
    from server.director import _folder_name

    async def go():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        g = await db.create_goal("speed", "speed it up")
        for cost, billing in ((0.05, "api"), (0.49, "subscription"), (0.40, "subscription"), (1.0, "free")):
            await db.create_task("t", "code", goal_id=g["id"], cost_usd=cost, billing=billing)
        out = await db.goal_spend(g["id"]), await db.goal_totals(g["id"])
        await db.close()
        return out

    (api, plan, n), (total, n2) = asyncio.run(go())
    assert round(api, 2) == 0.05 and round(plan, 2) == 0.89 and n == n2 == 4 and round(total, 2) == 0.94
    assert _folder_name({"title": "I need you to improve performance drastically on web, the game should be 3-4 times faster", "objective": ""}) == "improve-performance-web-game"


def test_goals_run_without_asking(client, tmp_path, monkeypatch):
    from server import settings_store
    from server.providers import mock

    # approvals are off by default, also for installs that saved the old "risky" default
    assert client.get("/api/settings").json()["approvals"]["mode"] == "off"
    old = tmp_path / "config.json"
    old.write_text(json.dumps({"approvals": {"mode": "risky"}}))
    saved = settings_store._cache
    monkeypatch.setattr(settings_store, "CONFIG_PATH", old)
    settings_store._cache = None
    try:
        assert settings_store.get()["approvals"] == {"mode": "off", "v": 2}
        old.write_text(json.dumps({"approvals": {"mode": "risky", "v": 2}}))  # chosen after the change: kept
        settings_store._cache = None
        assert settings_store.get()["approvals"]["mode"] == "risky"
    finally:
        settings_store._cache = saved
        monkeypatch.undo()

    # a goal's task asks a question: the director answers it and the operator is never asked
    g = client.post("/api/goals", json={"objective": "ASK_TASK pick a theme colour", "max_usd": 1}).json()
    done = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["status"] == "done" and x, timeout=15)
    tid = done["tasks"][0]["id"]
    evs = client.get(f"/api/tasks/{tid}/events").json()["events"]
    assert any(e["kind"] == "auto_answered" and "Use blue" in e["payload"]["a"] for e in evs)
    assert client.get(f"/api/tasks/{tid}").json()["meta"]["qa"][0]["by"] == "director"
    assert not any(e["kind"] == "waiting_for_human" for e in evs)
    assert "Use blue" in client.get(f"/api/tasks/{tid}").json()["summary"]  # the reply reached the worker
    assert any("operator delegated" in (sp.system or "") for sp in mock.SEEN)  # goal tasks are told not to ask permission

    # what only the operator has still reaches them
    g = client.post("/api/goals", json={"objective": "ASK_TASK OPERATOR_ONLY log in to the portal", "max_usd": 1}).json()
    t = wait_for(lambda: next((t for t in client.get(f"/api/goals/{g['id']}").json()["tasks"] if t["status"] == "waiting_for_human"), None))
    assert client.post(f"/api/tasks/{t['id']}/answer", json={"reply": "hunter2"}).status_code == 200
    wait_for(lambda: client.get(f"/api/goals/{g['id']}").json()["status"] == "done", timeout=15)

    # a "blocked" decision gets a second look before it interrupts the operator
    g = client.post("/api/goals", json={"objective": "BLOCK_ME tidy the docs", "max_usd": 1}).json()
    done = wait_for(lambda: (x := client.get(f"/api/goals/{g['id']}").json())["status"] in ("done", "blocked") and x, timeout=15)
    assert done["status"] == "done"
    assert any("Didn't ask you" in (e["payload"].get("thought") or "") for e in done["events"])


def test_claude_mcp_opt_in(client):
    from server import settings_store
    from server.providers import claude_cli
    from server.providers.base import RunSpec

    p = claude_cli.ClaudeCLI()
    spec = lambda tools: RunSpec(prompt="hi", tools=tools, cwd="/tmp")  # noqa: E731
    assert "--strict-mcp-config" in p.command(spec("agent"))
    settings_store.update({"mcp": {"allow": ["claude.ai Scrols"]}})
    try:
        agent, ask = p.command(spec("agent")), p.command(spec("none"))
        assert "--strict-mcp-config" not in agent and "mcp__claude_ai_Scrols" in agent
        assert "--strict-mcp-config" in ask and not any(a.startswith("mcp__") for a in ask)
    finally:
        settings_store.update({"mcp": {"allow": []}})
    m = claude_cli.LIST_RE.match("claude.ai Scrols: https://app.scrols.com/api/mcp - ✔ Connected")
    assert m[1] == "claude.ai Scrols" and m[3] == "✔"


def test_mcp_oauth_flow(client, monkeypatch):
    import asyncio
    import json as _json
    from urllib.parse import parse_qs, urlparse

    import httpx

    from server import mcp_oauth, settings_store
    from server.providers import claude_cli
    from server.providers.base import RunSpec

    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        u = req.url
        if u.path.startswith("/.well-known/oauth-protected-resource"):
            return httpx.Response(200, json={"resource": "https://mcp.test/api/mcp", "authorization_servers": ["https://mcp.test"], "scopes_supported": ["a:read"]})
        if u.path == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json={"authorization_endpoint": "https://mcp.test/authorize", "token_endpoint": "https://mcp.test/token",
                                             "registration_endpoint": "https://mcp.test/register"})
        if u.path == "/register":
            seen["reg"] = _json.loads(req.content)
            return httpx.Response(201, json={"client_id": "cid"})
        if u.path == "/token":
            form = parse_qs(req.content.decode())
            seen.setdefault("grants", []).append(form["grant_type"][0])
            return httpx.Response(200, json={"access_token": f"tok{len(seen['grants'])}", "refresh_token": "ref", "expires_in": 3600})
        return httpx.Response(404)

    monkeypatch.setattr(mcp_oauth, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    settings_store.update({"mcp": {"servers": []}})
    entry = mcp_oauth.add("", "https://mcp.test/api/mcp", "oauth")
    sid = entry["id"]
    try:
        assert sid == "mcp-test" and not mcp_oauth.view(entry)["connected"]
        url = asyncio.run(mcp_oauth.start(sid, "http://desk.local"))
        q = parse_qs(urlparse(url).query)
        assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["cid"] and q["scope"] == ["a:read"]
        assert seen["reg"]["redirect_uris"] == ["http://desk.local/api/mcp/oauth/callback"]
        # the provider redirects the browser here without a session, authorised only by `state`
        r = client.get("/api/mcp/oauth/callback", params={"state": "bogus", "code": "c"})
        assert r.status_code == 400 and "expired" in r.text
        r = client.get("/api/mcp/oauth/callback", params={"state": q["state"][0], "code": "c"})
        assert r.status_code == 200 and "Connected" in r.text
        assert mcp_oauth.view(mcp_oauth.get(sid))["connected"]
        assert client.get("/api/mcp-servers").json()["managed"][0]["connected"]

        path = asyncio.run(mcp_oauth.config_file())
        cfg = _json.loads(open(path).read())["mcpServers"][sid]
        assert cfg["headers"]["Authorization"] == "Bearer tok1" and oct(__import__("os").stat(path).st_mode & 0o777) == "0o600"
        __import__("os").unlink(path)

        tok = _json.loads(settings_store.get_secret("mcp", sid, "tokens"))
        settings_store.put_secret("mcp", sid, "tokens", _json.dumps({**tok, "expires_at": 0}))  # expired -> refreshed
        path = asyncio.run(mcp_oauth.config_file())
        assert _json.loads(open(path).read())["mcpServers"][sid]["headers"]["Authorization"] == "Bearer tok2" and seen["grants"][-1] == "refresh_token"
        __import__("os").unlink(path)

        cmd = claude_cli.ClaudeCLI().command(RunSpec(prompt="hi", tools="agent", cwd="/tmp"), "/x/cfg.json")
        assert cmd[cmd.index("--mcp-config") + 1] == "/x/cfg.json" and "--strict-mcp-config" in cmd and "mcp__mcp-test" in cmd
        assert "--mcp-config" not in claude_cli.ClaudeCLI().command(RunSpec(prompt="hi", tools="none", cwd="/tmp"), "/x/cfg.json")

        assert client.put(f"/api/mcp/servers/{sid}", json={"enabled": False}).status_code == 200
        assert asyncio.run(mcp_oauth.config_file()) is None
    finally:
        assert client.delete(f"/api/mcp/servers/{sid}").status_code == 200
    assert settings_store.get_secret("mcp", sid, "tokens") is None


def test_managed_mcp_reaches_full_ask_tasks(client):
    from server import settings_store
    from server.providers import claude_cli
    from server.providers.base import RunSpec

    # a quick question still runs with the full harness, so it needs the servers signed in under Settings
    assert claude_cli.managed_mcp(RunSpec(prompt="hi", tools="none", cwd="/tmp", task=True))
    assert not claude_cli.managed_mcp(RunSpec(prompt="hi", tools="none", cwd="/tmp"))  # internal calls stay lean
    assert not claude_cli.managed_mcp(RunSpec(prompt="hi", tools="agent", cwd="/tmp", task=True, cloud="c"))
    settings_store.update({"claude": {"access": "lean"}})
    try:
        assert not claude_cli.managed_mcp(RunSpec(prompt="hi", tools="none", cwd="/tmp", task=True))
        assert claude_cli.managed_mcp(RunSpec(prompt="hi", tools="research", cwd="/tmp", task=True))
    finally:
        settings_store.update({"claude": {"access": "full"}})


def test_mcp_oauth_refresh_margin_and_rejection(client, monkeypatch):
    import asyncio
    import json as _json
    import time

    import httpx

    from server import mcp_oauth, settings_store

    status = {"code": 200}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/.well-known/oauth-protected-resource"):
            return httpx.Response(200, json={"authorization_servers": ["https://r.test"]})
        if req.url.path == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json={"authorization_endpoint": "https://r.test/a", "token_endpoint": "https://r.test/t"})
        if req.url.path == "/t":
            return httpx.Response(status["code"], json={"access_token": "new", "refresh_token": "ref2", "expires_in": 3600}
                                  if status["code"] == 200 else {"error": "invalid_grant"})
        return httpx.Response(404)

    monkeypatch.setattr(mcp_oauth, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    settings_store.update({"mcp": {"servers": []}})
    sid = mcp_oauth.add("r", "https://r.test/mcp", "oauth")["id"]
    put = lambda **t: settings_store.put_secret("mcp", sid, "tokens", _json.dumps({"access_token": "old", "refresh_token": "ref", **t}))  # noqa: E731
    settings_store.put_secret("mcp", sid, "client", _json.dumps({"client_id": "cid"}))
    bearer = lambda: asyncio.run(mcp_oauth._bearer(mcp_oauth.get(sid)))  # noqa: E731
    try:
        put(expires_at=time.time() + 300)  # five minutes left: too little for a run, so it is refreshed now
        assert bearer() == "new"
        put(expires_at=time.time() + 300)
        status["code"] = 400  # provider rejects the refresh token: keep the still-valid token, show signed out once it lapses
        assert bearer() == "old"
        tok = _json.loads(settings_store.get_secret("mcp", sid, "tokens"))
        assert tok["refresh_token"] == "" and mcp_oauth.view(mcp_oauth.get(sid))["connected"]
        settings_store.put_secret("mcp", sid, "tokens", _json.dumps({**tok, "expires_at": time.time() - 1}))
        assert bearer() is None and not mcp_oauth.view(mcp_oauth.get(sid))["connected"]
    finally:
        mcp_oauth.remove(sid)


def test_mcp_header_server_and_validation(client):
    import asyncio
    import json as _json
    import os

    from server import mcp_oauth

    assert client.post("/api/mcp/servers", json={"url": "nope"}).status_code == 400
    assert client.post("/api/mcp/servers", json={"url": "https://x.test/mcp", "auth": "header"}).status_code == 400
    s = client.post("/api/mcp/servers", json={"url": "https://x.test/mcp", "name": "My Key", "auth": "header", "header_name": "X-Api-Key", "header_value": "k"}).json()
    try:
        assert s["id"] == "my-key" and s["connected"]
        path = asyncio.run(mcp_oauth.config_file())
        assert _json.loads(open(path).read())["mcpServers"]["my-key"]["headers"] == {"X-Api-Key": "k"}
        os.unlink(path)
    finally:
        client.delete("/api/mcp/servers/my-key")


def test_usage_api(client):
    client.post("/api/command", json={"text": "hello", "mode": "ask"})
    u = client.get("/api/usage", params={"days": 7, "tz": 60}).json()
    assert len(u["daily"]) == 7 and u["daily"][-1]["tasks"] >= 1
    assert set(u["daily"][0]) == {"day", "sub", "api", "tasks", "tokens"} and "week" in u and "plan" in u and "budget" in u
    assert client.get("/api/usage", params={"days": 999}).json()["daily"].__len__() == 60


def test_weekly_cap_and_subscription_usage(client):
    import asyncio
    from types import SimpleNamespace

    from server import providers, settings_store
    from server.orchestrator import TaskOrchestrator

    u = client.get("/api/usage").json()
    assert isinstance(u["subscriptions"], list) and "spent_week" in u and {"sub_weekly_usd", "weekly_usd"} <= set(u["budget"])

    async def spent_today(secs=86400):
        return {"api": 0.0, "subscription": 3.0 if secs > 86400 else 1.0}  # 1 today, 3 over the week

    async def attention(*a):
        pass

    fake = SimpleNamespace(db=SimpleNamespace(spent_today=spent_today), _attention=attention, _plan_held=False, _limited=False, on_unblocked=[])
    try:
        settings_store.update({"budget": {"sub_daily_usd": 5.0, "sub_weekly_usd": 2.0}})
        asyncio.run(TaskOrchestrator.refresh_caps(fake))
        assert providers._capped == {"subscription"}  # under the daily cap, over the weekly one
        settings_store.update({"budget": {"sub_weekly_usd": 0.0}})
        asyncio.run(TaskOrchestrator.refresh_caps(fake))
        assert not providers._capped
    finally:
        settings_store.update({"budget": {"sub_daily_usd": 0.0, "sub_weekly_usd": 0.0}})
        providers.set_capped(frozenset())


def test_plan_usage_from_unified_windows_and_usage_text():
    from server import plan_usage

    plan_usage.reset_for_tests()
    plan_usage.record({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 1796865600, "rateLimitType": "five_hour",
                       "unifiedWindows": {"five_hour": {"utilization": 0.45, "resetsAt": 1796865600, "status": "allowed"},
                                          "seven_day": {"utilization": 0.14, "resetsAt": 1797256800, "status": "allowed"}}}}, now=1796860000)
    s = plan_usage.summary(now=1796860001)
    assert s["windows"]["five_hour"]["utilization"] == 0.45 and s["windows"]["seven_day"]["utilization"] == 0.14 and s["known"]
    ev = plan_usage.parse_usage_text("Current session: 45% used · resets Dec 10, 1:20am (UTC)\nCurrent week (all models): 14% used · resets Dec 14, 2pm (UTC)\n", now=1796860000)
    assert [e["rate_limit_info"]["rateLimitType"] for e in ev] == ["five_hour", "seven_day"]
    assert ev[0]["rate_limit_info"]["utilization"] == 0.45 and ev[1]["rate_limit_info"]["resetsAt"] == 1797256800
    plan_usage.reset_for_tests()


def test_claude_uses_real_plan_percent_not_dollar_cap(monkeypatch):
    from server import plan_usage, providers, settings_store

    plan_usage.reset_for_tests()
    monkeypatch.setitem(settings_store.get(), "budget", {**settings_store.get()["budget"], "weekly_day_pct": 0, "weekly_stop_pct": 90})
    only = {k: v for k, v in providers.registry().items() if k == "claude"}
    monkeypatch.setattr(providers, "registry", lambda: only)
    monkeypatch.setattr(providers, "available", lambda p: (True, ""))
    monkeypatch.setattr(providers, "_capped", frozenset({"subscription"}))
    now = time.time()
    rec = lambda u: plan_usage.record({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rate_limit_type": "seven_day", "utilization": u, "resets_at": now + 86400}}, now=now)
    assert not providers.plan_known()
    with pytest.raises(providers.NoProvider):
        providers.route("code", "standard", "claude")  # no reading yet: the $ cap still applies
    rec(0.40)
    assert providers.route("code", "standard", "claude")[0].name == "claude" and not plan_usage.blocked(now)[0]
    rec(0.93)
    assert plan_usage.blocked(now)[0] and "93%" in plan_usage.blocked(now)[1]
    plan_usage.reset_for_tests()


def test_lifting_a_limit_wakes_waiting_goals(client):
    from server import main, providers

    async def go():
        g = await main.director.create("wake test")
        await main.director.set_status(g["id"], "paused")
        await main.orch.db.update_goal(g["id"], status="active", next_run_at=time.time() + 3600, meta={"held_until": time.time() + 3600})
        main.orch._limited = True
        providers.set_capped(frozenset())
        await main.orch.refresh_caps()
        return await main.orch.db.get_goal(g["id"])

    g = client.portal.call(go)
    assert g["next_run_at"] < time.time() + 60 and "lifted" in g["notes"]


def test_manage_goal_tool_reopens_and_raises_budget(client):
    gid = client.post("/api/goals", json={"objective": "finish me"}).json()["id"]
    client.post(f"/api/goals/{gid}/complete")
    call = lambda a: _rpc(client, "tools/call", {"name": "manage_goal", "arguments": {"id": gid, **a}})["result"]
    assert "$50.00" in call({"action": "set_budget", "max_usd": 50})["content"][0]["text"]
    assert "active" in call({"action": "resume"})["content"][0]["text"]
    assert client.get(f"/api/goals/{gid}").json()["max_usd"] == 50
    client.post(f"/api/goals/{gid}/cancel")


def test_threads_sort_into_tasks(client):
    from server import groups
    assert groups.pick("Fix the arcasia tutorial onboarding", {"Arcasia tutorial": ["Redo the tutorial"]}) == "Arcasia tutorial"
    assert groups.pick("Research NAS drives", {"Arcasia tutorial": ["Redo the tutorial"]}) == "Research nas drives"
    a = client.post("/api/command", json={"text": "redesign the quest tracker HUD", "mode": "ask"}).json()["task"]
    b = client.post("/api/command", json={"text": "quest tracker HUD colours too", "mode": "ask"}).json()["task"]
    c = client.post("/api/command", json={"text": "plan my trip", "mode": "ask", "group": "Travel"}).json()["task"]
    assert a["meta"]["group"] == b["meta"]["group"] and c["meta"]["group"] == "Travel"
    assert client.post(f"/api/threads/{a['id']}/group", json={"text": "Travel"}).json()["ok"]
    assert client.get(f"/api/tasks/{a['id']}").json()["meta"]["group"] == "Travel"
    assert client.post("/api/groups/rename", json={"old": "Travel", "new": "Trips"}).json()["moved"] >= 2
    assert client.get(f"/api/tasks/{c['id']}").json()["meta"]["group"] == "Trips"


def test_code_sessions_get_their_own_worktree(client, tmp_path):
    import subprocess
    from server import settings_store, worktrees
    repo = tmp_path / "wtproj"
    repo.mkdir()
    for cmd in (["init", "-q"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True)
    settings_store.update({"projects": [*settings_store.get().get("projects", []), str(repo)]})
    a = client.post("/api/command", json={"text": "refactor the parser module and fix the failing tests", "mode": "task", "kind": "code", "cwd": str(repo)}).json()["task"]
    b = client.post("/api/command", json={"text": "add a test for the parser", "mode": "task", "kind": "code", "cwd": str(repo)}).json()["task"]
    q = client.post("/api/command", json={"text": "what does the parser do?", "mode": "ask", "cwd": str(repo)}).json()["task"]
    wt = repo / ".desk-worktrees"
    assert a["cwd"] != b["cwd"] and Path(a["cwd"]).parent == Path(b["cwd"]).parent == wt  # parallel sessions never share a checkout
    assert a["meta"]["worktree"]["branch"].startswith("desk/refactor-parser")
    assert q["cwd"] == str(repo)  # questions read the main checkout
    wait_for(lambda: client.get(f"/api/tasks/{a['id']}").json()["status"] == "completed")
    f = client.post(f"/api/sessions/{a['id']}/send", json={"text": "also update the docs"}).json()["task"]
    assert f["cwd"] == a["cwd"] and f["meta"]["worktree"]["branch"] == a["meta"]["worktree"]["branch"]  # follow-ups stay on the branch
    assert "/.desk-worktrees/" in (repo / ".git" / "info" / "exclude").read_text()
    assert a["meta"]["worktree"]["branch"] in worktrees.note(a["cwd"])
    wait_for(lambda: all(client.get(f"/api/tasks/{i}").json()["status"] == "completed" for i in (b["id"], f["id"])))
    assert worktrees.prune(set(), [str(repo)]) == 0  # fresh: still within the idle window
    import os
    old = time.time() - 5 * 86400
    for d in wt.iterdir():
        os.utime(d, (old, old))
    assert worktrees.prune({a["cwd"]}, [str(repo)]) == 1  # a's in use; b's is merged (no commits of its own), idle, clean
    assert Path(a["cwd"]).exists() and not Path(b["cwd"]).exists()


def test_session_transcript_steps_and_access(client):
    from server.providers import mock
    tid = client.post("/api/command", json={"text": "what is in the readme", "mode": "task", "kind": "ask", "access": "plan"}).json()["task"]["id"]
    t = wait_for(lambda: (x := client.get(f"/api/tasks/{tid}").json())["status"] == "completed" and x)
    assert t["meta"]["access"] == "plan" and mock.SEEN[-1].access == "plan" and t["summary"].startswith("Plan:")
    tr = client.get(f"/api/sessions/{tid}/transcript").json()["turns"]
    assert [s["t"] for s in tr[0]["steps"]] == ["tool", "result"] and tr[0]["steps"][0]["name"] == "Read" and tr[0]["result"]
    # approving the plan: the next turn runs with edit access on the same executor session
    f = client.post(f"/api/sessions/{tid}/send", json={"text": "Approved, go ahead", "access": "edit"}).json()["task"]
    assert f["meta"]["access"] == "edit" and f["meta"]["root"] == tid and f["session_id"] == "mock-1"
    wait_for(lambda: client.get(f"/api/tasks/{f['id']}").json()["status"] == "completed")
    g = client.post(f"/api/sessions/{tid}/send", json={"text": "and one more"}).json()["task"]
    assert g["meta"]["access"] == "edit"  # settings carry over
    wait_for(lambda: client.get(f"/api/tasks/{g['id']}").json()["status"] == "completed")
    assert len(client.get(f"/api/sessions/{tid}/transcript").json()["turns"]) == 3


def test_session_queue_interrupt_and_fork(client):
    tid = client.post("/api/command", json={"text": "SLOW_ME build the thing", "mode": "task", "kind": "ask"}).json()["task"]["id"]
    wait_for(lambda: client.get(f"/api/tasks/{tid}").json()["status"] == "running")
    assert client.post(f"/api/sessions/{tid}/send", json={"text": "first queued"}).json()["queued"] == 1
    assert client.post(f"/api/sessions/{tid}/send", json={"text": "second queued"}).json()["queued"] == 2
    assert client.delete(f"/api/sessions/{tid}/queue/1").json()["queue"] == [{"text": "first queued"}]
    # the queue drains in order once the running turn ends
    wait_for(lambda: len(turns := [t for t in client.get("/api/tasks").json()["tasks"] if (t["meta"] or {}).get("root") == tid]) == 1
             and turns[0]["status"] == "completed", timeout=10)
    assert not client.get(f"/api/tasks/{tid}").json()["meta"].get("queue")
    # interrupt: "now" stops the running turn and sends straight away, resuming the stopped turn's session
    s2 = client.post("/api/command", json={"text": "SLOW_ME another long one", "mode": "task", "kind": "ask"}).json()["task"]["id"]
    wait_for(lambda: client.get(f"/api/tasks/{s2}").json()["session_id"])  # the executor session is known as soon as it starts
    client.post(f"/api/sessions/{s2}/send", json={"text": "change of plan", "now": True})
    assert client.get(f"/api/tasks/{s2}").json()["status"] == "cancelled"
    nxt = wait_for(lambda: [t for t in client.get("/api/tasks").json()["tasks"] if (t["meta"] or {}).get("root") == s2])
    assert len(nxt) == 1 and nxt[0]["goal"] == "change of plan" and nxt[0]["session_id"] == "mock-1"
    # stop
    s3 = client.post("/api/command", json={"text": "SLOW_ME third", "mode": "task", "kind": "ask"}).json()["task"]["id"]
    wait_for(lambda: client.get(f"/api/tasks/{s3}").json()["status"] == "running")
    assert client.post(f"/api/sessions/{s3}/stop").json()["stopped"] == 1
    # fork: a new session that starts from a copy of this one
    fk = client.post(f"/api/tasks/{tid}/fork", json={"text": "try it another way"}).json()
    assert fk["meta"]["forked_from"] == tid and fk["meta"]["fork"] is True and "parent" not in fk["meta"]
    wait_for(lambda: client.get(f"/api/tasks/{fk['id']}").json()["status"] == "completed")
    from server.providers import mock
    assert any(s.fork and s.resume == "mock-1" for s in mock.SEEN)


def test_review_flags(tmp_path):
    from server import orchestrator as o
    (tmp_path / "a.html").write_text("x")
    (tmp_path / "b.md").write_text("y")
    text, found = o.extract_review("Done.\nREVIEW: a.html - check the tier colours\n- REVIEW: `b.md`\nSUMMARY: ok")
    assert found == [("a.html", "check the tier colours"), ("b.md", "")] and "REVIEW" not in text and "SUMMARY: ok" in text
    files = o.flag_review([{"path": "a.html", "status": "new", "size": 1}], found, str(tmp_path))
    assert files[0]["review"] == "check the tier colours" and files[1]["path"] == "b.md" and files[1]["review"]
    assert o.flag_review([], [("../x", "")], str(tmp_path)) == []


def test_forks_get_their_own_worktree(client, tmp_path):
    import subprocess
    from server import settings_store
    repo = tmp_path / "forkproj"
    repo.mkdir()
    for cmd in (["init", "-q"], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True)
    settings_store.update({"projects": [*settings_store.get().get("projects", []), str(repo)]})
    a = client.post("/api/command", json={"text": "add a dark mode toggle", "mode": "task", "cwd": str(repo)}).json()["task"]  # no code keyword
    assert a["meta"]["worktree"]["branch"].startswith("desk/")
    wait_for(lambda: client.get(f"/api/tasks/{a['id']}").json()["status"] == "completed")
    f = client.post(f"/api/tasks/{a['id']}/fork", json={"text": "try it with CSS variables instead"}).json()
    assert f["cwd"] != a["cwd"] and f["meta"]["worktree"]["branch"] != a["meta"]["worktree"]["branch"]
    assert Path(f["cwd"]).parent == Path(a["cwd"]).parent


def test_files_named_in_the_reply_become_artifacts(tmp_path):
    from server import orchestrator
    (tmp_path / "pick").mkdir()
    (tmp_path / "pick" / "index.html").write_text("<p>hi</p>")
    out = orchestrator.mentioned("It's open: `pick/index.html`, also `nope.html` and `../x.html`.", str(tmp_path), set())
    assert out == [("pick/index.html", "Mentioned in the reply")]
    assert orchestrator.flag_review([], out, str(tmp_path))[0]["review"] == "Mentioned in the reply"
    bare = orchestrator.mentioned(f"Open as an artifact: pick/index.html. Also {tmp_path}/pick/index.html and http://localhost:5180/pick/index.html",
                                  str(tmp_path), set())
    assert [p for p, _ in bare] == ["pick/index.html"]
    assert orchestrator.mentioned(f"at {tmp_path}/pick/index.html", str(tmp_path), {"pick/index.html"}) == []  # already shown with its caption


def test_start_goal_tool_is_for_desk_runs(client):
    rpc = lambda scope, a: client.post(f"/mcp?scope={scope}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                    "params": {"name": "start_goal", "arguments": a}}).json()["result"]
    assert rpc("read", {"objective": "x"})["isError"]
    text = rpc("agent", {"objective": "Import Shoreline Grotto into the game client"})["content"][0]["text"]
    gid = text.split()[2].rstrip(":")
    assert client.get(f"/api/goals/{gid}").json()["objective"] == "Import Shoreline Grotto into the game client"
    client.post(f"/api/goals/{gid}/cancel")


def test_follow_ups_repick_the_tier_unless_chosen(client):
    a = client.post("/api/command", json={"text": "what is 2+2", "mode": "ask"}).json()["task"]
    assert a["tier"] == "fast"
    wait_for(lambda: client.get(f"/api/tasks/{a['id']}").json()["status"] == "completed")
    b = client.post(f"/api/tasks/{a['id']}/followup", json={"text": "now design a comprehensive plan"}).json()
    assert b["tier"] == "deep"
    c = client.post("/api/command", json={"text": "what is 3+3", "mode": "ask", "tier": "fast"}).json()["task"]
    wait_for(lambda: client.get(f"/api/tasks/{c['id']}").json()["status"] == "completed")
    assert client.post(f"/api/tasks/{c['id']}/followup", json={"text": "and 4+4?"}).json()["tier"] == "fast"


def test_claude_todo_tools_become_the_pinned_plan():
    from server.providers.claude_cli import plan_step
    todo: dict = {}
    assert plan_step("TodoWrite", {"todos": [{"content": "a", "status": "completed"}, {"content": "b", "status": "in_progress"}]}, todo)["items"] == [
        {"content": "a", "status": "completed"}, {"content": "b", "status": "in_progress"}]
    plan_step("TaskCreate", {"subject": "read"}, todo)
    plan_step("TaskCreate", {"subject": "fix"}, todo)
    assert plan_step("TaskUpdate", {"taskId": "1", "status": "completed"}, todo)["items"] == [
        {"content": "read", "status": "completed"}, {"content": "fix", "status": "pending"}]
    assert plan_step("Bash", {"command": "ls"}, todo) is None


def test_ask_user_and_show_file_reach_the_runs_chat(client):
    rpc = lambda q, m, p=None: client.post(f"/mcp?{q}", json={"jsonrpc": "2.0", "id": 1, "method": m, "params": p or {}}).json()["result"]
    names = lambda q: {t["name"] for t in rpc(q, "tools/list")["tools"]}
    assert {"ask_user", "show_file", "update_plan"} <= names("scope=agent&task=x")
    assert not {"ask_user", "show_file"} & (names("scope=agent") | names(""))
    t = client.post("/api/command", json={"text": "write a script that prints hi", "kind": "code", "mode": "task"}).json()["task"]
    wait_for(lambda: client.get(f"/api/tasks/{t['id']}").json()["status"] in ("completed", "failed"))
    cwd = Path(client.get(f"/api/tasks/{t['id']}").json()["cwd"])
    (cwd / "out.html").write_text("<p>hi</p>")
    call = lambda name, a: rpc(f"scope=agent&task={t['id']}", "tools/call", {"name": name, "arguments": a})
    assert "out.html" in call("show_file", {"paths": [str(cwd / "out.html"), "../nope.html"], "caption": "the page"})["content"][0]["text"]
    assert client.get(f"/api/tasks/{t['id']}").json()["meta"]["shown"][0] == {"path": "out.html", "status": "edited", "size": 9, "review": "the page"}
    call("update_plan", {"items": [{"content": "write", "status": "in_progress"}, {"content": "check", "status": "pending"}]})
    assert "1 of 2 done" in call("update_plan", {"advance": True})["content"][0]["text"]
    assert [i["status"] for i in client.get(f"/api/tasks/{t['id']}").json()["meta"]["plan"]] == ["completed", "in_progress"]
    assert "QUESTION" in call("ask_user", {"question": "which colour?", "options": ["red", "blue"]})["content"][0]["text"]  # not live any more


def test_ask_user_holds_the_run_until_the_operator_answers(client):
    from server import main
    from server.orchestrator import Runtime
    t = client.post("/api/command", json={"text": "what is 5+5", "mode": "ask"}).json()["task"]
    wait_for(lambda: client.get(f"/api/tasks/{t['id']}").json()["status"] == "completed")

    async def live():
        await main.db.update_task(t["id"], status="running")
        main.orch._rt[t["id"]] = Runtime(t["id"])
    client.portal.call(live)
    fut = client.portal.start_task_soon(main.orch.ask_from_tool, t["id"], "Which colour?", ["Red (Recommended)", "Blue"])
    wait_for(lambda: client.get(f"/api/tasks/{t['id']}").json()["status"] == "waiting_for_human")
    assert client.get(f"/api/tasks/{t['id']}").json()["meta"]["question_options"] == ["Red (Recommended)", "Blue"]
    client.post(f"/api/tasks/{t['id']}/answer", json={"reply": "Blue"})
    assert fut.result(5) == "The operator answered: Blue"
    main.orch._rt.pop(t["id"], None)


def test_unanswered_ask_user_keeps_its_buttons_after_the_run_ends(client, monkeypatch):
    from server import main, orchestrator
    from server.providers.base import RunResult
    from server.providers.mock import MockProvider
    monkeypatch.setattr(orchestrator, "ASK_WAIT", 0.05)

    async def run(self, spec, progress=None):
        if "Operator replied" in spec.prompt:
            return RunResult(text="SUMMARY: done", session_id="m", model="mock")
        tid = next(iter(main.orch._rt))
        assert "hasn't answered" in await main.orch.ask_from_tool(tid, "Which colour?", ["Red", "Blue"])
        return RunResult(text="QUESTION: Which colour is it?", session_id="m", model="mock")
    monkeypatch.setattr(MockProvider, "run", run)
    t = client.post("/api/command", json={"text": "what is 6+6", "mode": "ask"}).json()["task"]
    get = lambda: client.get(f"/api/tasks/{t['id']}").json()
    wait_for(lambda: get()["status"] == "waiting_for_human" and get()["question"] == "Which colour is it?")
    assert get()["meta"]["question_options"] == ["Red", "Blue"]
    client.post(f"/api/tasks/{t['id']}/answer", json={"reply": "Blue"})
    wait_for(lambda: get()["status"] == "completed")


def test_claude_run_ends_at_result_even_if_a_background_process_holds_stdout(tmp_path, monkeypatch):
    import asyncio
    from server.providers.base import RunSpec
    from server.providers.claude_cli import ClaudeCLI

    result = json.dumps({"type": "result", "result": "done", "session_id": "s1"})
    script = tmp_path / "fake-claude"
    script.write_text(f"#!/bin/sh\necho '{result}'\nsleep 30 &\nsleep 30\n")
    script.chmod(0o755)
    monkeypatch.setattr(ClaudeCLI, "command", lambda self, spec, mcp="": [str(script)])
    t0 = time.time()
    res = asyncio.run(ClaudeCLI().run(RunSpec(prompt="x", cwd=str(tmp_path), timeout=20)))
    assert res.text == "done" and res.session_id == "s1" and time.time() - t0 < 5


def test_read_state_is_shared_between_devices(client):
    """One device marking a chat read reaches the others, live and on their next connect."""
    url = "ws://localhost:8088/ws/events"
    with client.websocket_connect(url) as phone:
        base = phone.receive_json()["read"]["base"]
        assert client.post("/api/seen", json={"id": "abc123", "at": base + 0.001}).status_code == 200
        m = phone.receive_json()
        while m["type"] != "seen":
            m = phone.receive_json()
        assert (m["id"], m["at"]) == ("abc123", base + 0.001)
    # a device that is behind can't move it back
    assert client.post("/api/seen", json={"id": "abc123", "at": 1}).json()["at"] == base + 0.001
    with client.websocket_connect(url) as laptop:
        assert laptop.receive_json()["read"]["seen"]["abc123"] == base + 0.001
    assert client.post("/api/seen", json={"id": "_base", "at": 1}).status_code == 400


def test_update_check_says_what_is_installed():
    from server import update

    if update.install_kind() != "git":
        pytest.skip("not a git checkout")
    out = update._check_sync()
    assert out["build"] and out["recent"][0]["text"] and out["recent"][0]["at"] > 0


# ---- the ways autopilot used to hang ----------------------------------------

def _done_task(client, text="what is 5+5"):
    t = client.post("/api/command", json={"text": text, "mode": "ask"}).json()["task"]
    wait_for(lambda: client.get(f"/api/tasks/{t['id']}").json()["status"] == "completed")
    return t["id"]


def _status(client, tid):
    return client.get(f"/api/tasks/{tid}").json()["status"]


@pytest.mark.parametrize("run_ends_first", [True, False])
def test_an_abandoned_question_never_revives_a_finished_task(client, monkeypatch, run_ends_first):
    """The agent's tool call gave up, the run completed, then desk's wait expired and set it 'running' for ever."""
    from server import main, orchestrator
    tid = _done_task(client)
    monkeypatch.setattr(orchestrator, "ASK_WAIT", 0.5)
    rt = orchestrator.Runtime(tid)

    async def live():
        await main.db.update_task(tid, status="running")
        main.orch._rt[tid] = rt
    client.portal.call(live)
    fut = client.portal.start_task_soon(main.orch.ask_from_tool, tid, "Where is the source?", [])
    wait_for(lambda: _status(client, tid) == "waiting_for_human")

    async def finish():
        if run_ends_first:  # what _run's cleanup does
            rt.over = True
            rt.reply.set()
        await main.db.update_task(tid, status="completed")
    client.portal.call(finish)
    assert "hasn't answered" in fut.result(5)
    assert _status(client, tid) == "completed"
    main.orch._rt.pop(tid, None)


def test_tasks_with_no_live_run_are_settled(client):
    from server import main
    ghost, lost = _done_task(client), _done_task(client, "what is 6+6")

    async def break_them():
        await main.db.update_task(ghost, status="running")  # it has a result: it really did finish
        await main.db.update_task(lost, status="running", result="", finished_at=0)
        await main.orch.reap()  # too fresh to judge
        assert (await main.db.get_task(lost))["status"] == "running"
        await main.orch.reap(grace=0)
    client.portal.call(break_them)
    assert (_status(client, ghost), _status(client, lost)) == ("completed", "failed")


def _script(tmp_path, body):
    p = tmp_path / "cli"
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)
    return str(p)


def test_a_silent_cli_is_stopped_as_stalled(tmp_path):
    from server.providers.base import Stalled, stream_lines

    async def go():
        async for _ in stream_lines([_script(tmp_path, "echo hi\nsleep 30\n")], str(tmp_path), 20, stall=0.5):
            pass
    t0 = time.time()
    with pytest.raises(Stalled):
        asyncio.run(go())
    assert time.time() - t0 < 5


def test_a_detached_process_holding_the_pipes_cannot_hang_the_run(tmp_path, monkeypatch):
    from server.providers import base
    real = base._reap
    monkeypatch.setattr(base, "_reap", lambda proc, secs=10: real(proc, 0.5))

    async def go():
        lines = base.stream_lines([_script(tmp_path, "setsid sleep 8 &\necho hi\nsleep 30\n")], str(tmp_path), 20)
        assert await lines.__anext__() == "hi"
        await lines.aclose()
    t0 = time.time()
    asyncio.run(go())
    assert time.time() - t0 < 5


@pytest.mark.parametrize("stuck_runs,status", [(2, "completed"), (99, "failed")])
def test_a_run_that_times_out_is_resumed_in_its_session(client, monkeypatch, stuck_runs, status):
    from server.providers import mock
    from server.providers.base import Stalled
    real, seen = mock.MockProvider.run, []

    async def run(self, spec, progress=None):
        if spec.task and ("STALL_ME" in spec.prompt or "You were stopped" in spec.prompt):
            seen.append((spec.resume, spec.prompt[:20]))
            if len(seen) <= stuck_runs:
                await progress({"t": "session", "id": "mock-1"})
                raise Stalled()
        return await real(self, spec, progress)
    monkeypatch.setattr(mock.MockProvider, "run", run)
    t = client.post("/api/command", json={"text": "STALL_ME write a script", "kind": "code", "mode": "task"}).json()["task"]
    wait_for(lambda: _status(client, t["id"]) in ("completed", "failed"))
    assert _status(client, t["id"]) == status
    assert seen[1] == ("mock-1", "You were stopped aft") and len(seen) == min(stuck_runs + 1, 4)


def test_a_goals_running_task_resumes_after_a_restart(client):
    from server import main
    from server.providers import mock
    tid = _done_task(client)

    async def restart():
        await main.db.update_task(tid, status="running", goal_id="nogoal", session_id="mock-1", result="", finished_at=0, provider="mock")
        await main.orch.start()
    client.portal.call(restart)
    wait_for(lambda: _status(client, tid) == "completed")
    assert mock.SEEN[-1].resume == "mock-1" and mock.SEEN[-1].prompt.startswith("Desk restarted")


def test_a_planner_limit_waits_instead_of_pausing_the_goal(client, monkeypatch):
    from server import main, providers

    async def limited(*a, **k):
        raise RuntimeError("API Error: 529 overloaded")
    monkeypatch.setattr(providers, "complete", limited)
    gid = client.post("/api/command", json={"text": "learn about widgets", "mode": "goal"}).json()["goal"]["id"]
    wait_for(lambda: client.portal.call(main.db.get_goal, gid)["next_run_at"] > time.time() + 600)
    g = client.portal.call(main.db.get_goal, gid)
    assert g["status"] == "active" and not (g["meta"] or {}).get("errors")


def test_desk_tools_outlast_claudes_idle_abort():
    from server import desk_context, orchestrator
    cfg = json.loads(open(desk_context.mcp_config("t1")).read())
    assert cfg["mcpServers"]["desk"]["timeout"] > orchestrator.ASK_WAIT * 1000


# ---- follow-ups to an autopilot goal are acted on or answered, never just "done" ----

def _goal(client, gid):
    return client.get(f"/api/goals/{gid}").json()


def _finished_goal(client, **kw):
    g = client.post("/api/goals", json={"objective": "learn about widgets", "max_usd": 1, **kw}).json()
    return wait_for(lambda: (x := _goal(client, g["id"]))["status"] == "done" and x, timeout=15)


def _script_director(monkeypatch, *decisions):
    """The planner returns these in turn (the last one repeats); gives back the prompts it was sent."""
    from server.providers.base import RunResult
    prompts = []

    async def complete(prompt, system="", **k):
        prompts.append(prompt)
        d = decisions[min(len(prompts), len(decisions)) - 1]
        d = await d() if callable(d) else d
        return RunResult(text=json.dumps({"thought": "t", "notes": "n", "tasks": [], **d}), model="mock")
    monkeypatch.setattr(providers, "complete", complete)
    return prompts


def _replies(g):
    return [x["a"] for x in g["meta"].get("qa", []) if x["by"] == "reply"]


def _follow_up(client, gid, text):
    client.post(f"/api/goals/{gid}/answer", json={"reply": text})
    return wait_for(lambda: (x := _goal(client, gid))["status"] == "done" and _replies(x) and x, timeout=15)


def test_a_planner_that_only_says_done_cannot_drop_a_follow_up(client):
    g = _finished_goal(client)  # the mock planner says "done" to everything once a task has finished
    after = _follow_up(client, g["id"], "merge all the branches")
    assert len(after["tasks"]) == len(g["tasks"]) + 1
    task = max(after["tasks"], key=lambda t: t["created_at"])
    assert "merge all the branches" in task["goal"] and task["kind"] == "code" and task["status"] == "completed"
    assert _replies(after) == [task["summary"]]


def test_a_follow_up_question_is_answered(client, monkeypatch):
    g = _finished_goal(client)
    prompts = _script_director(monkeypatch, {"status": "done", "reply": "Everything but captions."})
    after = _follow_up(client, g["id"], "is there anything you didn't deliver")
    assert _replies(after) == ["Everything but captions."] and len(after["tasks"]) == len(g["tasks"])
    assert after["report"] == g["report"]  # the reply doesn't wipe the report
    assert "NOTHING DONE ABOUT IT YET] is there anything you didn't deliver" in prompts[0] and "LAST REPORT" in prompts[0]
    assert "YOU JUST CHOSE" in prompts[1]  # finishing without work gets a second look
    prompts.clear()
    client.post(f"/api/goals/{g['id']}/answer", json={"reply": "why not captions?"})
    wait_for(lambda: len(prompts) == 2 and _goal(client, g["id"])["status"] == "done")
    earlier, now = prompts[0].split("EARLIER CONVERSATION")[1].split("LAST REPORT")
    assert "You: Everything but captions." in earlier and "why not captions?" not in earlier and "why not captions?" in now
    prompts.clear()
    client.post(f"/api/goals/{g['id']}/resume")
    wait_for(lambda: prompts and _goal(client, g["id"])["status"] == "done")
    assert "OPERATOR MESSAGES" not in prompts[0]  # answered: it isn't brought up again


def test_the_second_look_starts_the_work_a_follow_up_asked_for(client, monkeypatch):
    g = _finished_goal(client)
    prompts = _script_director(monkeypatch, {"status": "done", "reply": "Merging is your call."},
                               {"status": "continue", "reply": "Merging now.", "tasks": [{"title": "merge", "kind": "code", "prompt": "merge them"}]},
                               {"status": "done", "reply": "Merged."})
    client.post(f"/api/goals/{g['id']}/answer", json={"reply": "merge all the branches"})
    after = wait_for(lambda: (x := _goal(client, g["id"]))["status"] == "done" and len(_replies(x)) == 2 and x, timeout=15)
    assert _replies(after) == ["Merging now.", "Merged."] and len(prompts) == 3
    assert "tasks were started after this one" in prompts[2]


def test_a_message_sent_while_the_director_is_planning_is_not_lost(client, monkeypatch):
    from server import main
    g = _finished_goal(client)

    async def written_mid_plan():
        await main.director.answer(g["id"], "and also tidy the readme")
        return {"status": "done", "reply": "First answered."}
    prompts = _script_director(monkeypatch, {"status": "done", "reply": "x"}, written_mid_plan, {"status": "done", "reply": "Both answered."})
    client.post(f"/api/goals/{g['id']}/answer", json={"reply": "is it finished?"})
    after = wait_for(lambda: (x := _goal(client, g["id"]))["status"] == "done" and _replies(x) and x, timeout=15)
    assert _replies(after) == ["Both answered."]
    assert "is it finished?" in prompts[2] and "and also tidy the readme" in prompts[2]
    assert [x["a"] for x in after["meta"]["qa"] if x["by"] == "you"] == ["is it finished?", "and also tidy the readme"]


def test_a_follow_up_past_the_budget_says_so(client):
    g = _finished_goal(client)
    client.patch(f"/api/goals/{g['id']}", json={"max_usd": 0})
    client.post(f"/api/goals/{g['id']}/answer", json={"reply": "add a dark theme"})
    p = wait_for(lambda: (x := _goal(client, g["id"]))["status"] == "paused" and x)
    assert p["question"].startswith("Budget reached") and "hasn't been dealt with" in p["question"] and p["report"] == g["report"]
    client.post(f"/api/goals/{g['id']}/resume")  # extends the budget; the message is still waiting
    after = wait_for(lambda: (x := _goal(client, g["id"]))["status"] == "done" and x, timeout=15)
    assert any("add a dark theme" in t["goal"] for t in after["tasks"])
