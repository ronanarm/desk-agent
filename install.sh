#!/usr/bin/env bash
# Desk Agent installer — one command, CPU-first, GPU optional.
set -euo pipefail
cd "$(dirname "$0")"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$*"; exit 1; }

bold "Desk Agent installer"
command -v docker >/dev/null || die "docker is required (https://docs.docker.com/engine/install/)"
docker compose version >/dev/null 2>&1 || die "docker compose v2 is required"
ok "docker $(docker version --format '{{.Server.Version}}')"

if [ ! -f .env ]; then
  cp .env.example .env
  ok "created .env"
else
  ok ".env already present (left untouched)"
fi

# ---- voice reference ----------------------------------------------------
mkdir -p voices data workdirs browser_profile
if [ ! -f voices/reference.wav ]; then
  warn "no voices/reference.wav — the cloned voice needs a 6-20s mono clip of the target voice"
  warn "drop one in and restart the voice container:  docker compose restart voice"
  warn "until then the voice service falls back to its built-in 'marius' voice"
fi

if [ ! -f .env.voice ]; then
  cat > .env.voice <<'VOICE'
# Pocket TTS needs a Hugging Face token to download the *clonable* weights:
# accept the licence at https://huggingface.co/kyutai/pocket-tts then paste a token here.
HF_TOKEN=
REFERENCE_WAV=/voices/reference.wav
OMP_NUM_THREADS=4
VOICE
  ok "created .env.voice (paste HF_TOKEN if you want voice cloning)"
fi

# ---- profiles -----------------------------------------------------------
PROFILES="${DESK_PROFILES:-search}"
ARGS=""
for p in $PROFILES; do ARGS="$ARGS --profile $p"; done
bold "Building and starting (profiles: $PROFILES)"
docker compose $ARGS up -d --build

bold "Waiting for the agent to answer…"
for i in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:${DESK_PORT:-8088}/api/health" >/dev/null 2>&1; then
    ok "agent is up"
    break
  fi
  sleep 2
  [ "$i" = 60 ] && die "agent did not come up — check: docker compose logs agent"
done

curl -fsS "http://127.0.0.1:${DESK_PORT:-8088}/api/health" | head -c 400; echo

cat <<EOF

$(bold "Next steps")
  1. Open  http://<this-host>:${DESK_PORT:-8088}/setup   (first-run wizard)
     - mail (IMAP), calendar (ICS), SSH targets, Claude, search, notifications, voice
  2. Voice needs HTTPS on anything but localhost: put Caddy in front
       DESK_PROFILES=edge DESK_DOMAIN=desk.example.com ./install.sh
  3. Dashboard: http://<host>:${DESK_PORT:-8088}

Logs:      docker compose logs -f agent
Restart:   docker compose restart agent
Stop:      docker compose down
EOF
