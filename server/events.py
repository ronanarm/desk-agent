"""Tiny in-process pub/sub used by /ws/events. Payloads are compact task dicts only."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Optional

from fastapi import WebSocket

BACKLOG = 2000  # messages a client may fall behind before it is dropped; it reconnects and gets a fresh snapshot


class EventHub:
    """Each client has its own queue and writer, so a phone on a bad connection never holds up the agents'
    progress or the other clients."""

    def __init__(self) -> None:
        self._clients: dict[WebSocket, tuple[asyncio.Queue, Optional[asyncio.Task]]] = {}
        self._closing: set[asyncio.Task] = set()
        self.taps: list[Callable[[dict], None]] = []  # in-process listeners, called with every payload

    async def register(self, ws: WebSocket, first: Any = None) -> None:
        """Start delivering events to ws. `first` (an async function) makes the opening message; events that
        happen meanwhile are queued behind it, so none is lost or overtaken by an older snapshot."""
        q: asyncio.Queue = asyncio.Queue(BACKLOG)
        self._clients[ws] = (q, None)
        if first:
            await ws.send_text(json.dumps(await first(), default=str))
        if ws in self._clients:
            self._clients[ws] = (q, asyncio.create_task(self._write(ws, q)))

    async def unregister(self, ws: WebSocket) -> None:
        _, writer = self._clients.pop(ws, (None, None))
        if writer:
            writer.cancel()

    async def _write(self, ws: WebSocket, q: asyncio.Queue) -> None:
        try:
            while True:
                await ws.send_text(await q.get())
        except Exception:  # noqa: BLE001 — the socket is gone; its reader cleans up
            self._clients.pop(ws, None)

    def _put(self, ws: WebSocket, data: str) -> None:
        if not (hit := self._clients.get(ws)):
            return
        try:
            hit[0].put_nowait(data)
        except asyncio.QueueFull:
            self._clients.pop(ws)
            if hit[1]:
                hit[1].cancel()
            t = asyncio.create_task(self._close(ws))
            self._closing.add(t)
            t.add_done_callback(self._closing.discard)

    @staticmethod
    async def _close(ws: WebSocket) -> None:
        try:
            await ws.close(code=1013)
        except Exception:  # noqa: BLE001
            pass

    async def send(self, ws: WebSocket, payload: dict[str, Any]) -> None:
        self._put(ws, json.dumps(payload, default=str))

    async def broadcast(self, payload: dict[str, Any]) -> None:
        for tap in list(self.taps):
            tap(payload)
        if not self._clients:
            return
        data = json.dumps(payload, default=str)
        for ws in list(self._clients):
            self._put(ws, data)
