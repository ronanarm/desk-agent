import time

import pytest
from fastapi.testclient import TestClient

from server import settings_store
from server.ext import backlog

backlog.INTERVAL = 0.1


def wait_for(fn, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if v := fn():
            return v
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


@pytest.fixture(scope="module")
def client():
    from server.main import app

    with TestClient(app, base_url="http://localhost:8088") as c:
        yield c


@pytest.fixture(autouse=True)
def clean(client):
    settings_store.update({"backlog": {**backlog.DEFAULTS}})
    for c in client.get("/api/backlog").json()["cards"]:
        client.delete(f"/api/backlog/{c['id']}")
    yield


def cards(client):
    return {c["id"]: c for c in client.get("/api/backlog").json()["cards"]}


def add(client, prompt, **kw):
    r = client.post("/api/backlog", json={"prompt": prompt, **kw})
    assert r.status_code == 200, r.text
    return r.json()["cards"][0]["id"]


def status(client, cid):
    return cards(client)[cid]["status"]


def test_create_many_and_validate(client):
    r = client.post("/api/backlog", json={"prompts": "first thing\n\n  second thing  \nthird", "priority": 9}).json()["cards"]
    assert [c["prompt"] for c in r] == ["first thing", "second thing", "third"]
    assert {c["priority"] for c in r} == {2}
    assert client.post("/api/backlog", json={}).status_code == 400
    assert client.post("/api/backlog", json={"prompt": "x", "access": "root"}).status_code == 400
    assert client.patch("/api/backlog/nope", json={"title": "x"}).status_code == 404


def test_priority_order_and_review_to_done(client):
    client.post("/api/backlog/pause")
    settings_store.update({"backlog": {"max_parallel": 1}})
    lo, hi, mid = (add(client, f"what is {n}", priority=p) for n, p in ((1, 0), (2, 2), (3, 1)))
    assert [c["id"] for c in client.get("/api/backlog").json()["cards"]] == [hi, mid, lo]
    client.post("/api/backlog/resume")
    wait_for(lambda: all(status(client, i) == "review" for i in (hi, mid, lo)))
    c = cards(client)
    assert c[hi]["started_at"] < c[mid]["started_at"] < c[lo]["started_at"]
    assert c[hi]["session_id"] and c[hi]["note"].startswith("Mock answer")
    assert client.post(f"/api/backlog/{hi}/done").json()["status"] == "done"
    assert client.patch(f"/api/backlog/{lo}", json={"priority": 2}).json()["priority"] == 2


def test_concurrency_limit(client):
    settings_store.update({"backlog": {"max_parallel": 2}})
    ids = [add(client, f"SLOW_ME job {i}") for i in range(4)]
    peak = 0
    while not all(status(client, i) == "review" for i in ids):
        peak = max(peak, sum(c["status"] == "running" for c in cards(client).values()))
        time.sleep(0.05)
    assert peak == 2


def test_dependency_gates_start(client):
    a = add(client, "SLOW_ME first")
    b = add(client, "what is 2+2", depends_on=a)
    wait_for(lambda: status(client, a) == "review")
    time.sleep(0.5)
    assert status(client, b) == "todo"  # review is not done
    client.post(f"/api/backlog/{a}/done")
    wait_for(lambda: status(client, b) == "review")
    gone = add(client, "what is 3+3", depends_on="deleted-card")
    wait_for(lambda: status(client, gone) == "review")


def test_failure_retries_once(client):
    cid = add(client, "FAIL_ME please")
    c = wait_for(lambda: (x := cards(client)[cid])["status"] == "failed" and x)
    assert c["attempts"] == 2 and "mock failure" in c["note"] and not c["needs_you"]
    settings_store.update({"backlog": {"auto_retry": False}})
    cid = add(client, "FAIL_ME again")
    assert wait_for(lambda: (x := cards(client)[cid])["status"] == "failed" and x)["attempts"] == 1


def test_pause_resume_and_run_now(client):
    assert client.post("/api/backlog/pause").json()["paused"] is True
    cid = add(client, "what is 4+4")
    time.sleep(0.6)
    assert status(client, cid) == "todo"
    assert client.get("/api/backlog").json()["settings"]["paused"] is True
    other = add(client, "what is 5+5")
    assert client.post(f"/api/backlog/{other}/start").json()["status"] in ("running", "review")
    wait_for(lambda: status(client, other) == "review")
    assert status(client, cid) == "todo"
    client.post("/api/backlog/resume")
    wait_for(lambda: status(client, cid) == "review")
    assert client.post(f"/api/backlog/{cid}/start").status_code == 200


def test_waiting_question_flags_card(client):
    cid = add(client, "ASK_ME something")
    c = wait_for(lambda: (x := cards(client)[cid])["needs_you"] and x)
    assert c["status"] == "running" and "colour" in c["note"]
    client.post(f"/api/tasks/{c['session_id']}/answer", json={"reply": "blue"})
    wait_for(lambda: status(client, cid) == "review")


def test_autopilot_card_runs_goal(client):
    cid = add(client, "learn about widgets", autopilot=True)
    c = wait_for(lambda: (x := cards(client)[cid])["status"] == "review" and x, timeout=20)
    assert client.get(f"/api/goals/{c['session_id']}").json()["status"] == "done"


def test_restart_reattaches(client):
    cid = add(client, "SLOW_ME survive restart")
    wait_for(lambda: cards(client)[cid]["session_id"])
    ctx = backlog._ctx

    async def restart():
        await backlog.stop()
        await ctx.db.conn.execute("UPDATE backlog SET status='running', session_id='' WHERE id=?", (orphan,))
        await ctx.db.conn.commit()
        await backlog.start(ctx)

    orphan = add(client, "what is 6+6")
    wait_for(lambda: status(client, orphan) == "review")  # before pausing, or it may never be claimed
    client.post("/api/backlog/pause")
    client.portal.call(restart)  # an orphan: claimed but never given a session
    assert cards(client)[cid]["status"] in ("running", "review")
    wait_for(lambda: status(client, cid) == "review")
    assert status(client, orphan) == "todo"
    client.post("/api/backlog/resume")
    wait_for(lambda: status(client, orphan) == "review")
