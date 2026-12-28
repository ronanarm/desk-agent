"""Behaviour the faster code paths must keep, and the stalls and leaks they fix."""
import asyncio
import difflib
import json
import os
import random
import time

import pytest

from server import artifacts, desk_context, groups, settings_store
from server.db import Database
from server.events import EventHub
from server.orchestrator import TaskOrchestrator


def with_db(tmp_path, fn):
    async def go():
        db = Database(str(tmp_path / "t.db"))
        await db.connect()
        try:
            return await fn(db)
        finally:
            await db.close()
    return asyncio.run(go())


def test_session_turns_follow_parents_and_use_the_index(tmp_path):
    async def go(db):
        orch = TaskOrchestrator(db, EventHub())
        a = await db.create_task("a", result="long report")
        b = await db.create_task("b", meta={"parent": a["id"]})
        c = await db.create_task("c", meta={"parent": b["id"]})
        await db.create_task("other")
        await db.create_task("goal step", goal_id="g", meta={"parent": a["id"]})
        await db.conn.execute("UPDATE tasks SET meta='not json' WHERE goal='other'")
        turns = await orch.session_turns(a["id"])
        assert [t["goal"] for t in turns] == ["a", "b", "c"]
        assert turns[0]["has_report"] and "result" not in turns[0]
        assert await orch.session_turns(b["id"]) == [] and await orch.session_turns("nope") == []
        for i in range(2100):  # a session older than the newest 2000 tasks still has all its turns
            await db.conn.execute("INSERT INTO tasks (id, goal, status, created_at, updated_at) VALUES (?,'x','completed',?,?)", (f"n{i}", time.time() + i, 0))
        assert len(await orch.session_turns(a["id"])) == 3
        from server.db import PARENT
        plan = await db._all(f"EXPLAIN QUERY PLAN WITH RECURSIVE s(id) AS (SELECT ? UNION SELECT t.id FROM s CROSS JOIN tasks t ON {PARENT}=s.id) SELECT * FROM s", (c["id"],))
        assert any("idx_tasks_parent" in r["detail"] for r in plan)
    with_db(tmp_path, go)


def test_steps_keep_the_latest_in_order_and_long_memories_dedupe(tmp_path):
    async def go(db):
        t = await db.create_task("x")
        for i in range(12):
            await db.log_event(t["id"], "step", {"i": i})
            await db.log_event(t["id"], "progress", {"i": i})
        assert await db.steps_for([t["id"], "none"], limit=5) == {t["id"]: [{"i": i} for i in range(7, 12)]}
        long = "fact " * 2000
        assert await db.remember(long) == await db.remember(long)
    with_db(tmp_path, go)


def test_typo_matching_agrees_with_difflib():
    random.seed(4)
    word = lambda: "".join(random.choices("abcde1", k=random.randint(4, 9)))  # few letters: many near misses
    vocab, query = {word() for _ in range(400)}, {word() for _ in range(60)} | {"arcasia"}
    vocab.add("acrasia")
    got = desk_context._spellings(query, vocab)
    for q in query:
        assert got[q] == {q} | set(difflib.get_close_matches(q, vocab, n=len(vocab), cutoff=0.8)), q
    assert "acrasia" in got["arcasia"]


def test_a_long_prompt_does_not_stall_the_event_loop(tmp_path):
    random.seed(1)
    words = ["".join(random.choices("abcdefghijklmnop", k=8)) for _ in range(2500)]
    text = lambda n: " ".join(random.choices(words, k=n))

    async def go(db):
        for _ in range(40):
            await db.create_goal(text(8), text(120))
        worst, stop = 0.0, False

        async def beat():
            nonlocal worst
            while not stop:
                t = time.perf_counter()
                await asyncio.sleep(0.005)
                worst = max(worst, time.perf_counter() - t)
        b = asyncio.create_task(beat())
        await desk_context.snapshot(db, text(400))
        stop = True
        await b
        assert worst < 0.4, worst
    with_db(tmp_path, go)


def test_snapshot_skips_other_sessions_checkouts(tmp_path):
    for p in ("a.py", "src/deep/b.md", ".desk-worktrees/other/a.py", "node_modules/x.js", ".DS_Store", "run.log"):
        f = tmp_path / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    os.symlink("/nonexistent", tmp_path / "dangling")
    assert set(artifacts.snapshot(str(tmp_path))) == {"a.py", "src/deep/b.md"}
    assert artifacts.snapshot(str(tmp_path / "missing")) == {} == artifacts.snapshot("")


