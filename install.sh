#!/usr/bin/env bash
# Desk Agent installer.
#   ./install.sh             native install (macOS/Linux): venv, browser, checks
#   ./install.sh --service   …and keep it running in the background (launchd / systemd --user)
#   ./install.sh --docker    docker compose (app + private SearXNG)
#   ./install.sh --no-voice  skip the hands-free "Hey Jarvis" voice loop (saves ~400 MB)
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"
PORT="${DESK_PORT:-8088}"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$*"; exit 1; }

MODE=native SERVICE=0 VOICE=1
for a in "$@"; do case "$a" in
  --docker) MODE=docker ;; --service) SERVICE=1 ;; --no-voice) VOICE=0 ;;
  -h|--help) sed -n 2,6p "$0"; exit 0 ;;
  *) die "unknown option $a" ;;
esac; done

[ -f .env ] || { cp .env.example .env; ok "created .env (defaults are fine)"; }
mkdir -p data workdirs browser_profile

if [ "$MODE" = docker ]; then
  bold "Docker install"
  command -v docker >/dev/null || die "docker is required"
  if docker compose version >/dev/null 2>&1; then DC="docker compose"
  elif command -v docker-compose >/dev/null; then DC="docker-compose"
  else die "docker compose v2 is required"; fi
  mkdir -p home/claude home/codex
  $DC up -d --build
  for i in $(seq 1 60); do curl -fsS "http://127.0.0.1:$PORT/api/auth" >/dev/null 2>&1 && break; sleep 2; done
  ok "running on http://127.0.0.1:$PORT"
  cat <<TXT

$(bold "Next")
  Token:          $DC exec agent cat /data/token
  Claude login:   $DC exec -it agent claude        (or ANTHROPIC_API_KEY in .env)
  Codex login:    $DC exec -it agent codex login   (or add an API key in Settings)
TXT
  exit 0
fi

bold "Native install"
PY=""
if command -v uv >/dev/null; then
  uv venv -q -p 3.12 .venv 2>/dev/null || uv venv -q .venv
  PIP="uv pip install -q -p .venv"
  ok "uv venv"
else
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v $c >/dev/null && $c -c 'import sys; sys.exit(sys.version_info < (3,10))' 2>/dev/null; then PY=$c; break; fi
  done
  [ -n "$PY" ] || die "Python 3.10+ is required (or install uv: https://docs.astral.sh/uv/)"
  $PY -m venv .venv
  PIP=".venv/bin/python -m pip install -q"
  $PIP --upgrade pip
  ok "venv ($($PY --version))"
fi
$PIP -e "$( [ "$VOICE" = 1 ] && echo '.[browser,computer,voice,dev]' || echo '.[browser,computer,dev]' )"
ok "python packages"
if [ "$VOICE" = 1 ]; then
  .venv/bin/python -c "from server.voice import ensure_models; ensure_models()" >/dev/null 2>&1 \
    && .venv/bin/python -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8')" >/dev/null 2>&1 \
    && ok "voice models (wake word, Whisper, Kokoro)" || warn "voice models will download on first use"
fi
.venv/bin/python -m playwright install chromium >/dev/null 2>&1 && ok "chromium for the browser worker" || warn "playwright chromium install failed — browser tasks disabled until: .venv/bin/python -m playwright install chromium"
command -v ffmpeg >/dev/null && ok "ffmpeg for recordings" || warn "ffmpeg not found — browser recordings fall back to WebM, screen recordings are off until you install it (brew install ffmpeg / apt install ffmpeg)"

# Private web search: run the bundled SearXNG if Docker is available (keyless, no rate-limit walls).
if ! grep -q '^DESK_SEARXNG_URL=' .env 2>/dev/null; then
  if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
    docker rm -f desk-searxng >/dev/null 2>&1 || true
    if docker run -d --name desk-searxng --restart unless-stopped -p 127.0.0.1:8888:8080 \
         -e SEARXNG_SECRET="$(LC_ALL=C tr -dc 'a-zA-Z0-9' </dev/urandom | head -c 32)" \
         -v "$ROOT/searxng/settings.yml:/etc/searxng/settings.yml:ro" searxng/searxng:latest >/dev/null; then
      echo "DESK_SEARXNG_URL=http://127.0.0.1:8888" >> .env
      ok "SearXNG search on 127.0.0.1:8888"
    else
      warn "could not start SearXNG — add a Brave/Tavily key in Settings → Web search"
    fi
  else
    warn "no Docker: web search falls back to DuckDuckGo (best effort). Add a Brave key or SearXNG URL in Settings for reliable search."
  fi
fi

bold "Checking this machine"
.venv/bin/python -m server doctor || true

if [ "$SERVICE" = 1 ]; then
  bold "Background service"
  if [ "$(uname)" = Darwin ]; then
    PLIST="$HOME/Library/LaunchAgents/dev.desk-agent.plist"
    mkdir -p "$(dirname "$PLIST")"
    cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.desk-agent</string>
  <key>ProgramArguments</key><array><string>$ROOT/.venv/bin/python</string><string>-m</string><string>server</string><string>serve</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$ROOT/data/desk.log</string><key>StandardErrorPath</key><string>$ROOT/data/desk.log</string>
</dict></plist>
PL
    launchctl unload "$PLIST" 2>/dev/null || true
    launchctl load -w "$PLIST"
    ok "launchd agent loaded (logs: data/desk.log). Keep the Mac awake for overnight goals: caffeinate -s"
  else
    UNIT="$HOME/.config/systemd/user/desk-agent.service"
    mkdir -p "$(dirname "$UNIT")"
    sed "s#@ROOT@#$ROOT#g" systemd/desk-agent.service > "$UNIT"
    systemctl --user daemon-reload && systemctl --user enable --now desk-agent
    loginctl enable-linger "$USER" 2>/dev/null || warn "run 'loginctl enable-linger $USER' so it survives logout"
    ok "systemd user service enabled (journalctl --user -u desk-agent -f)"
  fi
fi

cat <<TXT

$(bold "Done.")
  Start:   .venv/bin/desk-agent serve --open      $( [ "$SERVICE" = 1 ] && echo "(already running as a service)")
  Open:    http://127.0.0.1:$PORT
  CLI:     .venv/bin/desk-agent ask "what's new in Python 3.14?"
TXT
