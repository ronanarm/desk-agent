#!/usr/bin/env bash
# Build a distributable tarball of the bundle (no data, no venv, no browser profile).
set -euo pipefail
cd "$(dirname "$0")"
NAME="desk-agent-bundle-$(date +%Y%m%d)"
OUT="${1:-dist}"
mkdir -p "$OUT"
tar czf "$OUT/$NAME.tar.gz" \
  --exclude='./.venv' --exclude='./data' --exclude='./workdirs' --exclude='./browser_profile' \
  --exclude='./voices/*.wav' --exclude='__pycache__' --exclude='./dist' --exclude='./.git' --exclude='./.env' --exclude='./.env.voice' --exclude='./gpu-node' \
  --exclude='./edge/Caddyfile' --exclude='./home' --exclude='./data-demo' --exclude='./.claude' \
  .
echo "wrote $OUT/$NAME.tar.gz ($(du -h "$OUT/$NAME.tar.gz" | cut -f1))"