def test_backfill_sorts_each_project_on_its_own(tmp_path, monkeypatch):
    one, two = str(tmp_path / "one"), str(tmp_path / "two")
    monkeypatch.setitem(settings_store.get(), "projects", [one, two])

    async def go(db):
        a = await db.create_task("Payment webhook retries", cwd=one, title="Payment webhook retries")
        b = await db.create_task("payment webhook logging", cwd=one + "/sub", title="payment webhook logging")
        c = await db.create_task("payment webhook docs", cwd=two, title="payment webhook docs")
        assert await groups.backfill(db) == 3 and await groups.backfill(db) == 0
        got = [(await db.get_task(t["id"]))["meta"]["group"] for t in (a, b, c)]
        assert got[0] == got[1] != got[2]
    with_db(tmp_path, go)


class Sock:
    def __init__(self, stuck=False):
        self.got, self.stuck, self.closed = [], stuck, 0

    async def send_text(self, data):
        if self.stuck:
            await asyncio.Event().wait()
        self.got.append(json.loads(data))

    async def close(self, code=1000):
        self.closed = code


def test_a_stuck_client_never_holds_up_the_others(monkeypatch):
    from server import events
    monkeypatch.setattr(events, "BACKLOG", 5)

    async def go():
        hub, ok, bad = EventHub(), Sock(), Sock(stuck=True)
        await hub.register(ok)
        await hub.register(bad)
        for i in range(10):
            await asyncio.wait_for(hub.broadcast({"i": i}), 0.5)
            await asyncio.sleep(0)
        await asyncio.sleep(0.02)
        assert [m["i"] for m in ok.got] == list(range(10))
        assert bad.closed == 1013 and bad not in hub._clients and ok in hub._clients
        await hub.unregister(ok)
        await hub.unregister(ok)
        assert not hub._clients
    asyncio.run(go())


def test_events_during_the_snapshot_arrive_after_it():
    async def go():
        hub, ws = EventHub(), Sock()

        async def first():
            await hub.broadcast({"type": "task"})
            return {"type": "snapshot"}
        await hub.register(ws, first)
        await asyncio.sleep(0.02)
        assert [m["type"] for m in ws.got] == ["snapshot", "task"]
        await hub.unregister(ws)
    asyncio.run(go())


def test_a_slow_push_server_does_not_delay_work(monkeypatch):
    from server import notify
    monkeypatch.setitem(settings_store.get(), "notify", {"ntfy_url": "http://x", "ntfy_topic": "t"})
    sent = []

    async def slow(*a):
        await asyncio.sleep(0.05)
        sent.append(a)
    monkeypatch.setattr(notify, "_post", slow)

    async def go():
        t = time.perf_counter()
        await notify.push(EventHub(), "Title", "body")
        assert time.perf_counter() - t < 0.04 and not sent
        await asyncio.gather(*notify._sending)
        assert len(sent) == 1
    asyncio.run(go())


def test_cron_leap_day_and_a_dead_row_do_not_stop_the_rest(tmp_path):
    import datetime as dt

    from server import schedules
    base = dt.datetime(2026, 12, 28, 10, 30).timestamp()
    nxt = lambda e: dt.datetime.fromtimestamp(schedules.next_after(e, base))
    assert nxt("0 9 29 2 *") == dt.datetime(2028, 2, 29, 9, 0)
    assert nxt("30,31 10 * * *") == dt.datetime(2026, 12, 28, 10, 31)
    assert nxt("30 10 * * *") == dt.datetime(2026, 12, 29, 10, 30)
    with pytest.raises(ValueError):
        nxt("0 0 30 2 *")

    async def go(db):
        dead = await db.create_schedule("dead", "0 0 30 2 *", base - 60)
        await db.create_schedule("live", "* * * * *", base - 60)
        ran = []

        async def submit(s):
            ran.append(s["prompt"])
            return {}
        assert await schedules.run_due(db, submit, base) == 1 and ran == ["live"]
        assert not (await db.get_schedule(dead["id"]))["enabled"]
    with_db(tmp_path, go)


