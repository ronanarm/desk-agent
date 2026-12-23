# UI audit

Audited at commit `6516a9e`. Line numbers refer to that commit. No source behaviour was changed.

## 1. Stack

| Item | What is there |
|---|---|
| Frontend | Vanilla JS, HTML, CSS. No framework. `ui/index.html` (2145 lines, 236 kB: CSS 16–650, markup 652–697, JS 699–2142) |
| Extensions | `ui/ext/{backlog,devices,guard,review,takeover}.js`, concatenated and served as `/ext.js` (`server/main.py:1576`). Each injects its own CSS and registers through `hook()` (`ui/index.html:1215`) |
| Other pages | `ui/setup.html` (315 lines, separate CSS and tokens); small server-rendered reply pages (`server/main.py:1530`) |
| Bundler / build | None. Files are served as they are |
| Styling | Inline CSS with custom properties. Layered overrides: base (17–152), "Chat layer" (154–345), app shell (346–432), sessions (433–516), "Claude Code skin" (517–649) |
| State | Global object `S` (`:702`), `V` for voice, `localStorage`; read state synced through the server |
| Rendering | Template strings into `innerHTML`; `patchHTML` / `patchThread` (`:1437`, `:1450`) keep typed text across live updates |
| Router | Hash router: `VIEWS`, `setView`, `fromHash` (`:1412`–`1416`) |
| Live data | `WS /ws/events` (`:777`), `WS /ws/voice` (`:1880`), 30 s polling of health and usage (`:2132`) |
| Server | Python, FastAPI + uvicorn, SQLite (`server/`, `pyproject.toml`) |
| Test tooling | pytest + pytest-asyncio. No JS test runner, no browser tests, no linter or formatter configured |
| Package manager | pip or uv (`install.sh`). No `package.json`, no lockfile |
| Versions | Python >= 3.10 (CI: 3.10, 3.12). Node is not needed to build or run the UI; one test uses it. Local: Node 22.23.5; Docker installs Node 22 for the agent CLIs |

`design/` holds earlier static mockups (15 HTML files). The server does not serve them.

## 2. PWA

**Manifest** (`ui/pwa/manifest.webmanifest`): name "Desk Agent", short name "Desk", `start_url`, `scope` and `id` `/`, `display: standalone`, `orientation: any`, background and theme `#faf9f5`; `share_target` (GET `/` with `title`, `text`, `url`, read at `ui/index.html:2134`); shortcuts "New chat" (`/#s/new`) and "Dashboard" (`/#home`).

**Icons:** 192 and 512 px PNG, each declared `any maskable` in one entry; 180 px apple-touch-icon; SVG favicon generated in `server/main.py:1607` (different colours from the app).

**Service worker** (`ui/pwa/sw.js`, cache `desk-shell-v2`): network-first for `/` only. `/ext.js`, icons, manifest and `/setup` are not cached. No push handler, no background sync. Registered at `ui/index.html:2139`.

**Install prompt:** none (`beforeinstallprompt` is not handled). The only guidance is a sentence under Settings → Connect your tools.

**Offline:** observed with the server stopped. The cached page opens and shows the Inbox with zeros and "Try" examples, as if the account were empty. On a phone there is no visible offline notice (the `#conn` text is inside the closed drawer). No data is cached and nothing is queued; composer drafts survive in `localStorage`.

**Notifications:** in-page `Notification` only when the window is unfocused (`:804`); phone push goes through ntfy (server side). No Web Push, no app badge.

**Updates:** the page reloads itself when `/api/health` reports a new build and nothing is being typed (`:2113`).

**Viewport and safe areas:**
- `width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content` (`:5`).
- `apple-mobile-web-app-capable`, status bar `default`, `theme-color` updated with the theme (`:2082`).
- `fitViewport()` (`:2092`) follows `visualViewport` so the composer stays above the keyboard.
- `env(safe-area-inset-*)` is used on the top bar, drawer menu, footer composer, detail drawer and toast.
- No safe-area padding on: the artifact pane header, modals, command palette, login overlay, voice orb (left/right).
- `ui/setup.html` pads header, content and toast, and links no manifest.
- Inputs are forced to 16 px on touch to stop iOS zoom (`:377`, `:395`).

