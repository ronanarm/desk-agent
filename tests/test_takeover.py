import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from server import config
from server.ext import qr, takeover
from tests.test_core import wait_for


@pytest.fixture(scope="module")
def client():
    from server.main import app

    with TestClient(app, base_url="http://localhost:8088") as c:
        yield c


@pytest.fixture(autouse=True)
def no_real_processes(monkeypatch):
    async def boom(argv):
        raise AssertionError(f"would have run {argv}")

    monkeypatch.setattr(takeover, "run", boom)
    monkeypatch.setitem(takeover.RESUME, "mock", ["mock", "--resume"])


@pytest.fixture
def session(client):
    r = client.post("/api/command", json={"text": "what is the capital of France", "mode": "ask"}).json()
    tid = r["task"]["id"]
    wait_for(lambda: client.get(f"/api/tasks/{tid}").json()["status"] == "completed")
    return tid


@pytest.fixture
def mac_local(monkeypatch):
    monkeypatch.setattr(takeover, "is_local", lambda request: True)
    monkeypatch.setattr(takeover, "platform", lambda: "darwin")


# ---- command building ----------------------------------------------------
def test_command_quoting():
    assert takeover.build_command("claude", "abc-123", "/tmp/proj") == "cd /tmp/proj && claude --resume abc-123"
    assert takeover.build_command("codex", "t1", "/Users/me/My Project") == "cd '/Users/me/My Project' && codex resume t1"
    cmd = takeover.build_command("claude", "s", "/tmp/it's here")
    assert cmd == "cd '/tmp/it'\"'\"'s here' && claude --resume s"
    assert takeover.build_command("claude", "s", "") == "claude --resume s"
    assert takeover.build_command("claude", "x; rm -rf /", "/a") == "cd /a && claude --resume 'x; rm -rf /'"


def test_applescript_escaping():
    s = takeover.terminal_script("terminal", 'cd "/a b" && claude --resume x')
    assert 'do script "cd \\"/a b\\" && claude --resume x"' in s and "Terminal" in s
    assert "iTerm" in takeover.terminal_script("iterm", "x")


def test_takeover_info(client, session, monkeypatch):
    d = client.get(f"/api/sessions/{session}/takeover").json()
    assert d["provider"] == "mock" and d["session_id"] == "mock-1" and d["resumable"] and d["why_not"]
    assert d["command"] == takeover.build_command("mock", "mock-1", d["cwd"]) and not d["can_open"]
    monkeypatch.setattr(takeover, "RESUME", {"claude": ["claude", "--resume"]})
    d = client.get(f"/api/sessions/{session}/takeover").json()
    assert not d["resumable"] and "mock" in d["reason"] and d["command"] == ""
    assert client.get("/api/sessions/nope/takeover").status_code == 404


def test_takeover_refused_for_goals(client):
    g = client.post("/api/goals", json={"objective": "learn about widgets", "max_usd": 1}).json()
    r = client.get(f"/api/sessions/{g['id']}/takeover")
    assert r.status_code == 400 and "Autopilot" in r.json()["detail"]


# ---- opening ---------------------------------------------------------------
def test_open_refuses_remote_and_non_mac(client, session, monkeypatch):
    r = client.post(f"/api/sessions/{session}/takeover/open", json={}).json()  # TestClient isn't loopback
    assert r["opened"] is False and "machine desk runs on" in r["reason"] and "mock --resume mock-1" in r["command"]
    monkeypatch.setattr(takeover, "is_local", lambda request: True)
    monkeypatch.setattr(takeover, "platform", lambda: "linux")
    r = client.post(f"/api/sessions/{session}/takeover/open", json={}).json()
    assert r["opened"] is False and "macOS" in r["reason"]


def test_open_stops_turn_then_opens_terminal(client, session, mac_local, monkeypatch):
    from server.main import orch

    calls = []

    async def stop(root_id):
        calls.append(("stop", root_id))
        return 1

    async def fake_run(argv):
        calls.append(("run", argv))
        return 0, ""

    monkeypatch.setattr(orch, "stop", stop)
    monkeypatch.setattr(takeover, "run", fake_run)
    r = client.post(f"/api/sessions/{session}/takeover/open", json={"app": "terminal"}).json()
    assert r["opened"] and r["stopped"] == 1
    assert calls[0] == ("stop", session) and calls[1][1][:2] == ["osascript", "-e"] and r["command"] in calls[1][1][2].replace('\\"', '"')
    assert client.get(f"/api/tasks/{session}").json()["meta"]["takeover"]["app"] == "terminal"
    assert client.post(f"/api/sessions/{session}/handback").json() == {"ok": True}
    t = client.get(f"/api/tasks/{session}").json()["meta"]["takeover"]
    assert t["back"] and t["app"] == "terminal"


def test_open_tmux(client, session, mac_local, monkeypatch):
    calls = []

    async def fake_run(argv):
        calls.append(argv)
        return (1 if argv[1] == "has-session" else 0), ""

    monkeypatch.setattr(takeover, "run", fake_run)
    monkeypatch.setattr(takeover, "which", lambda name: None)
    r = client.post(f"/api/sessions/{session}/takeover/open", json={"app": "tmux"}).json()
    assert r["opened"] is False and "tmux" in r["reason"] and not calls

    monkeypatch.setattr(takeover, "which", lambda name: "/usr/bin/tmux")
    r = client.post(f"/api/sessions/{session}/takeover/open", json={"app": "tmux"}).json()
    name = f"desk-{session}"
    assert r["opened"] and r["command"] == f"tmux attach -t {name}"
    new = next(c for c in calls if c[1] == "new-session")
    assert ["-s", name] == new[3:5] and new[-1] == "mock --resume mock-1"
    assert calls[-1][0] == "osascript" and f"tmux attach -t {name}" in calls[-1][2]


