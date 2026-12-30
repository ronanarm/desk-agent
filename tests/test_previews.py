"""Chat titles and "working on" lines (server/ext/previews.py)."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from server import providers
from server.ext import previews
from server.main import app

LONG = "make another game mode where it is round based just like cs2 please"


@pytest.fixture()
def desk(monkeypatch):
    asked = []

    async def complete(prompt, system="", **kw):
        if "label chats" not in system:
            return providers.RunResult(text="{}")
        asked.append(prompt)
        ids = [b.split("\n")[0] for b in prompt.split("\n\n")]
        # one object per item, as small models sometimes answer
        return providers.RunResult(text="\n".join(json.dumps({i: ("Round-based game mode." if i[0] == "t" else f"Line {len(asked)}")}) for i in ids))

    monkeypatch.setattr(providers, "complete", complete)
    with TestClient(app, base_url="http://localhost") as c:
        c.asked = asked
        yield c
        c.put("/api/previews", json={"subtext": False})


def wait(fn, secs=10):
    end = time.time() + secs
    while time.time() < end:
        if (v := fn()):
            return v
        time.sleep(.05)
    raise AssertionError("timed out")


def chat(c, text):
    t = c.post("/api/command", json={"text": text, "mode": "ask", "provider": "mock"}).json()["task"]
    wait(lambda: c.get(f"/api/tasks/{t['id']}").json()["status"] == "completed")
    return t["id"]


def item(c, i):
    return c.get("/api/previews").json()["items"].get(i) or {}


def test_a_chat_is_titled_from_its_first_message_only(desk):
    i = chat(desk, LONG)
    p = wait(lambda: item(desk, i))
    assert p["title"] == "Round-based game mode" and "now" not in p  # no line, and no call for one, unless turned on
    r = desk.post(f"/api/sessions/{i}/send", json={"text": "alright merge it"}).json()["task"]
    wait(lambda: desk.get(f"/api/tasks/{r['id']}").json()["status"] == "completed")
    time.sleep(1.5)
    assert not any("merge it" in a for a in desk.asked)


def test_the_line_follows_the_latest_turn_when_on(desk):
    i = chat(desk, LONG)
    assert desk.put("/api/previews", json={"subtext": True}).json()["subtext"]
    p = wait(lambda: item(desk, i).get("key", "").endswith(":end") and item(desk, i))
    assert p["now"].startswith("Line") and any("RESULT: Mock answer" in a for a in desk.asked)
    r = desk.post(f"/api/sessions/{i}/send", json={"text": "alright merge it"}).json()["task"]
    wait(lambda: item(desk, i)["key"] == f"{r['id']}:end")


def test_renamed_and_short_chats_keep_their_own_words():
    row = {"id": "a", "goal": LONG, "title": LONG, "goal_id": "", "meta": {}, "status": "completed", "created_at": 1, "updated_at": 1, "summary": ""}
    previews._items.clear()
    assert [w["id"] for w in previews.wanted([row], [])] == ["a"]
    assert not previews.wanted([{**row, "title": "My name for it"}], [])
    assert not previews.wanted([{**row, "goal": "fix the readme", "title": "fix the readme"}], [])
    assert not previews.wanted([{**row, "meta": {"archived": True}}], [])


def test_an_account_at_its_limit_hands_over(desk, monkeypatch):
    seen = []

    async def limited(prompt, system="", **kw):
        seen.append(1)
        if len(seen) == 1:
            return providers.RunResult(error="You've hit your 5-hour limit · resets 3am (UTC)", meta={"provider": "claude"})
        return providers.RunResult(text='{"t1": "Game mode"}')

    monkeypatch.setattr(providers, "complete", limited)
    try:
        import asyncio
        out = asyncio.run(previews.write([{"id": "a", "first": LONG, "title": True}]))
        assert out == {"a": {"title": "Game mode"}} and "claude" in providers.cooling()
    finally:
        providers._cooldown.clear()


def test_attached_file_paths_stay_out_of_titles(desk):
    chat(desk, LONG + "\n\nAttached files (open them with your file tools):\n- /data/uploads/ab12/secret-plan.png")
    wait(lambda: any("another game mode" in a for a in desk.asked))
    assert not any("secret-plan" in a for a in desk.asked)
