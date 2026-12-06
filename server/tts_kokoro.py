"""OpenAI-compatible TTS over HTTP.

Pipecat's bundled OpenAITTSService validates `voice` against OpenAI's own voice names,
which rejects Kokoro voices like `af_heart`. This subclass speaks the same protocol but
only requires an OpenAI-compatible `/audio/speech` endpoint (Kokoro-FastAPI, speaches,
OpenAI itself), so any voice id the server knows works.
"""
from __future__ import annotations

import re
from typing import AsyncGenerator

import httpx
from loguru import logger

from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService

from .timing import since

CHUNK_SECS = 0.02


class OpenAICompatTTS(TTSService):
    def __init__(
        self,
        *,
        base_url: str,
        voice: str,
        model: str,
        api_key: str = "local",
        sample_rate: int = 24000,
        on_text=None,
        speed: float = 1.0,
        **kwargs,
    ):
        super().__init__(
            sample_rate=sample_rate,
            push_start_frame=True,
            push_stop_frames=True,
            settings=TTSSettings(model=model, voice=voice, language=None),
            **kwargs,
        )
        self._url = base_url.rstrip("/") + "/audio/speech"
        self._voice = voice
        self._model = model
        self._api_key = api_key
        self._on_text = on_text
        self._speed = speed

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        # Models sometimes narrate tool calls in markdown ("Call `check_task_status`").
        # Strip formatting and drop pure tool-narration sentences before speaking.
        text = (text or "").replace("`", "").replace("**", "")
        if re.search(r"(?i)\b(check task status|dispatch objective|answer human prompt)\b", text):
            text = re.sub(
                r"(?i)[^.!?]*\b(check task status|dispatch objective|answer human prompt)\b[^.!?]*[.!?]?",
                "",
                text,
            ).strip()
        if not text:
            return
        logger.info(f"tts latency {since('speech_end')}s for {text[:48]!r}")
        if self._on_text and text.strip():
            try:
                await self._on_text(text.strip())
            except Exception:  # noqa: BLE001
                logger.debug("on_text callback failed")
        payload = {
            "model": self._model,
            "input": text,
            "voice": self._voice,
            "response_format": "pcm",
            "sample_rate": self.sample_rate,
        }
        if self._speed and abs(self._speed - 1.0) > 0.01:
            payload["speed"] = self._speed
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            async with httpx.AsyncClient(timeout=90) as client:
                resp = await client.post(self._url, json=payload, headers=headers)
        except Exception as exc:  # noqa: BLE001
            logger.error(f"TTS request failed: {exc}")
            return
        if resp.status_code != 200:
            logger.error(f"TTS {resp.status_code}: {resp.text[:200]}")
            return
        pcm = resp.content
        step = int(self.sample_rate * CHUNK_SECS) * 2  # 16-bit mono
        for i in range(0, len(pcm), step):
            chunk = pcm[i : i + step]
            if len(chunk) < 2:
                continue
            yield TTSAudioRawFrame(
                audio=chunk, sample_rate=self.sample_rate, num_channels=1, context_id=context_id
            )
