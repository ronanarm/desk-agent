"""Kyutai Pocket TTS (100M, CPU) with zero-shot cloning of /voices/reference.wav.

POST /tts -> WAV, and the OpenAI-compatible POST /v1/audio/speech -> 24 kHz PCM16 that the desk
uses when TTS_BASE_URL=http://127.0.0.1:8882/v1.
"""
import io
import os
import threading

import soundfile as sf
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from pocket_tts import TTSModel

REFERENCE = os.getenv("REFERENCE_WAV", "/voices/reference.wav")

app = FastAPI()
state: dict = {"model": None, "voice": None, "error": None}


def load() -> None:
    try:
        model = TTSModel.load_model()
        if os.path.exists(REFERENCE):
            voice = model.get_state_for_audio_prompt(REFERENCE)
        else:
            # no reference clip: fall back to a stock voice so the stack still talks
            voice = model.get_state_for_audio_prompt(os.getenv("FALLBACK_VOICE", "marius"))
        model.generate_audio(voice, "Systems nominal, sir.")  # warm
        state.update(model=model, voice=voice)
        print("pocket-tts ready", flush=True)
    except Exception as exc:  # noqa: BLE001
        state["error"] = str(exc)
        print(f"load failed: {exc}", flush=True)


@app.on_event("startup")
def startup() -> None:
    threading.Thread(target=load, daemon=True).start()


class Req(BaseModel):
    text: str
    speaker_wav: str | None = None
    speed: float | None = None


@app.get("/health")
def health() -> dict:
    return {"ok": state["model"] is not None, "model": "pocket-tts", "error": state["error"]}


@app.post("/tts")
def tts(req: Req) -> Response:
    model = state["model"]
    if model is None:
        raise HTTPException(503, state["error"] or "model loading")
    text = (req.text or "").strip()[:600]
    if not text:
        raise HTTPException(400, "empty text")
    audio = model.generate_audio(state["voice"], text)
    buf = io.BytesIO()
    sf.write(buf, audio.numpy(), model.sample_rate, format="WAV")
    return Response(content=buf.getvalue(), media_type="audio/wav")


class SpeechReq(BaseModel):
    input: str
    model: str | None = None
    voice: str | None = None
    response_format: str | None = "pcm"
    speed: float | None = None


@app.post("/v1/audio/speech")
def speech(req: SpeechReq) -> Response:
    import numpy as np
    from scipy.signal import resample_poly

    model = state["model"]
    if model is None:
        raise HTTPException(503, state["error"] or "model loading")
    text = (req.input or "").strip()[:600]
    if not text:
        raise HTTPException(400, "empty text")
    audio = model.generate_audio(state["voice"], text).numpy()
    if model.sample_rate != 24000:
        audio = resample_poly(audio, 24000, model.sample_rate)
    if req.response_format == "wav":
        buf = io.BytesIO()
        sf.write(buf, audio, 24000, format="WAV")
        return Response(content=buf.getvalue(), media_type="audio/wav")
    return Response(content=(np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes(), media_type="audio/pcm")