def test_plan_history_stays_small_while_the_number_stands_still():
    from server import plan_usage
    plan_usage.reset_for_tests()
    now = 1796860000
    for i in range(500):
        plan_usage.record({"rate_limit_info": {"rateLimitType": "seven_day", "utilization": 0.1 if i < 250 else 0.2, "resetsAt": now + 9e4 + i % 3}}, now + i)
    h = plan_usage.history()
    assert [(x[0] - now, x[1]) for x in h] == [(0, 0.1), (249, 0.1), (250, 0.2), (499, 0.2)]
    assert abs(plan_usage.used_last_day(now + 500) - 0.1) < 1e-9
    plan_usage.reset_for_tests()


def test_transcripts_are_continued_not_reread(tmp_path, monkeypatch):
    from server import claude_sessions as cs, config
    monkeypatch.setattr(cs, "SESSIONS_DIR", tmp_path)
    f = tmp_path / "p" / "abc.jsonl"
    f.parent.mkdir()
    line = lambda kind, text, cwd="/home/x/projects/shop": json.dumps({"type": kind, "cwd": cwd, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.0Z", time.gmtime()), "message": {"content": text}})
    f.write_text(line("user", "first") + "\n[1]\nbroken\n" + line("assistant", "hello") + "\n")
    (s,) = cs.scan()
    assert (s.first_prompt, s.turns, s.last_reply, s.project) == ("first", 1, "hello", "shop")
    read = []
    real = cs._add
    monkeypatch.setattr(cs, "_add", lambda s, r: read.append(r) or real(s, r))
    half = line("user", "second")
    with f.open("a") as fh:
        fh.write(half[:30])
    os.utime(f, (time.time(), time.time() + 1))
    assert cs.scan()[0].turns == 1 and not read
    with f.open("a") as fh:
        fh.write(half[30:] + "\n" + line("assistant", "bye") + "\n")
    os.utime(f, (time.time(), time.time() + 2))
    (s,) = cs.scan()
    assert (s.first_prompt, s.turns, s.last_reply, len(read)) == ("first", 2, "bye", 2)
    f.write_text(line("user", "new") + "\n")  # rewritten shorter: start over
    os.utime(f, (time.time(), time.time() + 3))
    assert cs.scan()[0].first_prompt == "new"
    (tmp_path / "p" / "own.jsonl").write_text(line("user", "x", str(config.WORKDIR_ROOT) + "/t1") + "\n")
    assert len(cs.scan()) == 1
    read.clear()
    cs._parsed.clear()
    assert cs.scan(skip={"abc", "own"}) == [] and not read


@pytest.fixture(scope="module")
def client():
    from starlette.testclient import TestClient

    from server.main import app

    with TestClient(app, base_url="http://localhost") as c:
        yield c


def test_unchanged_shell_files_are_not_sent_again(client):
    for path in ("/", "/app.css", "/ext.js", "/icon-192.png", "/setup"):
        r = client.get(path)
        assert r.status_code == 200 and r.content and r.headers["cache-control"] == "no-cache"
        again = client.get(path, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and not again.content
        plain = client.get(path, headers={"Accept-Encoding": "identity"})
        assert "content-encoding" not in plain.headers and plain.content == r.content
    assert client.get("/").headers["content-type"].startswith("text/html")


def test_project_files_survive_a_dangling_link(client, tmp_path):
    (tmp_path / "Sub").mkdir()
    (tmp_path / "b.txt").write_text("hi")
    os.symlink("/nonexistent", tmp_path / "a-link")
    client.post("/api/projects", json={"path": str(tmp_path)})
    r = client.get("/api/projects/files", params={"root": str(tmp_path)})
    assert r.status_code == 200 and [(e["name"], e["dir"], e["size"]) for e in r.json()["entries"]] == [("Sub", True, 0), ("b.txt", False, 2)]
    client.delete("/api/projects", params={"path": str(tmp_path)})


def test_a_browser_that_fails_to_open_leaves_no_session(monkeypatch):
    from types import SimpleNamespace

    from server.workers import web_worker

    async def boom(self, url=""):
        raise RuntimeError("no browser")
    monkeypatch.setattr(web_worker.BrowserSession, "start", boom)

    async def progress(_):
        pass
    with pytest.raises(RuntimeError):
        asyncio.run(web_worker.run(SimpleNamespace(task_id="t-x", progress=progress)))
    assert "t-x" not in web_worker.SESSIONS
