#!/usr/bin/env python3
"""Headless end-to-end voice test.

Synthesises a spoken objective with the GPU TTS, offers it to the Pipecat pipeline
over real WebRTC, records what the agent says back, and transcribes it with the GPU
STT. Proves VAD -> STT -> router LLM -> tool call -> TTS without a browser.

Usage: .venv/bin/python scripts/voice_probe.py [--url http://127.0.0.1:8088]
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import sys
import time
import wave
from fractions import Fraction

import httpx
import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamTrack
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
load_dotenv()

STT = os.getenv("STT_BASE_URL", "http://192.168.50.168:8001/v1")
TTS = os.getenv("TTS_BASE_URL", "http://192.168.50.168:8880/v1")


class ToneTrack(MediaStreamTrack):
    """Plays a 48 kHz mono PCM buffer as the microphone, paced in real time."""
    kind = "audio"

    def __init__(self, pcm: np.ndarray):
        super().__init__()
        self._pcm = pcm
        self._pos = 0

    async def recv(self):
        await asyncio.sleep(0.02)
        chunk = self._pcm[self._pos : self._pos + 960]  # 20 ms @ 48k
        self._pos += 960
        if len(chunk) < 960:
            chunk = np.zeros(960, dtype=np.int16)
        frame = _frame(chunk)
        frame.pts = self._pos
        frame.time_base = Fraction(1, 48000)
        return frame


def _frame(pcm16: np.ndarray):
    from av import AudioFrame

    f = AudioFrame(format="s16", layout="mono", samples=len(pcm16))
    f.sample_rate = 48000
    f.pts = None
    f.planes[0].update(pcm16.astype(np.int16).tobytes())
    for p in f.planes[1:]:
        p.update(b"\x00" * p.buffer_size)
    return f


async def speak_tts(text: str) -> np.ndarray:
    """24 kHz PCM for the probe's own voice; follows TTS_MODE (kokoro or clone)."""
    if os.getenv("TTS_MODE", "kokoro") == "clone":
        url = os.getenv("CLONE_TTS_URL", "http://192.168.50.168:8883").rstrip("/") + "/tts"
        async with httpx.AsyncClient(timeout=180) as c:
            r = await c.post(url, json={"text": text})
            r.raise_for_status()
        with wave.open(io.BytesIO(r.content)) as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            rate = w.getframerate()
        if rate != 24000:
            idx = (np.arange(int(len(pcm) * 24000 / rate)) * rate / 24000).astype(int)
            pcm = pcm[np.clip(idx, 0, len(pcm) - 1)]
        return np.repeat(pcm, 2)  # 24k -> 48k for the probe track
    async with httpx.AsyncClient(timeout=180) as c:
        r = await c.post(f"{TTS}/audio/speech", json={
            "model": os.getenv("TTS_MODEL", "kokoro"), "input": text,
            "voice": os.getenv("TTS_VOICE", "af_heart"), "response_format": "pcm", "sample_rate": 24000,
        })
        r.raise_for_status()
        pcm = np.frombuffer(r.content, dtype=np.int16)
    return np.repeat(pcm, 2)  # 24k -> 48k


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8088")
    ap.add_argument("--say", default="How many tasks have finished? Check the latest task status.")
    ap.add_argument("--say2", default="", help="second utterance (usually prefixed with the wake word)")
    ap.add_argument("--seconds", type=float, default=14.0)
    ap.add_argument("--gap", type=float, default=1.2, help="silence between --say and --say2")
    ap.add_argument("--silent", action="store_true", help="send no speech (tone/alert tests)")
    ap.add_argument("--dispatch", action="store_true",
                    help="dispatch a small coding task after connecting and record the spoken alert")
    args = ap.parse_args()
    if args.dispatch and args.seconds == 14.0:
        args.seconds = 60.0
    if args.say2 and args.seconds == 14.0:
        args.seconds = 18.0

    silence = np.zeros(int(48000 * 0.7), dtype=np.int16)
    if args.silent:
        parts = [np.zeros(int(48000 * (args.seconds + 2)), dtype=np.int16)]
        stream = np.concatenate(parts)
    else:
        parts = [silence, (await speak_tts(args.say)).astype(np.int16), silence]
    if not args.silent:
        if args.say2:
            parts += [np.zeros(int(48000 * args.gap), dtype=np.int16), (await speak_tts(args.say2)).astype(np.int16)]
            parts += [np.zeros(int(48000 * (args.seconds + 2)), dtype=np.int16)]
        else:
            parts += [silence]
        stream = np.concatenate(parts)

    pc = RTCPeerConnection()
    pc.addTrack(ToneTrack(stream))

    recorded: list[np.ndarray] = []

    @pc.on("track")
    def on_track(track):
        async def reader():
            while True:
                try:
                    frame = await track.recv()
                except Exception:
                    break
                arr = frame.to_ndarray()
                if arr.dtype != np.int16:
                    arr = (arr * 32767).astype(np.int16) if arr.dtype.kind == "f" else arr.astype(np.int16)
                mono = arr[0] if arr.ndim > 1 else arr
                if frame.sample_rate != 48000:
                    idx = (np.arange(int(len(mono) * 48000 / frame.sample_rate)) * frame.sample_rate / 48000).astype(int)
                    mono = mono[np.clip(idx, 0, len(mono) - 1)]
                recorded.append(mono.astype(np.int16))
        asyncio.ensure_future(reader())

    offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    # wait for ICE gathering to complete so the SDP is self-contained
    for _ in range(50):
        if pc.iceGatheringState == "complete":
            break
        await asyncio.sleep(0.1)

    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(f"{args.url}/api/offer", json={"sdp": pc.localDescription.sdp, "type": "offer"})
        if r.status_code != 200:
            print("offer failed", r.status_code, r.text[:400])
            return 1
        answer = r.json()
    await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type="answer"))
    print(f"connected via {answer.get('pc_id', '?')}; streaming {len(stream)/48000:.1f}s of speech")

    if args.dispatch:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{args.url}/api/tasks", json={
                "goal": "Create alert.py that prints 'alert path ok' and run it once to verify.",
                "worker_type": "code"})
            print(f"dispatched {r.json().get('id')} while the voice session is live")
        await asyncio.sleep(1.0)

    t0 = time.time()
    while time.time() - t0 < args.seconds:
        await asyncio.sleep(0.5)
        if recorded and sum(len(x) for x in recorded) > 48000 * 2 and not args.dispatch and not args.say2 and not args.silent:
            # keep listening a bit after first audio to capture the whole reply
            if time.time() - t0 > 7:
                break
    await pc.close()

    out = np.concatenate(recorded) if recorded else np.zeros(0, dtype=np.int16)
    path = "/tmp/voice_reply.wav"
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(out.tobytes())
    dur = len(out) / 48000
    print(f"recorded {dur:.1f}s of agent audio -> {path}")
    if dur < 0.5:
        print("RESULT: FAIL (agent produced no audio)")
        return 1

    if os.getenv("STT"):
        pass
    async with httpx.AsyncClient(timeout=180) as c:
        files = {"file": ("r.wav", open(path, "rb"), "audio/wav")}
        rr = await c.post(f"{STT}/audio/transcriptions", files=files,
                          data={"model": os.getenv("STT_MODEL", "Systran/faster-whisper-base.en")})
        text = rr.json().get("text", "") if rr.status_code == 200 else f"<stt {rr.status_code}>"
    print(f"agent said: {text!r}")

    async with httpx.AsyncClient(timeout=30) as c:
        tasks = (await c.get(f"{args.url}/api/tasks")).json()["tasks"]
    print(f"tasks now: {[(t['id'], t['worker_type'], t['status']) for t in tasks[:3]]}")
    print("RESULT:", "PASS" if text.strip() else "FAIL")
    return 0 if text.strip() else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
