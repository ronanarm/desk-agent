"""Any OpenAI-compatible chat endpoint: OpenAI, Anthropic, Gemini, OpenRouter, Ollama, LM Studio…

No built-in agent loop: `research` is done by fetching search results up front (one call, cited),
`agent` is not offered — code tasks route to a CLI agent instead.
"""
from __future__ import annotations

import re
from typing import Optional

import httpx

from server import settings_store

from .base import Provider, ProgressCb, RunResult, RunSpec

PRESETS = {
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1",
               "models": {"fast": "gpt-5-mini", "standard": "gpt-5", "deep": "gpt-5"}},
    "anthropic": {"label": "Anthropic API", "base_url": "https://api.anthropic.com/v1",
                  "models": {"fast": "claude-haiku-5-5", "standard": "claude-sonnet-5-5", "deep": "claude-opus-5-5"}},
    "gemini": {"label": "Google Gemini API", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "models": {"fast": "gemini-2.5-flash", "standard": "gemini-2.5-pro", "deep": "gemini-2.5-pro"}},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1",
                   "models": {"fast": "anthropic/claude-haiku-5.5", "standard": "anthropic/claude-sonnet-5.5", "deep": "anthropic/claude-opus-5.5"}},
    "ollama": {"label": "Ollama (local)", "base_url": "http://127.0.0.1:11434/v1",
               "models": {"fast": "qwen2.5:7b-instruct", "standard": "qwen2.5:14b-instruct", "deep": "qwen2.5:32b-instruct"}},
}

# not chat models: an API lists these next to them
NOT_CHAT = re.compile(r"embed|whisper|tts|dall-e|image|imagen|veo|sora|moderation|realtime|audio|transcri|rerank|\baqa\b", re.I)

_http: httpx.AsyncClient | None = None


def http() -> httpx.AsyncClient:
    global _http
    if _http is None or _http.is_closed:
        _http = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10))
    return _http


class OpenAIAPI(Provider):
    modes = ("none", "research")

    def __init__(self, entry: dict):
        self.entry = entry
        self.name = f"api:{entry['id']}"
        self.label = entry.get("label") or entry["id"]

    @property
    def models(self) -> dict:
        return self.entry.get("models") or {}

    def key(self) -> str:
        return settings_store.get_secret("apis", self.entry["id"], "api_key") or ""

    def available(self) -> tuple[bool, str]:
        if not self.entry.get("base_url"):
            return False, "no base URL"
        local = "127.0.0.1" in self.entry["base_url"] or "localhost" in self.entry["base_url"]
        if not local and not self.key():
            return False, "no API key"
        return True, self.entry["base_url"]

    lists_models = True

    def headers(self) -> dict:
        h = {"Authorization": f"Bearer {self.key() or 'local'}"}
        if "anthropic.com" in self.entry["base_url"]:
            h |= {"x-api-key": self.key(), "anthropic-version": "2023-06-01"}
        return h

    async def list_models(self) -> dict:
        url = self.entry["base_url"].rstrip("/") + "/models"
        r = await http().get(url, headers=self.headers(), params={"limit": 1000} if "anthropic.com" in url else None, timeout=20)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}")
        rows = [(str(m["id"]).removeprefix("models/"), m) for m in r.json().get("data") or [] if m.get("id")]
        return {"models": sorted(({"id": i, "label": m.get("display_name") or m.get("name") or i, "desc": ""} for i, m in rows if not NOT_CHAT.search(i)),
                                 key=lambda m: m["label"].lower())}

    async def chat(self, messages: list[dict], model: str, max_tokens: int = 4000) -> RunResult:
        url = self.entry["base_url"].rstrip("/") + "/chat/completions"
        r = await http().post(url, headers=self.headers(), json={"model": model, "messages": messages, "max_tokens": max_tokens})
        if r.status_code >= 400:
            raise RuntimeError(f"{self.label} HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        u = data.get("usage") or {}
        return RunResult(text=(data["choices"][0]["message"].get("content") or ""), model=data.get("model") or model,
                         tokens_in=int(u.get("prompt_tokens", 0)), tokens_out=int(u.get("completion_tokens", 0)))

    async def run(self, spec: RunSpec, progress: Optional[ProgressCb] = None) -> RunResult:
        prompt = spec.prompt
        if spec.tools == "research":
            from server.tools import web

            if progress:
                await progress("searching the web")
            context, hits = await web.research_context(spec.prompt[:300])
            prompt = (f"{spec.prompt}\n\nWEB RESULTS (cite as [n]):\n{context}\n\n"
                      "Answer from these sources, cite them, and say if they are insufficient.")
        messages = ([{"role": "system", "content": spec.system}] if spec.system else []) + [{"role": "user", "content": prompt}]
        return await self.chat(messages, spec.model or self.models.get("standard", ""))
