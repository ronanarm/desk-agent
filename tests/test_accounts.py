"""Several Claude and ChatGPT accounts, and model lists that come from the executors themselves (fake CLIs)."""
import asyncio
import json
import sys
import time

import pytest
from fastapi.testclient import TestClient

from server import accounts, catalog, config, plan_usage, providers, settings_store
from server.main import app

FAKE = r'''#!%s
import json, os, sys, time
a, home = sys.argv[1:], os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get("CODEX_HOME") or os.environ["FAKE_HOME"]
who = os.path.join(home, "who")
say = lambda o: print(json.dumps(o), flush=True)
email = open(who).read() if os.path.exists(who) else os.environ.get("FAKE_MAIN", "")
if a[:2] == ["auth", "login"]:
    print("If the browser didn't open, visit:\nhttps://claude.ai/oauth/authorize?x=1\nPaste code here if prompted > ", end="", flush=True)
    code = sys.stdin.readline().strip()
    if "@" not in code:
        print("Couldn't log in: That code wasn't accepted."); sys.exit(1)
    open(who, "w").write(code)
elif a[:1] == ["app-server"]:
    for line in sys.stdin:
        m = json.loads(line)
        if m["method"] == "account/read":
            say({"id": m["id"], "result": {"account": {"type": "chatgpt", "email": email, "planType": "plus"} if email else None}})
        elif m["method"] == "account/rateLimits/read":
            say({"id": m["id"], "result": {"rateLimits": {"primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": time.time() + 600},
                                                          "secondary": {"usedPercent": 12, "windowDurationMins": 10080, "resetsAt": time.time() + 9999}}}})
        elif m["method"] == "model/list":
            c = m["params"].get("cursor")
            say({"id": m["id"], "result": {"data": [{"model": "gpt-b" if c else "gpt-a", "displayName": "GPT-B" if c else "GPT-A", "hidden": False},
                                                    {"model": "secret", "hidden": True}], "nextCursor": None if c else "2"}})
        elif m["method"] == "account/login/start":
            say({"id": m["id"], "result": {"type": "chatgptDeviceCode", "loginId": "l", "verificationUrl": "https://auth.openai.com/codex/device", "userCode": "AB-12"}})
            time.sleep(.3)
            open(who, "w").write("gpt@x.io"); open(os.path.join(home, "auth.json"), "w").write("{}")
            say({"method": "account/login/completed", "params": {"success": True}})
elif a == ["-p", "/usage"]:
    week = 20 if email == "work@x.io" else 70
    print("Current session: 5%% used · 23m of 5h · resets Dec 30, 6:50am (UTC)")
    print("Current week (all models): " + str(week) + "%% used · day 2 of 7 · resets Jan 4, 2099, 2pm (UTC)")
elif "--input-format" in a:
    sys.stdin.readline()
    say({"type": "control_response", "response": {"subtype": "success", "response": {
        "models": [{"value": "default", "displayName": "Default"}, {"value": "opus", "displayName": "Opus 5.6"}, {"value": "haiku", "displayName": "Haiku 5.5"}],
        "account": {"email": email, "subscriptionType": "Claude Pro"}}}})
else:
    say({"type": "system", "session_id": "s1", "model": a[a.index("--model") + 1] if "--model" in a else ""})
    say({"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "seven_day", "utilization": .99, "status": "allowed", "resetsAt": time.time() + 9999}})
    say({"type": "result", "subtype": "success", "session_id": "s1", "result": json.dumps({"who": email, "key": os.environ.get("ANTHROPIC_API_KEY"), "args": a})})
''' % sys.executable


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    cli = tmp_path / "cli"
    cli.write_text(FAKE)
    cli.chmod(0o755)
    monkeypatch.setattr(config, "CLAUDE_CLI", str(cli))
    monkeypatch.setattr(config, "CODEX_CLI", str(cli))
    monkeypatch.setattr(config, "CODEX_HOME", tmp_path / "codex")
    monkeypatch.setattr(config, "CLAUDE_PROJECTS_DIR", tmp_path / "main" / "projects")
    monkeypatch.setenv("FAKE_MAIN", "main@x.io")
    monkeypatch.setenv("FAKE_HOME", str(tmp_path))  # where the fake keeps the main login
    monkeypatch.setattr(config, "ENABLE_MOCK", False)  # it would take every task
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (tmp_path / "main" / "skills").mkdir(parents=True)
    (tmp_path / "codex").mkdir()
    plan_usage.reset_for_tests()
    providers.invalidate()
    with TestClient(app, base_url="http://localhost") as c:
        yield c
    settings_store.get()["ai_accounts"] = []
    settings_store.get()["ai_labels"] = {}
    settings_store.save()
    for n in list(catalog._load()):
        catalog.drop(n)
    providers._cooldown.clear()
    plan_usage.reset_for_tests()
    providers.invalidate()


def wait(fn, secs=10):
    end = time.time() + secs
    while time.time() < end:
        if (v := fn()):
            return v
        time.sleep(.05)
    raise AssertionError("timed out")


