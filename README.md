# Desk Agent

A self-hosted agent you run on your own machine. Ask it questions, hand it tasks, or give it
goals that take hours or days. It researches, delegates each piece to the right model, reads
the reports that come back, and keeps going, overnight if it has to. It uses the Claude Code
and Codex logins you already have, so nothing needs an API key.

```
┌──────────── you ────────────┐
│ web app · CLI · "Hey Jarvis"│
└──────────────┬──────────────┘
               ▼
        ┌─────────────┐   cheap planner (Haiku-class), sees summaries + notes only
        │  Director   │── goals: plan → delegate → review → repeat, with budgets
        └──────┬──────┘
               ▼
        ┌─────────────┐   picks executor by task kind + your preference,
        │   Router    │── and the model by tier: fast / standard / deep
        └──────┬──────┘
   ┌───────────┼───────────┬────────────┬─────────────┬───────────────┐
   ▼           ▼           ▼            ▼             ▼               ▼
Claude Code  Codex       Gemini CLI   Antigravity   OpenAI-compatible  Browser worker
haiku/sonnet (ChatGPT    (Google)     (desktop app  APIs: OpenAI,      (Playwright, your
/opus        login)                   hand-off)     Anthropic, Gemini, logged-in profile)
                                                    OpenRouter, Ollama
               └─────── memory (SQLite FTS5) · web search · reports ───────┘
```

## Features

- **One input box.** Type a question, a task, or a goal. *Auto* works out which one you meant
  (or pick it yourself) and also picks the kind of work: **ask**, **research** (web search with
  cited sources), **code** (an agent working in a folder) or **web** (it drives a real browser).
- **Sessions you drive like a terminal agent.** The sidebar lists every project and its sessions with live
  status (working, needs you, unread). Each session streams every tool call and result as it happens, and you
  pick the model and access (Plan / Edit / Full) per message. Queue messages while it works, interrupt with
  ⌘↵, stop with Esc, fork a conversation, approve plans in one click, `/` commands and ⌘K to jump anywhere.
  Code sessions in a git project get their own worktree and branch. See [USAGE.md](USAGE.md).
- **Hand off from anywhere.** `desk-agent ask`, an MCP server for Claude Code / Desktop, an
  installable phone app that accepts shared text and links, and ntfy pushes with Approve / Reject /
  Reply buttons. See [integrations/](integrations/README.md).
- **Autonomous by default.** A goal is your go-ahead for every step it needs: nothing waits for
  permission. When a goal's task asks a question, the director answers it from the goal, and before
  marking a goal blocked it takes a second look for a way forward. Only input it can't supply (a
  login, a 2FA code, a fact only you know) reaches you. Cron-style schedules run the same way;
  Settings → Approvals can bring back an OK for risky steps (send, publish, deploy, delete, pay).
- **Model routing that saves tokens.** Every task gets a tier: `fast` → Haiku, `standard` →
  Sonnet, `deep` → Opus, or the equivalent on whichever executor runs it. Planning and browser
  steps use the cheapest option that will do. You can override the executor or tier on any task,
  or pin a kind to an executor ("always use Codex for code").
- **Long-horizon goals.** A director model plans in short steps, runs up to N tasks in
  parallel, reads their summaries, updates its notes and decides the next step. It can wait and
  check back later (monitoring), stop to ask you something, and finishes with a report. Each
  goal has a dollar budget and a task cap. Goals survive restarts, so they keep running overnight.
- **Every agent session, desktop and cloud, in one place.** The Agents view lists your Claude
  Code, Codex (CLI and ChatGPT desktop) and Antigravity sessions on this machine. You can send a
  message to any of them and it continues in its own CLI. Add Claude Code on the web sessions by
  ID or URL and message them the same way. Starting a new cloud session can only be done from
  claude.ai/code or with `claude --cloud`.
- **Memory.** Facts you add, the outcome of every task, and lessons goals learn are stored in
  SQLite FTS5. Each task gets only the few most relevant items plus anything you pinned. The
  Memory view lets you filter by kind, edit, pin, clean up old items, export, and preview exactly
  what a given prompt would be sent with.
