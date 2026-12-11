"""Computer use on the machine desk runs on: screenshots plus mouse and keyboard, in the action
vocabulary of Anthropic's computer-use tool (left_click, type, key "ctrl+s", scroll, …).

Screenshots are scaled to at most ~1.15 MP (what vision models read best) and every coordinate is
in that screenshot's pixels; this module maps them back to the screen.

macOS: screencapture + Quartz events. The app running desk needs Screen Recording and Accessibility
(System Settings → Privacy & Security). Linux: xdotool on $DISPLAY (Xvfb works for a headless box),
screenshots through ffmpeg's x11grab.
"""
from __future__ import annotations

import asyncio
import base64
import io
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

from .recorder import ScreenRecorder, ffmpeg, out_path

MAX_PIXELS = 1_150_000
MAX_EDGE = 1568
MAC = sys.platform == "darwin"
_lock = asyncio.Lock()
_scale = {"f": 1.0}  # screen points per screenshot pixel, from the latest screenshot
recorder = ScreenRecorder()

ACTIONS = ("screenshot", "left_click", "right_click", "middle_click", "double_click", "triple_click", "mouse_move",
           "left_click_drag", "left_mouse_down", "left_mouse_up", "scroll", "type", "key", "hold_key", "wait",
           "cursor_position", "zoom", "open_app", "record_start", "record_stop")


# ---- status ---------------------------------------------------------------
def status() -> dict[str, Any]:
    if MAC:
        try:
            import Quartz as Q
        except ImportError:
            return {"ok": False, "why": "install pyobjc-framework-Quartz (pip install 'desk-agent[computer]')"}
        import ctypes

        ax = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        ax.AXIsProcessTrusted.restype = ctypes.c_bool
        screen, control = bool(Q.CGPreflightScreenCaptureAccess()), bool(ax.AXIsProcessTrusted())
        missing = [n for n, ok in (("Screen Recording", screen), ("Accessibility", control)) if not ok]
        return {"ok": not missing, "platform": "macOS", "size": list(_size()), "screen_recording": screen,
                "accessibility": control, "app": _responsible_app(),
                "why": f"grant {' and '.join(missing)} to {_responsible_app()} (System Settings → Privacy & Security), "
                "then restart desk" if missing else ""}
    if sys.platform.startswith("linux"):
        if not os.environ.get("DISPLAY"):
            return {"ok": False, "platform": "Linux", "why": "no $DISPLAY: run desk inside an X session or Xvfb (see DEPLOY.md)"}
        if not shutil.which("xdotool"):
            return {"ok": False, "platform": "Linux", "why": "install xdotool"}
        if not ffmpeg():
            return {"ok": False, "platform": "Linux", "why": "install ffmpeg"}
        return {"ok": True, "platform": "Linux", "size": list(_size()), "why": ""}
    return {"ok": False, "platform": sys.platform, "why": "computer use supports macOS and Linux (X11)"}


def _responsible_app() -> str:
    """macOS attributes permissions to the app that launched desk (Terminal, iTerm…), else to python itself."""
    pid = os.getppid()
    for _ in range(12):
        try:
            out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        except Exception:  # noqa: BLE001
            break
        if not out:
            break
        ppid, comm = out.split(None, 1)
        if ".app/" in comm:
            return comm.split(".app/")[0].rsplit("/", 1)[-1]
        if ppid in ("0", "1"):
            break
        pid = int(ppid)
    return os.path.realpath(sys.executable)


def request_access() -> dict[str, Any]:
    """Ask macOS for both permissions; it shows its prompts (or adds desk to the lists to switch on)."""
    if not MAC:
        return status()
    import ctypes

    import objc
    import Quartz as Q
    from Foundation import NSDictionary

    Q.CGRequestScreenCaptureAccess()
    ax = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    opts = NSDictionary.dictionaryWithDictionary_({"AXTrustedCheckOptionPrompt": True})  # kept alive across the call
    ax.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
    ax.AXIsProcessTrustedWithOptions(objc.pyobjc_id(opts))
    return status()


def _size() -> tuple[int, int]:
    """The screen in the units input events use (points on macOS, pixels on X11)."""
    if MAC:
        import Quartz as Q

        b = Q.CGDisplayBounds(Q.CGMainDisplayID())
        return int(b.size.width), int(b.size.height)
    out = subprocess.run(["xdotool", "getdisplaygeometry"], capture_output=True, text=True, check=True).stdout.split()
    return int(out[0]), int(out[1])


def target_size(w: int, h: int) -> tuple[int, int]:
    f = min(1.0, math.sqrt(MAX_PIXELS / (w * h)), MAX_EDGE / max(w, h))
    return max(1, round(w * f)), max(1, round(h * f))


