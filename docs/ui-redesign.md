# UI redesign

The web UI and installed app follow direction A ("Stack") from [ui-audit.md](ui-audit.md), with the command
sheet from C. The API, data contracts, routes and agent/MCP tools are unchanged. The only server edit is in
`server/main.py`: it serves six new static files and a redrawn favicon.

![Inbox, light](screenshots/phone-light-inbox.png)

## Design decisions

| Decision | Why |
|---|---|
| Phones (800 px and below) get a title bar and bottom tabs: Inbox, Sessions, New, Library, Settings | Primary actions sit under the thumb. The ☰ drawer is gone |
| Sessions, projects and Library screens open full screen with Back | Goals and Agent runs were reachable only by palette or URL. They are now in Library and in the desktop sidebar |
| Desktop keeps the sidebar | It already suited wide screens, with sessions always in view |
| Details, menus, dialogs and the palette are bottom sheets on phones, panels on desktop | One pattern to learn, closed the same way everywhere |
| Settings is 17 groups instead of one page of about 8,400 px, with one Save | Edits in a group you left are still saved |
| Colour carries meaning: green = desk and actions, brass = needs you, red = failed, finished = neutral | Status also has a shape or a word, so it never depends on colour alone |
| The mark is a desk lamp that lights when desk is working | A small identity that also says something. It is the app icon too |
| One stylesheet with tokens replaces five layers of overrides | `ui/app/tokens.css` holds every colour, in light and dark, and `/setup` uses it too |
| System fonts, no framework, no build step, no outside requests | Fast first paint, and nothing new to install |

**Speed.** Only transcript turns that changed are redrawn. Movement uses `transform` and `opacity`. Updates still
wait while a finger is down.

**Files.** `ui/app/` holds `tokens.css`, `app.css`, `gestures.js` (gesture rules and touch engine) and `shell.js`
(tabs, Back, sheets, theme, offline, install). The application code stays in `ui/index.html`, because extensions
and a test depend on its globals and layout. A new shell file must be listed in `APP` (`server/main.py`) and in
`SHELL` (`ui/pwa/sw.js`); a test checks this.

## Gestures and their alternatives

| Gesture | Does | Without the gesture | Keyboard |
|---|---|---|---|
| Swipe left or right on a tab screen | Next or previous tab | Tap a tab | `1`–`4` |
| Swipe left or right in a project | Sessions, Files, Overview | Tap the segment | Tab, Enter |
| Swipe a session left | Archive or unarchive, with Undo | Long-press menu, or ⋯ in the session | `⇧F10`, or `/archive` |
| Swipe a session right | Mark as read | Long-press menu, or open it | `⇧F10` |
| Press and hold a session, project or card | Its actions | ⋯ in the session | `⇧F10` or right-click |
| Swipe from the left edge | Back | Back arrow, system Back | `[` |
| Pull down at the top | Refresh | Refresh under Library | `R` |
| Drag a sheet down | Close (a question counts as cancel) | ✕, or tap outside | `Esc` |
| Swipe the details panel right (tablet) | Close | ✕ | `Esc` |

- Deleting is never a swipe; it is in the menu, behind a confirmation.
- Swipes are ignored on text fields, video, the live browser and anything that scrolls sideways.
- With `prefers-reduced-motion`, gestures still work but nothing slides.
- The list is in the app: Library → Shortcuts and gestures, or `?`.

## Installed app

- **Manifest:** standalone, separate normal and maskable icons (192 and 512), theme colour, shortcuts, share target.
- **Service worker:** stores the 14 shell files as one set, so a page never mixes versions. It asks the network
  first and falls back to the saved set after 2.5 seconds. API responses are never stored.
- **Updates:** old caches are deleted, and an open page reloads once nothing is being typed.
- **Offline:** the app opens and says desk can't be reached, instead of showing an empty account. It reconnects by itself.
- **Install:** Library → Install desk opens the browser's prompt, or explains the steps on iOS.

## Capability parity

Every item in section 4 of the audit is preserved. Two kinds of evidence:

- **Used**: a browser test operates it.
- **Compared**: the code behind it was compared with the old page and its screen was opened, but the action itself was
  not run. All 83 API paths and their methods, the functions, slash commands, `localStorage` keys and `data-` hooks
  are still present. The five extension files are unchanged.

A row marked "Used" lists what was operated; everything else in the row is "Compared".

### Start and drive work
- [x] Start a session from Inbox, project or New; auto, task, goal. *Used: Inbox, project, goal*
- [x] Pick project, executor, model, access, Autopilot. *Used: model, Plan access*
- [x] Drafts per view, example chips, shared text and links. *Used: shared text and links*
- [x] Reply, queue, remove from queue, send now, stop. *Compared*
- [x] Answer questions, Approve / Reject, approve a plan. *Used: approve a plan*
- [x] All slash commands. *Used: `/plan`, `/rename`; the menu lists the extension commands*
- [x] Copy, fork, retry, details, expand tool calls, jump to latest. *Used: fork, details*

### Organise
- [x] All / Active, collapse, show more, unread and needs-you. *Used: unread*
- [x] Rename, archive / unarchive, delete, copy link, show archived. *Used: rename, archive, undo*
- [x] Add a project (new, existing, create, suggestions), remove, copy path. *Used: new*
- [x] Missing folder: relocate, start fresh, recover. *Compared*
- [x] Browse and open files; keep or discard scratch folders. *Used: browse and open*
- [x] Board by status or by space. *Compared*

