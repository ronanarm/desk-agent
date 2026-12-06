"""Attention notifications: dashboard broadcast + optional ntfy push."""
from __future__ import annotations

import httpx
from loguru import logger

from server import settings_store


async def push(hub, title: str, body: str, task: dict | None = None) -> None:
    payload = {"type": "attention", "title": title, "body": body, "task": task or {}}
    try:
        await hub.broadcast(payload)
    except Exception:
        pass
    cfg = settings_store.get().get("notify", {})
    url, topic = (cfg.get("ntfy_url") or "").rstrip("/"), cfg.get("ntfy_topic") or ""
    if url and topic:
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                await client.post(
                    f"{url}/{topic}",
                    content=body.encode(),
                    headers={"Title": title.encode().decode("latin-1", "ignore"), "Tags": "robot"},
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"ntfy push failed: {exc}")
