"""Central configuration. Everything is env-driven so the same tree runs on any host."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env(key: str, default: str) -> str:
    v = os.getenv(key)
    return default if v is None or v == "" else v


# ---- server -------------------------------------------------------------
HOST = _env("DESK_HOST", "0.0.0.0")
PORT = int(_env("DESK_PORT", "8088"))
PUBLIC_URL = _env("DESK_PUBLIC_URL", "http://192.168.50.191:8088")

# ---- paths --------------------------------------------------------------
DATA_DIR = Path(_env("DESK_DATA_DIR", str(BASE_DIR / "data")))
WORKDIR_ROOT = Path(_env("DESK_WORKDIR_ROOT", str(BASE_DIR / "workdirs")))
BROWSER_PROFILE = Path(_env("DESK_BROWSER_PROFILE", str(BASE_DIR / "browser_profile")))
DB_PATH = DATA_DIR / "tasks.db"

# ---- GPU node: STT / TTS (OpenAI compatible) ----------------------------
STT_BASE_URL = _env("STT_BASE_URL", "http://192.168.50.168:8001/v1")
STT_MODEL = _env("STT_MODEL", "Systran/faster-whisper-base.en")
STT_API_KEY = _env("STT_API_KEY", "local")

TTS_BASE_URL = _env("TTS_BASE_URL", "http://192.168.50.168:8880/v1")
TTS_MODEL = _env("TTS_MODEL", "kokoro")
TTS_VOICE = _env("TTS_VOICE", "af_heart")
TTS_API_KEY = _env("TTS_API_KEY", "local")
TTS_SAMPLE_RATE = int(_env("TTS_SAMPLE_RATE", "24000"))
TTS_SPEED = float(_env("TTS_SPEED", "0.95"))
# kokoro  = stock voice ids (af_heart, bm_george…)
# clone   = zero-shot XTTS-v2 in the operator's reference voice
TTS_MODE = _env("TTS_MODE", "kokoro")
CLONE_TTS_URL = _env("CLONE_TTS_URL", "http://192.168.50.168:8881")
CLONE_TTS_REFERENCE = _env("CLONE_TTS_REFERENCE", "/voices/reference.wav")
CLONE_SPEED = float(_env("CLONE_SPEED", "0.95"))

# ---- voice router LLM (tiny + fast, tool calling only) ------------------
ROUTER_BASE_URL = _env("ROUTER_BASE_URL", "http://192.168.50.168:11434/v1")
ROUTER_MODEL = _env("ROUTER_MODEL", "qwen2.5:3b-instruct")
ROUTER_API_KEY = _env("ROUTER_API_KEY", "ollama")

# The browser worker needs a bit more instruction-following than the voice router.
WEB_MODEL = _env("WEB_MODEL", ROUTER_MODEL)
WEB_BASE_URL = _env("WEB_BASE_URL", ROUTER_BASE_URL)
WEB_API_KEY = _env("WEB_API_KEY", ROUTER_API_KEY)

# ---- coding worker ------------------------------------------------------
# Empty => use the logged-in Claude Code subscription (claude.ai OAuth).
ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY", "")
CODE_MODEL = _env("CODE_MODEL", "sonnet")
CODE_MAX_TURNS = int(_env("CODE_MAX_TURNS", "30"))
CODE_TIMEOUT_SECS = int(_env("CODE_TIMEOUT_SECS", "1800"))
CLAUDE_CLI_PATH = _env("CLAUDE_CLI_PATH", "") or None
CLAUDE_PROJECTS_DIR = _env("CLAUDE_PROJECTS_DIR", "/home/claude/.claude/projects")

# ---- web worker ---------------------------------------------------------
WEB_MAX_STEPS = int(_env("WEB_MAX_STEPS", "14"))
WEB_HEADLESS = _env("WEB_HEADLESS", "true").lower() not in ("0", "false", "no")
BROWSER_VIEWPORT = (
    int(_env("BROWSER_WIDTH", "1280")),
    int(_env("BROWSER_HEIGHT", "800")),
)

# ---- voice conversation window -----------------------------------------
MAX_CONTEXT_TURNS = int(_env("MAX_CONTEXT_TURNS", "10"))
MAX_CONTEXT_MESSAGES = MAX_CONTEXT_TURNS * 2

# ---- wake word ---------------------------------------------------------
WAKE_WORD = _env("WAKE_WORD", "jarvis").strip().lower()
WAKE_SLEEP_SECS = float(_env("WAKE_SLEEP_SECS", "5"))
WAKE_LISTEN_SECS = float(_env("WAKE_LISTEN_SECS", "15"))
WAKE_FUZZY = float(_env("WAKE_FUZZY", "0.72"))
# Whisper prompt conditioning: names get transcribed far more reliably when the decoder
# is primed with them ("Jarvis" was coming back as "job is" with a British voice).
STT_PROMPT = _env("STT_PROMPT", "")

# ---- secrets ------------------------------------------------------------
VAULT_PATH = Path(_env("DESK_VAULT_PATH", str(BASE_DIR / "credentials" / "vault.enc")))
VAULT_KEY_PATH = Path(_env("DESK_VAULT_KEY", str(DATA_DIR / "vault.key")))
KEYRING_SERVICE = _env("KEYRING_SERVICE", "desk-agent")


def ensure_dirs() -> None:
    for p in (DATA_DIR, WORKDIR_ROOT, BROWSER_PROFILE, VAULT_PATH.parent):
        p.mkdir(parents=True, exist_ok=True)
