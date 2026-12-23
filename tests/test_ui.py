"""The web UI's gesture and navigation rules (run in Node) and the files the installed app is made of."""
import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui"


@pytest.fixture(scope="module")
def client():
    from starlette.testclient import TestClient

    from server.main import app

    with TestClient(app, base_url="http://localhost") as c:
        yield c


def gest(*exprs):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    js = f"const G=require({str(UI / 'app' / 'gestures.js')!r});process.stdout.write(JSON.stringify([{','.join(exprs)}]))"
    return json.loads(subprocess.run([node, "-e", js], capture_output=True, text=True, check=True).stdout)


def test_axis_needs_a_clear_direction():
    assert gest("G.axis(3,4)", "G.axis(20,4)", "G.axis(4,-20)", "G.axis(20,18)") == [None, "x", "y", "y"]


def test_a_drag_becomes_the_right_gesture():
    def p(c, ax, d):
        return f"G.pick({json.dumps(c)},{ax!r},{d})"
    root = {"root": True, "atTop": True, "refresh": True}
    pushed = {"canBack": True, "atTop": True, "refresh": True}
    assert gest(
        p(root, "x", -1), p({**root, "row": 1}, "x", -1), p({**root, "row": 1, "onBar": True}, "x", 1), p({**root, "hscroll": True}, "x", -1),
        p({**pushed, "edge": True}, "x", 1), p({**pushed, "edge": True, "hscroll": True}, "x", 1), p(pushed, "x", 1), p({**pushed, "segs": True}, "x", 1),
        p(root, "y", 1), p({**root, "atTop": False}, "y", 1), p(root, "y", -1), p({**root, "refresh": False}, "y", 1), p({**root, "blocked": True}, "x", 1),
        p({"sheet": 1, "atTop": True}, "y", 1), p({"sheet": 1, "atTop": False}, "y", 1), p({"sheet": 1, "atTop": False, "onHandle": True}, "y", 1), p({"sheet": 1, "atTop": True}, "x", 1),
        p({"side": 1}, "x", 1), p({"side": 1}, "x", -1), p({"side": 1, "hscroll": True}, "x", 1),
    ) == ["tab", "row", "tab", None,
          "back", "back", None, "seg",
          "pull", None, None, None, None,
          "sheet", None, "sheet", None,
          "side", None, None]


def test_release_commits_on_distance_or_a_flick():
    assert gest("G.commits(200,390,0)", "G.commits(100,390,0)", "G.commits(60,390,.8)", "G.commits(60,390,-.8)", "G.commits(10,390,2)", "G.commits(-60,390,-.8)") \
        == [True, False, True, False, False, True]
    assert gest("G.speed([[0,0],[50,50]],50)", "G.speed([[0,0],[50,50]],500)") == [1, 0]  # a pause before lifting is not a flick
    near, far = gest("G.rubber(10,90)", "G.rubber(5000,90)")
    assert 8 < near < 10 and 85 < far < 90


def test_back_and_history_rules():
    def s(view, arg="", h=None):
        return json.dumps({"view": view, "arg": arg, "hash": h or (f"s/{arg}" if view == "session" else f"{view}/{arg}" if arg else view)})
    def m(a, b):
        return f"G.historyMode({a},{b})"
    assert gest(m("null", s("home")), m(s("home"), s("home")), m(s("home"), s("library")), m(s("library"), s("sessions")), m(s("library"), s("memory")),
                m(s("session", "new"), s("session", "abc")), m(s("settings"), s("settings", "budget"))) \
        == ["replace", "none", "push", "push", "push", "replace", "push"]
    assert gest("G.parentOf('session','x')", "G.parentOf('memory','')", "G.parentOf('settings','budget')", "G.parentOf('sessions','')", "G.parentOf('home','')", "G.parentOf('usage','')") \
        == [["sessions", ""], ["library", ""], ["settings", ""], None, ["sessions", ""], ["library", ""]]


def test_the_offline_shell_is_complete_and_served(client):
    sw = client.get("/sw.js").text
    shell = json.loads(re.search(r"SHELL = (\[.*?\]);", sw, re.S)[1])
    for path in shell:
        r = client.get(path)
        assert r.status_code == 200 and r.content, path
        assert path in ("/favicon.ico", "/ext.js") or r.headers["cache-control"] == "no-cache", path
    wanted = {u for page in ("/", "/setup") for u in re.findall(r'(?:src|href)="(/[\w.-]+\.\w+)"', client.get(page).text)}
    assert wanted <= set(shell), wanted - set(shell)  # a file a page needs but the worker doesn't keep would break it offline
    assert not [p for p in shell if p.startswith("/api")]


def test_manifest_meets_install_criteria(client):
    m = client.get("/manifest.webmanifest").json()
    assert m["name"] and m["short_name"] and m["start_url"] == "/" == m["scope"] and m["display"] == "standalone"
    assert re.fullmatch(r"#[0-9a-f]{6}", m["theme_color"]) and m["background_color"]
    have = set()
    for i in m["icons"]:
        png = client.get(i["src"]).content
        assert "%dx%d" % struct.unpack(">II", png[16:24]) == i["sizes"]
        have.add((i["sizes"], i["purpose"]))
    assert have == {(f"{n}x{n}", p) for n in (192, 512) for p in ("any", "maskable")}
    assert {s["url"] for s in m["shortcuts"]} == {"/#s/new", "/#home"}  # installed apps and phones hold on to these


def test_text_colours_are_readable():
    css = (UI / "app" / "tokens.css").read_text()

    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        return sum(w * (v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4) for w, v in zip((.2126, .7152, .0722), c))
    for block in re.findall(r"(?::root|\[data-theme=dark\])\{(.*?--shadow)", css, re.S)[:2]:
        t = {k: "#" + "".join(c * 2 for c in v) if len(v) == 3 else "#" + v for k, v in re.findall(r"--([\w]+):#([0-9a-f]{3,6})", block)}
        for fg, bgs in {"fg": ("bg", "bg2", "panel", "panel2"), "dim": ("bg", "bg2", "panel", "panel2"), "faint": ("bg", "bg2", "panel"), "accent": ("bg", "panel"), "warn": ("bg", "panel"), "bad": ("bg", "panel"), "on": ("accent",)}.items():
            for bg in bgs:
                hi, lo = sorted((lum(t[fg]), lum(t[bg])), reverse=True)
                assert (hi + .05) / (lo + .05) >= 4.5, (fg, bg, t[fg], t[bg])
