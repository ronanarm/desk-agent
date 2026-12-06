"""Pipecat voice pipeline.

Chain: WebRTC in -> Silero VAD -> Speaches STT -> context aggregator -> router LLM
-> Kokoro TTS -> WebRTC out.

Hard rules enforced here:
  * the router LLM only ever sees the last MAX_CONTEXT_TURNS conversational turns;
  * tool results handed back to the LLM are compact JSON, never worker logs;
  * background completions/questions are pushed into the output queue as a chime +
    one spoken sentence, so the desk talks while the worker keeps running.
"""
from __future__ import annotations

import asyncio
import difflib
import math
import re
import struct
import time
from typing import Any, Optional

import httpx
import numpy as np
from loguru import logger

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (
    AudioRawFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    OutputAudioRawFrame,
    TTSSpeakFrame,
    TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.turns.empty_user_turn import EmptyUserTurnConfig
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.base_llm import OpenAILLMSettings
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.stt import OpenAISTTService
from .tts_kokoro import OpenAICompatTTS
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCRequestHandler
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

from . import config
from .claude_sessions import digest as claude_digest
from .connectors import calendar as cal_conn
from .connectors import mail as mail_conn
from .connectors import search as search_conn
from .timing import mark

SYSTEM_PROMPT = """You are J.A.R.V.I.S., the operator's private desk assistant. British,
unflappable, faintly amused. Speak one short sentence, under 18 words, in formal Received
Pronunciation register: "Certainly, sir.", "Shall I…", "Might I suggest…", "I have taken the
liberty of…". Never waffle, never use slang, exclamation marks, markdown or tool names.
Call your tools without preamble and report the result as a butler would. Write numbers and
symbols as words so they read aloud naturally. If the request is vague, ask one brief question."""


def _tones(notes: list[tuple[float, float, float]], sample_rate: int = 24000) -> bytes:
    """Generate a short multi-tone pip as raw PCM16. (freq, start_secs, dur_secs)."""
    end = max(start + dur for _, start, dur in notes) + 0.05
    frames = int(sample_rate * end)
    out = np.zeros(frames, dtype=np.float32)
    for freq, start, dur in notes:
        i0 = int(start * sample_rate)
        n = int(dur * sample_rate)
        t = np.arange(n) / sample_rate
        env = np.minimum(1.0, np.minimum(t / 0.01, (dur - t) / 0.05))
        out[i0 : i0 + n] += 0.25 * env * np.sin(2 * math.pi * freq * t)
    return np.clip(out * 32767, -32768, 32767).astype(np.int16).tobytes()


# attention / finished: two-tone up-down
CHIME = _tones([(880.0, 0.0, 0.12), (1318.5, 0.13, 0.15)], config.TTS_SAMPLE_RATE)
# wake: rising, "I'm listening"
WAKE_TONE = _tones([(659.3, 0.0, 0.09), (987.8, 0.10, 0.09), (1318.5, 0.20, 0.14)], config.TTS_SAMPLE_RATE)
# sleep: falling, "I stopped listening"
SLEEP_TONE = _tones([(1318.5, 0.0, 0.10), (987.8, 0.11, 0.10), (659.3, 0.22, 0.16)], config.TTS_SAMPLE_RATE)


class ContextWindowLimiter(FrameProcessor):
    """Keeps the router LLM's context to the last N turns. Drop oldest messages first."""

    def __init__(self, context: LLMContext, keep_messages: int, **kwargs: Any):
        super().__init__(**kwargs)
        self._context = context
        self._keep = keep_messages

    async def process_frame(self, frame: Any, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        try:
            t = getattr(self._context, "tools", None)
            n = len(t.standard_tools) if t is not None and hasattr(t, "standard_tools") else 0
            logger.trace(f"LLM turn: tools={n} messages={len(self._context.get_messages())}")
        except Exception:
            pass
        try:
            msgs = self._context.get_messages()
            if len(msgs) > self._keep:
                head = [m for m in msgs if isinstance(m, dict) and m.get("role") == "system"][:1]
                tail = msgs[-self._keep :]
                self._context.set_messages(head + [m for m in tail if m not in head])
        except Exception:  # noqa: BLE001
            logger.debug("context trim skipped")
        await self.push_frame(frame, direction)


class EchoGate(FrameProcessor):
    """Drops microphone audio while the agent is speaking (plus a reverb tail).

    The phone speaker feeds the mic; without this the VAD hears the agent's own voice, starts
    a user turn, and interrupts the very sentence the user is listening to. Dropping audio
    upstream of STT/VAD means the echo never becomes a turn at all. Cost: no voice barge-in.
    """

    def __init__(self, tail_secs: float = 1.2, **kwargs: Any):
        super().__init__(**kwargs)
        self._speaking = False
        self._tail = tail_secs
        self._until = 0.0
        self._swallowed = 0

    async def process_frame(self, frame: Any, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStartedSpeakingFrame):
            self._speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._speaking = False
            self._until = time.time() + self._tail
            if self._swallowed:
                logger.info(f"echo gate swallowed {self._swallowed} audio frames during the reply")
                self._swallowed = 0
        if isinstance(frame, AudioRawFrame) and (self._speaking or time.time() < self._until):
            self._swallowed += 1
            return
        await self.push_frame(frame, direction)


class WakeWordGate(FrameProcessor):
    """Sleep-by-default microphone gate.

    Idle: every transcription is discarded — it never reaches the LLM or the dashboard.
    Saying the wake word plays a rising pip, arms the gate and forwards any words that
    followed it. A gap longer than `sleep_secs` disarms again with a falling pip.
    """

    def __init__(
        self,
        wake_word: str,
        sleep_secs: float,
        listen_secs: float,
        fuzzy: float,
        on_wake: Any,
        on_sleep: Any,
        hub: Any,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self._wake = wake_word.lower().strip()
        self._sleep_secs = sleep_secs
        self._listen_secs = listen_secs
        self._fuzzy = fuzzy
        self._on_wake = on_wake
        self._on_sleep = on_sleep
        self._hub = hub
        self._armed = False
        self._timer: Optional[asyncio.Task] = None
        self._bot_speaking = False
        self._echo_until = 0.0
        self._awaiting_command = False

    @property
    def armed(self) -> bool:
        return self._armed

    async def force_arm(self) -> None:
        """Arm from the dashboard, for when the wake word is misheard."""
        await self._arm()
        self._awaiting_command = True
        self._touch(self._listen_secs)

    # ---- wake matching ---------------------------------------------------
    def strip_wake(self, text: str) -> Optional[str]:
        """Return the words after the wake word, '' if only the wake word, None if absent."""
        words = re.sub(r"[^a-z0-9' ]+", " ", text.lower()).split()
        target = self._wake.split()
        n = max(1, len(target))
        for i in range(len(words)):
            span = words[i : i + n]
            if len(span) < n:
                break
            cand = " ".join(span)
            if difflib.SequenceMatcher(None, cand, self._wake).ratio() >= self._fuzzy:
                return " ".join(words[i + n :]).strip()
        return None

    # ---- state -----------------------------------------------------------
    async def _arm(self) -> None:
        if self._armed:
            return
        self._armed = True
        logger.info("wake word heard — listening")
        await self._on_wake()
        self._awaiting_command = True
        await self._hub.broadcast({"type": "wake", "armed": True, "word": self._wake})
        self._touch(self._listen_secs)

    async def _disarm(self) -> None:
        if not self._armed:
            return
        self._armed = False
        if self._timer and not self._timer.done():
            self._timer.cancel()
        logger.info("no speech for a while — sleeping")
        await self._on_sleep()
        await self._hub.broadcast({"type": "wake", "armed": False, "word": self._wake})

    def _touch(self, secs: float | None = None) -> None:
        if self._timer and not self._timer.done():
            self._timer.cancel()
        self._timer = asyncio.create_task(self._expire(secs if secs is not None else self._sleep_secs))

    async def _expire(self, secs: float) -> None:
        try:
            await asyncio.sleep(secs)
        except asyncio.CancelledError:
            return
        if self._bot_speaking:  # never sleep out from under an answer
            self._touch(2.0)
            return
        await self._disarm()

    # ---- frame path ------------------------------------------------------
    async def process_frame(self, frame: Any, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        # Echo guard: never let the agent's own voice (or the room echoing it) be counted as
        # user activity — that kept the gate armed forever.
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
            self._echo_until = time.time() + 1.2

        if isinstance(frame, TranscriptionFrame) and frame.text.strip():
            text = frame.text.strip()
            if self._bot_speaking or time.time() < self._echo_until:
                logger.debug(f"echo guard: ignoring own speech {text[:40]!r}")
                return
            mark("speech_end")
            if not self._armed:
                rest = self.strip_wake(text)
                if rest is None:
                    logger.debug(f"asleep, ignoring: {text[:60]}")
                    return
                await self._arm()
                if not rest:
                    return
                frame.text = rest
                self._awaiting_command = False
                self._touch()
                await self.push_frame(frame, direction)
                return
            if self._awaiting_command:
                self._awaiting_command = False
            self._touch()
        await self.push_frame(frame, direction)


class TranscriptTap(FrameProcessor):
    """Mirrors user speech to the dashboard. Never fed back into any model."""

    def __init__(self, hub: Any, **kwargs: Any):
        super().__init__(**kwargs)
        self._hub = hub

    async def process_frame(self, frame: Any, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and frame.text.strip():
            await self._hub.broadcast({"type": "transcript", "role": "user", "text": frame.text[:300]})
        await self.push_frame(frame, direction)


class ToneInjector(FrameProcessor):
    """Sits immediately before the output transport so pips bypass every other processor.

    Queuing an OutputAudioRawFrame at the head of the pipeline looks fine in logs but the
    aggregator/services in between can swallow it; pushing straight downstream always plays.
    """

    async def process_frame(self, frame: Any, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

    async def play(self, pcm: bytes, sample_rate: int) -> None:
        await self.push_frame(
            OutputAudioRawFrame(audio=pcm, sample_rate=sample_rate, num_channels=1)
        )


class VoiceAgent:
    def __init__(self, orchestrator: Any, hub: Any):
        self.orch = orchestrator
        self.hub = hub
        self.handler = SmallWebRTCRequestHandler(
            ice_servers=["stun:stun.l.google.com:19302"]
        )
        self.task: Optional[PipelineTask] = None
        self.runner: Optional[WorkerRunner] = None
        self.gate: Optional[WakeWordGate] = None
        self.tone: Optional[ToneInjector] = None
        self._pending_alerts: list[str] = []
        self._connected = asyncio.Event()

    @property
    def listening(self) -> bool:
        return bool(self.gate and self.gate.armed)

    async def _play_tone(self, pcm: bytes) -> None:
        """Play a generated pip straight into the output transport (no TTS, no LLM)."""
        if not self.tone:
            return
        try:
            await self.tone.play(pcm, config.TTS_SAMPLE_RATE)
        except Exception:  # noqa: BLE001
            logger.debug("tone could not be played")

    async def arm(self) -> bool:
        if not self.gate:
            return False
        await self.gate.force_arm()
        return True

    async def play_named_tone(self, name: str) -> bool:
        tones = {"wake": WAKE_TONE, "sleep": SLEEP_TONE, "alert": CHIME}
        if name not in tones or not self.tone:
            return False
        await self._play_tone(tones[name])
        return True

    # ---- WebRTC entry point --------------------------------------------
    async def handle_offer(self, request: Any) -> dict:
        async def on_connection(connection: SmallWebRTCConnection) -> None:
            try:
                await self._start_pipeline(connection)
            except Exception:
                logger.exception("failed to start voice pipeline")
                raise

        answer = await self.handler.handle_web_request(request, on_connection)
        return answer or {}

    async def _start_pipeline(self, connection: SmallWebRTCConnection) -> None:
        transport = SmallWebRTCTransport(
            webrtc_connection=connection,
            params=TransportParams(
                audio_in_enabled=True,
                audio_out_enabled=True,
                audio_in_sample_rate=16000,
                audio_out_sample_rate=config.TTS_SAMPLE_RATE,
                audio_in_passthrough=True,
            ),
        )

        stt = OpenAISTTService(
            model=config.STT_MODEL,
            base_url=config.STT_BASE_URL,
            api_key=config.STT_API_KEY,
            prompt=config.STT_PROMPT or f"{config.WAKE_WORD.capitalize()}. Hey {config.WAKE_WORD}.",
        )
        if config.TTS_MODE == "clone":
            from .tts_clone import CloneTTS

            tts = CloneTTS(
                on_text=self._announce_reply,
                url=config.CLONE_TTS_URL,
                reference=config.CLONE_TTS_REFERENCE,
                speed=config.CLONE_SPEED,
                sample_rate=config.TTS_SAMPLE_RATE,
            )
            logger.info(f"tts mode: clone ({config.CLONE_TTS_URL})")
        else:
            tts = OpenAICompatTTS(
                on_text=self._announce_reply,
                base_url=config.TTS_BASE_URL,
                api_key=config.TTS_API_KEY,
                voice=config.TTS_VOICE,
                model=config.TTS_MODEL,
                sample_rate=config.TTS_SAMPLE_RATE,
                speed=config.TTS_SPEED,
            )
            logger.info(f"tts mode: kokoro ({config.TTS_VOICE})")
        llm = OpenAILLMService(
            model=config.ROUTER_MODEL,
            base_url=config.ROUTER_BASE_URL,
            api_key=config.ROUTER_API_KEY,
            # NOTE: do not add frequency_penalty/presence_penalty here — Ollama's
            # OpenAI shim silently stops emitting tool_calls when they are set.
            settings=OpenAILLMSettings(max_tokens=120, temperature=0.25),
        )

        tools = ToolsSchema(
            standard_tools=[
                FunctionSchema(
                    name="dispatch_objective",
                    description="Start a background worker to do real work: create or change code, run commands, or operate a browser. Use whenever the operator asks for something to be done.",
                    properties={
                        "goal": {"type": "string", "description": "The task in one sentence."},
                        "worker_type": {
                            "type": "string",
                            "enum": ["auto", "code", "web"],
                            "description": "code = repos/scripts, web = browser work.",
                        },
                    },
                    required=["goal"],
                ),
                FunctionSchema(
                    name="check_task_status",
                    description="Get the current status of a task: queued, running, waiting for a human, completed or failed, with a short summary. Omit task_id to get the most recent task. Use for any question about progress, finished work, task counts or results.",
                    properties={"task_id": {"type": "string", "description": "Task id, may be empty."}},
                    required=[],
                ),
                FunctionSchema(
                    name="claude_sessions",
                    description=(
                        "Read the operator's recent Claude Code sessions on this machine: what "
                        "projects were worked on, what they asked, what Claude answered. Use for "
                        "questions about recent work, coding sessions or 'what was I doing'."
                    ),
                    properties={
                        "days": {"type": "number", "description": "How far back, default 2."},
                        "question": {"type": "string", "description": "Optional focus, e.g. 'pixelart'."},
                    },
                    required=[],
                ),
                FunctionSchema(
                    name="mail_summary",
                    description="Summarise the operator's recent or unread email across all configured mail accounts.",
                    properties={"unread_only": {"type": "boolean", "description": "Only unread mail."},
                                "limit": {"type": "number", "description": "How many messages, default 5."}},
                    required=[],
                ),
                FunctionSchema(
                    name="calendar_today",
                    description="What is on the operator's calendar: today, or the next few days.",
                    properties={"days": {"type": "number", "description": "Horizon in days, default 1."}},
                    required=[],
                ),
                FunctionSchema(
                    name="web_search",
                    description="Search the web through the local SearXNG instance for current facts.",
                    properties={"query": {"type": "string"}},
                    required=["query"],
                ),
                FunctionSchema(
                    name="answer_human_prompt",
                    description="Answer a worker that is paused waiting for a human reply or approval, then let it continue.",
                    properties={
                        "task_id": {"type": "string"},
                        "reply": {"type": "string"},
                    },
                    required=["task_id", "reply"],
                ),
            ]
        )

        context = LLMContext(
            messages=[{"role": "system", "content": SYSTEM_PROMPT}], tools=tools
        )
        user_agg, assistant_agg = LLMContextAggregatorPair(
            context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=SileroVADAnalyzer(),
                # The wake gate deliberately swallows audio, so a VAD-detected turn with no
                # transcript must stay silent instead of making the LLM ask "say that again".
                empty_user_turn=EmptyUserTurnConfig(interrupted_prompt=None, idle_prompt=None),
            ),
        )

        # Sleep-by-default: nothing reaches the LLM until the wake word is heard.
        tone_injector = ToneInjector()
        self.tone = tone_injector

        wake_gate = WakeWordGate(
            wake_word=config.WAKE_WORD,
            sleep_secs=config.WAKE_SLEEP_SECS,
            listen_secs=config.WAKE_LISTEN_SECS,
            fuzzy=config.WAKE_FUZZY,
            on_wake=lambda: self._play_tone(WAKE_TONE),
            on_sleep=lambda: self._play_tone(SLEEP_TONE),
            hub=self.hub,
        )
        self.gate = wake_gate

        llm.register_function("dispatch_objective", self._tool_dispatch)
        llm.register_function("check_task_status", self._tool_status)
        llm.register_function("claude_sessions", self._tool_sessions)
        llm.register_function("mail_summary", self._tool_mail)
        llm.register_function("calendar_today", self._tool_calendar)
        llm.register_function("web_search", self._tool_search)
        llm.register_function("answer_human_prompt", self._tool_answer)

        echo_gate = EchoGate()

        pipeline = Pipeline(
            [
                transport.input(),
                echo_gate,
                stt,
                wake_gate,
                TranscriptTap(self.hub),
                user_agg,
                ContextWindowLimiter(context, config.MAX_CONTEXT_MESSAGES),
                llm,
                tts,
                tone_injector,
                transport.output(),
                assistant_agg,
            ]
        )

        task = PipelineTask(pipeline, params=PipelineParams(enable_metrics=False))
        runner = WorkerRunner()
        await runner.add_workers(task)
        self.task, self.runner = task, runner

        @transport.event_handler("on_client_disconnected")
        async def _on_disconnect(_transport: Any, _client: Any) -> None:
            logger.info("voice client disconnected")
            self.task = None
            self.gate = None
            self.tone = None
            self._connected.clear()
            try:
                await runner.end()
            except Exception:
                pass

        @transport.event_handler("on_client_connected")
        async def _on_connect(_transport: Any, _client: Any) -> None:
            logger.info("voice client connected")
            self._connected.set()
            await asyncio.sleep(0.8)
            for text in list(self._pending_alerts):
                await self.speak_alert(text, chime=False)
            self._pending_alerts.clear()

        asyncio.create_task(runner.run())
        asyncio.create_task(self._warm_backends())
        logger.info("voice pipeline started")

    async def _announce_reply(self, text: str) -> None:
        """Mirror every spoken line to the dashboard, so the reply is readable as text."""
        await self.hub.broadcast({"type": "transcript", "role": "assistant", "text": text[:500]})

    async def _warm_backends(self) -> None:
        """Load the router model + whisper weights before the first command (saves 2-3s)."""
        try:
            async with httpx.AsyncClient(timeout=180) as client:
                await client.post(
                    config.ROUTER_BASE_URL.rstrip("/") + "/chat/completions",
                    headers={"Authorization": f"Bearer {config.ROUTER_API_KEY}"},
                    json={"model": config.ROUTER_MODEL,
                          "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1},
                )
            logger.info("router warmed")
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"router warmup skipped: {exc}")
        try:
            import io
            import wave

            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(b"\x00\x00" * 16000)
            async with httpx.AsyncClient(timeout=180) as client:
                await client.post(
                    config.STT_BASE_URL.rstrip("/") + "/audio/transcriptions",
                    headers={"Authorization": f"Bearer {config.STT_API_KEY}"},
                    files={"file": ("warm.wav", buf.getvalue(), "audio/wav")},
                    data={"model": config.STT_MODEL},
                )
            logger.info("stt warmed")
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"stt warmup skipped: {exc}")

    # ---- tools ----------------------------------------------------------
    async def _tool_dispatch(self, params: FunctionCallParams) -> None:
        goal = str(params.arguments.get("goal", "")).strip()
        logger.info(f"tool dispatch_objective called goal={goal[:80]!r}")
        wtype = str(params.arguments.get("worker_type", "auto") or "auto")
        try:
            task = await self.orch.dispatch(goal, wtype)
            await params.result_callback(
                {"ok": True, "task_id": task["id"], "worker": task["worker_type"], "status": task["status"]}
            )
        except Exception as exc:  # noqa: BLE001
            await params.result_callback({"ok": False, "error": str(exc)[:200]})

    async def _tool_status(self, params: FunctionCallParams) -> None:
        task_id = str(params.arguments.get("task_id", "") or "").strip()
        logger.info(f"tool check_task_status called id={task_id!r}")
        try:
            if task_id:
                task = await self.orch.get(task_id)
            else:
                tasks = await self.orch.list(1)
                task = tasks[0] if tasks else None
            if not task:
                await params.result_callback({"ok": False, "error": "no such task"})
                return
            counts = await self.orch.db.status_counts()
            await params.result_callback(
                {
                    "ok": True,
                    "task_id": task["id"],
                    "status": task["status"],
                    "counts": counts,
                    "goal": task["goal"][:120],
                    "summary": (task["summary"] or "")[:240],
                    "question": (task["question"] or "")[:240],
                }
            )
        except Exception as exc:  # noqa: BLE001
            await params.result_callback({"ok": False, "error": str(exc)[:200]})

    async def _tool_sessions(self, params: FunctionCallParams) -> None:
        try:
            days = float(params.arguments.get("days") or 2)
        except Exception:
            days = 2.0
        focus = str(params.arguments.get("question") or "").strip()
        try:
            text = await asyncio.to_thread(claude_digest, days, 6, 1500)
            if focus:
                text = f"focus: {focus}\n{text}"
            await params.result_callback({"ok": True, "days": days, "digest": text[:1500]})
        except Exception as exc:  # noqa: BLE001
            await params.result_callback({"ok": False, "error": str(exc)[:200]})

    async def _tool_mail(self, params: FunctionCallParams) -> None:
        unread = bool(params.arguments.get("unread_only"))
        try:
            limit = int(params.arguments.get("limit") or 5)
        except Exception:
            limit = 5
        try:
            text = await asyncio.to_thread(mail_conn.digest, limit)
            await params.result_callback({"ok": True, "unread_only": unread, "mail": text[:1200]})
        except Exception as exc:  # noqa: BLE001
            await params.result_callback({"ok": False, "error": str(exc)[:200]})

    async def _tool_calendar(self, params: FunctionCallParams) -> None:
        try:
            days = float(params.arguments.get("days") or 1)
        except Exception:
            days = 1.0
        try:
            text = await asyncio.to_thread(cal_conn.digest, days)
            await params.result_callback({"ok": True, "days": days, "calendar": text[:1200]})
        except Exception as exc:  # noqa: BLE001
            await params.result_callback({"ok": False, "error": str(exc)[:200]})

    async def _tool_search(self, params: FunctionCallParams) -> None:
        query = str(params.arguments.get("query") or "").strip()
        if not query:
            await params.result_callback({"ok": False, "error": "empty query"})
            return
        try:
            text = await asyncio.to_thread(search_conn.digest, query, 4)
            await params.result_callback({"ok": True, "query": query, "results": text[:1200]})
        except Exception as exc:  # noqa: BLE001
            await params.result_callback({"ok": False, "error": str(exc)[:200]})

    async def _tool_answer(self, params: FunctionCallParams) -> None:
        task_id = str(params.arguments.get("task_id", "") or "").strip()
        reply = str(params.arguments.get("reply", "") or "").strip()
        try:
            if not task_id:
                tasks = await self.orch.list(5)
                waiting = [t for t in tasks if t["status"] == "waiting_for_human"]
                if not waiting:
                    await params.result_callback({"ok": False, "error": "nothing is waiting"})
                    return
                task_id = waiting[0]["id"]
            await self.orch.answer(task_id, reply)
            await params.result_callback({"ok": True, "task_id": task_id})
        except Exception as exc:  # noqa: BLE001
            await params.result_callback({"ok": False, "error": str(exc)[:200]})

    # ---- spoken alerts --------------------------------------------------
    async def speak_alert(self, text: str, chime: bool = True) -> None:
        """Interrupt the idle pipeline with a chime + one sentence."""
        text = " ".join(text.split())[:300]
        if not text:
            return
        if not self.task:
            self._pending_alerts.append(text)
            self._pending_alerts = self._pending_alerts[-5:]
            return
        try:
            if chime:
                await self._play_tone(CHIME)
            await self.task.queue_frames([TTSSpeakFrame(text=text, append_to_context=False)])
            await self.hub.broadcast({"type": "transcript", "role": "assistant", "text": text})
        except Exception:  # noqa: BLE001
            logger.exception("speak_alert failed")

    async def shutdown(self) -> None:
        try:
            if self.runner:
                await self.runner.end()
        except Exception:
            pass
