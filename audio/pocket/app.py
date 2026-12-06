"""Kyutai Pocket TTS (100M, CPU) with zero-shot cloning: POST /tts -> WAV."""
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
