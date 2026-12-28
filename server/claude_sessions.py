"""Read the user's Claude Code sessions (transcripts on this box).

Claude Code writes one JSONL per session under ~/.claude/projects/<project-slug>/<uuid>.jsonl.
This module turns those into a compact digest — never raw transcripts — so the voice router
can answer "what did I work on yesterday" without blowing up its context.
"""
from __future__ import annotations

import calendar
import json
import os
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Collection, Optional

from server import config

SESSIONS_DIR = config.CLAUDE_PROJECTS_DIR
MAX_PROMPT = 150
MAX_REPLY = 130
MAX_LINE_BYTES = 400_000  # skip gigantic tool-result lines


@dataclass
class Session:
    path: str
    session_id: str
    cwd: str = ""
    started: float = 0.0
    ended: float = 0.0
    turns: int = 0
    first_prompt: str = ""
    last_reply: str = ""

    @property
    def project(self) -> str:
        """Human project name: /home/claude/projects/<name>/… → <name>."""
        cwd = self.cwd or ""
        if "/projects/" in cwd:
            rest = cwd.split("/projects/", 1)[1]
            return rest.split("/")[0] or "projects"
        if cwd:
            return Path(cwd).name
        slug = Path(self.path).parent.name.lstrip("-")
        return slug.split("-")[0] if "-" in slug else slug[-40:]


def _blocks_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                out.append(str(b["text"]))
        return "\n".join(out)
    return ""


def _short(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


@dataclass
class _Read:
    """How far a transcript has been read. They only grow, and to many MB, so a changed one is continued, not reread."""
    mtime: float
    offset: int
    session: Optional[Session]
    ours: bool = False  # a desk worker's own session


_parsed: dict[str, _Read] = {}
_reading = threading.Lock()  # scans run in worker threads; two must not continue the same file at once


def _parse_cached(path: Path, mtime: float) -> Optional[Session]:
    with _reading:
        hit = _parsed.get(str(path))
        if not hit or hit.mtime != mtime:
            hit = _parsed[str(path)] = _continue(path, mtime, hit)
    s = hit.session
    return s if s and (s.first_prompt or s.last_reply) else None


def _continue(path: Path, mtime: float, prev: Optional[_Read]) -> _Read:
    try:
        size = path.stat().st_size
        if prev and prev.ours and size >= prev.offset:
            return _Read(mtime, prev.offset, None, True)
        if prev and prev.session and size >= prev.offset:
            s, offset = replace(prev.session), prev.offset
        else:
            s, offset = Session(path=str(path), session_id=path.stem), 0
        with path.open("rb") as fh:
            fh.seek(offset)
            for raw in fh:
                if len(raw) <= MAX_LINE_BYTES:
                    try:
                        rec = json.loads(raw)
                    except ValueError:
                        if not raw.endswith(b"\n"):
                            break  # still being written: read it next time
                        rec = None
                    if isinstance(rec, dict) and not _add(s, rec):
                        return _Read(mtime, offset, None, True)
                offset += len(raw)
        return _Read(mtime, offset, s)
    except Exception:  # noqa: BLE001 — an unreadable transcript is just not listed
        return _Read(mtime, 0, None)


def _add(s: Session, rec: dict) -> bool:
    """Take one transcript record into the digest. False: this is one of desk's own worker sessions, not the operator's work."""
    ts = rec.get("timestamp")
    if ts:
        try:
            t = calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
            s.started = s.started or t
            s.ended = max(s.ended, t)
        except (TypeError, ValueError):
            pass
    if rec.get("cwd") and not s.cwd:
        s.cwd = str(rec["cwd"])
        if s.cwd.startswith((str(config.WORKDIR_ROOT), str(config.DATA_DIR))):
            return False
    msg = rec.get("message")
    text = _blocks_text(msg.get("content")) if isinstance(msg, dict) else ""
    if not text:
        return True
    if rec.get("type") == "user":
        if not text.startswith(("<", "Caveat:", "This session is being continued")):
            s.turns += 1
            s.first_prompt = s.first_prompt or _short(text, MAX_PROMPT)
    elif rec.get("type") == "assistant":
        s.last_reply = _short(text, MAX_REPLY)
    return True


def scan(days: float = 7, limit: int = 40, skip: Collection[str] = ()) -> list[Session]:
    """The most recent sessions, leaving out the ids in `skip` without opening their files."""
    if not SESSIONS_DIR.exists():
        return []
    cutoff = time.time() - days * 86400
    out: list[Session] = []
    paths = []
    for path in SESSIONS_DIR.glob("*/*.jsonl"):
        if path.stem in skip:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            paths.append((mtime, path))
    # newest first, so the limit keeps the most recent sessions rather than glob order
    for mtime, path in sorted(paths, reverse=True)[: limit * 2]:
        s = _parse_cached(path, mtime)
        if s:
            out.append(s)
    out.sort(key=lambda s: s.ended or os.path.getmtime(s.path), reverse=True)
    return out[:limit]


def _ago(ts: float) -> str:
    if not ts:
        return "unknown"
    d = time.time() - ts
    if d < 3600:
        return f"{int(d // 60)}m ago"
    if d < 86400:
        return f"{int(d // 3600)}h ago"
    return f"{int(d // 86400)}d ago"


def digest(days: float = 2, limit: int = 6, max_chars: int = 1600) -> str:
    """Compact, human-readable roll-up of recent sessions."""
    sessions = scan(days=days, limit=limit)
    if not sessions:
        return f"No Claude Code sessions touched in the last {days:g} days."
    total_turns = sum(s.turns for s in sessions)
    lines = [f"{len(sessions)} recent Claude Code session(s), {total_turns} operator turns:"]
    used = len(lines[0])
    for s in sessions:
        entry = (
            f"- {_ago(s.ended)} · {s.project} · {s.turns} turns · "
            f"asked: {s.first_prompt}"
        )
        if s.last_reply and s.last_reply != s.first_prompt:
            entry += f" | last said: {s.last_reply}"
        if used + len(entry) > max_chars:
            lines.append("- …more sessions omitted")
            break
        used += len(entry)
        lines.append(entry)
    return "\n".join(lines)
