"""Signed links that let a phone notification answer a question without a dashboard login.

A link carries (kind, id, action, expiry) under an HMAC with a server-local secret, so it can approve or
reject exactly one thing, and only while that thing is still waiting.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from urllib.parse import quote

from . import config

TTL = 3 * 86400


def _secret() -> bytes:
    path = config.DATA_DIR / "link_secret"
    if not path.exists():
        config.ensure_dirs()
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_text().strip().encode()


def _mac(kind: str, ident: str, act: str, exp: int) -> str:
    return hmac.new(_secret(), f"{kind}|{ident}|{act}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def sign(kind: str, ident: str, act: str) -> str:
    exp = int(time.time()) + TTL
    return f"{exp}.{_mac(kind, ident, act, exp)}"


def verify(kind: str, ident: str, act: str, sig: str) -> bool:
    try:
        exp_s, mac = sig.split(".", 1)
        return int(exp_s) > time.time() and hmac.compare_digest(mac, _mac(kind, ident, act, int(exp_s)))
    except (ValueError, AttributeError):
        return False


def url(base: str, kind: str, ident: str, act: str) -> str:
    return f"{base.rstrip('/')}/a/{kind}/{ident}/{act}?sig={quote(sign(kind, ident, act))}"


def page(base: str, kind: str, ident: str) -> str:
    return f"{base.rstrip('/')}/reply/{kind}/{ident}?sig={quote(sign(kind, ident, 'reply'))}"