## 3. Screens and components

All in `ui/index.html` unless noted.

| Screen (route) | Function | Notes |
|---|---|---|
| Inbox (`#home`) | `home` :1453 | Stats, usage charts, Needs you, Backlog, board, briefing, recurring |
| Project (`#p/<path>`) | `projectView` :1053 | Tabs: Sessions, Files, Overview |
| Session (`#s/<id>`, `#s/new`) | `sessionView` :1346 | Chat transcript or autopilot goal thread |
| Goals (`#goals`) | `goalsView` :1518 | Reached from the command palette or URL only |
| Agent runs (`#tasks`) | `tasksView` :1539 | Reached from the command palette or URL only |
| Agents (`#agents`) | `agentsView` :1547 | |
| Memory (`#memory`) | `memoryView` :1567 | |
| Settings (`#settings`) | `settingsView` :1596 | About 8,400 px tall on a 375 px screen |
| Setup (`/setup`) | `ui/setup.html` | Connector wizard |
| Sign-in | `#login` :689, `showLogin` :2103 | Password or token |
| Signed reply (`/reply/…`, `/a/…`) | `server/main.py:1536`–`1571` | Used by phone notifications |

| Component | Where |
|---|---|
| Sidebar / mobile menu, session list | markup :655, `projNav` :880 |
| Mobile top bar, desktop usage strip | :673, `gbarHtml` :1118 |
| Composer, controls, slash menu | `composerBox` :723, `ctlRow` :1228, `wireSlash` :1261 |
| Transcript turn, tool steps, task plan | `turnHtml` :1323, `stepsHtml` :1310, `todoHtml` :1320 |
| Task card, goal card, board card | :811, :821, :1501 |
| Detail drawer (task, goal, live browser) | `drawTask` :1770, `drawGoal` :1808, `watchBrowser` :1800 |
| Artifact viewer pane | `showFile` :954, `vtabs` :950 |
| Command palette, shortcuts list | `palItems` :1907, `showKeys` :1932 |
| Context menu, modals, toast | `ctxMenu` :1936, `showModal` :893, `askText`/`askSure` :1945, `toast` :734 |
| Voice orb and panel | markup :687, JS :1841–1903 |
| Markdown renderer | `md` :747 |
| Extension UI | backlog lanes, Devices settings, guard tag, review bar/diff/best-of, takeover modal (`ui/ext/`) |

## 4. Capabilities (redesign checklist)

**Start and drive work**
- [ ] Start a session from Inbox, project or New session; modes auto / task / goal
- [ ] Pick project (auto, named, none), executor and model, access (Plan, Edit, Full), Autopilot
- [ ] Drafts kept per view; example chips; shared text and links land in the composer
- [ ] Reply, queue while busy, remove a queued message, send now (interrupt), stop
- [ ] Answer questions (free text or option buttons), Approve / Reject, approve a plan and run (edit or full)
- [ ] Slash commands: `/plan /edit /full /model /autopilot /fork /stop /retry /rename /archive /new /help`, plus `/todo /guard /bestof /takeover /phone`
- [ ] Copy reply, fork from a turn, retry, open details; expand tool calls; jump to latest

**Organise**
- [ ] Session list: All / Active filter, collapse project, show more, unread and needs-you state
- [ ] Rename, archive / unarchive, delete, copy link; show archived
- [ ] Add project (new folder, existing folder, create if missing, suggestions), remove, copy path
- [ ] Missing folder: relocate, start fresh, recover from scratch work
- [ ] Browse project files and open them; scratch folders: keep as project, discard
- [ ] Board by status or by space

