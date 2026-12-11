# Desk Agent — one image: web app, orchestrator, browser worker, Claude Code + Codex CLIs.
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DESK_HOST=0.0.0.0 DESK_DATA_DIR=/data DESK_WORKDIR_ROOT=/workdirs DESK_BROWSER_PROFILE=/browser_profile \
    HOME=/home/agent

RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates git gnupg ffmpeg \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g @anthropic-ai/claude-code @openai/codex @google/gemini-cli \
    && npm cache clean --force && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt
# Voice (wake word, Whisper, Kokoro) is on by default; build with --build-arg VOICE=0 to leave it out.
ARG VOICE=1
RUN pip install --no-cache-dir -r requirements.txt && playwright install --with-deps chromium \
    && if [ "$VOICE" = 1 ]; then pip install --no-cache-dir faster-whisper openwakeword kokoro-onnx soundfile numpy edge-tts; fi

COPY server /app/server
COPY credentials /app/credentials
COPY ui /app/ui

RUN useradd -m -u 1000 agent && mkdir -p /data /workdirs /browser_profile /home/agent/.claude /home/agent/.codex && \
    chown -R agent:agent /data /workdirs /browser_profile /app /home/agent /ms-playwright

USER agent
EXPOSE 8088
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD curl -fs http://127.0.0.1:8088/api/auth >/dev/null || exit 1
CMD ["python", "-m", "server", "serve"]