### Goals, tasks, schedules, backlog
- [x] Create a goal with criteria, workspace, budget, max tasks. *Used: create*
- [x] Pause, resume, plan next step, cancel, delete, change workspace, follow up. *Used: delete*
- [x] Task: cancel, retry, copy report, follow up, event log; filters. *Used: details, filters*
- [x] Watch and control a live browser. *Compared*
- [x] Recurring: add, run now, pause, resume, delete. *Used: add, pause, delete*
- [x] Backlog: add, start, priority, done, delete, pause and resume queue. *Used: all but the queue switch*

### Review and hand-off
- [x] Artifacts: preview, source, copy, download, resize. *Used: markdown preview*
- [x] Worktree: diff, commit, merge or squash, open PR, discard. *Compared*
- [x] Best of N. *Compared*
- [x] Take over, hand back, open on phone. *Used: opening the dialog*
- [x] Guard mode and block notices. *Used: the menu entry*

### Agents, memory, voice
- [x] Agents: list, filter, message, add a cloud session. *Compared*
- [x] Memory: add, pin, edit, delete, search, filter, clean up, export, preview. *Used: add, pin, edit, search, delete*
- [x] Voice: toggle, wake word, push to talk, type, autostart. *Compared*
- [x] Briefing: show and read aloud. *Used: show*

### Settings
- [x] Executors, routing, web search, budgets. *Used: budget*
- [x] Name and context, folders, voice, updates, briefing, notifications. *Used: name*
- [x] Account and approvals mode. *Compared*
- [x] MCP snippets and test, MCP servers, Claude's own servers. *Compared*
- [x] Devices: switches, computer use, logins, passkeys, browser sessions, recordings. *Compared*
- [x] Theme. *Used*
- [x] `/setup`: all sections. *Used: loads at both sizes; no section was submitted*

### Keyboard and pointer
- [x] Every existing shortcut. *Used: `⌘K`, `?`, `Esc`, right-click.* New: `1`–`4`, `[`, `R`

## Behaviour that changed

- Moving between screens now adds browser history, so Back returns to the previous screen. Before, it left the app.
- Theme has a System option, so you can return to following the device after picking light or dark.
- `/setup` had a "Skin" button (minimal or paper). It is now the same light/dark choice as the app.
- Inbox shows "Needs you" before the statistics.
- Archiving offers Undo.

## The native layout (design/sidebar.html)
This replaces the tab bar and the project tree described above.

- **Sidebar** (`ui/app/sidebar.js`): sessions waiting on you are cards you answer in place, then Pinned, Working and by day. Projects are spaces in a dock (keys 1–9). The bottom line shows the Claude week and opens the tools menu. `⌘\` hides it.
- **Phone:** that list is the home screen. Everything else is pushed on top of it; swiping the list changes space.
- **Workbench** (`ui/app/workbench.js`, `⌘I`): Files, Browser, Screen, Changes, Steps and Hand off beside the conversation.
- **Look:** one glass material (`--desk`, `--glass`, `--card`, `--frost` in `tokens.css`): sidebar, conversation and Workbench float as frosted panes over a gradient tinted by the current space. `prefers-reduced-transparency` makes them solid.
- **Chat:** the header is the title, one status line, Workbench and ⋯ (Fork, Take over and Guard mode are in the menu). The message box floats over the thread with model, access, Voice and Commands along its bottom edge; on a new chat it starts mid-window and glides down when you send.
- **Motion:** layout changes animate (views, Workbench open, close, tabs and full width, menus, sidebar). `prefers-reduced-motion` turns it off.
- **Views** (`ui/app/views.js`): Backlog, Schedules, Usage, Logins and Recordings have their own pages. The Inbox is now Today, and Library is All tools.
- **Server:** `POST /api/threads/{id}/pin`, and `POST /api/devices/computer/input` for Take control on the Screen tab (click, type, key and scroll only).
- Screen take control and the workbench browser do not pause the agent.

## Checks

Run on 23 December 2026, Python 3.12, Chromium.

| Check | Result |
|---|---|
| Existing suite, own port and `HOME` | 222 passed, 3 skipped, the same as before the change |
| `tests/test_ui.py` (new: gesture rules, shell files, manifest, contrast) | 7 passed |
| `tests/test_ui_browser.py` (new: 390×844 and 1440×900) | 24 passed |
| `node --check`, `python -m compileall server credentials` | no errors |

There is no build step. The browser tests open every main screen at both sizes in light and dark and fail on a
console error, sideways overflow or an unnamed control. On the phone they also fail on a main-screen control under
44 px. Text contrast is at least 4.5:1. The 3 skips need `numpy`, as before.

Chromium reports a valid manifest and no installability problem except `in-incognito`, which every test window has.
The offline test stops the server and reloads the app.

```bash
.venv/bin/pip install playwright && .venv/bin/playwright install chromium
DESK_PORT=18188 HOME="$(mktemp -d)" PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright" .venv/bin/pytest -q
DESK_UI_SHOTS=docs/screenshots .venv/bin/pytest -q tests/test_ui_browser.py   # also saves the screenshots
```

Screenshots are in [screenshots/](screenshots/) and show made-up demo data.

| Swipe a session | Press and hold | Offline | Desktop, dark |
|---|---|---|---|
| ![](screenshots/gesture-swipe-read.png) | ![](screenshots/gesture-long-press.png) | ![](screenshots/phone-offline.png) | ![](screenshots/desktop-dark-inbox.png) |

## Caveats

- Not tried on a real iPhone or Android phone, or as an app installed on one. Touch was simulated in Chromium.
  Smoothness was not measured.
- Safari and Firefox were not tested.
- In Safari's normal tabs iOS keeps the left edge for itself, so edge swipe is only dependable in the installed app.
- Voice, real agents and the live browser were not run; the tests use the mock executor.
- CI does not install a browser, so `tests/test_ui_browser.py` is skipped there.
