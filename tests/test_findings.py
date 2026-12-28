"""The seven findings left over from the optimization survey."""
import asyncio
import datetime as dt
import json
import threading
import time

import pytest

from server import schedules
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


BIG = {"t": "result", "out": "line of tool output é\n" * 2000}


def test_long_step_logs_are_stored_compressed_and_read_back_whole(tmp_path):
    async def go(db):
        t = await db.create_task("x")
        await db.log_event(t["id"], "step", BIG)
        await db.log_event(t["id"], "progress", {"text": "short"})
        stored = await db._all("SELECT typeof(payload) AS kind, length(payload) AS n FROM events ORDER BY id")
        assert [r["kind"] for r in stored] == ["blob", "text"] and stored[0]["n"] < 2000
        assert await db.steps_for([t["id"]]) == {t["id"]: [BIG]}
        events = await db.events_for(t["id"])
        assert [e["payload"] for e in events] == [BIG, {"text": "short"}]
        assert await db.events_for(t["id"], after=events[0]["id"]) == events[1:]
        assert await db.events_for(t["id"], after=events[-1]["id"]) == []
    with_db(tmp_path, go)


def test_logs_written_before_are_compressed_once_and_the_file_shrinks(tmp_path):
    async def old(db):
        for _ in range(600):  # more than one batch
            await db.conn.execute("INSERT INTO events (task_id, kind, payload, created_at) VALUES ('t','step',?,0)", (json.dumps(BIG),))
        await db.conn.execute("PRAGMA user_version=0")
        await db.conn.commit()
    with_db(tmp_path, old)
    before = (tmp_path / "t.db").stat().st_size

    async def check(db):
        assert (await db._all("SELECT COUNT(*) AS n FROM events WHERE typeof(payload)='text'"))[0]["n"] == 0
        assert (await db.events_for("t", 1))[0]["payload"] == BIG
    with_db(tmp_path, check)
    assert (tmp_path / "t.db").stat().st_size < before / 5


def test_changes_made_at_once_to_one_thread_are_all_kept(tmp_path):
    async def go(db):
        t = await db.create_task("x", meta={"keep": 1})
        g = await db.create_goal("g", "do it")
        add = lambda k: lambda m: {**m, k: True}  # noqa: E731
        await asyncio.gather(*(db.update_task(t["id"], meta=add(f"k{i}")) for i in range(20)),
                             *(db.update_goal(g["id"], meta=add(f"k{i}")) for i in range(20)))
        assert len((await db.get_task(t["id"]))["meta"]) == 21 and len((await db.get_goal(g["id"]))["meta"]) == 20

        orch = TaskOrchestrator(db, EventHub())
        await db.update_task(t["id"], status="running")
        await asyncio.gather(orch.set_plan(t["id"], [{"content": "a", "status": "in_progress"}]),
                             orch.send(t["id"], "one"), orch.send(t["id"], "two"))
        meta = (await db.get_task(t["id"]))["meta"]
        assert [q["text"] for q in meta["queue"]] == ["one", "two"] and meta["plan"] and meta["keep"] == 1
    with_db(tmp_path, go)


def test_a_long_follow_up_to_a_goal_is_still_read_once_compressed(tmp_path):
    async def go(db):
        await db.log_event("g", "operator", {"reply": "please fix this " * 300, "open": True})
        assert (await db.open_messages("g"))[0]["reply"] == "please fix this " * 300
    with_db(tmp_path, go)


def test_the_goal_list_for_live_clients_leaves_out_reports_and_notes(tmp_path):
    async def go(db):
        await db.create_goal("g", "do it", report="r" * 9000, notes="n" * 3000)
        (light,), (full,) = await db.list_goals(light=True), await db.list_goals()
        assert "report" not in light and "notes" not in light and light["has_report"]
        assert set(full) - set(light) == {"report", "notes"}
    with_db(tmp_path, go)


def test_cron_with_day_of_month_and_weekday_fires_on_either():
    base = dt.datetime(2026, 3, 1, 12, 0).timestamp()  # a Sunday
    nxt = lambda e: dt.datetime.fromtimestamp(schedules.next_after(e, base))  # noqa: E731
    assert nxt("0 9 13 * 1") == dt.datetime(2026, 3, 2, 9)  # Monday comes before the 13th
    assert nxt("0 9 3 * 5") == dt.datetime(2026, 3, 3, 9)  # the 3rd comes before Friday
    assert nxt("0 9 13 * *") == dt.datetime(2026, 3, 13, 9)
    assert nxt("0 9 * * 5") == dt.datetime(2026, 3, 6, 9)
    assert nxt("0 9 */2 * 1") == dt.datetime(2026, 3, 9, 9)  # a starred field still narrows, as in cron


def test_wake_word_detection_runs_off_the_server_loop():
    numpy = pytest.importorskip("numpy")
    from server import voice

    seen = []

    class Model:
        def predict(self, x):
            time.sleep(0.05)
            seen.append(threading.current_thread().name)
            return {"hey": 0.0}

    async def go():
        session = object.__new__(voice.Session)
        session.v = type("V", (), {"cfg": {}})()
        session.wake, session.state = Model(), "sleeping"
        ticks = 0

        async def tick():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.005)
                ticks += 1

        other = asyncio.create_task(tick())
        await session._frame(numpy.zeros(1280, numpy.int16))
        other.cancel()
        assert seen[0].startswith("wake") and ticks > 2
    asyncio.run(go())
