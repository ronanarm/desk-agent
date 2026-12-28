"""Central configuration. Everything is env-driven so the same tree runs on any host."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
if not os.getenv("DESK_PROFILE"):  # .env holds the main desk's keys; a profile gets its whole environment from it (profiles.env_for)
    load_dotenv(BASE_DIR / ".env")


def _env(key: str, default: str) -> str:
    v = os.getenv(key)
    return default if v is None or v == "" else v


def _flag(key: str, default: str) -> bool:
    return _env(key, default).lower() not in ("0", "false", "no", "off")


# ---- server -------------------------------------------------------------
# Loopback by default: anything else requires DESK_TOKEN (generated on first run if unset).
HOST = _env("DESK_HOST", "127.0.0.1")
PORT = int(_env("DESK_PORT", "8088"))
TOKEN = _env("DESK_TOKEN", "")
# Generated pages are served from their own origin (so they get cookies/storage without touching the dashboard's).
# 0 disables it; ARTIFACT_URL is where browsers reach it when behind a proxy.
ARTIFACT_PORT = int(_env("DESK_ARTIFACT_PORT", str(PORT + 1)))
ARTIFACT_URL = _env("DESK_ARTIFACT_URL", "").rstrip("/")
# Where you reach it through a reverse proxy (Caddy, Tailscale serve…). Setting it requires a token.
PUBLIC_URL = _env("DESK_PUBLIC_URL", "")
UPDATE_REPO = _env("DESK_UPDATE_REPO", "ronanarm/desk-agent")

# ---- paths --------------------------------------------------------------
DATA_DIR = Path(_env("DESK_DATA_DIR", str(BASE_DIR / "data"))).expanduser()
PROJECTS_ROOT = _env("DESK_PROJECTS_ROOT", "~/Projects")  # where new projects get their folder (Settings can change it)
WORKDIR_ROOT = Path(_env("DESK_WORKDIR_ROOT", str(BASE_DIR / "workdirs"))).expanduser()
BROWSER_PROFILE = Path(_env("DESK_BROWSER_PROFILE", str(BASE_DIR / "browser_profile"))).expanduser()
DB_PATH = DATA_DIR / "desk.db"
REPORTS_DIR = DATA_DIR / "reports"

# ---- profiles (server/profiles.py) ----------------------------------------
# Set by the main desk when it starts a profile's process; empty in the main desk itself.
PROFILE = _env("DESK_PROFILE", "")
PARENT_DATA = Path(_env("DESK_PARENT_DATA", str(DATA_DIR))) if PROFILE else DATA_DIR
WEB_HOST = _env("DESK_PARENT_HOST", HOST) if PROFILE else ""  # where browsers reach it: the main desk's address…
WEB_PORT = int(_env("DESK_PARENT_PORT", str(PORT))) if PROFILE else 0
WEB_PREFIX = f"/p/{PROFILE}" if PROFILE else ""  # …under this path

# ---- execution ----------------------------------------------------------
MAX_PARALLEL = int(_env("DESK_MAX_PARALLEL", "0")) or sys.maxsize  # 0 = no limit
TASK_TIMEOUT_SECS = int(_env("DESK_TASK_TIMEOUT_SECS", _env("CODE_TIMEOUT_SECS", "2700")))
# A run that prints nothing for this long is wedged (longer than any single tool call); it is killed and resumed.
TASK_STALL_SECS = int(_env("DESK_TASK_STALL_SECS", "1200"))  # 0 = off
# How many times a run that stalled or hit the time limit is resumed in its own session before it fails.
TASK_CONTINUES = int(_env("DESK_TASK_CONTINUES", "3"))
DIRECTOR_STEP_TIMEOUT_SECS = float(_env("DESK_DIRECTOR_STEP_TIMEOUT_SECS", "900"))
AGENT_MAX_TURNS = int(_env("DESK_AGENT_MAX_TURNS", _env("CODE_MAX_TURNS", "200")))  # 0 = no limit (the task timeout still applies)
SCHEDULER_TICK_SECS = float(_env("DESK_SCHEDULER_TICK_SECS", "20"))
# A fake provider that echoes prompts; used by tests and `desk-agent demo`.
ENABLE_MOCK = _flag("DESK_ENABLE_MOCK", "false")

# ---- agent CLIs (auto-detected when blank) -------------------------------
CLAUDE_CLI = _env("CLAUDE_CLI_PATH", "")
CODEX_CLI = _env("CODEX_CLI_PATH", "")
GEMINI_CLI = _env("GEMINI_CLI_PATH", "")
ANTIGRAVITY_CLI = _env("ANTIGRAVITY_CLI_PATH", "")
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY", "")
CLAUDE_PROJECTS_DIR = Path(_env("CLAUDE_PROJECTS_DIR", str(Path.home() / ".claude" / "projects"))).expanduser()
CODEX_HOME = Path(_env("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
ANTIGRAVITY_HOME = Path(_env("ANTIGRAVITY_HOME", str(Path.home() / ".gemini" / "antigravity"))).expanduser()

# ---- web worker ---------------------------------------------------------
WEB_MAX_STEPS = int(_env("WEB_MAX_STEPS", "20"))
WEB_HEADLESS = _flag("WEB_HEADLESS", "true")
BROWSER_VIEWPORT = (int(_env("BROWSER_WIDTH", "1280")), int(_env("BROWSER_HEIGHT", "800")))
RECORDINGS_DIR = Path(_env("DESK_RECORDINGS_DIR", str(DATA_DIR / "recordings"))).expanduser()
BROWSER_IDLE_SECS = int(_env("DESK_BROWSER_IDLE_SECS", "1800"))  # agent browser sessions close after this long unused

# ---- voice (optional extra: pip install '.[voice]') ----------------------
# Everything runs in-process: openWakeWord ("hey jarvis") -> faster-whisper -> desk brain -> Kokoro.
MODELS_DIR = Path(_env("DESK_MODELS_DIR", str(DATA_DIR / "models"))).expanduser()
STT_MODEL = _env("STT_MODEL", "base.en")
STT_BASE_URL = _env("STT_BASE_URL", "")  # set to use an OpenAI-compatible server instead of local whisper
STT_API_KEY = _env("STT_API_KEY", "local")
TTS_BASE_URL = _env("TTS_BASE_URL", "")  # set to use an OpenAI-compatible /audio/speech server
TTS_MODEL = _env("TTS_MODEL", "kokoro")
TTS_API_KEY = _env("TTS_API_KEY", "local")

# ---- secrets ------------------------------------------------------------
VAULT_PATH = Path(_env("DESK_VAULT_PATH", str(DATA_DIR / "vault.enc"))).expanduser()
VAULT_KEY_PATH = Path(_env("DESK_VAULT_KEY", str(DATA_DIR / "vault.key"))).expanduser()
KEYRING_SERVICE = _env("KEYRING_SERVICE", "desk-agent")


def ensure_dirs() -> None:
    for p in (DATA_DIR, WORKDIR_ROOT, BROWSER_PROFILE, REPORTS_DIR, VAULT_PATH.parent):
        p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
    except OSError:
        pass
