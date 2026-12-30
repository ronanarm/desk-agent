"""The UI in a real Chromium at phone and desktop size. Skipped when Playwright or a browser isn't installed.
DESK_UI_SHOTS=<folder> also saves screenshots; DESK_TEST_CHROMIUM=<path> picks the browser."""
import http.server
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

pw = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
SHOTS = os.environ.get("DESK_UI_SHOTS")
PHONE = dict(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, device_scale_factor=2)
DESKTOP = dict(viewport={"width": 1440, "height": 900})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        exe = os.environ.get("DESK_TEST_CHROMIUM") or p.chromium.executable_path
        if not Path(exe).exists():
            pytest.skip("Chromium not installed")
        b = p.chromium.launch(executable_path=exe, args=["--headless=new"])
        yield b
        b.close()


@pytest.fixture(scope="module")
def desk(tmp_path_factory):
    """A desk server with the mock executor, its own home and some work in it."""
    d, port = tmp_path_factory.mktemp("desk"), free_port()
    (d / "home").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("DESK_")}
    env.update({"HOME": str(d / "home"), "DESK_ENABLE_MOCK": "1", "DESK_DATA_DIR": str(d / "data"), "DESK_WORKDIR_ROOT": str(d / "work"), "DESK_PROJECTS_ROOT": str(d / "home/Projects"),
                "DESK_BROWSER_PROFILE": str(d / "b"), "DESK_SCHEDULER_TICK_SECS": "0.2", "DESK_HOST": "127.0.0.1", "DESK_TOKEN": "", "CLAUDE_CLI_PATH": "/nonexistent", "CODEX_CLI_PATH": "/nonexistent",
                "CODEX_HOME": str(d / "c"), "ANTIGRAVITY_HOME": str(d / "ag"), "CLAUDE_PROJECTS_DIR": str(d / "cl"), "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin"})
    proc = subprocess.Popen([sys.executable, "-m", "server", "serve", "--port", str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://localhost:{port}"
    try:
        with httpx.Client(base_url=url, timeout=10) as c:
            for _ in range(80):
                try:
                    c.get("/api/health").raise_for_status()
                    break
                except httpx.HTTPError:
                    time.sleep(.2)

            def post(path, **body):
                r = c.post(path, json=body)
                r.raise_for_status()
                return r.json()
            c.put("/api/settings", json={"operator": {"name": "Sam"}})
            shop, notes = (post("/api/projects/new", name=n)["path"] for n in ("storefront", "field-notes"))
            for p in (shop, notes):
                Path(p, "README.md").write_text("# Read me\n\nNotes and **plans**.\n")
            for text, cwd in (("Add retries to the payment webhook", shop), ("Why does checkout fail on Safari 17?", shop), ("Draft release notes for 2.4", shop), ("Compare three offline map libraries", notes),
                              ("Pick the accent for the landing page ASK_ME", notes), ("Sync the staging database FAIL_ME", shop), ("What changed in Python 3.15?", "")):
                post("/api/command", text=text, mode="task", cwd=cwd, provider="mock")
            post("/api/backlog/pause")
            post("/api/backlog", prompts="Tidy the README\nUpgrade the date library")
            post("/api/schedules", prompt="Summarise new GitHub issues", cron="weekdays")
            post("/api/memory", text="Main repo is storefront and uses pnpm", pinned=True)
            for _ in range(60):
                if not [t for t in c.get("/api/tasks").json()["tasks"] if t["status"] in ("queued", "running")]:
                    break
                time.sleep(.1)
        yield url, proc
    finally:
        proc.terminate()
        proc.wait(10)


class Page:
    """A page that remembers console errors and can be dragged with a finger."""

    def __init__(self, browser, url, path="/", **ctx):
        self.ctx = browser.new_context(**ctx)
        self.p = self.ctx.new_page()
        self.p.set_default_timeout(5000)
        self.errors = []
        self.p.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.goto(url + path)
        self.p.wait_for_function("window.S===undefined&&typeof S!=='undefined'&&S.loaded&&S.booted")
        self.cdp = self.ctx.new_cdp_session(self.p)

    def js(self, code):
        return self.p.evaluate(code)

    def until(self, code):
        self.p.wait_for_function(code)

    def at(self):
        return self.js("[S.view,curArg()]")

    def drag(self, x, y, dx, dy, hold=0.0, lift=True):
        def touch(kind, *pt):
            self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": pt[0], "y": pt[1]}] if pt else []})
        touch("touchStart", x, y)
        if hold:
            time.sleep(hold)
        for i in range(1, 11):
            if dx or dy:
                touch("touchMove", x + dx * i / 10, y + dy * i / 10)
                time.sleep(.012)
        if lift:
            touch("touchEnd")

    def mid(self, sel):
        b = self.p.locator(sel).first.bounding_box()
        return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2

    def shot(self, name):
        if SHOTS:
            self.p.wait_for_timeout(450)
            self.p.screenshot(path=f"{SHOTS}/{name}.png")


@pytest.fixture
def phone(browser, desk):
    g = Page(browser, desk[0], **PHONE)
    yield g
    assert not g.errors
    g.ctx.close()


@pytest.fixture
def wide(browser, desk):
    g = Page(browser, desk[0], **DESKTOP)
    yield g
    assert not g.errors
    g.ctx.close()


SCREENS = ["home", "sessions", "library", "settings", "settings/executors", "settings/devices", "goals", "tasks", "agents", "memory",
           "backlog", "schedules", "usage", "vault", "recordings", "s/new"]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("size", ["phone", "desktop"])
def test_every_screen_loads_without_errors_or_overflow(browser, desk, size, theme):
    g = Page(browser, desk[0], color_scheme=theme, **(PHONE if size == "phone" else DESKTOP))
    assert g.js("document.documentElement.dataset.theme") == theme
    session = g.js("sessionList().find(x=>/retries/.test(x.title)).id")
    project = g.js("encodeURIComponent(projPaths().find(x=>/store/.test(x)))")
    for h in [*SCREENS, f"s/{session}", f"p/{project}"]:
        g.js(f"location.hash={h!r}")
        g.until(f"location.hash.slice(1)==={h!r}&&hashOf(S.view,curArg())==={h!r}&&!/Loading…/.test($('#page').textContent)")
        assert g.js("document.scrollingElement.scrollWidth<=innerWidth&&$('#main').scrollWidth<=$('#main').clientWidth"), h
        if size == "phone":
            small = g.js("""[...document.querySelectorAll('.col button,.col a,.col select,.col input:not([type=checkbox],[type=range]),.col summary')].filter(e=>{const r=e.getBoundingClientRect();
              return r.width&&e.checkVisibility()&&!e.matches('.md a,p a,button.ttl')&&(r.height<43.5||r.width<43.5)}).map(e=>`${e.className||e.id||e.tagName} ${e.textContent.trim().slice(0,20)}`)""")
            assert not small, (h, small)
        unnamed = g.js("""new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))).then(()=>[...document.querySelectorAll('.col input,.col select,.col textarea,.col button')].filter(e=>e.checkVisibility()&&!(e.labels?.length||e.getAttribute('aria-label')||e.title||e.textContent.trim())).map(e=>e.outerHTML.slice(0,90)))""")
        assert not unnamed, (h, unnamed)
        if h in ("home", "sessions", "library", "settings", f"s/{session}", f"p/{project}"):
            g.shot(f"{size}-{theme}-{h.split('/')[0].replace('s', 'session') if h.startswith('s/') else 'project' if h.startswith('p/') else 'inbox' if h == 'home' else h}")
    assert not g.errors
    g.ctx.close()


def test_the_phone_opens_on_the_list_and_spaces_change_by_tap_swipe_and_key(phone):
    assert phone.at() == ["sessions", ""] and phone.p.is_visible("#tabbar")
    first = phone.js("navSpaces()[0]")
    phone.p.tap(f'#tabSpaces [data-space="{first}"]')
    assert phone.js("S.space") == first
    assert phone.js("[...document.querySelectorAll('#sessPage .srow')].every(r=>sess(r.dataset.sess).proj===S.space)")
    phone.p.tap('#tabSpaces [data-space="*"]')
    phone.drag(320, 190, -250, 3)  # across the empty top of the list
    phone.until("S.space===navSpaces()[0]")
    phone.p.keyboard.press("1")
    phone.until("S.space===null")
    phone.p.tap("#tbTools")
    assert phone.at() == ["library", ""] and not phone.p.is_visible("#tabbar")
    phone.p.tap("#tbBack")
    phone.until("S.view==='sessions'")
    phone.p.tap("#tabNew")
    assert phone.at() == ["session", "new"] and not phone.p.is_visible("#tabbar")


def test_needs_you_is_answered_from_the_list_and_sessions_can_be_pinned(wide):
    row = wide.js("sessionList().find(x=>/release notes/.test(x.title)).id")
    wide.p.hover(f'#sessNav [data-sess="{row}"]')
    wide.p.click(f'#sessNav [data-pin="{row}"]')
    wide.until(f"!!sess('{row}').r.meta.pinned&&/Pinned/.test($('#sessNav').textContent)")
    assert wide.at() == ["home", ""]  # pinning is not opening
    sid = wide.js("sessionList().find(x=>/accent/.test(x.title)).id")
    card = wide.p.locator(f'#sessNav [data-need="{sid}"]')
    if not card.is_visible():
        wide.p.click("#sessNav [data-needs]")
    card.locator("input").fill("Terracotta")
    card.locator("[data-send-task]").click()
    wide.until(f"!sess('{sid}').attn")


def test_workbench_tabs_files_and_shortcut(wide):
    sid = wide.js("sessionList().find(x=>/retries/.test(x.title)).id")
    wide.js(f"setView('session','{sid}')")
    wide.p.keyboard.press("Control+i")
    wide.until("document.body.classList.contains('art-open')")
    for tab in ("browser", "screen", "changes", "steps", "handoff", "files"):
        wide.p.click(f'[data-wb="{tab}"]')
        wide.until(f"$('#wbBody').classList.contains('wb-{tab}')&&$('#wbBody').textContent.trim().length>0")
    project = wide.js("projPaths().find(x=>/store/.test(x))")
    wide.js(f"openProjFile({project!r},'README.md')")
    wide.until("$('#vBody .md')")
    wide.p.click("#vSrc")
    wide.until("$('#vBody pre')")
    wide.p.click("#wbFull")
    assert wide.js("document.body.classList.contains('wb-full')")
    wide.p.click("[data-fclose]")
    wide.until("!$('#vBody')&&!$('.ftab')")
    wide.p.click("#vX")
    assert not wide.js("document.body.classList.contains('art-open')")


def test_swipe_a_session_to_read_and_archive_with_undo(phone):
    phone.js("setView('sessions')")
    row = phone.js("sessionList().find(x=>x.unread).id")
    sel = f'#sessPage [data-sess="{row}"]'
    x, y = phone.mid(sel)
    phone.drag(60, y, 230, 0, lift=False)
    phone.shot("gesture-swipe-read")
    phone.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    phone.until(f"!sess('{row}').unread")
    assert phone.at() == ["sessions", ""]  # the swipe is not a tap
    phone.drag(320, phone.mid(sel)[1], -40, 0)  # too short: nothing happens
    phone.p.wait_for_timeout(300)
    assert phone.js(f"!sess('{row}').arch")
    phone.drag(320, phone.mid(sel)[1], -250, 0)
    phone.until(f"sess('{row}').arch")
    phone.p.tap("#toast button")
    phone.until(f"!sess('{row}').arch")


def test_long_press_menu_is_a_sheet_you_can_drag_away(phone):
    phone.js("setView('sessions')")
    phone.drag(*phone.mid("#sessPage .srow"), 0, 0, hold=.6)
    phone.until("topLayer()==='ctx'")
    assert phone.at() == ["sessions", ""] and "Archive" in phone.p.inner_text("#ctx")
    phone.shot("gesture-long-press")
    top = phone.p.locator("#ctx").bounding_box()["y"]
    phone.drag(200, top + 10, 0, 260)
    phone.until("!topLayer()")
    phone.p.locator("#sessPage .srow").first.tap()
    phone.until("S.view==='session'")


def test_back_by_edge_swipe_button_browser_and_key(phone):
    for back in (lambda: phone.drag(8, 400, 260, 4), lambda: phone.p.tap("#tbBack"), lambda: phone.p.go_back(), lambda: phone.p.keyboard.press("[")):
        phone.js("setView('library')")
        phone.p.tap('.mi[data-view="memory"]')
        phone.until("S.view==='memory'")
        back()
        phone.until("S.view==='library'")
    phone.js("setView('memory')")
    phone.drag(200, 400, 160, 4)  # not from the edge
    phone.p.wait_for_timeout(300)
    assert phone.at() == ["memory", ""]


def test_pull_to_refresh_and_its_key(phone):
    phone.js("window.hits=0;const f=api;api=(p,o)=>{if(p.startsWith('/api/tasks?'))hits++;return f(p,o)};void 0")
    phone.drag(200, 130, 3, 60)
    phone.p.wait_for_timeout(300)
    assert phone.js("hits") == 0
    phone.drag(200, 130, 3, 420, lift=False)
    phone.shot("gesture-pull-to-refresh")
    phone.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    phone.until("hits===1&&/Up to date/.test($('#toast').textContent)")
    phone.p.keyboard.press("r")
    phone.until("hits===2")


def test_pull_inside_a_scrolled_box_scrolls_it_instead_of_refreshing(phone):
    phone.js("""setView('library');window.hits=0;const f=api;api=(p,o)=>{if(p.startsWith('/api/goals'))hits++;return f(p,o)};
      $('#page').insertAdjacentHTML('afterbegin','<div class="sx tool"><pre id="box">'+'line\\n'.repeat(200)+'</pre></div>');$('#box').scrollTop=600""")
    x, y = phone.mid("#box")
    phone.drag(x, y - 60, 0, 200)
    phone.until("$('#box').scrollTop<600")
    phone.p.wait_for_timeout(300)
    assert phone.js("hits") == 0


def test_sheets_drag_scroll_and_answer(phone):
    phone.js("openTask(tasks().find(t=>t.status==='completed').id)")
    phone.until("$('#dx')")
    phone.p.wait_for_timeout(350)
    phone.shot("sheet-task")
    assert phone.js("$('.app').inert&&$('#drawer').contains(document.activeElement)")
    phone.drag(200, 60, 0, 60)  # a small drag springs back
    phone.p.wait_for_timeout(300)
    assert phone.js("topLayer()") == "drawer"
    phone.drag(200, 60, 0, 420)
    phone.until("!S.drawer&&!$('.app').inert")
    # a dialog dismissed by dragging answers "no", so whatever asked can go on
    phone.js("window.ans='?';askSure('Sure?','','Yes').then(v=>ans=v);void 0")
    phone.p.wait_for_timeout(300)
    phone.drag(200, phone.p.locator("#mbox").bounding_box()["y"] + 10, 0, 200)
    phone.until("ans===false&&!topLayer()")


def test_project_segments_swipe_and_file_viewer(phone):
    phone.js("setView('project',projPaths().find(x=>/store/.test(x)))")
    phone.drag(330, 95, -260, 2)
    phone.until("S.ptab==='files'&&$('.frow')")
    phone.p.tap(".frow")
    phone.until("topLayer()==='artpane'&&$('#vBody .md')")
    phone.drag(8, 500, 300, 0)
    phone.until("!topLayer()")
    assert phone.js("S.ptab") == "files"


def test_chat_list_titles_and_the_line_under_them(phone):
    phone.js("setView('sessions')")
    assert not phone.p.locator("#sessPage .srow .ss").count()  # titles only, unless you turn the line on
    phone.js("""(()=>{const x=sessionList().find(x=>/retries/.test(x.title));window.X=x.id;S.previews[x.id]={title:'Payment webhook retries',auto:x.r.title,now:'Added retries with backoff',key:x.last.id+':end'};render()})()""")
    row = "#sessPage [data-sess='" + phone.js("X") + "']"
    assert phone.p.inner_text(row + " .sn") == "Payment webhook retries"
    phone.p.tap(".phead2 [data-spacemenu]")
    phone.shot("space-menu")
    phone.p.tap("#ctx button:has-text('Show summary under chats')")
    phone.until("S.subtext&&$('#sessPage .srow .ss')")
    phone.js("(S.previews[X]={title:'Payment webhook retries',auto:S.tasks[X].title,now:'Added retries with backoff',key:sess(X).last.id+':end'},render())")
    assert "Added retries with backoff" in phone.p.inner_text(row + " .ss")
    phone.shot("chat-lines")
    phone.js("S.tasks[X].title='My own name',render()")
    assert phone.p.inner_text(row + " .sn") == "My own name"
    phone.js("S.tasks[X].title='Add retries to the payment webhook',setSubtext(false)")
    phone.until("!S.subtext&&!$('#sessPage .srow .ss')")


def test_composer_unfolds_and_starts_a_session(phone):
    phone.js("setView('home')")
    assert not phone.p.is_visible("#cAcct")
    phone.p.tap("#cmd")
    phone.until("$('#cAcct').checkVisibility()&&document.body.classList.contains('kb')")
    phone.shot("composer-open")
    phone.p.fill("#cmd", "Name three prime numbers")
    assert not phone.p.is_visible("#cAgent")  # Auto has no model to pick
    phone.p.select_option("#cAcct", "mock")
    assert phone.js("[$('#cAgent').value,...[...$('#cAgent').options].map(o=>o.textContent)]") == ["mock|standard", "fast", "standard", "deep"]
    phone.p.select_option("#cAgent", "mock|fast")
    phone.p.tap("#ssend")
    phone.until("S.view==='session'&&S.sess!=='new'&&/Mock answer/.test($('#sthread').textContent)")
    assert phone.js("$('#dock .composer textarea').value") == ""


def test_phone_session_menu_keeps_every_header_action(phone):
    phone.js("setView('session',sessionList().find(x=>/retries/.test(x.title)).id)")
    phone.until("$('[data-guard]')&&/auto|strict|off/.test($('[data-guard]').textContent)")
    phone.p.tap("#tbMore")
    text = phone.p.inner_text("#ctx")
    for label in ("Take over", "Guard mode", "Search and commands", "Details", "Rename", "Fork", "Archive", "Copy link", "Delete"):
        assert label in text


def test_a_goal_follow_up_shows_the_directors_reply(phone):
    """A follow-up to a finished goal ends in an answer to it, not in the old report and an empty question."""
    gid = phone.js("post('/api/goals',{objective:'Learn about sprockets',max_usd:1}).then(g=>g.id)")
    phone.until(f"S.goals['{gid}']?.status==='done'")
    phone.js(f"setView('session','{gid}')")
    phone.js(f"post('/api/goals/{gid}/answer',{{reply:'compare the two sizes'}})")
    phone.until(f"S.goals['{gid}'].status==='done'&&goalReply(S.goals['{gid}'])")
    phone.until("[...document.querySelectorAll('.u')].some(e=>e.textContent==='compare the two sizes')")
    phone.until("[...document.querySelectorAll('.a .md')].at(-1)?.textContent.includes('Mock answer')")
    text = phone.js("document.body.innerText")
    assert "The director asked" not in text and "Read full report" in text
    phone.shot("goal-follow-up")
    phone.js("setView('home')")  # a page still showing the goal would fetch it again once it's gone
    phone.js(f"api('/api/goals/{gid}',{{method:'DELETE'}})")


def test_library_work_by_tapping(phone):
    """Goals, runs, memory, backlog and schedules: every button does its job on a phone."""
    p = phone.p
    p.on("dialog", lambda d: d.accept())
    phone.js("setView('goals')")
    p.fill("#gObj", "Keep the changelog tidy BLOCK_ME")
    p.tap("#gGo")
    phone.until("Object.values(S.goals).some(g=>/changelog/.test(g.objective)&&g.status!=='active')")
    p.locator("#db summary", has_text="Details").first.tap()
    p.tap("#gDel")
    phone.until("!topLayer()&&!Object.values(S.goals).some(g=>/changelog/.test(g.objective))")
    phone.js("setView('tasks')")
    p.tap('#tf [data-f="failed"]')
    phone.until("$$('#taskList .card').length===1&&/FAIL_ME/.test($('#taskList').textContent)")
    p.tap('#tf [data-f="all"]')
    phone.js("setView('memory')")
    p.fill("#mNew", "Prefers tabs over spaces")
    p.tap("#mAdd")
    card = p.locator("#mList .card", has_text="Prefers tabs")
    card.locator("[data-mpin]").tap()
    card.locator('[data-mpin][data-v="0"]').wait_for()
    card.locator("[data-medit]").tap()
    p.fill("#mList textarea", "Prefers spaces")
    p.tap("#mList [data-ok]")
    phone.until("/Prefers spaces/.test($('#mList').textContent)")
    p.fill("#mQ", "spaces")
    phone.until("$$('#mList .card').length===1")
    p.tap("#mList [data-mdel]")
    phone.until("!/Prefers spaces/.test($('#mList').textContent)")
    phone.js("setView('backlog')")
    p.fill("#blText", "Rotate the logs")
    p.keyboard.press("Enter")
    log = p.locator("#blBox .bc", has_text="Rotate the logs")
    log.locator('[data-bl="up"]').tap()
    log.locator('[data-bl="run"]').tap()  # started, reviewed, done, removed
    log.locator('[data-bl="done"]').tap()
    p.locator("#blBox .lane", has_text="Done today").locator(".bc", has_text="Rotate the logs").locator('[data-bl="del"]').tap()
    phone.until("!/Rotate the logs/.test($('#blBox').textContent)")
    phone.js("setView('schedules')")
    p.fill("#sPrompt", "Check the certificates")
    p.select_option("#sWhen", "daily")
    p.tap("#sAdd")
    row = p.locator("#schedBox .card", has_text="Check the certificates")
    row.locator("[data-sch-tog]").tap()
    row.get_by_text("Resume").wait_for()
    row.locator("[data-sch-del]").tap()
    row.wait_for(state="detached")


def test_session_work_by_tapping(phone):
    """Projects, plans, slash commands, rename, fork, take over and every settings group on a phone."""
    p = phone.p
    box = "#dock .composer textarea"
    phone.js("setView('sessions')")
    p.tap("#tabSpaces [data-addproj]")
    p.fill("#mpName", "orchard")
    p.tap("#mpMake")
    phone.until("S.view==='project'&&/orchard/.test(S.proj)")
    p.tap(box)
    p.fill(box, "/plan Map the modules")
    p.tap("#ssend")
    p.tap('[data-approve-plan="edit"]')
    phone.until("sess(S.sess).turns.length===2&&!sess(S.sess).busy")
    first = phone.js("S.sess")
    p.tap(box)
    p.fill(box, "/rename Orchard map")
    p.tap("#ssend")
    phone.until("/Orchard map/.test($('.topbar').textContent)")
    p.tap(box)
    p.fill(box, "/")
    for name in ("takeover", "bestof", "archive", "guard"):
        p.locator(f'[data-sl="{name}"]').wait_for()
    p.fill(box, "")
    p.tap("#tbMore")
    p.locator("#ctx button", has_text="Take over").tap()
    phone.until("topLayer()==='modal'")
    p.keyboard.press("Escape")
    phone.until("!topLayer()")
    p.locator("#sthread [data-fork]").last.tap()
    phone.until(f"S.view==='session'&&S.sess!=='{first}'")
    phone.js("setView('settings')")
    phone.until("$$('[data-setg]').length>0")
    groups = phone.js("[...$$('[data-setg]')].map(b=>b.dataset.setg)")
    assert len(groups) == 18
    for g in groups:
        phone.js(f"setView('settings','{g}')")
        phone.until("[...$$('.sgrp')].filter(e=>e.checkVisibility()&&e.textContent.trim()).length===1")


PASTE = """([sel, types]) => {const d=new DataTransfer(),b=Uint8Array.from(atob("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="),c=>c.charCodeAt(0));
  d.items.add(new File([b],"image.png",{type:"image/png"}));types.forEach(t=>d.setData(t,"copied"));
  document.querySelector(sel).dispatchEvent(new ClipboardEvent("paste",{clipboardData:d,bubbles:true,cancelable:true}))}"""


def test_paste_drop_and_pick_files(wide):
    p = wide.p
    wide.js("newSess()")
    p.wait_for_selector("#scmd")
    p.evaluate(PASTE, ["#scmd", ["text/plain", "text/html"]])  # copied cells: the text wins
    assert p.locator(".composer .att").count() == 0
    p.evaluate(PASTE, ["#scmd", []])
    p.evaluate("""() => {const d=new DataTransfer();d.items.add(new File(["a,b"],"data.csv",{type:"text/csv"}));
      document.querySelector("#main").dispatchEvent(new DragEvent("drop",{dataTransfer:d,bubbles:true,cancelable:true}))}""")
    p.set_input_files(".composer input[type=file]", [{"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hi"}])
    wide.until("pending().length===3&&pending().every(f=>f.path)")
    p.click('[data-unatt="2"]')
    wide.shot("attach-composer")
    p.fill("#scmd", "What is in these?")
    p.click("#ssend")
    p.wait_for_selector(".u .att")
    assert p.locator(".u .att").count() == 2 and "Attached files" not in p.locator(".u").first.inner_text()
    wide.until("document.querySelector('.u .att img').naturalWidth===1")
    assert p.locator(".composer .att").count() == 0
    wide.shot("attach-sent")
    wide.until("!sess(S.sess).busy")
    p.evaluate(PASTE, ["#scmd", []])  # a file with no words, in a running thread
    wide.until("pending().length===1&&pending()[0].path")
    p.click("#ssend")
    wide.until("document.querySelectorAll('.u').length===2")
    assert not wide.errors


def test_live_updates_stay_cheap_and_recover_after_sleep(wide):
    """Rendered text is reused between streamed steps, and a socket that died while the device slept is replaced."""
    page = wide.p
    page.wait_for_function("()=>S.loaded&&S.ws.readyState===1")
    out = page.evaluate("""()=>{
      const id=Object.values(S.tasks).find(t=>!t.goal_id&&!parentOf(t)).id,big=("Some **bold** text with `code` and [a link](https://x.dev).\\n\\n- one\\n- two\\n\\n").repeat(12);
      S.steps[id]=[];for(let i=0;i<300;i++)S.steps[id].push({t:"text",text:big+i},{t:"tool",id:"u"+i,name:"Bash",input:JSON.stringify({command:"ls "+i,description:"x".repeat(900)})},{t:"result",id:"u"+i,out:"ok"});
      const run=()=>{const t=performance.now(),h=stepsHtml(S.tasks[id]);return[performance.now()-t,h]};
      const[cold,a]=run(),warm=Math.min(...[1,2,3].map(()=>run()[0])),b=run()[1];delete S.steps[id];
      return{cold,warm,same:a===b,md:md(big)===mdRender(big),proj:Object.values(S.tasks).every(t=>projOf(t.cwd)===(spaces().filter(p=>inProj(t.cwd,p)).sort((x,y)=>y.length-x.length)[0]||""))}}""")
    print(out)
    assert out["same"] and out["md"] and out["proj"] and out["warm"] < out["cold"]
    page.evaluate("()=>{window.oldWs=S.ws;S.trAt={stale:1};oldWs.onmessage=null;checkSocket()}")
    page.wait_for_function("()=>S.ws!==oldWs&&S.ws.readyState===1&&!S.trAt.stale", timeout=9000)
    page.wait_for_function("()=>oldWs.readyState===3")
    page.evaluate("()=>{window.live=S.ws;checkSocket()}")
    page.wait_for_timeout(5300)
    assert page.evaluate("()=>S.ws===live&&S.ws.readyState===1")  # a socket that answers is kept


def test_a_new_step_leaves_the_earlier_ones_in_place(wide):
    page = wide.p
    page.wait_for_function("()=>S.loaded")
    out = page.evaluate("""()=>{
      const el=document.createElement("div");document.body.append(el);
      const t={id:"m1",status:"running",meta:{},cwd:""},draw=()=>patchList(el,`<div class="a turn">${stepsHtml(t)}<div class="think"><span>Working</span></div></div>`);
      S.steps.m1=[{t:"text",text:"Looking"},{t:"tool",id:"u1",name:"Bash",input:"{}"}];draw();
      const turn=el.firstChild,first=$('[data-dk="m1:1"]',el),text=$(".sx.txt",el);first.open=true;S.openD["m1:1"]=true;
      S.steps.m1.push({t:"result",id:"u1",out:"done"},{t:"tool",id:"u2",name:"Read",input:"{}"},{t:"text",text:"Now this"});draw();
      const r={turn:el.firstChild===turn,tool:$('[data-dk="m1:1"]',el)===first,text:$(".sx.txt",el)===text,open:first.open,ok:first.classList.contains("ok"),
        out:first.textContent.includes("done"),same:(()=>{const f=document.createElement("div");f.innerHTML=el._h;return f.innerHTML===el.innerHTML})()};
      el.remove();delete S.steps.m1;delete S.openD["m1:1"];return r}""")
    assert all(out.values()), out


def test_a_finished_goals_report_shows_though_the_live_list_leaves_it_out(wide):
    page = wide.p
    page.wait_for_function("()=>S.loaded")
    page.route("**/api/goals/rep1", lambda r: r.fulfill(json={"id": "rep1", "report": "The **full** report", "events": [], "tasks": []}))
    page.evaluate("""()=>{S.goals.rep1={id:"rep1",title:"Ship it",objective:"Ship it",status:"done",has_report:1,meta:{},workspace:"",question:"",
      steps:1,spent_usd:0,max_usd:5,created_at:1,updated_at:Date.now()/1000};setView("session","rep1")}""")
    page.locator("#sthread .md.clamp b").wait_for()
    page.evaluate("()=>{delete S.goals.rep1;setView('home')}")


def test_a_late_reply_never_undoes_a_newer_live_update(wide):
    """The turn finishes before the request that started it is answered: it must not go back to "queued"."""
    page = wide.p
    page.wait_for_function("()=>S.loaded")

    def late(route):
        r = route.fetch()
        page.wait_for_timeout(1200)
        route.fulfill(response=r)
    page.route("**/api/command", late)
    page.evaluate("()=>setView('session','new')")
    page.fill("#dock .composer textarea", "/plan Late reply")
    page.click("#ssend")
    page.wait_for_function("()=>S.sess!=='new'&&sess(S.sess)")
    page.wait_for_function("()=>!sess(S.sess).busy", timeout=3000)
    page.locator('[data-approve-plan="edit"]').wait_for(timeout=3000)


def test_reduced_motion_keeps_gestures_without_movement(browser, desk):
    g = Page(browser, desk[0], reduced_motion="reduce", **PHONE)
    g.drag(320, 190, -250, 3, lift=False)
    assert g.js("$('#page').style.transform") == ""
    g.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    g.until("S.space!==null")
    g.ctx.close()


def test_usage_bar_has_a_slice_per_account(wide, phone):
    acct = """(n,f,e,wk,five)=>({name:n,family:f,email:e,label:n,nick:'',plan:'pro',reports:true,day:{usd:0,tasks:0},week:{usd:1,tasks:2},history:[[1,.1,9],[2,wk,9]],
      windows:{seven_day:{label:'weekly',utilization:wk,resets_at:Date.now()/1000+9e4},five_hour:{label:'5-hour',utilization:five,status:five>=1?'rejected':'allowed',resets_at:Date.now()/1000+900}}})"""
    for g, bar in ((wide, "#stBar"), (phone, "#tabUse")):
        if g is phone:
            g.js("setView('sessions')")
        g.js(f"(()=>{{const a={acct};loadUsage=async()=>{{}};S.usage.subscriptions=[a('claude','claude','ann@x.io',.6,1),a('claude:1','claude','work@x.io',.2,.1),a('codex','codex','g@x.io',0,0)];paintUsage()}})()")
        assert g.p.locator(f"{bar} .uslice").count() == 3 and g.p.is_visible(bar)
        text = g.p.locator(bar).inner_text()
        assert text.split() == ["100%", "20%", "0%"]  # each account's limit closest to full
        assert len(set(g.js(f"$$('{bar} .utrack i').map(e=>getComputedStyle(e).backgroundColor)"))) == 3
        g.shot(f"usage-bar-{bar[1:]}")
    wide.p.click("#statusBtn")
    menu = wide.p.locator("#useMenu").inner_text()
    assert all(x in menu for x in ("ann", "work", "ChatGPT", "60%", "100%"))
    wide.shot("usage-menu")
    phone.p.click("#tabUse")
    phone.until("S.view==='usage'")
    assert phone.p.locator("#usage .ugrid .urow").count() == 3
    phone.until("$('#main').scrollWidth<=$('#main').clientWidth")  # once the screen has slid in
    phone.shot("usage-page-phone")


def test_desktop_navigation_keys_and_settings_groups(wide):
    p = wide.p
    assert p.is_visible("#nav") and not p.is_visible("#tabbar") and not p.is_visible(".topbar")
    p.keyboard.press("Escape")
    for v in ("goals", "tasks", "agents", "memory", "settings"):
        if v in ("tasks", "agents", "settings"):
            p.click("#statusBtn")
        p.click(f'.nav-item[data-view="{v}"]')
        wide.until(f"S.view==='{v}'")
    wide.until("$$('.sgrp').length===18")
    p.click('[data-setg="budget"]')
    p.fill("#bGoal", "7")
    p.click('[data-setg="about-you"]')
    p.fill("#oName", "Alex")
    p.click("#saveAll")
    wide.until("S.settings.operator.name==='Alex'")
    assert wide.js("S.settings.budget.goal_usd") == 7  # one Save covers groups you have left
    p.go_back()
    assert wide.at() == ["settings", "budget"] and p.input_value("#bGoal") == "7"
    p.keyboard.press("Escape")
    p.keyboard.press("Control+k")
    p.keyboard.type("memory")
    p.keyboard.press("Enter")
    wide.until("S.view==='memory'")
    p.locator("body").press("?")
    wide.until("topLayer()==='modal'")
    p.keyboard.press("Escape")
    wide.until("!topLayer()")


def test_right_click_menu_and_focus_return(wide):
    wide.p.locator("#sessNav .srow").first.focus()
    wide.p.locator("#sessNav .srow").first.click(button="right")
    wide.until("topLayer()==='ctx'")
    wide.p.keyboard.press("Escape")
    wide.until("!topLayer()&&document.activeElement.matches('#sessNav .srow')")


def test_theme_follows_the_system_until_chosen(wide):
    theme = "document.documentElement.dataset.theme"
    wide.p.emulate_media(color_scheme="dark")
    wide.until(f"{theme}==='dark'")
    wide.p.click("#statusBtn")
    wide.p.click("#theme")
    assert wide.js(theme) == "light" and wide.js("localStorage.desk_theme") == "light"
    wide.p.reload()
    wide.until("S.booted")
    assert wide.js(theme) == "light"
    wide.js("applyTheme('system')")
    assert wide.js(theme) == "dark" and wide.js("localStorage.desk_theme===undefined")


def test_links_from_outside_still_open(browser, desk):
    g = Page(browser, desk[0], "/?title=Look&url=https%3A%2F%2Fexample.com", **PHONE)
    g.until("$('#cmd')&&$('#cmd').value==='Look\\nhttps://example.com'")
    g.ctx.close()
    sid = httpx.get(desk[0] + "/api/tasks").json()["tasks"][0]["id"]
    g = Page(browser, desk[0], f"/#s/{sid}", **PHONE)
    g.p.tap("#tbBack")  # opened cold from a notification: Back still leads somewhere
    assert g.at() == ["sessions", ""]
    g.ctx.close()


def test_setup_page(browser, desk):
    for name, size in (("phone", PHONE), ("desktop", DESKTOP)):
        ctx = browser.new_context(**size)
        p, errors = ctx.new_page(), []
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.goto(desk[0] + "/setup")
        p.wait_for_function("document.querySelector('#vProv').options.length>1")
        assert p.evaluate("document.scrollingElement.scrollWidth<=innerWidth") and not errors
        if SHOTS:
            p.screenshot(path=f"{SHOTS}/{name}-light-setup.png")
        ctx.close()


# ---- the installed app -----------------------------------------------------
class Shell(http.server.BaseHTTPRequestHandler):
    """Only the shell files, with switches for a slow or changed server."""
    delay, css, protocol_version = 0.0, "", "HTTP/1.0"

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/" and Shell.delay:
            time.sleep(Shell.delay)
        name = {"/": "index.html", "/setup": "setup.html", "/favicon.ico": "pwa/icon-192.png"}.get(path)
        f = next((x for x in ([UI / name] if name else [UI / "app" / path[1:], UI / "pwa" / path[1:]]) if x.is_file()), None)
        body = b"" if path == "/ext.js" else f.read_bytes() if f else None
        self.send_response(404 if body is None else 200)
        ext = path.rsplit(".", 1)[-1]
        self.send_header("Content-Type", {"js": "text/javascript", "css": "text/css", "png": "image/png"}.get(ext, "text/html"))
        self.end_headers()
        try:
            self.wfile.write((body or b"") + (Shell.css.encode() if path == "/app.css" else b""))
        except OSError:
            pass

    def log_message(self, *a):
        pass


READY = "navigator.serviceWorker.ready.then(()=>caches.open('desk-shell-v4')).then(c=>c.keys()).then(k=>k.length)"


def test_a_slow_server_opens_the_saved_app_then_updates_it(browser):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Shell)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ctx = browser.new_context()
    try:
        p = ctx.new_page()
        url = f"http://localhost:{srv.server_port}/"
        p.goto(url)
        assert p.evaluate(READY) == 17
        Shell.delay, Shell.css = 4, "\n:root{--marker:new}"
        marker = "getComputedStyle(document.documentElement).getPropertyValue('--marker')"
        t = time.time()
        p.goto(url)
        assert time.time() - t < 3.8 and p.evaluate(marker) == ""  # the saved page with its own files, not a mix
        Shell.delay = 0
        p.wait_for_function(marker + "==='new'", timeout=12000)  # reloads itself into the new version
    finally:
        Shell.delay, Shell.css = 0, ""
        ctx.close()
        srv.shutdown()


def test_installable_and_opens_offline(browser, desk):  # last: it stops the server
    url, proc = desk
    g = Page(browser, url, **PHONE)
    assert g.p.evaluate(READY) == 17
    man = g.cdp.send("Page.getAppManifest")
    assert man["url"].endswith("/manifest.webmanifest") and not man["errors"]
    errs = [e["errorId"] for e in g.cdp.send("Page.getInstallabilityErrors")["installabilityErrors"]]
    assert set(errs) <= {"in-incognito"}, errs  # test contexts are always private windows
    proc.terminate()
    proc.wait(10)
    g.p.reload()
    g.until("S.booted&&document.body.classList.contains('offline')")
    assert g.p.is_visible("#tabbar") and "reach desk" in g.p.inner_text("#page") + g.p.inner_text("#netMsg")
    g.shot("phone-offline")
    g.p.tap("#tbTools")
    assert g.at() == ["library", ""]
    assert g.js("fetch('/api/tasks').then(()=>1,()=>0)") == 0  # API answers are never kept
    g.ctx.close()
