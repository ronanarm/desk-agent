"""Uploaded files, and the limits on running agents."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from server import config, orchestrator, providers, settings_store, uploads
from server.ext import backlog

BLOCK = "\n\nAttached files (open them with your file tools):\n- {}"


@pytest.fixture(scope="module")
def client():
    from server.main import app

    with TestClient(app, base_url="http://localhost") as c:
        yield c


def up(client, name="shot.png", data=b"\x89PNG"):
    r = client.post("/api/uploads", params={"name": name}, content=data)
    r.raise_for_status()
    return r.json()


def test_upload_round_trip(client):
    f = up(client)
    assert Path(f["path"]).read_bytes() == b"\x89PNG" and uploads.used(f["path"])
    r = client.get("/api/uploads/" + "/".join(f["path"].split("/")[-2:]))
    assert r.content == b"\x89PNG" and r.headers["content-type"] == "image/png" and "sandbox" in r.headers["content-security-policy"]


def test_names_stay_inside_the_folder(client):
    for name in ("../../evil.sh", "..", "a\nb.txt", "C:\\x\\y.txt", "/"):
        p = Path(up(client, name)["path"])
        assert p.parent.parent == uploads.DIR and "\n" not in p.name
    assert client.get("/api/uploads/x/%2e%2e%2f%2e%2e%2fdesk.db").status_code == 404


def test_html_downloads_instead_of_opening(client):
    f = up(client, "page.html", b"<script>1</script>")
    r = client.get("/api/uploads/" + "/".join(f["path"].split("/")[-2:]))
    assert r.headers["content-disposition"].startswith("attachment")


def test_too_large_leaves_nothing_behind(client, monkeypatch):
    before = set(uploads.DIR.iterdir())
    monkeypatch.setattr(uploads, "MAX_BYTES", 3)
    assert client.post("/api/uploads", params={"name": "big.bin"}, content=b"12345").status_code == 413
    assert set(uploads.DIR.iterdir()) == before


def test_paths_do_not_decide_kind_or_title(client):
    text = "What is this?" + BLOCK.format(up(client, "fix the python bug.png")["path"])
    t = client.post("/api/command", json={"text": text, "mode": "task"}).json()["task"]
    assert t["kind"] == "ask" and t["title"] == "What is this?" and t["goal"] == text


def test_files_need_an_agent_run(client, monkeypatch):
    """An executor whose "ask" has no tools gets the task as an agent run."""
    kinds = []
    real = providers.route
    monkeypatch.setattr(providers, "route", lambda kind, *a: kinds.append(kind) or real(kind, *a))
    client.post("/api/command", json={"text": "What is this?" + BLOCK.format(up(client)["path"]), "mode": "ask"})
    for _ in range(100):
        if "code" in kinds:
            break
        client.get("/api/health")
        asyncio.run(asyncio.sleep(.05))
    assert "code" in kinds


def test_no_limit_by_default(monkeypatch):
    assert backlog.DEFAULTS["max_parallel"] == backlog.DEFAULTS["per_project"] == 0
    assert config.MAX_PARALLEL == sys.maxsize

    async def go():
        o = orchestrator.TaskOrchestrator(SimpleNamespace(), SimpleNamespace())
        for _ in range(50):
            await o.sem.acquire()
        return o.sem.locked()
    assert asyncio.run(go()) is False


def test_backlog_starts_every_card(client, monkeypatch):
    # projects left by other tests would send each card through the mock's 1.5 s "which project is this?" call first
    monkeypatch.setitem(settings_store.get(), "projects", [])
    for i in range(6):
        client.post("/api/backlog", json={"prompt": f"SLOW_ME job {i}", "project": ""}).raise_for_status()
    peak = 0
    for _ in range(100):
        peak = max(peak, sum(c["status"] == "running" for c in client.get("/api/backlog").json()["cards"]))
        if peak == 6:
            break
        asyncio.run(asyncio.sleep(.05))
    assert peak == 6
