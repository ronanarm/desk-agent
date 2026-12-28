"""Hands-free voice loop, all in-process.

browser mic (16 kHz PCM over /ws/voice) -> openWakeWord "hey jarvis" -> Silero VAD end-pointing
-> faster-whisper -> one cheap tool-free call that answers or delegates -> TTS (Kokoro by default; the provider is chosen in setup) -> browser.
Without a working TTS the browser speaks with its own speech synthesis, so the loop degrades rather
than breaks. Finished tasks and questions from the desk are announced on every open session.
"""
from __future__ import annotations

import asyncio
import io
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

import httpx

try:
    import numpy as np
except ImportError:  # the voice extra is optional; the rest of the app must import without it
    np = None
from fastapi import WebSocket
from loguru import logger

from . import briefing, config, providers, settings_store
from .director import parse_json

RATE = 16000
_LISTENER = ThreadPoolExecutor(1, "wake")  # one thread: the detectors keep state between frames
OUT_RATE = 24000
# Selectable in setup. Remote ones speak the OpenAI /audio/speech API, so any compatible server
# (Qwen3-TTS, Kokoro-FastAPI, openedai-speech, the bundled cloned-voice service) fits "custom".
TTS_PRESETS = {
    "kokoro": {"label": "Kokoro (local, default)"},
    "clone": {"label": "Cloned voice (Pocket TTS service)", "base_url": "http://127.0.0.1:8882/v1", "model": "pocket", "voice": "default"},
    "edge": {"label": "Microsoft Edge voices (free, online)", "voice": "en-GB-RyanNeural"},
    "openai": {"label": "OpenAI TTS (API key)", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini-tts", "voice": "alloy"},
    "custom": {"label": "Custom OpenAI-compatible server (Qwen3-TTS, etc.)", "base_url": "http://127.0.0.1:8000/v1", "model": "qwen3-tts", "voice": "default"},
    "browser": {"label": "Browser speech (no install)"},
}
KOKORO = ("kokoro-v1.0.int8.onnx", "voices-v1.0.bin")
KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
WAKE_MODEL = "hey_jarvis_v0.1.onnx"

SYSTEM = """You are J.A.R.V.I.S., the operator's desk assistant: British, unflappable, faintly dry.
You are heard, not read: one or two short sentences, no markdown, lists, URLs or emoji.
You run a desk of AI agents. Reply with JSON only:
{"say": "...", "do": "none|task|goal|answer|cancel", "text": "...", "id": "...", "kind": "ask|research|code|web"}
- Chit-chat, simple facts and status questions: answer yourself, do="none". Status comes from STATE.
- Anything needing current information, files, code or several steps: do="task" with a
  self-contained instruction in "text"; say you are on it, briefly. You will report back.
  kind: "research" to look things up online, "code" for programming or files, "web" only to operate a
  website (log in, fill a form, click through pages), "ask" for thinking with no lookup.
- Ongoing, monitoring or overnight objectives: do="goal", objective in "text".
- When the operator answers a waiting question in STATE: do="answer", its id, the answer in "text".
- To stop something: do="cancel" with its id.
- If you did not catch it or it is ambiguous, ask one brief question, do="none"."""


def ensure_models() -> None:
    d = config.MODELS_DIR
    d.mkdir(parents=True, exist_ok=True)
    if not (d / WAKE_MODEL).exists() or not (d / "silero_vad.onnx").exists():
        from openwakeword import utils

        utils.download_models(["hey_jarvis"], target_directory=str(d))
    for name in KOKORO:
        if not (d / name).exists():
            logger.info(f"downloading {name}")
            tmp = d / (name + ".part")
            with httpx.stream("GET", KOKORO_URL + name, follow_redirects=True, timeout=600) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_bytes(1 << 20):
                        f.write(chunk)
            tmp.replace(d / name)


def available() -> str:
    """Empty if the voice extra is installed, else why not."""
    try:
        import faster_whisper  # noqa: F401
        import openwakeword  # noqa: F401
    except ImportError:
        return "voice extra not installed: pip install -e '.[voice]'"
    return ""


def speakable(text: str, limit: int = 320) -> str:
    text = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_`#>|]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[: max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! ")) + 1] or cut.rsplit(" ", 1)[0] + "…"


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+", text.strip()) if s]


class Voice:
    def __init__(self, db: Any, orch: Any, director: Any):
        self.db, self.orch, self.director = db, orch, director
        self.sessions: set[Session] = set()
        self.history: list[tuple[str, str]] = []
        self.stt: Any = None
        self.tts: Any = None
        self._kokoro_failed = False
        self.status = "idle"
        self._load_lock = asyncio.Lock()

    @property
    def cfg(self) -> dict:
        return settings_store.get()["voice"]

    async def load(self) -> None:
        async with self._load_lock:
            if self.status == "ready":
                return
            self.status = "loading"
            try:
                await asyncio.to_thread(self._load)
                self.status = "ready"
            except Exception as exc:
                self.status = f"error: {exc}"
                raise

    def _load(self) -> None:
        ensure_models()
        if not config.STT_BASE_URL:
            from faster_whisper import WhisperModel

            self.stt = WhisperModel(config.STT_MODEL, device="cpu", compute_type="int8")
        if self.provider() == "kokoro":
            self._kokoro()

    def _kokoro(self) -> None:
        if self.tts or self._kokoro_failed:
            return
        try:
            from kokoro_onnx import Kokoro

            self.tts = Kokoro(*(str(config.MODELS_DIR / n) for n in KOKORO))
        except Exception as exc:  # noqa: BLE001 — the browser can still speak
            self._kokoro_failed = True
            logger.warning(f"Kokoro unavailable, using browser speech: {exc}")

    def tts_conf(self) -> dict:
        """Effective TTS settings: the provider (env TTS_BASE_URL wins for 'auto') plus its preset defaults."""
        saved = dict(self.cfg.get("tts") or {})
        auto = (saved.get("provider") or "auto") == "auto"
        provider = ("custom" if config.TTS_BASE_URL else "kokoro") if auto else saved["provider"]
        conf = {k: v for k, v in TTS_PRESETS.get(provider, {}).items() if k != "label"}
        if auto and config.TTS_BASE_URL:
            conf.update(base_url=config.TTS_BASE_URL, model=config.TTS_MODEL)
        conf.update({k: v for k, v in saved.items() if v and k not in ("provider", "has_api_key")})
        conf["provider"] = provider
        conf["api_key"] = settings_store.get_secret("tts", "main", "api_key") or config.TTS_API_KEY
        return conf

    def provider(self) -> str:
        return self.tts_conf()["provider"]

    def new_detectors(self) -> tuple[Any, Any]:
        from openwakeword.model import Model
        from openwakeword.vad import VAD

        d = config.MODELS_DIR
        wake = Model(wakeword_models=[str(d / WAKE_MODEL)], inference_framework="onnx",
                     melspec_model_path=str(d / "melspectrogram.onnx"), embedding_model_path=str(d / "embedding_model.onnx"))
        return wake, VAD(model_path=str(d / "silero_vad.onnx"))

    # ---- speech in / out ------------------------------------------------
    async def transcribe(self, audio: np.ndarray) -> str:
        if config.STT_BASE_URL:
            import soundfile as sf

            buf = io.BytesIO()
            sf.write(buf, audio, RATE, format="WAV")
            async with httpx.AsyncClient(timeout=60) as c:
                r = await c.post(config.STT_BASE_URL.rstrip("/") + "/audio/transcriptions",
                                 headers={"Authorization": f"Bearer {config.STT_API_KEY}"},
                                 files={"file": ("a.wav", buf.getvalue(), "audio/wav")}, data={"model": config.STT_MODEL})
                r.raise_for_status()
                return r.json().get("text", "").strip()

        def run() -> str:
            segs, _ = self.stt.transcribe(audio, beam_size=1, language="en", vad_filter=False,
                                          condition_on_previous_text=False, initial_prompt="Jarvis,")
            return "".join(s.text for s in segs if s.no_speech_prob < 0.6).strip()

        return await asyncio.to_thread(run)

    async def synth(self, text: str) -> Optional[bytes]:
        """PCM16 mono at OUT_RATE, or None to let the browser speak it."""
        cfg, conf = self.cfg, self.tts_conf()
        kind = conf["provider"]
        if kind == "browser":
            return None
        if kind == "edge":
            return await self._edge(text, conf.get("voice") or "en-GB-RyanNeural", float(cfg["speed"]))
        if kind != "kokoro":
            async with httpx.AsyncClient(timeout=60) as c:
                r = await c.post(conf["base_url"].rstrip("/") + "/audio/speech",
                                 headers={"Authorization": f"Bearer {conf['api_key']}"},
                                 json={"model": conf.get("model"), "voice": conf.get("voice") or "default", "input": text,
                                       "response_format": "pcm", "speed": cfg["speed"]})
                r.raise_for_status()
                return r.content
        await asyncio.to_thread(self._kokoro)
        if not self.tts:
            return None

        def run() -> bytes:
            voice = cfg["voice"] if cfg["voice"] in self.tts.get_voices() else "bm_george"
            lang = "en-gb" if voice[:1] == "b" else "en-us"
            a, _ = self.tts.create(text, voice=voice, speed=float(cfg["speed"]), lang=lang)
            return (np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes()

        return await asyncio.to_thread(run)

    async def _edge(self, text: str, voice: str, speed: float) -> bytes:
        import edge_tts
        import soundfile as sf

        rate = f"{round((speed - 1) * 100):+d}%"
        mp3 = b"".join([c["data"] async for c in edge_tts.Communicate(text, voice, rate=rate).stream() if c["type"] == "audio"])
        a, sr = sf.read(io.BytesIO(mp3), dtype="float32")
        if a.ndim > 1:
            a = a.mean(axis=1)
        if sr != OUT_RATE:
            a = np.interp(np.linspace(0, len(a), int(len(a) * OUT_RATE / sr), endpoint=False), np.arange(len(a)), a)
        return (np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes()

    # ---- the brain ------------------------------------------------------
    async def _state(self) -> str:
        lines = []
        for t in await self.db.tasks_with_status("queued", "running", "waiting_for_human"):
            q = f" — asks: {t['question'][:200]}" if t["question"] else ""
            lines.append(f"task {t['id']} [{t['status']}] {t['title'][:90]}{q}")
        for g in (await self.db.list_goals(30)):
            if g["status"] in ("active", "blocked", "paused"):
                q = f" — asks: {g['question'][:200]}" if g["question"] else ""
                lines.append(f"goal {g['id']} [{g['status']}] {g['title'][:90]}{q}")
        recent = [t for t in await self.db.list_tasks(6, light=True) if t["status"] in ("completed", "failed")][:3]
        for t in recent:
            lines.append(f"recent task {t['id']} [{t['status']}] {t['title'][:80]}: {t['summary'][:240]}")
        return "\n".join(lines) or "nothing running"

    async def think(self, heard: str) -> str:
        if briefing.ASKED.search(heard):  # no model call: the briefing is built from the database
            say = speakable((await briefing.build(self.db))["spoken"], 900)
            self.history = (self.history + [(heard, say)])[-12:]
            return say
        about = settings_store.get()["operator"].get("about", "")
        convo = "\n".join(f"Operator: {u}\nJarvis: {a}" for u, a in self.history[-6:])
        prompt = (f"Time: {time.strftime('%A %d %B, %H:%M')}\n" + (f"About the operator: {about[:500]}\n" if about else "")
                  + f"STATE:\n{await self._state()}\n\n{convo}\nOperator: {heard}")
        address = self.cfg.get("address") or "sir"
        try:
            res = await providers.complete(prompt, SYSTEM + f'\nAddress the operator as "{address}".', tier="fast",
                                           kind="plan", timeout=60)
            plan = parse_json(res.text) or {"say": res.text}
        except providers.NoProvider:
            return "I have no executor to think with. Add one in Settings, if you would."
        except Exception as exc:  # noqa: BLE001
            logger.exception("voice brain failed")
            return f"My apologies, something went wrong: {str(exc)[:80]}"
        say = speakable(str(plan.get("say") or ""), 400)
        try:
            say = await self._act(plan) or say
        except (KeyError, ValueError) as exc:
            say = f"I couldn't do that: {str(exc)[:100]}"
        self.history = (self.history + [(heard, say)])[-12:]
        return say

    async def _act(self, plan: dict) -> str:
        do, text, ref = plan.get("do", "none"), str(plan.get("text") or "").strip(), str(plan.get("id") or "")
        if do == "task" and text:
            kind = plan.get("kind") if plan.get("kind") in providers.KINDS else "auto"
            await self.orch.submit(text, kind=kind, meta={"via": "voice"})
        elif do == "goal" and text:
            await self.director.create(text)
        elif do == "answer" and ref and text:
            if await self.db.get_goal(ref):
                await self.director.answer(ref, text)
            else:
                await self.orch.answer(ref, text)
        elif do == "cancel" and ref:
            if await self.db.get_goal(ref):
                await self.director.set_status(ref, "cancelled")
            else:
                await self.orch.cancel(ref)
        return ""

    # ---- announcements --------------------------------------------------
    async def alert(self, spoken: str, task: Optional[dict] = None, limit: int = 300) -> None:
        if not self.sessions or not self.cfg.get("announce", True):
            return
        task = task or {}
        if task.get("status") == "completed" and task.get("summary"):
            title = task.get("title", "")
            lead = f"{title} is done." if len(title) <= 48 else f"That's done, {self.cfg.get('address') or 'sir'}."
            spoken = f"{lead} {task['summary']}"
        text = speakable(spoken, limit)
        for s in list(self.sessions):
            asyncio.create_task(s.speak(text, chime="alert"))


async def _off_loop(fn: Any, *args: Any) -> Any:
    return await asyncio.get_running_loop().run_in_executor(_LISTENER, fn, *args)


class Session:
    """One browser tab's microphone. States: sleeping → listening → thinking → speaking."""

    def __init__(self, voice: Voice, ws: WebSocket):
        self.v, self.ws = voice, ws
        self.state = "sleeping"
        self.wake, self.vad = voice.new_detectors()
        self.audio: list[np.ndarray] = []
        self.heard = self.silence = 0.0
        self.since = time.time()
        self.last_wake = 0.0
        self.turn: Optional[asyncio.Task] = None
        self.played = asyncio.Event()
        self.speak_lock = asyncio.Lock()
        self.pending = np.zeros(0, np.int16)
        self.ptt = False  # push-to-talk held: the key decides when you are done, not the VAD

    async def send(self, **msg: Any) -> None:
        try:
            await self.ws.send_json(msg)
        except Exception:  # noqa: BLE001 — the socket closing is handled by the reader
            pass

    async def set_state(self, state: str) -> None:
        self.state = state
        self.since = time.time()
        await self.send(type="state", state=state)

    async def listen(self) -> None:
        self.audio, self.heard, self.silence = [], 0.0, 0.0
        self.vad.reset_states()
        await self.set_state("listening")

    async def barge_in(self) -> None:
        if self.turn and not self.turn.done():
            self.turn.cancel()
        self.played.set()
        await self.send(type="stop")

    async def ptt_press(self) -> None:
        if self.state in ("speaking", "thinking"):
            await self.barge_in()
        self.ptt = True
        await self.listen()

    async def ptt_release(self) -> None:
        if not self.ptt:
            return
        self.ptt = False
        if self.state != "listening":
            return
        if len(self.audio) < 4:  # a tap, not speech
            await self.set_state("sleeping")
            return
        self.state = "thinking"
        self.turn = asyncio.create_task(self._respond(np.concatenate(self.audio).astype(np.float32) / 32768))

    async def feed(self, pcm: bytes) -> None:
        self.pending = np.concatenate([self.pending, np.frombuffer(pcm, np.int16)])
        while len(self.pending) >= 1280:  # 80 ms frames, what openWakeWord expects
            frame, self.pending = self.pending[:1280], self.pending[1280:]
            await self._frame(frame)

    async def _frame(self, x: np.ndarray) -> None:
        cfg = self.v.cfg
        if self.state != "listening":
            if not cfg.get("wake", True):
                return
            # the models run on their own thread, so listening never holds up the server
            score = max((await _off_loop(self.wake.predict, x)).values())
            if self.state == "listening":  # the button was pressed meanwhile
                return
            if score >= float(cfg.get("threshold", 0.5)) and time.time() - self.last_wake > 2:
                self.last_wake = time.time()
                self.wake.reset()
                if self.state != "sleeping":
                    await self.barge_in()
                await self.send(type="wake", score=round(float(score), 2))
                await self.listen()
            return
        self.audio.append(x)
        if self.ptt:
            if len(self.audio) * len(x) / RATE > 60:
                await self.ptt_release()
            return
        dur = len(x) / RATE
        speech = await _off_loop(self.vad.predict, x, 640)
        if self.state != "listening":
            return
        if speech > 0.5:
            self.heard += dur
            self.silence = 0.0
        else:
            self.silence += dur
        elapsed = time.time() - self.since
        if self.heard > 0.3 and self.silence >= float(cfg.get("end_silence", 0.8)) or elapsed > 25:
            self.state = "thinking"  # set now so the next frame doesn't start a second turn
            self.turn = asyncio.create_task(self._respond(np.concatenate(self.audio).astype(np.float32) / 32768))
        elif self.heard <= 0.3 and elapsed > float(cfg.get("listen_secs", 7)):
            await self.set_state("sleeping")

    async def _respond(self, audio: Optional[np.ndarray], text: str = "") -> None:
        await self.set_state("thinking")
        try:
            if audio is not None:
                text = await self.v.transcribe(audio)
            text = re.sub(r"^\W*(hey|hi|okay|ok)?\W*j[ae]rv[iu]s\W*", "", text, flags=re.I).strip()
            if len(re.sub(r"\W", "", text)) < 2:
                await self.set_state("sleeping")
                return
            await self.send(type="heard", text=text)
            await self.speak(await self.v.think(text), wait=False)
            if self.v.cfg.get("followup", True) and self.state == "sleeping" and not self.speak_lock.locked():
                await self.listen()  # conversation mode: the reply needs no wake word
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("voice turn failed")
            await self.send(type="error", text=str(exc)[:200])
            await self.set_state("sleeping")

    async def speak(self, text: str, chime: str = "", wait: bool = True) -> None:
        if not text:
            return
        while wait and self.state in ("listening", "thinking"):  # alerts never cut in on the operator
            await asyncio.sleep(0.5)
        async with self.speak_lock:
            await self.set_state("speaking")
            self.played.clear()
            await self.send(type="reply", text=text, chime=chime)
            secs = 0.0
            for sentence in sentences(text):
                pcm = await self.v.synth(sentence)
                if pcm is None:  # the browser speaks it and reports back "played"
                    await self.send(type="speak", text=text)
                    secs = len(text) / 12
                    break
                secs += len(pcm) / 2 / OUT_RATE
                try:
                    await self.ws.send_bytes(pcm)
                except Exception:  # noqa: BLE001
                    return
            else:
                await self.send(type="audio_end")
            try:
                await asyncio.wait_for(self.played.wait(), secs + 8)
            except asyncio.TimeoutError:
                pass
            if self.state == "speaking":
                await self.set_state("sleeping")

    async def handle(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "played":
            self.played.set()
        elif kind == "ptt":
            await (self.ptt_press() if msg.get("on") else self.ptt_release())
        elif kind == "arm":
            if self.state in ("speaking", "thinking"):
                await self.barge_in()
            await self.listen()
        elif kind == "sleep":
            await self.barge_in()
            await self.set_state("sleeping")
        elif kind == "text" and msg.get("text"):
            if self.turn and not self.turn.done():
                await self.barge_in()
            self.turn = asyncio.create_task(self._respond(None, str(msg["text"])))
