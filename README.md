# Desk Agent

Private, token-light, voice-enabled desk agent split across two hosts:

| host | role |
|---|---|
| **CT 112 `claude-sandbox`** @ 192.168.50.191 | FastAPI + WebSocket server, Pipecat voice pipeline, orchestrator, Claude Agent SDK coding worker, Playwright web worker, secret broker |
| **VM 111 `inference`** @ 192.168.50.168 (RTX 2080 SUPER) | Speaches (faster-whisper STT, :8001) + Kokoro-FastAPI (TTS, :8880) + Ollama (router LLM, :11434) |

Dashboard: **https://desk.ronanarmstrong.com** (Caddy basic auth on CT 102; password in
`/root/.desk-agent-https-pw` on CT 101). The plain `http://192.168.50.191:8088` still serves
the dashboard, but browsers make `navigator.mediaDevices` undefined on an insecure origin —
the microphone only works over HTTPS/localhost, which is why the edge proxy exists.

## Token discipline

* The voice router LLM only ever receives the last `MAX_CONTEXT_TURNS` (default 10) turns of
  conversation plus compact JSON tool results. `ContextWindowLimiter` trims the context on
  every turn.
* Workers return a short summary string; raw CLI output, HTML, screenshots and full agent
  transcripts never leave the worker process.
* Playwright pages are described to the model only as a trimmed ARIA snapshot
  (`aria_snapshot`, ≤110 nodes / 6000 chars) — no screenshots, no HTML.
* Tasks, states and summaries live in SQLite (`data/tasks.db`, aiosqlite, WAL).

## Voice

Two TTS modes (`TTS_MODE`):

* **kokoro** — stock Kokoro voices (`TTS_VOICE=bm_george` is the British butler tenor).
* **clone** — Kyutai Pocket TTS (100M, **CPU-only, zero VRAM**) at `:8882`,
  `/srv/audio-pocket`, cloning `/srv/audio-clone/voices/reference.wav` (6-20s mono, silence
  trimmed). RTF ~0.34 on 6 threads (2.2s for a 6.5s line), so the whole GPU stays with
  Whisper + the 7B router. Its clonable weights are gated on HF — the token lives in
  `/srv/audio-pocket/.env` (0600). Same `on_text` hook, so replies stay readable on the
  dashboard.

Measured alternatives that were rejected and deleted: Qwen3-TTS 0.6B (RTF 1.55 — 7-8s per
sentence on a 2080 without flash-attn), Chatterbox-Turbo (RTF 0.29 but 4.7GB VRAM, which
OOM-killed Whisper alongside the 7B router, and the project is retired), XTTS-v2 (superseded
by the above). Kokoro is kept stopped as a 0.3s, no-clone fallback (`TTS_MODE=kokoro`).

The voice router's persona is fixed by `SYSTEM_PROMPT` in `server/voice_pipeline.py`:
J.A.R.V.I.S. register — "Certainly, sir", "Shall I…", "Might I suggest…", numbers written
as words, one short sentence, no markdown or tool names. That prompt is what makes the TTS
say "Shall I dispatch that, sir?" instead of "OK, dispatching now!".

## Setup wizard, connectors, bundle

* `/setup` — first-run wizard: operator + wake word, Claude (subscription or API key), any
  number of IMAP/SMTP mail accounts, ICS calendars, SSH targets, SearXNG, notifications,
  voice mode. Every entry has a **Test** button; settings land in `data/config.json`, secrets
  in the vault.
* Connectors (`server/connectors/`): IMAP/SMTP, ICS calendar, SSH targets, SearXNG search.
  Three of them are also voice tools — `mail_summary`, `calendar_today`, `web_search`.
* Dashboard `/` — attention inbox, agent list with status dots, today counters, calendar/mail
  health, desktop notifications, and four skins (minimal / slate / hermes / paper) cycled by
  the ◐ button.
* Bundle: `sed -n '1,60p' install.sh` and `docker compose --profile {search,gpu,edge} up -d`.
  `./package.sh` builds `dist/desk-agent-bundle-YYYYMMDD.tar.gz` (no `.env`, no data).

## Voice pipeline

```
browser mic ──WebRTC──► SmallWebRTCTransport ──► Silero VAD ──► Speaches STT
                                                                    │
                            router LLM (3 tools) ◄── context (10 turns)
                                    │                               │
      dispatch_objective / check_task_status / answer_human_prompt   │
                                    ▼                               ▼
                              orchestrator                     Kokoro TTS ──► browser speaker
```

`POST /api/offer` is the WebRTC signalling endpoint; the browser UI does the offer/answer
handshake itself. Alerts (task finished / needs a human) are pushed into the running
pipeline as a two-tone chime plus one spoken sentence — they interrupt whatever the agent
was saying.

### Wake word ("Jarvis")

The microphone is **dormant by default**. `WakeWordGate` sits right after STT and throws
away every transcription until the wake word is heard:

1. say **"Jarvis"** → rising three-note pip (``listening`` pill turns green in the UI);
2. the words after the wake word in the same breath are treated as the first command
   ("Jarvis, what's the status" works);
3. after the bare wake word you get `WAKE_LISTEN_SECS` (default 15s) to phrase the command —
   say "Jarvis", think, then speak, and it is still listening;
4. once a real command has been accepted, `WAKE_SLEEP_SECS` (default 5s) of silence puts it
   back to sleep (falling pip). Anything said while asleep is discarded before it can reach
   the LLM, the SQLite task table or the dashboard.
5. the agent never answers its own echo or a VAD blip: `empty_user_turn` prompts are disabled,
   and transcripts arriving while it speaks (or 0.6s after) are dropped.
6. every spoken reply is mirrored to the dashboard as text (`AGENT SAID …` panel + event log)
   because `run_tts` broadcasts the exact string it sent to Kokoro.