def add_claude(c, email="work@x.io"):
    s = c.post("/api/ai-accounts/login", json={"type": "claude"}).json()
    assert s["state"] == "waiting" and s["url"] == "https://claude.ai/oauth/authorize?x=1"
    return s["name"], c.post(f"/api/ai-accounts/{s['name']}/code", json={"code": f" {email} "}).json()


def test_models_are_read_from_the_executor(desk):
    desk.get("/api/executors")  # starts the refresh
    e = wait(lambda: next((e for e in desk.get("/api/executors").json()["executors"] if e["name"] == "claude" and e["catalog"]["models"]), None))
    assert [(m["id"], m["label"]) for m in e["catalog"]["models"]] == [("opus", "Opus 5.6"), ("haiku", "Haiku 5.5")]
    assert e["title"] == "Claude · main@x.io" and not e["extra"]


def test_add_claude_account_and_run_on_it(desk, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-main")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-main")
    desk.post("/api/models/refresh")
    name, s = add_claude(desk)
    assert s["state"] == "done", s
    home = accounts.home(name)
    assert (home / "projects").resolve() == config.CLAUDE_PROJECTS_DIR.resolve() and (home / "skills").is_symlink()
    r = desk.post("/api/command", json={"text": "hello", "mode": "ask", "provider": name, "model": "opus"}).json()["task"]
    t = wait(lambda: (x := desk.get(f"/api/tasks/{r['id']}").json()) and x["status"] == "completed" and x)
    out = json.loads(t["result"])
    assert out["who"] == "work@x.io" and out["key"] is None  # its own login, never the main one's key
    assert out["args"][out["args"].index("--model") + 1] == "opus" and t["provider"] == name
    assert not plan_usage.known()  # another account's limits don't hold back the main one
    # the chat moves to the main account and keeps its session; to ChatGPT it takes the conversation along instead
    r = desk.post(f"/api/sessions/{t['id']}/send", json={"text": "go on", "provider": "claude", "tier": "auto", "model": "haiku"}).json()["task"]
    t2 = wait(lambda: (x := desk.get(f"/api/tasks/{r['id']}").json()) and x["status"] == "completed" and x)
    args = json.loads(t2["result"])["args"]
    assert args[args.index("--resume") + 1] == "s1" and args[args.index("--model") + 1] == "haiku"


def test_bad_code_and_duplicates_leave_nothing_behind(desk):
    desk.post("/api/models/refresh")
    name, s = add_claude(desk, "nonsense")
    assert s["state"] == "error" and "wasn't accepted" in s["error"] and "https" not in s["error"]
    dup, s = add_claude(desk, "main@x.io")
    assert s["state"] == "error" and "already has" in s["error"]
    assert not accounts.listing() and not accounts.home(name).exists() and not accounts.home(dup).exists()


def test_first_chatgpt_account_takes_the_main_slot(desk, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(config.CODEX_HOME))  # the real CLI finds ~/.codex by itself
    assert not providers.available(providers.registry()["codex"])[0]
    s = desk.post("/api/ai-accounts/login", json={"type": "codex"}).json()
    assert (s["name"], s["code"]) == ("codex", "AB-12")
    wait(lambda: desk.get("/api/ai-accounts/codex/login").json()["state"] == "done")
    e = next(e for e in desk.get("/api/executors").json()["executors"] if e["name"] == "codex")
    assert e["available"] and [m["id"] for m in e["catalog"]["models"]] == ["gpt-a", "gpt-b"]
    second = desk.post("/api/ai-accounts/login", json={"type": "codex"}).json()["name"]  # the slot is taken: a folder of its own
    assert second.startswith("codex:") and accounts.env(second)["CODEX_HOME"] == str(accounts.home(second))


def test_added_accounts_only_work_when_chosen_and_can_be_removed(desk):
    desk.post("/api/models/refresh")
    name, _ = add_claude(desk)
    assert providers.route("ask")[0].name == "claude" and providers.route("ask", prefer=name)[0].name == name
    providers.cool_down("claude", "usage limit")
    with pytest.raises(providers.NoProvider):
        providers.route("ask")
    assert desk.patch(f"/api/ai-accounts/{name}", json={"label": "Work"}).status_code == 200
    assert next(e for e in desk.get("/api/executors").json()["executors"] if e["name"] == name)["title"] == "Claude · Work"
    home, keep = accounts.home(name), config.CLAUDE_PROJECTS_DIR / "p" / "s.jsonl"
    keep.parent.mkdir(parents=True)
    keep.write_text("{}")
    assert desk.delete(f"/api/ai-accounts/{name}").status_code == 200
    assert not home.exists() and keep.exists()  # shared transcripts are linked, not deleted
    assert name not in providers.registry() and desk.delete("/api/ai-accounts/claude").status_code == 404