def test_open_failure_returns_command(client, session, mac_local, monkeypatch):
    async def fail(argv):
        return 1, "not allowed"

    monkeypatch.setattr(takeover, "run", fail)
    r = client.post(f"/api/sessions/{session}/takeover/open", json={}).json()
    assert r["opened"] is False and r["reason"] == "not allowed" and r["command"]
    assert "takeover" not in client.get(f"/api/tasks/{session}").json()["meta"]


def test_open_refuses_unresumable(client, session, mac_local, monkeypatch):
    monkeypatch.setattr(takeover, "RESUME", {})
    r = client.post(f"/api/sessions/{session}/takeover/open", json={}).json()
    assert r["opened"] is False and "can't be resumed" in r["reason"]


# ---- phone -------------------------------------------------------------------
def test_phone_link_public_url(client, session, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_URL", "https://desk.example.com/")
    d = client.get(f"/api/sessions/{session}/phone").json()
    assert d["url"] == f"https://desk.example.com/#s/{session}" and d["qr_svg"].startswith("<svg") and not d["note"]
    assert client.get("/api/sessions/nope/phone").status_code == 404


def test_phone_link_lan_fallback(client, session, monkeypatch):
    monkeypatch.setattr(config, "PUBLIC_URL", "")
    monkeypatch.setattr(takeover, "lan_ip", lambda: "192.168.1.5")
    d = client.get(f"/api/sessions/{session}/phone").json()
    assert d["url"] == f"http://192.168.1.5:{config.PORT}/#s/{session}" and "DESK_HOST" in d["note"]
    monkeypatch.setattr(takeover, "lan_ip", lambda: "")
    assert client.get(f"/api/sessions/{session}/phone").status_code == 409


def test_phone_link_signed_when_token_required(client, session, monkeypatch):
    from server import main

    monkeypatch.setattr(config, "PUBLIC_URL", "https://desk.example.com")
    monkeypatch.setattr(main, "TOKEN", "t0k3n")
    d = client.get(f"/api/sessions/{session}/phone", headers={"Authorization": "Bearer t0k3n"}).json()
    assert "t0k3n" not in d["url"] and d["url"].startswith(f"https://desk.example.com/s/{session}?sig=") and d["expires_in"] == takeover.PHONE_TTL
    sig = d["url"].split("sig=")[1].replace("%2E", ".")
    r = client.get(f"/s/{session}", params={"sig": sig}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/#s/{session}" and "desk_token=t0k3n" in r.headers["set-cookie"]
    assert client.get(f"/s/{session}", params={"sig": sig}, follow_redirects=False).status_code == 303  # reusable until it expires
    assert client.get("/s/other", params={"sig": sig}, follow_redirects=False).status_code == 403
    assert client.get(f"/s/{session}", params={"sig": "1.abc"}, follow_redirects=False).status_code == 403
    assert client.get(f"/s/{session}", follow_redirects=False).status_code == 403


# ---- QR encoder ---------------------------------------------------------------
def test_qr_reed_solomon_vector():
    data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]  # "HELLO WORLD", 1-M (ISO 18004 example)
    assert qr.rs_remainder(data, 10) == [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]


def test_qr_format_bits_vector():
    assert f"{qr.format_bits('L', 0):015b}" == "111011111000100"
    assert f"{qr.format_bits('M', 0):015b}" == "101010000010010"


def test_qr_codewords_byte_mode():
    cw = qr.codewords(b"123", 1, 16, 10, 1)
    assert cw[:7] == [0x40, 0x33, 0x13, 0x23, 0x30, 0xEC, 0x11] and cw[15] == 0xEC and len(cw) == 26
    assert cw[16:] == qr.rs_remainder(cw[:16], 10)


def test_qr_matrix_structure():
    m = qr.encode("hi")
    assert len(m) == 21 and all(len(r) == 21 for r in m)
    for x, y in ((0, 0), (14, 0), (0, 14)):  # finder patterns
        assert all(m[y][x + i] and m[y + 6][x + i] and m[y + i][x] and m[y + i][x + 6] for i in range(7)) and m[y + 3][x + 3]
    assert [m[6][x] for x in range(8, 13)] == [True, False, True, False, True] and m[13][8]  # timing row, dark module
    assert len(qr.encode("x" * 15, "L")) == 21 and len(qr.encode("x" * 15, "M")) == 25  # M needs v2 sooner than L
    assert len(qr.encode("x" * 100)) == 41  # version 6


def test_qr_capacity_and_fallback():
    assert len(qr.encode("x" * 271, "L")) == 57  # version 10-L is full
    assert len(qr.encode("x" * 250, "M")) == 57  # M doesn't fit, falls back to L
    with pytest.raises(ValueError):
        qr.encode("x" * 272)
    with pytest.raises(ValueError):
        qr.encode("x" * 272, "L")


def test_qr_svg_is_valid():
    root = ET.fromstring(qr.svg("https://desk.example.com/s/abc?sig=123.deadbeef"))
    assert root.tag.endswith("svg") and root.get("viewBox")
    n = int(root.get("viewBox").split()[2])
    assert n == len(qr.encode("https://desk.example.com/s/abc?sig=123.deadbeef")) + 8
    path = next(e for e in root if e.tag.endswith("path"))
    assert path.get("d").startswith("M")
