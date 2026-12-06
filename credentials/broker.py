"""Local secret broker.

Secrets never touch an LLM prompt, a transcript, a task summary or the SQLite task
table. They are read here and typed straight into the DOM by Playwright.

Storage strategy:
  1. OS keyring (SecretService / keyrings.alt) when one is actually available.
  2. Otherwise an encrypted file vault (Fernet, key at DATA_DIR/vault.key, 0600) —
     the headless-LXC fallback.

TOTP codes are derived here too (RFC 6238, stdlib only) so 2FA seeds stay local.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from pathlib import Path
from typing import Any, Optional

from cryptography.fernet import Fernet

from server import config


def _normalise(service: str) -> str:
    return service.strip().lower()


class SecretBroker:
    def __init__(self, vault_path: Optional[Path] = None, key_path: Optional[Path] = None):
        self.vault_path = Path(vault_path or config.VAULT_PATH)
        self.key_path = Path(key_path or config.VAULT_KEY_PATH)
        self._fernet: Optional[Fernet] = None
        self._cache: Optional[dict[str, dict[str, str]]] = None
        self._keyring_ok = self._probe_keyring()

    # ---- backends -------------------------------------------------------
    @staticmethod
    def _probe_keyring() -> bool:
        try:
            import keyring

            backend = keyring.get_keyring()
            name = type(backend).__name__.lower()
            if "fail" in name:
                return False
            # SecretService needs a session bus; without one the D-Bus call can block for
            # minutes inside request handlers. Headless LXCs always use the file vault.
            if "secret" in name or "dbus" in name:
                if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
                    return False
            backend.get_password(config.KEYRING_SERVICE, "__probe__")
            return True
        except Exception:
            return False

    def _vault(self) -> Fernet:
        if self._fernet:
            return self._fernet
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.key_path.exists():
            self.key_path.write_bytes(Fernet.generate_key())
            os.chmod(self.key_path, 0o600)
        self._fernet = Fernet(self.key_path.read_bytes().strip())
        return self._fernet

    def _load(self) -> dict[str, dict[str, str]]:
        if self._cache is not None:
            return self._cache
        if not self.vault_path.exists():
            self._cache = {}
            return self._cache
        try:
            raw = self._vault().decrypt(self.vault_path.read_bytes())
            self._cache = json.loads(raw.decode())
        except Exception:
            self._cache = {}
        return self._cache

    def _save(self) -> None:
        self._vault().encrypt  # touch
        blob = self._vault().encrypt(json.dumps(self._cache or {}).encode())
        tmp = self.vault_path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        os.chmod(tmp, 0o600)
        tmp.replace(self.vault_path)

    # ---- public secret API ---------------------------------------------
    def put(self, service: str, kind: str, value: str) -> None:
        """store(service, 'password'|'username'|'totp'|'note', value)"""
        if value is None or value == "":
            return
        service = _normalise(service)
        data = self._load()
        data.setdefault(service, {})[kind] = value
        if self._keyring_ok:
            try:
                import keyring

                keyring.set_password(config.KEYRING_SERVICE, f"{service}:{kind}", value)
                if not self.vault_path.exists():
                    # Keep the file vault as the durable copy for workers running
                    # without a session keyring.
                    self._cache = data
                    self._save()
                return
            except Exception:
                pass
        self._save()

    def get(self, service: str, kind: str) -> Optional[str]:
        service = _normalise(service)
        if self._keyring_ok:
            try:
                import keyring

                v = keyring.get_password(config.KEYRING_SERVICE, f"{service}:{kind}")
                if v:
                    return v
            except Exception:
                pass
        return self._load().get(service, {}).get(kind)

    def delete_service(self, service: str) -> bool:
        service = _normalise(service)
        data = self._load()
        if service not in data:
            return False
        del data[service]
        self._save()
        if self._keyring_ok:
            try:
                import keyring

                for kind in ("username", "password", "totp", "note"):
                    try:
                        keyring.delete_password(config.KEYRING_SERVICE, f"{service}:{kind}")
                    except Exception:
                        pass
            except Exception:
                pass
        return True

    def services(self) -> list[str]:
        return sorted(self._load().keys())

    # ---- Playwright helpers --------------------------------------------
    async def fill_credential(
        self,
        page: Any,
        selector: str,
        service_name: str,
        kind: str = "password",
        clear_first: bool = True,
    ) -> bool:
        """Type a stored secret into a field. Returns False when no secret is stored."""
        value = self.get(service_name, kind)
        if value is None:
            return False
        loc = page.locator(selector).first
        if clear_first:
            await loc.fill("")
        await loc.type(value, delay=15)
        return True

    async def fill_login(
        self,
        page: Any,
        service_name: str,
        username_selector: str,
        password_selector: str,
        submit_selector: Optional[str] = None,
    ) -> dict[str, bool]:
        user_ok = await self.fill_credential(page, username_selector, service_name, "username")
        pass_ok = await self.fill_credential(page, password_selector, service_name, "password")
        if submit_selector:
            await page.locator(submit_selector).first.click()
        return {"username": user_ok, "password": pass_ok}

    def totp(self, service_name: str, at: Optional[float] = None) -> Optional[str]:
        secret = self.get(service_name, "totp")
        if not secret:
            return None
        key = base64.b32decode(secret.replace(" ", "").upper() + "=" * (-len(secret) % 8))
        counter = int((at or time.time()) // 30)
        digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
        offset = digest[-1] & 0x0F
        code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
        return f"{code % 1000000:06d}"

    async def fill_totp(self, page: Any, selector: str, service_name: str) -> bool:
        code = self.totp(service_name)
        if not code:
            return False
        loc = page.locator(selector).first
        await loc.fill("")
        await loc.type(code, delay=25)
        return True


broker = SecretBroker()