def test_switching_to_another_maker_brings_the_conversation(desk, monkeypatch):
    monkeypatch.setattr(config, "ENABLE_MOCK", True)
    r = desk.post("/api/command", json={"text": "My cat is called Biscuit", "mode": "ask", "provider": "mock"}).json()["task"]
    wait(lambda: desk.get(f"/api/tasks/{r['id']}").json()["status"] == "completed")
    monkeypatch.setattr(config, "ENABLE_MOCK", False)
    r2 = desk.post(f"/api/sessions/{r['id']}/send", json={"text": "Name?", "provider": "claude", "tier": "auto", "model": "opus"}).json()["task"]
    t = wait(lambda: (x := desk.get(f"/api/tasks/{r2['id']}").json()) and x["status"] == "completed" and x)
    assert "--resume" not in json.loads(t["result"])["args"] and "Biscuit" in json.loads(t["result"])["args"][-1]


def test_usage_covers_every_account(desk, monkeypatch):
    """Each Claude and ChatGPT account reports its own limits; only the main login's count for the guard."""
    name, _ = add_claude(desk)
    monkeypatch.setenv("CODEX_HOME", str(config.CODEX_HOME))
    s = desk.post("/api/ai-accounts/login", json={"type": "codex"}).json()
    wait(lambda: desk.get(f"/api/ai-accounts/{s['name']}/login").json()["state"] == "done")
    subs = {x["name"]: x for x in desk.get("/api/usage").json()["subscriptions"]}
    week = {n: x["windows"]["seven_day"]["utilization"] for n, x in subs.items() if x["reports"]}
    assert week == {"claude": .7, name: .2, "codex": .12}
    assert subs["codex"]["windows"]["five_hour"]["status"] == "rejected" and subs[name]["email"] == "work@x.io"
    assert subs["claude"]["windows"]["seven_day"]["resets_at"] == 4071218400  # the year in the text counts
    assert plan_usage.summary()["windows"]["seven_day"]["utilization"] == .7
    assert {x["name"] for x in desk.get("/api/plan-usage").json()["accounts"]} >= set(week)
    url = f"/api/ai-accounts/{name}"
    assert desk.patch(url, json={"label": "Work"}).status_code == desk.patch(url, json={"color": "#12AB9f"}).status_code == 200
    assert desk.patch(url, json={"color": "red;x"}).status_code == 400 and desk.patch("/api/ai-accounts/nope", json={"color": "3"}).status_code == 404
    desk.patch("/api/ai-accounts/claude", json={"color": "7"})
    subs = {x["name"]: x for x in desk.get("/api/usage").json()["subscriptions"]}
    assert (subs[name]["color"], subs[name]["nick"], subs["claude"]["color"], subs["codex"]["color"]) == ("#12ab9f", "Work", "7", "")
    settings_store.get()["ai_colors"] = {}
    settings_store.save()
    plan_usage.forget(name)
    assert name not in plan_usage._load()["accounts"]


def test_window_past_its_reset_starts_from_zero_and_unknown_resets_keep_the_day_share():
    now = time.time()
    plan_usage.reset_for_tests()
    ev = lambda u, r: {"rate_limit_info": {"rateLimitType": "seven_day", "utilization": u, "resetsAt": r, "status": "allowed"}}  # noqa: E731
    plan_usage.record(ev(.9, now - 5), now - 60, "codex")
    assert plan_usage.accounts_view("codex", now)["windows"]["seven_day"]["utilization"] == 0
    plan_usage.record(ev(.5, None), now - 90000)
    plan_usage.record(ev(.55, None), now - 50000)
    plan_usage.record(ev(.59, now + 9999), now)
    assert abs(plan_usage.used_last_day(now) - .09) < 1e-9
    plan_usage.reset_for_tests()


def test_usage_answers_with_known_readings_and_waits_only_for_new_accounts(monkeypatch):
    asked = []

    async def slow(binary, max_age=300, name="claude"):
        asked.append(name)
        await asyncio.sleep(.6)
        plan_usage.record({"rate_limit_info": {"rateLimitType": "seven_day", "utilization": .3, "resetsAt": time.time() + 9999}}, name=name)

    async def took(bins):
        t0 = time.time()
        await plan_usage.refresh_all(bins)
        return time.time() - t0

    async def go():
        first = await took({"claude": "x", "codex": "x"})
        again = await took({"claude": "x", "codex": "x"})
        await asyncio.sleep(.8)  # the background readings finish
        return first, again

    plan_usage.reset_for_tests()
    monkeypatch.setattr(plan_usage, "refresh", slow)
    first, again = asyncio.run(go())
    assert first >= .5 and again < .3 and sorted(asked) == ["claude", "claude", "codex", "codex"]
    plan_usage.reset_for_tests()


def test_a_message_with_files_runs_on_the_chosen_account(desk):
    name, _ = add_claude(desk)
    up = desk.post("/api/uploads?name=notes.txt", content=b"hello").json()
    text = f"summarise this for me\n\nAttached files (open them with your file tools):\n- {up['path']}"
    t = desk.post("/api/command", json={"text": text, "mode": "ask", "provider": name}).json()["task"]
    t = wait(lambda: (x := desk.get(f"/api/tasks/{t['id']}").json())["status"] in ("completed", "failed") and x)
    assert t["status"] == "completed" and t["provider"] == name and "work@x.io" in t["result"] and up["path"] in t["result"]
