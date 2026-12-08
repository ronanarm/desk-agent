"""Username/password sign-in for the dashboard (the API token keeps working for the CLI, MCP and scripts).

Credentials live in data/auth.json (0600) as a scrypt hash. A session is a signed cookie that dies when the
password changes, because the signature covers a fingerprint of the stored hash.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

from . import config, links

SESSION_DAYS = 30
COOKIE = "desk_session"
_attempts: dict[str, list[float]] = {}


def _path():
    return config.DATA_DIR / "auth.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text())
    except (OSError, ValueError):
        return {}


def configured() -> bool:
    a = _load()
    return bool(a.get("username") and a.get("hash"))


def username() -> str:
    return _load().get("username", "")


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()


def set_credentials(user: str, password: str) -> None:
    salt = os.urandom(16)
    config.ensure_dirs()
    _path().write_text(json.dumps({"username": user, "hash": f"scrypt${salt.hex()}${_hash(password, salt)}"}))
    _path().chmod(0o600)


def clear() -> None:
    _path().unlink(missing_ok=True)


def check_password(user: str, password: str) -> bool:
    a = _load()
    try:
        _, salt, digest = a["hash"].split("$")
    except (KeyError, ValueError):
        return False
    ok_user = hmac.compare_digest(user.strip().lower(), a.get("username", "").lower())
    return hmac.compare_digest(_hash(password, bytes.fromhex(salt)), digest) and ok_user


def allow_attempt(client: str) -> bool:
    """At most 8 failed sign-ins per client per 10 minutes."""
    now = time.time()
    recent = [t for t in _attempts.get(client, []) if now - t < 600]
    _attempts[client] = recent
    return len(recent) < 8


def failed(client: str) -> None:
    _attempts.setdefault(client, []).append(time.time())


def _sig(user: str, exp: int) -> str:
    fp = _load().get("hash", "")[-16:]
    return hmac.new(links._secret(), f"session|{user}|{exp}|{fp}".encode(), hashlib.sha256).hexdigest()[:40]


def make_session(user: str) -> str:
    exp = int(time.time()) + SESSION_DAYS * 86400
    return f"{base64.urlsafe_b64encode(user.encode()).decode().rstrip('=')}.{exp}.{_sig(user, exp)}"


def valid_session(cookie: str) -> bool:
    if not cookie or not configured():
        return False
    try:
        u64, exp_s, sig = cookie.split(".")
        user = base64.urlsafe_b64decode(u64 + "=" * (-len(u64) % 4)).decode()
        exp = int(exp_s)
    except ValueError:
        return False
    return exp > time.time() and user.lower() == username().lower() and hmac.compare_digest(sig, _sig(user, exp))
