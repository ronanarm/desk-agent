"""Google: Gemini CLI (`gemini -p`) and Antigravity's `agentapi` hand-off."""
from __future__ import annotations

import asyncio
import json
import os
from typing import Optional

from server import config

from .base import Provider, ProgressCb, RunResult, RunSpec, find_binary, stream_lines


class GeminiCLI(Provider):
    name = "gemini"
    label = "Gemini CLI"
    modes = ("none", "research", "agent")

    def binary(self) -> str:
        return find_binary(config.GEMINI_CLI, ["gemini"])

    def available(self) -> tuple[bool, str]:
        b = self.binary()
        return (True, b) if b else (False, "install Gemini CLI: npm i -g @google/gemini-cli")

    def command(self, spec: RunSpec) -> list[str]:
        prompt = f"{spec.system}\n\n{spec.prompt}" if spec.system else spec.prompt
        cmd = [self.binary(), "--output-format", "json"]
        if spec.model:
            cmd += ["-m", spec.model]
        if spec.tools == "agent":
            cmd.append("--yolo")
        return cmd + ["-p", prompt]

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        lines = [ln async for ln in stream_lines(self.command(spec), spec.cwd, spec.timeout)]
        raw = "\n".join(lines).strip()
        res = RunResult(model=spec.model or "gemini")
        try:
            data = json.loads(raw[raw.find("{"):]) if "{" in raw else {}
        except json.JSONDecodeError:
            data = {}
        if isinstance(data, dict) and "response" in data:
            res.text = str(data.get("response") or "")
            for m, s in ((data.get("stats") or {}).get("models") or {}).items():
                tok = s.get("tokens") or {}
                res.tokens_in += int(tok.get("prompt", 0))
                res.tokens_out += int(tok.get("candidates", 0))
                res.model = m
        else:
            res.text = raw
        return res


class Antigravity(Provider):
    """Starts a conversation inside the running Antigravity desktop app and waits for it.

    `agentapi` talks to the app's language server, so Antigravity must be open. The address
    is taken from ANTIGRAVITY_LS_ADDRESS (or settings) when the app does not export it.
    """

    name = "antigravity"
    label = "Google Antigravity"
    modes = ("none", "research", "agent")

    def binary(self) -> str:
        return find_binary(config.ANTIGRAVITY_CLI, ["agentapi"], [str(config.ANTIGRAVITY_HOME / "bin" / "agentapi")])

    def available(self) -> tuple[bool, str]:
        b = self.binary()
        if not b:
            return False, "install Google Antigravity"
        if not os.environ.get("ANTIGRAVITY_LS_ADDRESS"):
            return False, "open Antigravity and set ANTIGRAVITY_LS_ADDRESS"
        return True, b

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        prompt = f"{spec.system}\n\n{spec.prompt}" if spec.system else spec.prompt
        cmd = [self.binary(), "new-conversation", f"--title=desk: {spec.prompt[:40]}"]
        if spec.model:
            cmd.append(f"--model={spec.model}")
        out = "\n".join([ln async for ln in stream_lines(cmd + [prompt], spec.cwd, 120)])
        data = _first_json(out)
        if data.get("error"):
            raise RuntimeError(str(data["error"]))
        conv = str(data.get("conversation_id") or data.get("conversationId") or data.get("id") or "")
        res = RunResult(session_id=conv, model=spec.model or "antigravity")
        if progress:
            await progress(f"delegated to Antigravity conversation {conv}")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + spec.timeout
        while conv and loop.time() < deadline:
            await asyncio.sleep(15)
            meta = _first_json("\n".join([ln async for ln in stream_lines(
                [self.binary(), "get-conversation-metadata", conv], spec.cwd, 60)]))
            status = str(meta.get("status") or meta.get("state") or "").lower()
            text = meta.get("summary") or meta.get("last_message") or meta.get("lastMessage") or ""
            if text:
                res.text = str(text)
            if status and any(s in status for s in ("done", "complete", "idle", "finished", "stopped")):
                break
        if not res.text:
            res.text = f"Delegated to Antigravity (conversation {conv}); open the app to see the result."
        return res


def _first_json(text: str) -> dict:
    i = text.find("{")
    if i < 0:
        return {}
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[i:])
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}