- **Spend caps that understand subscriptions.** A daily cap on real API spend, plus an optional
  cap on the list-price value of plan usage (Claude plan, Codex…) so overnight goals can't burn
  your plan's limits. At a cap work moves to the other class, or pauses with a notification. An
  executor that hits a rate limit sits out for ~30 minutes while the next one takes over.
- **Morning briefing.** What finished overnight, what needs you and today's calendar, at a set
  time as a push and spoken, on the home page, or by saying "good morning". No model call.
- **Human in the loop.** Executors can stop and ask you a question. You answer in the app, in
  the CLI or by voice, and the same session picks up where it left off. Claude Code runs unattended
  behind the *guard*, which blocks a few dangerous actions (`sudo`, `rm -rf` outside the working
  folder, force-push, `curl | sh`, …; see `docs/guard.md`). The browser worker asks
  before it buys, sends or submits anything that can't be undone, and you can take over its
  browser live, for example to log in.
- **Browser, computer use and a shared login vault.** Agents with full Claude Code access get three desk MCP
  tools: `browser`, a shared headless Chromium whose profile keeps logins, signs in from the vault (2FA codes
  included) without the model seeing secrets, uses and saves passkeys, and records video; `computer`, screenshots
  plus mouse and keyboard on this machine in the usual computer-use action set; and `vault`. Web tasks record
  themselves. Manage logins, passkeys, live browser sessions and recordings in Settings → Devices. On macOS, grant
  the app that runs desk Screen Recording and Accessibility (the panel's *Request access* button asks); on Linux,
  run desk on an X display (Xvfb works) with `xdotool` and `ffmpeg`.
- **Web search.** Bundled SearXNG (Docker), Brave or Tavily keys, or DuckDuckGo as a
  best-effort fallback. Claude and Codex research tasks also use their own built-in search.
- **Hands-free voice.** Click 🎙 Jarvis, then say *"Hey Jarvis, research the best NAS for a home lab
  and report back"*. The wake word (openWakeWord), speech recognition (faster-whisper) and the voice
  (Kokoro, a British butler by default) all run on your machine. Only the transcribed request goes to
  your cheapest executor, which answers on the spot or delegates and tells you when the work is done.
  Ask "what's running?", answer a waiting question out loud, or say "Hey Jarvis" to interrupt.
- **Notifications.** Desktop notifications, plus [ntfy](https://ntfy.sh) pushes to your phone
  when a goal finishes or needs you.
- **Light on tokens.** Executors return a short summary for planners and a full report for you.
  The director never sees transcripts. Tool-free calls swap Claude Code's system prompt for a
  short one, so a planning step costs about 1k tokens instead of 15k.

## Quick start

```bash
git clone https://github.com/<you>/desk-agent && cd desk-agent
./install.sh            # venv + browser + a check of which executors are installed
.venv/bin/desk-agent serve --open
```

To keep it running in the background (launchd on macOS, a systemd user unit on Linux), which you
need for overnight goals:

```bash
./install.sh --service
```

Or run it with Docker (the app plus a private SearXNG instance):

```bash
./install.sh --docker
```

### Executors

At least one is needed. The app finds them automatically. Settings → Executors shows their
status and has a **Test** button for each.

| executor | install | auth | used for |
|---|---|---|---|
| Claude Code | `npm i -g @anthropic-ai/claude-code` | `claude` (subscription) or `ANTHROPIC_API_KEY` | everything; default |
| Codex | `npm i -g @openai/codex`, **or** the ChatGPT desktop app (bundled CLI is detected) | `codex login` | everything |
| Gemini CLI | `npm i -g @google/gemini-cli` | `gemini` | everything |
| Antigravity | Google Antigravity app | app must be open; `ANTIGRAVITY_LS_ADDRESS` | hand-off of tasks into the app (experimental) |
| API endpoints | Settings → Add an API endpoint | API key | ask, research, planning |
| Browser | `playwright install chromium` (done by the installer) | your saved logins in `browser_profile/` | web tasks |

**Several accounts.** Settings → AI accounts signs in to any number of Claude and ChatGPT accounts, from your phone
too: open the link, approve, done. Each account keeps its own login in `data/accounts/`, and the message
box has two menus: the account, then its models. *Auto* only uses the main accounts (the ones `claude` and `codex` use in a terminal);
added ones do the work you send them, or a kind you pin to them under Routing preference. Claude accounts share your
CLAUDE.md, skills, plugins and transcripts, so a chat can switch between them and keep its context. Switching between
Claude and ChatGPT passes the recent conversation along. The weekly-limit settings under Budget follow the main Claude account.

**Chat titles.** The cheapest model names each chat from its first message, in batches. The space menu (or Settings →
Appearance → Chat list) adds a line under each title saying what the chat is working on; that costs one more small
call when a turn starts and ends. A chat you rename keeps your name.

**Models.** Desk asks Claude Code, Codex and API endpoints which models your account has (no tokens used), every
six hours and when you press *Refresh models*, so new ones show up by themselves.

### CLI

```bash
desk-agent ask "Summarise the top Hacker News story right now" --kind research
desk-agent ask "Add a --json flag to ./cli.py" --kind code      # answers its questions inline
desk-agent goal "Get the test suite in ~/code/api to 100% passing" --budget 3
desk-agent doctor                                               # check this machine
desk-agent brief                                                # the morning briefing
desk-agent ask - < notes.txt                                    # or --clip to append the clipboard
desk-agent mcp                                                  # MCP server on stdio (for Claude Code / Desktop)
desk-agent update                                               # pull the latest version (--check to only look)
```

## Using it

| you type | what happens |
|---|---|
| "What's the difference between TCP and UDP?" | **ask** on the fast tier. About 3 s and under 1k tokens on Haiku |
| "Research the best self-hosted vector databases, with sources" | **research** on the standard tier, with web search and a cited report |
| "Fix the failing tests" (set the working folder under Options) | **code**: an agent edits and tests in that folder |
| "Log in to my utility portal and download the latest bill" | **web**: the browser worker, which asks you to take over for logins |
| "Keep an eye on the Python 3.15 release and summarise changes when it lands" | **goal**: the director plans, waits and checks back on a schedule |

**Where work lives.** New projects get a git-tracked folder under `~/Projects` (Settings → Projects,
or `DESK_PROJECTS_ROOT`): use **Create folder** in *New project*. A goal that starts writing code without a
project gets one there too, so its tasks build on the same files. Tasks without a project work in a
scratch folder of their own under `workdirs/`. Empty ones are removed after 3 days. Ones with work in them
(files, commits, an agent's clone) are never deleted automatically: Settings → Projects lists them with
**Keep as project** and **Discard**. A project whose folder went missing offers to recover matching
scratch work, point it at the right folder, or start a fresh one.

Questions about desk itself ("how is the arcasia speedup going?") work from any chat: every task
you start gets a live summary of your goals, tasks and projects, with full detail on whatever the
question names (typos included). With full access, Claude Code also gets desk's MCP tools
(read-only) and your project folders, and searches the web instead of saying it can't check.

Follow-ups ("and for Postgres?") resume the same executor session, so earlier context isn't
paid for twice.

## Configuration

Most settings are in the app. `.env` holds settings for how the server itself runs (see
`.env.example`):

| var | default | |
|---|---|---|
| `DESK_HOST` / `DESK_PORT` | `127.0.0.1` / `8088` | any non-loopback host requires a token |
| `DESK_TOKEN` | auto-generated in `data/token` when exposed | bearer token for the API and UI |
| `DESK_PUBLIC_URL` | — | the URL behind your proxy; requires the token |
| `DESK_DOMAIN` | `localhost` | domain for the Caddy `edge` profile |
| `DESK_MAX_PARALLEL` | `0` | concurrent executor runs (0 = no limit) |
| `DESK_TASK_TIMEOUT_SECS` | `2700` | per-task wall clock |
| `DESK_AGENT_MAX_TURNS` | `60` | agent turn cap per run |
| `CLAUDE_CLI_PATH`, `CODEX_CLI_PATH`, … | auto-detected | point at a specific binary |
| `STT_MODEL` | `base.en` | faster-whisper model for voice |
| `STT_BASE_URL`, `TTS_BASE_URL` | local | offload voice to OpenAI-compatible servers |

Data lives in `data/` (SQLite `desk.db`, `config.json`, the encrypted vault `vault.enc` +
`vault.key`, and reports). Secrets (API keys, mail and calendar passwords) are kept only in the
vault, never in `config.json` or the task database.

## Security

- Binds to `127.0.0.1` by default. If you bind it anywhere else, or set `DESK_PUBLIC_URL`, a token
  is required (`data/token`). See *Remote access* below.
- Code tasks run with your user's permissions in their working folder, or in a scratch folder
  under `workdirs/` if you don't set one. Claude Code runs behind the guard, a PreToolUse hook that
  blocks destructive commands (`docs/guard.md`). Codex runs in its `workspace-write` sandbox.
- Tasks can also write to your project folders, your home folder and `/tmp`. If you turned on Claude Code's own
  sandbox, desk adds those to it (`--add-dir`, `sandbox.filesystem.allowWrite`) without removing
  anything you set. Codex code tasks get them as writable roots, with network access for installs.
- The browser profile keeps your logins. Treat `browser_profile/` and `data/` like a password
  manager.

## Remote access

To have an agent do all of this for you (Proxmox CT, Caddy or another proxy, Cloudflare DDNS, Tailscale or a
tunnel), point it at [DEPLOY.md](DEPLOY.md).

Open `/setup` → **Remote access**, enter the URL you'll reach it at (e.g. `https://desk.example.com`)
and it turns the token on and gives you a ready Caddyfile. Caddy handles HTTPS and websockets; the
app's token is the login, so Caddy needs no extra auth (a `basic_auth` block also works). HTTPS also
lets the browser use the microphone away from the machine.

- Caddy on the same host: `reverse_proxy 127.0.0.1:8088` (the block is shown in setup).
- Docker: set `DESK_DOMAIN=desk.example.com` in `.env`, point its DNS here, then
  `docker compose --profile edge up -d` (`edge/Caddyfile` reads `DESK_DOMAIN`).
- Open the URL, paste the token once. `DESK_PUBLIC_URL` does the same from the environment.

## Updates

Git checkouts fast-forward from origin and reinstall dependencies; other installs follow GitHub
releases. Settings → Updates shows what's new and can update and restart in one click, or set it to
install automatically when nothing is running. Docker: `docker compose pull && docker compose up -d`.

## Voice

The installer sets it up (skip with `--no-voice`). Click **🎙 Jarvis** in the sidebar (on a phone: Library → Jarvis) and allow the
microphone, then:

| say | what happens |
|---|---|
| "Hey Jarvis, what's the capital of Australia?" | answered straight away, spoken back in about 3 s |
| "…and New Zealand?" | follow-ups need no wake word for a few seconds after each reply |
| "Hey Jarvis, look up who won the last F1 championship" | a research task; Jarvis tells you when it's done |
| "Hey Jarvis, what's running?" | a status read-out of tasks and goals |
| "Hey Jarvis, tell it to use the staging database" | answers a task or goal that is waiting on you |
| "Hey Jarvis, every morning summarise AI news for me" | starts a recurring goal |

**Push-to-talk:** hold Space (or the key you pick in Settings → Voice; Right Ctrl, F9 and others are
available) or press and hold the orb, speak, release. Turn off the wake word and the microphone
only streams while you hold the key. Click the orb to talk without the wake word, or type to Jarvis in its panel. Voice, speed, wake
sensitivity, how it addresses you and whether it announces finished work are in Settings → Voice.

Under the hood: the browser streams 16 kHz audio over `/ws/voice`. The server runs openWakeWord
("hey jarvis") and Silero VAD on it, transcribes with faster-whisper (`STT_MODEL`, default
`base.en`), makes one tool-free call that either answers or delegates, and streams Kokoro speech
back. About 120 MB of models download into `data/models/` the first time. To offload speech, set
`STT_BASE_URL` to any OpenAI-compatible server.

**Voice (TTS) providers** are chosen in `/setup` → Voice, which saves and plays a sample:

| Provider | Notes |
|---|---|
| Kokoro | Local default, no key |
| Cloned voice | Put a 10-second `voices/reference.wav`, run `docker compose --profile voice up -d` (Pocket TTS) |
| Edge voices | Free Microsoft neural voices, no key, needs internet (`en-GB-RyanNeural`) |
| OpenAI | `gpt-4o-mini-tts`, needs an API key |
| Custom | Any OpenAI-compatible `/audio/speech` server: self-hosted Qwen3-TTS, Kokoro-FastAPI, openedai-speech |
| Browser | Built-in speech synthesis, zero install |

`TTS_BASE_URL` still works as an override when the provider is Automatic. If a provider fails, the browser speaks instead.

## API

All routes are JSON under `/api`. Live updates are on `WS /ws/events`.

| | |
|---|---|
| `POST /api/command` `{text, mode, kind, tier, provider, cwd}` | the one input box |
| `GET/POST /api/tasks`, `GET /api/tasks/{id}` | tasks (`result` holds the full report) |
| `POST /api/tasks/{id}/answer · cancel · retry · followup` | |
| `GET/POST /api/goals`, `GET/PATCH/DELETE /api/goals/{id}` | goals (+ tasks, timeline) |
| `POST /api/goals/{id}/answer · pause · resume · cancel · step` | |
| `GET/POST/PATCH/DELETE /api/memory` | memory (`?q=` search, `?kind=`); `/preview?q=`, `/export` |
| `GET/POST /api/schedules`, `PATCH/DELETE /api/schedules/{id}`, `POST …/run` | recurring tasks (`cron`: 5 fields or `hourly/daily/weekdays/weekly`; with both day-of-month and weekday set, either one fires, as in cron) |
| `POST /mcp` | MCP over HTTP (JSON-RPC): `delegate`, `status`, `needs_you`, `answer`, `follow_up`, `cancel`, `recent` |
| `GET /api/mcp` | Connection details for MCP clients (URL, tools; `?reveal=true` adds the token) |
| `POST /a/task/{id}/approve\|reject?sig=` · `GET/POST /reply/{task\|goal}/{id}?sig=` | signed links used by phone notifications (no token; expire in 3 days) |
| `GET /api/budget`, `GET /api/briefing`, `POST /api/briefing/send` | spend by billing class and rate-limit state; the morning briefing |
| `GET /api/update`, `POST /api/update/apply` | check for and install updates |
| `GET /api/agents`, `POST /api/agents/{source}/{id}/message` | agent sessions (local + registered cloud) |
| `POST /api/agents/cloud` `{session, label}`, `DELETE /api/agents/cloud/{id}` | register Claude Code cloud sessions |
| `GET /api/executors`, `POST /api/executors/{name}/test` | executor status |
| `GET/PUT /api/settings`, `POST/DELETE /api/apis` | routing, budget, endpoints |
| `GET /api/voice`, `WS /ws/voice` | voice status; 16 kHz PCM16 in, 24 kHz PCM16 + JSON events out |
| `GET /api/search?q=` · `GET /api/health` | |

## Development

```bash
.venv/bin/pytest -q          # offline: uses the built-in mock executor
DESK_ENABLE_MOCK=1 .venv/bin/desk-agent serve   # try the UI with no executors
```

The code is small on purpose. `server/providers/` holds one file per executor,
`server/orchestrator.py` runs tasks, `server/director.py` runs goals, and `ui/index.html` is
the whole frontend, with no build step.

## License

MIT
