"""Cloned-voice TTS over an XTTS-v2 HTTP service (/tts -> WAV).

Synthesis is request/response (not token streaming), so Pipecat's sentence aggregation
matters: it hands us one short sentence at a time, which keeps time-to-first-audio low.
"""
from __future__ import annotations

import asyncio
import io
import wave
from typing import AsyncGenerator

import httpx
from loguru import logger

from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService

from .timing import since

CHUNK_SECS = 0.02


class CloneTTS(TTSService):
    def __init__(
        self,
        *,
        url: str,
        reference: str,
        speed: float = 1.0,
        sample_rate: int = 24000,
        on_text=None,
        **kwargs,
    ):
        super().__init__(
            sample_rate=sample_rate,
            push_start_frame=True,
            push_stop_frames=True,
            settings=TTSSettings(model="xtts-v2", voice="reference", language="en"),
            **kwargs,
        )
        self._url = url.rstrip("/") + "/tts"
        self._reference = reference
        self._speed = speed
        self._on_text = on_text
        self._client = httpx.AsyncClient(timeout=120)

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        text = (text or "").strip()
        if not text:
            return
        logger.info(f"clone tts {since('speech_end')}s for {text[:48]!r}")
        if self._on_text:
            try:
                await self._on_text(text)
            except Exception:  # noqa: BLE001
                logger.debug("on_text callback failed")

        wav_bytes = None
        for attempt in range(3):
            try:
                r = await self._client.post(
                    self._url,
                    json={
                        "text": text[:600],
                        "language": "en",
                        "speaker_wav": self._reference,
                        "speed": self._speed,
                    },
                )
                if r.status_code == 503:  # model still loading
                    await asyncio.sleep(1.5)
                    continue
                if r.status_code != 200:
                    logger.error(f"clone tts {r.status_code}: {r.text[:160]}")
                    return
                wav_bytes = r.content
                break
            except Exception as exc:  # noqa: BLE001
                logger.error(f"clone tts failed: {exc}")
                await asyncio.sleep(0.5)
        if not wav_bytes:
            return

        try:
            with wave.open(io.BytesIO(wav_bytes)) as w:
                rate = w.getframerate()
                channels = w.getnchannels()
                width = w.getsampwidth()
                pcm = w.readframes(w.getnframes())
        except Exception as exc:  # noqa: BLE001
            logger.error(f"clone tts bad wav: {exc}")
            return
        if width != 2 or channels != 1:
            logger.error(f"clone tts unexpected format {channels}ch {width*8}bit")
            return

        step = int(rate * CHUNK_SECS) * 2
        for i in range(0, len(pcm), step):
            chunk = pcm[i : i + step]
            if len(chunk) < 2:
                continue
            yield TTSAudioRawFrame(
                audio=chunk, sample_rate=rate, num_channels=1, context_id=context_id
            )

    async def close(self) -> None:
        try:
            await self._client.aclose()
        except Exception:
            pass
