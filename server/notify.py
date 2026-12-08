"""Attention notifications: dashboard broadcast + optional ntfy push."""
from __future__ import annotations

import httpx
from loguru import logger

from server import settings_store


async def push(hub, title: str, body: str, task: dict | None = None, actions: list[tuple[str, str, str]] | None = None,
               click: str = "") -> None:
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
                headers = {"Title": title.encode().decode("latin-1", "ignore"), "Tags": "robot"}
                if actions:  # (kind, label, url): ntfy action buttons, "http" posts straight to desk, "view" opens a page
                    headers["Actions"] = "; ".join(f"{k}, {label}, {u}" + (", clear=true" if k == "http" else "") for k, label, u in actions)
                if click:
                    headers["Click"] = click
                await client.post(f"{url}/{topic}", content=body.encode(), headers=headers)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"ntfy push failed: {exc}")