Wake matches fuzzily (`WAKE_FUZZY`, default 0.78) so "Jervis"/"Jarvis." still trigger.
Tones are generated in-process (`server/voice_pipeline.py::_tones`) and played through a
`ToneInjector` that sits immediately before the output transport — queuing an
`OutputAudioRawFrame` at the head of the pipeline is silently swallowed by the processors in
between. `POST /api/tone {"name":"wake"|"sleep"|"alert"}` plays one on the live session.

## Tools the voice router may call

| tool | effect |
|---|---|
| `dispatch_objective(goal, worker_type)` | queue a `code` / `web` / `auto` task |
| `check_task_status(task_id)` | compact status + summary + pending question |
| `answer_human_prompt(task_id, reply)` | release a worker that is waiting on a human |

## Workers

**code_worker** — `ClaudeSDKClient` in an isolated git workdir (`workdirs/<task_id>`).
`PreToolUse` hook pattern-matches destructive Bash (rm -rf, force-push, sudo, apt, docker,
`curl | sh`, …) and blocks the call until a human approves via voice, dashboard or API.
An in-process MCP tool `ask_human` lets Claude escalate genuine ambiguity itself.
Auth uses the existing Claude Code subscription (`~/.claude`); `ANTHROPIC_API_KEY` is optional.

**web_worker** — Playwright Chromium with a persistent profile (`browser_profile/`), so
cookies and logged-in sessions survive runs. A bounded loop (≤ `WEB_MAX_STEPS`) asks the
router model for one JSON action at a time: `goto`, `click`, `type`, `press`, `credential`,
`totp`, `ask_human`, `done`.

**credential broker** — `credentials/broker.py`: OS keyring when available, otherwise a
Fernet-encrypted vault (`credentials/vault.enc`, key `data/vault.key`, 0600). Secrets are
typed directly into the DOM; TOTP codes (RFC 6238) are generated locally. Add them with:

```bash
cd /srv/desk-agent
.venv/bin/python scripts/credstore.py set github username
.venv/bin/python scripts/credstore.py set github password
.venv/bin/python scripts/credstore.py set github totp
.venv/bin/python scripts/credstore.py list
```

## API

| method | path | purpose |
|---|---|---|
| POST | `/api/offer` | WebRTC SDP offer → answer |
| WS | `/ws/events` | task snapshots/updates + transcripts for the dashboard |
| GET | `/api/tasks` | list tasks |
| POST | `/api/tone` | play `wake` / `sleep` / `alert` pip on the live session |
| POST | `/api/tasks` | `{goal, worker_type}` |
| GET | `/api/tasks/{id}` | one task |
| POST | `/api/tasks/{id}/answer` | `{reply}` — release a waiting worker |
| POST | `/api/tasks/{id}/cancel` | cancel |
| GET | `/api/tasks/{id}/events` | compact event log |
| GET | `/api/tasks/{id}/frame` | JPEG of the live browser (human takeover pane) |
| POST | `/api/tasks/{id}/browser` | `goto` / `click` / `type` / `key` / `reload` / `done_login` |
| GET | `/api/health` | STT / TTS / router reachability |

`:8088` itself has no authentication — the only route to it from outside the LAN is
`https://desk.ronanarmstrong.com`, where Caddy (CT 102) terminates TLS, requires basic auth
and proxies websocket + long-lived requests. `desk` is in the cf-ddns zone list, so the
A record follows the WAN IP automatically. Keep the 8088 port closed at the router.

## GPU node

`gpu-node/docker-compose.yml` is deployed at `/srv/audio/docker-compose.yml` on VM 111:

```bash
ssh dune@192.168.50.168
cd /srv/audio && sudo docker compose up -d
curl -s localhost:8001/v1/models            # STT
curl -s localhost:8880/health               # TTS
```

Ollama must listen on the LAN (`OLLAMA_HOST=0.0.0.0:11434` in
`/etc/systemd/system/ollama.service.d/override.conf`, ufw already allows 11434 from
192.168.50.0/24). Docker-published 8001/8880 bypass ufw.

Models: `qwen2.5:3b-instruct` (voice router), `qwen2.5:7b-instruct` (browser worker),
`Systran/faster-whisper-base.en` (STT), Kokoro `af_heart` (TTS).

## Operations

```bash
systemctl status desk-agent
journalctl -u desk-agent -f
systemctl restart desk-agent

cd /srv/desk-agent
.venv/bin/python scripts/smoke_test.py          # health + speech + one real coding task
.venv/bin/python scripts/voice_probe.py         # headless voice round-trip over WebRTC
```

## Configuration

All settings live in `.env` (see `.env.example`). Notable knobs: `STT_BASE_URL`,
`TTS_BASE_URL`, `TTS_VOICE`, `ROUTER_MODEL`, `WEB_MODEL`, `CODE_MODEL`, `MAX_CONTEXT_TURNS`,
`WEB_MAX_STEPS`, `DESK_PORT`, `CLAUDE_CLI_PATH`, and the wake-word trio `WAKE_WORD`,
`WAKE_SLEEP_SECS`, `WAKE_LISTEN_SECS`, `WAKE_FUZZY`.

### Keys

* **Nothing is required to run as deployed.** Claude uses the logged-in Pro subscription;
  STT/TTS/router are local on the GPU node.
* Optional: `ANTHROPIC_API_KEY` (switch the coding worker to API billing),
  `ROUTER_API_KEY` + `ROUTER_BASE_URL=https://openrouter.ai/api/v1` (+ `WEB_*` equivalents)
  to move the router/browser model to OpenRouter or Haiku.
* Web logins: stored locally with `scripts/credstore.py`, never in `.env`.