**Goals, tasks, schedules, backlog**
- [ ] Create goal (objective, criteria, workspace, budget, max tasks)
- [ ] Pause, resume (extend budget), plan next step, cancel, delete, change workspace, follow up
- [ ] Task: cancel, retry, copy report, follow up, event log; filter all / active / completed / failed
- [ ] Watch and control a task's live browser (click, type, "I've logged in")
- [ ] Recurring: add (presets or cron), run now, pause, resume, delete
- [ ] Backlog: add lines, add and start, run, raise priority, done, delete, pause and resume queue

**Review and hand-off**
- [ ] Artifacts: preview HTML, image, video, markdown, code; source toggle, copy, download; resizable pane
- [ ] Worktree: review diff, commit, merge or squash, open PR, discard
- [ ] Best of N: start, compare, review, pick
- [ ] Take over in terminal / iTerm / tmux, hand back, open on phone (QR)
- [ ] Guard mode: auto, strict, off; block notices

**Agents, memory, voice**
- [ ] Agents: list, filter by text, source and age; message a session; add a cloud session
- [ ] Memory: add, pin, edit, delete, search, filter by kind, clean up old, export, preview a prompt
- [ ] Voice: toggle, wake word, push to talk (key or hold orb), type to Jarvis, turn off, autostart
- [ ] Briefing: show "Since you were away", read aloud

**Settings**
- [ ] Executors: enable, test, models per tier, Claude access; add and remove API endpoints
- [ ] Routing order and per-kind pinning; web search provider; budgets and plan limits
- [ ] Name and context, project folders, voice options, updates (check, apply, mode)
- [ ] Briefing time and channels; desktop and ntfy notifications (test)
- [ ] Account (set, change, sign out, turn off); approvals mode
- [ ] MCP client snippets and test; MCP servers (add, sign in, enable, delete); Claude's own servers toggle
- [ ] Devices: tool switches, computer-use access and screenshot, vault logins, passkeys, restore deleted, browser sessions, recordings
- [ ] Theme toggle
- [ ] `/setup`: operator and wake word, Claude login or key, mail, calendar, SSH, search, voice provider, remote access, notifications, checks, finish

**Keyboard and pointer**
- ⌘/Ctrl+K palette; C or N new session; J / K or Alt+↓ / ↑ next or previous; I inbox; `/` focus composer; ? help
- Enter send (newline on touch); Shift+Enter newline; ⌘/Ctrl+Enter send now; ⌘. or Esc stop; Esc also closes menu, modal, drawer, pane
- Slash menu and palette: arrows, Enter, Tab, Esc
- Push to talk: Space, backtick, Right Ctrl, Right Alt, F9 or Caps Lock
- Right-click (or touch long-press where the browser fires `contextmenu`) menus on sessions, projects and cards

**API calls made by the UI**

| Group | Paths |
|---|---|
| Auth | `/api/auth`, `login`, `logout`, `account` |
| Work | `/api/command`; `sessions/{id}/send, stop, queue, transcript`; `tasks/{id}` + `answer, cancel, retry, fork, followup, events, files, frame, browser, browser-info`; `goals` + `{id}/{action}`; `threads/{id}` + `rename, archive`; `seen` |
| Projects | `/api/projects` + `new, suggest, missing, relocate, files, f/…`; `scratch`; `schedules`; `artifact-url` |
| Data | `/api/memory` (+ `preview`, `export`); `agents` (+ `cloud`, `message`) |
| Status | `/api/health`, `usage`, `plan-usage`, `budget`, `briefing`, `update`, `voice`, `notify/test` |
| Config | `/api/settings`, `executors`, `apis`, `mcp`, `mcp/servers`, `mcp-servers`, `setup/*`, `/mcp` |
| Extensions | `backlog`, `devices`, `vault`, `passkeys`, `recordings`, `guard`, `sessions/{id}/review, diff, commit, merge, pr, discard, takeover, handback, phone`, `bestof` |

