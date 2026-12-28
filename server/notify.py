"""Attention notifications: dashboard broadcast + optional ntfy push."""
from __future__ import annotations

import asyncio

import httpx
from loguru import logger

from server import profiles, settings_store


_sending: set[asyncio.Task] = set()


async def push(hub, title: str, body: str, task: dict | None = None, actions: list[tuple[str, str, str]] | None = None,
               click: str = "") -> None:
    payload = {"type": "attention", "title": title, "body": body, "task": task or {}}
    try:
        await hub.broadcast(payload)
    except Exception:
        pass
    cfg = settings_store.get().get("notify", {})
    if name := profiles.current_name():  # your phone gets every profile's notifications
        title = f"{name}: {title}"
    url, topic = (cfg.get("ntfy_url") or "").rstrip("/"), cfg.get("ntfy_topic") or ""
    if url and topic:
        headers = {"Title": title.encode().decode("latin-1", "ignore"), "Tags": "robot"}
        if actions:  # (kind, label, url): ntfy action buttons, "http" posts straight to desk, "view" opens a page
            headers["Actions"] = "; ".join(f"{k}, {label}, {u}" + (", clear=true" if k == "http" else "") for k, label, u in actions)
        if click:
            headers["Click"] = click
        # in the background: a finished task must not wait for a slow ntfy server before the next one starts
        t = asyncio.create_task(_post(f"{url}/{topic}", body.encode(), headers))
        _sending.add(t)
        t.add_done_callback(_sending.discard)


async def _post(url: str, body: bytes, headers: dict) -> None:
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            await client.post(url, content=body, headers=headers)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"ntfy push failed: {exc}")
