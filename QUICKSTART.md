# Desk Agent bundle

A voice-first desk assistant you can hand to a fresh machine: Claude Code as the coding
worker, Playwright as the hands, a private search engine, multi-account mail and calendar,
SSH targets, and a cloned voice — with a first-run web wizard and a glanceable dashboard.

```
docker compose up -d          # core: agent + cloned voice (CPU)
./install.sh                  # same, plus checks and a setup URL
```

## What's inside

| piece | what it does |
|---|---|
| `server/` | FastAPI + Pipecat voice pipeline, orchestrator, Claude SDK worker, Playwright worker |
| `server/setup_api.py` | first-run wizard API (mail/calendar/ssh/claude/search/notify/voice) |
| `server/connectors/` | IMAP+SMTP, ICS calendar, SSH targets, SearXNG search |
| `ui/index.html` | dashboard with skins (minimal / slate / hermes / paper), attention inbox, desktop pings |
| `ui/setup.html` | setup wizard |
| `audio/pocket/` | Pocket TTS clone service (100M, CPU, zero VRAM) |
| `docker-compose.yml` | profiles: core, `search`, `gpu`, `edge` |

## Profiles

```bash
docker compose up -d                                   # agent + voice
docker compose --profile search up -d                  # + SearXNG on :8888
docker compose --profile gpu up -d                     # + Speaches STT (:8001) + Ollama (:11434), needs nvidia toolkit
docker compose --profile edge up -d                    # + Caddy TLS (put DESK_DOMAIN in edge/Caddyfile)
```

On a split setup (agent on a small box, GPU elsewhere) leave the GPU profile off and point
`.env` at the remote node:

```
STT_BASE_URL=http://gpu-host:8001/v1
ROUTER_BASE_URL=http://gpu-host:11434/v1
CLONE_TTS_URL=http://gpu-host:8882
```

## First run

1. `./install.sh` → it builds, starts, and prints the setup URL.
2. Open `/setup`: operator name + wake word, Claude (subscription login or API key), mail
   accounts, calendar ICS URLs, SSH targets, search URL, notifications, voice.
3. Open `/` — connect the mic, say the wake word, talk.

Voice cloning needs a reference clip at `voices/reference.wav` (6–20 s, mono, silence
trimmed) **and** a Hugging Face token in `.env.voice` (accept the licence at
huggingface.co/kyutai/pocket-tts). Without them the voice service falls back to a stock
Pocket voice.

## Keys

* None required to boot. Claude uses the local `claude` login; STT/TTS/router are local.
* Optional: `ANTHROPIC_API_KEY`, an OpenRouter key for the router, an HF token for cloning.
* Mail/calendar/SSH secrets live in the encrypted vault (`data/vault.enc` + `data/vault.key`),
  never in `.env` or the SQLite task table.

## HTTPS (required for the mic)

Browsers only expose `getUserMedia` on HTTPS/localhost. For a LAN-only box either browse from
`localhost` or put TLS in front:

```bash
cp edge/Caddyfile.example edge/Caddyfile   # set your hostname
docker compose --profile edge up -d
```

## Layout

```
data/            SQLite tasks, config.json, vault, ssh keys    (git-ignore, 0700)
workdirs/        one git worktree per coding task
browser_profile/ persistent Chromium profile (cookies/sessions)
voices/          reference.wav for the cloned voice
```