## 5. Gestures and touch today

There are **no swipe, pull, pinch or edge gestures**. What exists:
- Live re-renders are held while a finger is down and 450 ms after (`:795`–`803`). Keep this behaviour.
- Voice orb press-and-hold (350 ms) to talk (`:1898`).
- Artifact pane resize by dragging its edge (`:960`), desktop only.
- `overscroll-behavior` disables browser pull-to-refresh and chaining (`:41`, `:347`).
- Mobile menu opens with ☰ and closes with ✕ or the scrim. No drag.
- `pointer:coarse` changes Enter behaviour and autofocus (`:713`).
- Long-press menus depend on the platform; iOS Safari does not fire `contextmenu` for them (not tested on a device). Project rows' ＋ button shows on hover only (`:443`).

## 6. Build, test, lint

There is no build step and no lint command.

| Command | Result |
|---|---|
| `uv venv .venv && uv pip install -p .venv -e '.[dev]'` | ok (Python 3.12.16) |
| `.venv/bin/pytest -q` in the desk agent's own shell | **fails**: `65 failed, 139 passed, 3 skipped, 23 errors`. Port 8089 (artifact site) was taken by the running desk |
| Same with `DESK_*` cleared and `DESK_PORT=18188` | `3 failed, 219 passed, 3 skipped`. The 3 tests found real folders under `~/Projects` |
| Same plus an empty `HOME` | **`222 passed, 3 skipped, 1 warning`** |
| `node --check` on `ui/ext/*.js`, `sw.js`; parse of inline scripts | ok |
| `python -m compileall server credentials` | ok |

Command that passes on this machine:

```bash
env -u DESK_PORT -u DESK_HOST -u DESK_PUBLIC_URL -u DESK_MAX_PARALLEL -u DESK_TASK_TIMEOUT_SECS \
  -u DESK_AGENT_MAX_TURNS HOME="$(mktemp -d)" DESK_PORT=18188 .venv/bin/pytest -q
```

The 3 skips need `numpy` (voice extra). The warning is a Starlette deprecation for `httpx` in its test client. Test isolation (`tests/conftest.py`) does not override the port or `HOME`; that is worth fixing separately.

To try the UI with no real agents: `DESK_ENABLE_MOCK=1 DESK_DATA_DIR=data-demo .venv/bin/python -m server serve --port 8099`. An installed `claude` CLI may still be detected, so pick the Mock model.

## 7. Risks and constraints for a rewrite

**Contracts**
- `tests/test_core.py:320` reads `ui/index.html`, slices it from `const esc=` to `/* ---------- live events` and runs `md()` in Node. Moving the renderer breaks it; update the test in the same change and keep the XSS assertions.
- `test_pwa_files` (`:638`) requires the manifest, `share_target.params.text`, `/sw.js`, `/icon-192.png`, `/favicon.ico`.
- **No static file route.** Only listed paths are served (`server/main.py:1593`). New JS or CSS files need a route, `sw.js` caching and the same-origin rules. `Dockerfile` and `package.sh` copy `ui/` whole.
- Extensions use globals (`S`, `api`, `$`, `hook`, `showModal`, `patchHTML`, `homeRefresh`, `SLASHX`) and DOM anchors (`#hext`, `#mcpBox`, `#mbox`, `#dvBox`, `data-*`). ES modules or a framework break them unless an adapter comes first.
- Deep links `#s/<id>`, `#p/<path>`, `#home`, `?title&text&url` and signed reply links are used outside the page (manifest, notifications, QR).
- `localStorage` keys: `desk_token`, `desk_theme`, `desk_drafts`, `desk_board`, `desk_shut`, `desk_sfilt`, `desk_opt`.

**Behaviour that is easy to lose**
- Typed text and focus survive live updates (`:1431`–`1448`); iOS keyboard handling (`:2089`); deferred renders during touch.
- Artifact iframes are sandboxed, with a separate origin when available (`:968`). `md()` escapes before formatting.
- There are no UI tests, so the checklist in section 4 is the only safety net. Add browser smoke tests before moving code.

