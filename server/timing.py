"""Tiny latency marks shared between pipeline stages (log-only, no state worth keeping)."""
from __future__ import annotations

import time
from typing import Optional

_marks: dict[str, float] = {}


def mark(name: str) -> None:
    _marks[name] = time.time()


def since(name: str) -> Optional[float]:
    t = _marks.get(name)
    return None if t is None else round(time.time() - t, 2)
