"""SSH targets + key storage for workers and the setup wizard.

Private keys are written 0600 under data/ssh/ and their passphrase (if any) stays in the
vault. `run()` is what a worker uses; `test()` is what the wizard uses.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from server import config, settings_store

KEY_DIR = config.DATA_DIR / "ssh"
SSH_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "ConnectTimeout=6",
    "-o", "UserKnownHostsFile=" + str(config.DATA_DIR / "ssh" / "known_hosts"),
]


def _key_path(item_id: str) -> Path:
    return KEY_DIR / f"{item_id}.key"


def materialise(item_id: str) -> Path | None:
    """Write the stored private key to disk 0600 (idempotent)."""
    key = settings_store.get_secret("ssh", item_id, "private_key")
    if not key:
        return None
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    path = _key_path(item_id)
    if not path.exists() or path.read_text() != key:
        path.write_text(key if key.endswith("\n") else key + "\n")
        os.chmod(path, 0o600)
    return path


def targets() -> list[dict]:
    return settings_store.get().get("ssh", [])


def _cmd(item: dict, argv: list[str]) -> list[str]:
    target = f"{item['user']}@{item['host']}"
    base = ["ssh", *SSH_OPTS, "-p", str(item.get("port") or 22)]
    key = materialise(item["id"])
    if key:
        base += ["-i", str(key)]
    return base + [target, *argv]


def test(item: dict) -> dict:
    start = time.time()
    try:
        proc = subprocess.run(
            _cmd(item, ["echo", "ok"]), capture_output=True, text=True, timeout=15
        )
        ok = proc.returncode == 0 and "ok" in proc.stdout
        return {
            "ok": ok,
            "ms": int((time.time() - start) * 1000),
            "detail": (proc.stdout or proc.stderr).strip()[:200],
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def run(item_id: str, command: str, timeout: int = 60) -> dict:
    for item in targets():
        if item["id"] != item_id:
            continue
        try:
            proc = subprocess.run(
                _cmd(item, [command]), capture_output=True, text=True, timeout=timeout
            )
            return {
                "ok": proc.returncode == 0,
                "code": proc.returncode,
                "stdout": proc.stdout[-4000:],
                "stderr": proc.stderr[-2000:],
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)[:300]}
    return {"ok": False, "error": "unknown target"}


def hosts_summary() -> str:
    items = targets()
    if not items:
        return "No SSH targets configured."
    return "\n".join(
        f"- {i.get('label') or i['id']}: {i['user']}@{i['host']}:{i.get('port') or 22}"
        for i in items
    )