**Accessibility gaps**
- 30 of 31 visible controls on the mobile Inbox are under 44 px in width or height.
- 40 form fields on Goals, Agents, Memory and Settings have no associated label or `aria-label` (placeholders or adjacent text stand in for them).
- Modals, drawer and palette have no dialog role, focus trap or focus return. The toast has no `aria-live`.
- Only 1 `role="menu"`; tabs and segmented controls have no tab or pressed semantics.
- Cards are clickable `div`s (`taskCard`, `goalCard`), not keyboard reachable.
- Status is often colour only (dots). `--faint` text on `--bg` looks low-contrast (not measured).

**Observed layout issues (375 × 812)**
- The composer's access selector is clipped beside the send button.
- "Try" example chips and the board run off the right edge; session header tags are cut off.
- Inbox spends the first screen on four stat tiles.

Not checked: desktop layout visually, a real iOS or Android device, standalone install, voice.

## 8. Design directions

All three keep every item in section 4, the current server API, no build step, and light and dark themes. Common to all: self-hosted files split from `index.html` (with routes), 44 px touch targets, a visible offline and reconnect state, a fully cached shell, safe areas everywhere, `prefers-reduced-motion`, and a non-gesture equivalent for every gesture.

### A. "Stack": phone-native tabs

- **Layout:** one column on phones; list + detail (+ artifact) on desktop.
- **Navigation:** bottom tab bar Inbox / Sessions / New / Library (Memory, Agents, Goals, Runs) / Settings. Sessions push full screen; details and pickers are bottom sheets.
- **Visual:** quiet neutral surfaces, one accent, hairlines instead of cards, system font, grouped settings pages.
- **Gestures:** edge swipe back; swipe row right to mark read, left to archive (delete behind a confirm); pull to refresh; drag sheets to close; long-press for the context menu; swipe between Sessions / Files / Overview.
- **Trade-off:** most familiar on a phone. Largest layout change; tabs take vertical space under the composer.

### B. "Deck": swipe between sessions

- **Layout:** the session is the whole screen; live sessions sit side by side.
- **Navigation:** horizontal pager; top title opens a switcher grid; palette for everything else.
- **Visual:** editorial, large type, almost no chrome.
- **Gestures:** swipe between sessions, pinch or swipe up for the overview, flick to dismiss.
- **Trade-off:** fast for juggling a few agents. Poor for long lists and settings; horizontal swipes fight code blocks, tables and the diff view; hardest to discover.

### C. "Console": command-first minimal

- **Layout:** keep the current sidebar/drawer structure; flatten it; composer always docked.
- **Navigation:** drawer plus a search-and-command sheet; no tab bar.
- **Visual:** dense, monospace accents, flat rows.
- **Gestures:** edge drag for the drawer, swipe down for the command sheet, swipe rows, long-press.
- **Trade-off:** smallest and safest change. Feels like a good website more than a native app.

### Recommendation: A, taking the command sheet from C

A gives the closest to native behaviour and maps cleanly onto the existing views and hash routes. It also fixes real problems: Goals and Runs are hidden, Settings is one very long page, and primary actions sit at the top of the screen.

Suggested order, each step shippable:
1. Browser smoke tests for the section 4 flows; fix test isolation.
2. Split CSS and JS into served files with one set of tokens; keep globals so extensions work; extend `sw.js`.
3. New shell: tab bar, navigation stack, sheets, safe areas, offline state.
4. Gestures in one small module on Pointer Events, with view transitions; disabled over horizontally scrolling content and text fields.
5. Restyle screens one at a time, then `setup.html` with the same tokens.

Constraint to decide early: iOS Safari owns the screen edge in the browser, so edge-swipe back is only dependable in the installed (standalone) app.
