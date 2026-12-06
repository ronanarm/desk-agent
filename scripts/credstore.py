#!/usr/bin/env python3
"""Store web logins in the local secret broker (encrypted vault / OS keyring).

    .venv/bin/python scripts/credstore.py list
    .venv/bin/python scripts/credstore.py set github username
    .venv/bin/python scripts/credstore.py set github password
    .venv/bin/python scripts/credstore.py set github totp
    .venv/bin/python scripts/credstore.py rm github

Values are read from a hidden prompt (or stdin when piped) and never printed back.
The web worker injects them straight into Playwright fields; they never reach an LLM.
"""
from __future__ import annotations

import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from credentials.broker import broker  # noqa: E402


def _read_value() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    return getpass.getpass("value (hidden): ")


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd = sys.argv[1]
    if cmd == "list":
        services = broker.services()
        if not services:
            print("vault is empty")
        for svc in services:
            kinds = [k for k in ("username", "password", "totp", "note") if broker.get(svc, k)]
            print(f"{svc}: {', '.join(kinds)}")
        return 0
    if cmd == "set" and len(sys.argv) >= 4:
        service, kind = sys.argv[2], sys.argv[3]
        if kind not in ("username", "password", "totp", "note"):
            print("kind must be username | password | totp | note")
            return 2
        broker.put(service, kind, _read_value())
        print(f"stored {service}:{kind}")
        return 0
    if cmd == "rm" and len(sys.argv) >= 3:
        data = broker._load()
        if sys.argv[2] in data:
            del data[sys.argv[2]]
            broker._save()
            print(f"removed {sys.argv[2]}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