# ---- screenshots ----------------------------------------------------------
def _grab() -> Any:
    from PIL import Image

    if MAC:
        with tempfile.NamedTemporaryFile(suffix=".png") as f:
            subprocess.run(["screencapture", "-x", "-C", "-m", "-t", "png", f.name], check=True, timeout=20)
            img = Image.open(f.name)
            img.load()
    else:
        w, h = _size()
        raw = subprocess.run([ffmpeg(), "-loglevel", "error", "-f", "x11grab", "-video_size", f"{w}x{h}", "-i",
                              os.environ["DISPLAY"], "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                             capture_output=True, check=True, timeout=20).stdout
        img = Image.open(io.BytesIO(raw))
        img.load()
    return img.convert("RGB")


def screenshot() -> tuple[str, int, int]:
    """Base64 JPEG of the main screen, scaled for the model; returns (b64, width, height)."""
    w, h = _size()
    tw, th = target_size(w, h)
    img = _grab().resize((tw, th))
    _scale["f"] = w / tw
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode(), tw, th


def zoom(region: list[float]) -> str:
    """A region (x0, y0, x1, y1 in screenshot pixels) at full screen resolution."""
    img = _grab()
    w, _ = _size()
    px = img.width / w * _scale["f"]  # image pixels per screenshot pixel
    x0, y0, x1, y1 = (round(v * px) for v in region)
    crop = img.crop((max(0, x0), max(0, y0), min(img.width, x1), min(img.height, y1)))
    tw, th = target_size(*crop.size)
    buf = io.BytesIO()
    crop.resize((tw, th)).save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


# ---- input: macOS ---------------------------------------------------------
MAC_KEYS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14,
    "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27,
    "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41,
    "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "kp_enter": 76, "tab": 48, "space": 49, "backspace": 51, "delete": 117, "escape": 53,
    "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126, "page_up": 116, "prior": 116, "page_down": 121,
    "next": 121, "home": 115, "end": 119, "capslock": 57, "minus": 27, "equal": 24, "comma": 43, "period": 47,
    "slash": 44, "semicolon": 41, "apostrophe": 39, "bracketleft": 33, "bracketright": 30, "grave": 50, "backslash": 42,
    **{f"f{i}": c for i, c in enumerate((122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113), 1)},
}
MOD_CODES = {"cmd": 55, "shift": 56, "alt": 58, "ctrl": 59, "fn": 63}
MODS = {"cmd": "cmd", "command": "cmd", "super": "cmd", "meta": "cmd", "win": "cmd", "ctrl": "ctrl", "control": "ctrl",
        "alt": "alt", "option": "alt", "opt": "alt", "shift": "shift", "fn": "fn"}


def _mac_flags(mods: list[str]) -> int:
    import Quartz as Q

    bits = {"cmd": Q.kCGEventFlagMaskCommand, "ctrl": Q.kCGEventFlagMaskControl, "alt": Q.kCGEventFlagMaskAlternate,
            "shift": Q.kCGEventFlagMaskShift, "fn": Q.kCGEventFlagMaskSecondaryFn}
    f = 0
    for m in mods:
        f |= bits[m]
    return f


def _split_combo(combo: str) -> tuple[list[str], str]:
    parts = [p for p in combo.replace(" ", "").split("+") if p] or [combo]
    mods = [MODS[p.lower()] for p in parts[:-1] if p.lower() in MODS]
    key = parts[-1]
    if key.lower() in MODS:  # a bare modifier press, e.g. "shift"
        return mods, MODS[key.lower()]
    return mods, key


class _Mac:
    def __init__(self) -> None:
        import Quartz as Q

        self.Q = Q

    def _post(self, ev: Any) -> None:
        self.Q.CGEventPost(self.Q.kCGHIDEventTap, ev)

    def pos(self) -> tuple[float, float]:
        p = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return p.x, p.y

    def move(self, x: float, y: float) -> None:
        self._post(self.Q.CGEventCreateMouseEvent(None, self.Q.kCGEventMouseMoved, (x, y), 0))

    def _btn(self, button: str) -> tuple[int, int, int, int]:
        Q = self.Q
        return {"left": (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGEventLeftMouseDragged, Q.kCGMouseButtonLeft),
                "right": (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGEventRightMouseDragged, Q.kCGMouseButtonRight),
                "middle": (Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp, Q.kCGEventOtherMouseDragged, Q.kCGMouseButtonCenter)}[button]

    def button(self, x: float, y: float, button: str, down: bool, clicks: int = 1, mods: int = 0) -> None:
        d, u, _, b = self._btn(button)
        ev = self.Q.CGEventCreateMouseEvent(None, d if down else u, (x, y), b)
        self.Q.CGEventSetIntegerValueField(ev, self.Q.kCGMouseEventClickState, clicks)
        self.Q.CGEventSetFlags(ev, mods)
        self._post(ev)

    def click(self, x: float, y: float, button: str = "left", count: int = 1, mods: list[str] = ()) -> None:
        self.move(x, y)
        time.sleep(0.05)
        flags = _mac_flags(list(mods))
        for i in range(1, count + 1):
            self.button(x, y, button, True, i, flags)
            self.button(x, y, button, False, i, flags)
            time.sleep(0.06)

    def drag(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.move(x0, y0)
        self.button(x0, y0, "left", True)
        steps = 20
        for i in range(1, steps + 1):
            x, y = x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps
            self._post(self.Q.CGEventCreateMouseEvent(None, self.Q.kCGEventLeftMouseDragged, (x, y), self.Q.kCGMouseButtonLeft))
            time.sleep(0.015)
        self.button(x1, y1, "left", False)

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        self.move(x, y)
        for _ in range(max(abs(dx), abs(dy))):
            ev = self.Q.CGEventCreateScrollWheelEvent2(None, self.Q.kCGScrollEventUnitLine, 2,
                                                       -int(math.copysign(3, dy)) if dy else 0, -int(math.copysign(3, dx)) if dx else 0, 0)
            self._post(ev)
            time.sleep(0.02)

    def _kev(self, code: int, down: bool, flags: int) -> None:
        ev = self.Q.CGEventCreateKeyboardEvent(None, code, down)
        self.Q.CGEventSetFlags(ev, flags)  # always explicit: otherwise a previous combo's modifiers leak into this event
        self._post(ev)
        time.sleep(0.015)

    def key(self, combo: str, down: bool | None = None) -> None:
        mods, key = _split_combo(combo)
        if key in MOD_CODES:
            mods, code = [*mods, key], None
        else:
            code = MAC_KEYS.get(key.lower())
            if code is None:
                if len(key) == 1:  # a character with no fixed key (é, @, …)
                    return self.type(key)
                raise ValueError(f"unknown key {key!r}")
            if len(key) == 1 and key.isupper():
                mods = [*mods, "shift"]
        mods = list(dict.fromkeys(mods))
        # Real modifier key events around the key, like a keyboard sends: apps that track modifier state need them.
        if down is not False:
            for i, m in enumerate(mods):
                self._kev(MOD_CODES[m], True, _mac_flags(mods[: i + 1]))
            if code is not None:
                self._kev(code, True, _mac_flags(mods))
        if down is not True:
            if code is not None:
                self._kev(code, False, _mac_flags(mods))
            for i in reversed(range(len(mods))):
                self._kev(MOD_CODES[mods[i]], False, _mac_flags(mods[:i]))

    def type(self, text: str) -> None:
        for ch in text:
            if ch == "\n":
                self.key("Return")
                continue
            if ch == "\t":
                self.key("Tab")
                continue
            for d in (True, False):
                ev = self.Q.CGEventCreateKeyboardEvent(None, 0, d)
                self.Q.CGEventSetFlags(ev, 0)
                self.Q.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
                self._post(ev)
            time.sleep(0.008)


# ---- input: Linux / X11 ---------------------------------------------------
class _X11:
    def _x(self, *args: str) -> str:
        return subprocess.run(["xdotool", *args], capture_output=True, text=True, check=True, timeout=30).stdout

    def pos(self) -> tuple[float, float]:
        out = dict(kv.split(":") for kv in self._x("getmouselocation").split() if ":" in kv)
        return float(out["x"]), float(out["y"])

    def move(self, x: float, y: float) -> None:
        self._x("mousemove", str(round(x)), str(round(y)))

    def button(self, x: float, y: float, button: str, down: bool, clicks: int = 1, mods: int = 0) -> None:
        self.move(x, y)
        self._x("mousedown" if down else "mouseup", {"left": "1", "middle": "2", "right": "3"}[button])

    def click(self, x: float, y: float, button: str = "left", count: int = 1, mods: list[str] = ()) -> None:
        keys = [{"cmd": "super"}.get(m, m) for m in mods]
        for k in keys:
            self._x("keydown", k)
        self._x("mousemove", str(round(x)), str(round(y)), "click", "--repeat", str(count), "--delay", "80",
                {"left": "1", "middle": "2", "right": "3"}[button])
        for k in reversed(keys):
            self._x("keyup", k)

    def drag(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self._x("mousemove", str(round(x0)), str(round(y0)), "mousedown", "1", "mousemove", "--sync", str(round(x1)), str(round(y1)), "mouseup", "1")

    def scroll(self, x: float, y: float, dx: int, dy: int) -> None:
        self.move(x, y)
        for amount, (neg, pos) in ((dy, ("4", "5")), (dx, ("6", "7"))):
            if amount:
                self._x("click", "--repeat", str(abs(amount)), neg if amount < 0 else pos)

    def key(self, combo: str, down: bool | None = None) -> None:
        mods, key = _split_combo(combo)
        xkey = "+".join([*({"cmd": "super"}.get(m, m) for m in mods), key])
        self._x({None: "key", True: "keydown", False: "keyup"}[down], "--", xkey)

    def type(self, text: str) -> None:
        self._x("type", "--delay", "12", "--", text)


def _input() -> Any:
    return _Mac() if MAC else _X11()


# ---- the tool -------------------------------------------------------------
def _pt(xy: Any) -> tuple[float, float]:
    if not (isinstance(xy, (list, tuple)) and len(xy) == 2):
        raise ValueError("coordinate must be [x, y] in screenshot pixels")
    return float(xy[0]) * _scale["f"], float(xy[1]) * _scale["f"]


async def run(a: dict[str, Any]) -> dict[str, Any]:
    """One action; returns {"text": ..., "image": b64 or None}."""
    action = str(a.get("action", ""))
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    st = status()
    if not st["ok"] and action not in ("record_stop",):
        raise RuntimeError(f"computer use is unavailable: {st['why']}")
    async with _lock:
        return await asyncio.to_thread(_run, action, a) if action not in ("record_start", "record_stop", "wait") else await _async(action, a)


async def _async(action: str, a: dict[str, Any]) -> dict[str, Any]:
    if action == "wait":
        await asyncio.sleep(min(float(a.get("duration") or 1), 30))
        return _after("waited", a)
    if action == "record_start":
        if recorder.proc:
            return {"text": "already recording the screen"}
        await recorder.start(out_path(str(a.get("path") or ""), "screen"))
        return {"text": "recording the screen; call record_stop to save it"}
    rec = await recorder.stop()
    return {"text": f"saved screen recording: {rec['path']} ({rec['seconds']} s)"}


def _after(text: str, a: dict[str, Any]) -> dict[str, Any]:
    if a.get("screenshot", True) is False:
        return {"text": text}
    time.sleep(float(a.get("settle", 0.6)))
    b64, w, h = screenshot()
    return {"text": f"{text}. Screenshot {w}x{h}:", "image": b64}


def _run(action: str, a: dict[str, Any]) -> dict[str, Any]:
    io_ = _input()
    if action == "screenshot":
        b64, w, h = screenshot()
        return {"text": f"Screenshot {w}x{h} (coordinates are in these pixels):", "image": b64}
    if action == "zoom":
        return {"text": "Zoomed region:", "image": zoom(list(a.get("region") or []))}
    if action == "cursor_position":
        x, y = io_.pos()
        return {"text": f"cursor at [{round(x / _scale['f'])}, {round(y / _scale['f'])}]"}
    if action == "open_app":
        name = str(a.get("text") or "")
        if MAC:
            subprocess.run(["open", "-a", name], check=True, timeout=30)
        else:
            subprocess.Popen([name], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return _after(f"opened {name}", {**a, "settle": 1.5})
    if action == "type":
        io_.type(str(a.get("text") or ""))
        return _after("typed", a)
    if action == "key":
        for combo in str(a.get("text") or "").split():
            io_.key(combo)
        return _after(f"pressed {a.get('text')}", a)
    if action == "hold_key":
        combo = str(a.get("text") or "")
        io_.key(combo, True)
        time.sleep(min(float(a.get("duration") or 0.5), 10))
        io_.key(combo, False)
        return _after(f"held {combo}", a)
    if action == "mouse_move":
        io_.move(*_pt(a.get("coordinate")))
        return _after("moved", a)
    if action == "left_click_drag":
        x0, y0 = _pt(a.get("start_coordinate")) if a.get("start_coordinate") else io_.pos()
        io_.drag(x0, y0, *_pt(a.get("coordinate")))
        return _after("dragged", a)
    if action in ("left_mouse_down", "left_mouse_up"):
        x, y = _pt(a["coordinate"]) if a.get("coordinate") else io_.pos()
        io_.button(x, y, "left", action == "left_mouse_down")
        return _after(action.replace("_", " "), a)
    if action == "scroll":
        x, y = _pt(a["coordinate"]) if a.get("coordinate") else io_.pos()
        n = int(a.get("scroll_amount") or 3)
        d = str(a.get("scroll_direction") or "down")
        io_.scroll(x, y, {"left": -n, "right": n}.get(d, 0), {"up": -n, "down": n}.get(d, 0))
        return _after(f"scrolled {d}", a)
    # clicks
    x, y = _pt(a["coordinate"]) if a.get("coordinate") else io_.pos()
    button = {"right_click": "right", "middle_click": "middle"}.get(action, "left")
    count = {"double_click": 2, "triple_click": 3}.get(action, 1)
    mods = [MODS[m.lower()] for m in str(a.get("text") or "").replace(" ", "").split("+") if m.lower() in MODS]
    io_.click(x, y, button, count, mods)
    return _after(action.replace("_", " "), a)
