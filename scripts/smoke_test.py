#!/usr/bin/env python3
"""End-to-end smoke test: health, speech round-trip, one real coding task.

Usage: .venv/bin/python scripts/smoke_test.py [--url http://127.0.0.1:8088] [--no-task]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

import httpx
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
load_dotenv()

OK, BAD = "\033[32mOK\033[0m", "\033[31mFAIL\033[0m"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8088")
    ap.add_argument("--no-task", action="store_true")
    args = ap.parse_args()
    failures = 0

    async with httpx.AsyncClient(timeout=180) as c:
        # 1. health
        h = (await c.get(f"{args.url}/api/health")).json()
        print(f"[health] {h}")
        for k, v in h["checks"].items():
            print(f"  {k}: {v} {OK if v == 'ok' else BAD}")
            failures += v != "ok"

        # 2. TTS -> STT round trip (proves both GPU services work)
        stt = os.getenv("STT_BASE_URL", "http://192.168.50.168:8001/v1")
        tts = os.getenv("TTS_BASE_URL", "http://192.168.50.168:8880/v1")
        phrase = "The desk agent speech pipeline is working."
        r = await c.post(f"{tts}/audio/speech", json={
            "model": os.getenv("TTS_MODEL", "kokoro"), "input": phrase,
            "voice": os.getenv("TTS_VOICE", "af_heart"), "response_format": "mp3",
        })
        if r.status_code == 200:
            r2 = await c.post(f"{stt}/audio/transcriptions",
                             files={"file": ("t.mp3", r.content, "audio/mpeg")},
                             data={"model": os.getenv("STT_MODEL", "Systran/faster-whisper-base.en")})
            text = r2.json().get("text", "") if r2.status_code == 200 else ""
            good = "desk agent" in text.lower()
            print(f"[speech] tts->stt: {text!r} {OK if good else BAD}")
            failures += not good
        else:
            print(f"[speech] TTS failed {r.status_code} {BAD}")
            failures += 1

        # 3. router model with tool calling
        router = os.getenv("ROUTER_BASE_URL", "http://192.168.50.168:11434/v1")
        rr = await c.post(f"{router}/chat/completions", json={
            "model": os.getenv("ROUTER_MODEL", "qwen2.5:3b-instruct"),
            "messages": [{"role": "user", "content": "Say the single word: ready"}], "max_tokens": 8,
        })
        print(f"[router] {rr.status_code} {rr.json()['choices'][0]['message']['content'][:40]!r}")
        failures += rr.status_code != 200

        if args.no_task:
            print("\nRESULT:", "PASS" if not failures else f"{failures} failure(s)")
            return 0 if not failures else 1

        # 4. dispatch a real coding task and follow it to a terminal state
        t0 = time.time()
        task = (await c.post(f"{args.url}/api/tasks", json={
            "goal": "Create hello.py that prints 'desk agent ok' and run it once to verify.",
            "worker_type": "code",
        })).json()
        print(f"[task] dispatched {task['id']} -> {task['status']}")
        last = ""
        while time.time() - t0 < 600:
            await asyncio.sleep(4)
            t = (await c.get(f"{args.url}/api/tasks/{task['id']}")).json()
            if t["status"] != last:
                last = t["status"]
                print(f"  {int(time.time()-t0):3d}s {t['status']}: {(t['summary'] or t['question'])[:100]}")
            if t["status"] in ("completed", "failed", "cancelled"):
                print(f"[task] final: {t['status']} — {t['summary'][:200]}")
                failures += t["status"] != "completed"
                break
        else:
            print("[task] timeout waiting for completion")
            failures += 1

    print("\nRESULT:", "PASS" if not failures else f"{failures} failure(s)")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
