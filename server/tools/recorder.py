"""Video recording: browser pages via the CDP screencast, the desktop via ffmpeg's screen grabber.

Browser frames arrive only when the page changes; each is stamped and the gaps become frame
durations, so a recording costs nothing while the page sits still and plays back in real time.
"""
from __future__ import annotations

import asyncio
import base64
import glob
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from server import config


def ffmpeg() -> str:
    """System ffmpeg, else the one Playwright downloads (VP8 only)."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""), str(Path.home() / "Library/Caches/ms-playwright"),
             str(Path.home() / ".cache/ms-playwright")]
    for root in filter(None, roots):
        hits = sorted(glob.glob(f"{root}/ffmpeg-*/ffmpeg-*"))
        if hits:
            return hits[-1]
    return ""


def _h264(binary: str) -> bool:
    return "ms-playwright" not in binary


def out_path(path: str, prefix: str) -> Path:
    """Where a recording goes: the caller's path, or DATA_DIR/recordings/<prefix>-<time>.mp4."""
    if path:
        p = Path(path).expanduser().resolve()
        return p if p.suffix else p.with_suffix(".mp4")
    config.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    return config.RECORDINGS_DIR.resolve() / f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.mp4"


async def _encode(listfile: Path, out: Path) -> Path:
    binary = ffmpeg()
    if not binary:
        raise RuntimeError("ffmpeg not found: install it (brew install ffmpeg / apt install ffmpeg)")
    if not _h264(binary) and out.suffix != ".webm":
        out = out.with_suffix(".webm")
    codec = (["-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
             if out.suffix != ".webm" else ["-c:v", "libvpx", "-b:v", "1M", "-pix_fmt", "yuv420p"])
    out.parent.mkdir(parents=True, exist_ok=True)
    p = await asyncio.create_subprocess_exec(
        binary, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listfile),
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-fps_mode", "vfr", *codec, str(out),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    err, _ = await p.communicate()
    if p.returncode:
        raise RuntimeError(f"ffmpeg failed: {err.decode(errors='replace')[-400:]}")
    return out


class PageRecorder:
    """Screencast one Playwright page to a video file."""

    def __init__(self, page: Any):
        self.page = page
        self.cdp: Any = None
        self.dir = Path(tempfile.mkdtemp(prefix="desk-rec-"))
        self.frames: list[tuple[float, str]] = []
        self.started = 0.0

    async def start(self) -> None:
        self.cdp = await self.page.context.new_cdp_session(self.page)
        self.cdp.on("Page.screencastFrame", self._frame)
        w, h = config.BROWSER_VIEWPORT
        await self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 75, "maxWidth": w, "maxHeight": h})
        self.started = time.time()

    def discard(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def _frame(self, ev: dict) -> None:
        name = f"f{len(self.frames):06d}.jpg"
        (self.dir / name).write_bytes(base64.b64decode(ev["data"]))
        self.frames.append((float((ev.get("metadata") or {}).get("timestamp") or time.time()), name))
        asyncio.ensure_future(self._ack(ev["sessionId"]))

    async def _ack(self, sid: int) -> None:
        try:
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": sid})
        except Exception:  # noqa: BLE001
            pass

    async def stop(self, out: Path) -> dict:
        stopped = time.time()
        try:
            await self.cdp.send("Page.stopScreencast")
            await self.cdp.detach()
        except Exception:  # noqa: BLE001
            pass  # the page may already be gone; keep what was captured
        try:
            if not self.frames:
                raise RuntimeError("no frames were captured")
            lines = ["ffconcat version 1.0"]
            for i, (ts, name) in enumerate(self.frames):
                nxt = self.frames[i + 1][0] if i + 1 < len(self.frames) else max(stopped, ts + 0.5)
                lines += [f"file '{self.dir / name}'", f"duration {max(nxt - ts, 0.04):.3f}"]
            lines.append(f"file '{self.dir / self.frames[-1][1]}'")  # concat drops the last entry's duration otherwise
            listfile = self.dir / "list.txt"
            listfile.write_text("\n".join(lines))
            out = await _encode(listfile, out)
            return {"path": str(out), "seconds": round(stopped - self.started, 1), "frames": len(self.frames)}
        finally:
            self.discard()


class ScreenRecorder:
    """Record the desktop with ffmpeg (avfoundation on macOS, x11grab on Linux)."""

    def __init__(self) -> None:
        self.proc: Optional[asyncio.subprocess.Process] = None
        self.out: Optional[Path] = None
        self.started = 0.0

    @staticmethod
    async def _mac_screen() -> str:
        p = await asyncio.create_subprocess_exec(ffmpeg(), "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", "",
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out = (await p.communicate())[0].decode(errors="replace")
        for line in out.splitlines():
            if "Capture screen 0" in line and "[" in line:
                return line.rsplit("[", 1)[1].split("]")[0]
        raise RuntimeError("no screen capture device (grant Screen Recording to the app running desk)")

    async def start(self, out: Path) -> None:
        binary = ffmpeg()
        if not binary or not _h264(binary):
            raise RuntimeError("desktop recording needs a system ffmpeg (brew install ffmpeg / apt install ffmpeg)")
        if sys.platform == "darwin":
            src = ["-f", "avfoundation", "-capture_cursor", "1", "-framerate", "15", "-i", f"{await self._mac_screen()}:none"]
        else:
            src = ["-f", "x11grab", "-framerate", "15", "-i", os.environ.get("DISPLAY", ":0")]
        out.parent.mkdir(parents=True, exist_ok=True)
        self.out = out.with_suffix(".mp4")
        self.proc = await asyncio.create_subprocess_exec(
            binary, "-y", "-loglevel", "error", *src, "-vf", "scale=trunc(iw/4)*2:trunc(ih/4)*2" if sys.platform == "darwin" else "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(self.out),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        self.started = time.time()
        await asyncio.sleep(1.0)
        if self.proc.returncode is not None:
            err = (await self.proc.stderr.read()).decode(errors="replace")
            self.proc = None
            raise RuntimeError(f"screen recording failed to start: {err[-300:] or 'ffmpeg exited'}")

    async def stop(self) -> dict:
        if not self.proc:
            raise RuntimeError("not recording")
        proc, self.proc = self.proc, None
        try:
            proc.stdin.write(b"q")
            await proc.stdin.drain()
            await asyncio.wait_for(proc.wait(), 20)
        except Exception:  # noqa: BLE001
            proc.terminate()
            await proc.wait()
        if not self.out or not self.out.exists():
            raise RuntimeError("recording produced no file")
        return {"path": str(self.out), "seconds": round(time.time() - self.started, 1)}
