"""Optional feature modules. Each `server/ext/<name>.py` may define:
  setup(app, ctx)         register routes (ctx: db, hub, orch, director, run_command)
  async start(ctx)        background work; started with the server
  async stop()            cleanup
Its browser half lives in `ui/ext/<name>.js` (concatenated and served as /ext.js).
"""
from __future__ import annotations

import importlib
from types import SimpleNamespace

from loguru import logger

NAMES = ("guard", "backlog", "review", "takeover", "devices", "accounts", "previews")
_mods: list = []


def load(app, ctx: SimpleNamespace) -> None:
    for name in NAMES:
        try:
            m = importlib.import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as exc:
            if exc.name != f"{__name__}.{name}":
                raise
            continue
        if hasattr(m, "setup"):
            m.setup(app, ctx)
        _mods.append(m)
    logger.info(f"extensions: {', '.join(m.__name__.rsplit('.', 1)[1] for m in _mods) or 'none'}")


async def start(ctx: SimpleNamespace) -> None:
    for m in _mods:
        if hasattr(m, "start"):
            await m.start(ctx)


async def stop() -> None:
    for m in reversed(_mods):
        if hasattr(m, "stop"):
            try:
                await m.stop()
            except Exception:  # noqa: BLE001
                logger.exception(f"extension {m.__name__} failed to stop")
