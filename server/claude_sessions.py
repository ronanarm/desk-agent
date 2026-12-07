"""Read the user's Claude Code sessions (transcripts on this box).

Claude Code writes one JSONL per session under ~/.claude/projects/<project-slug>/<uuid>.jsonl.
This module turns those into a compact digest — never raw transcripts — so the voice router
can answer "what did I work on yesterday" without blowing up its context.
"""
from __future__ import annotations

import calendar
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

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
    prompts: list[str] = field(default_factory=list)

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


_parsed: dict[str, tuple[float, Optional[Session]]] = {}


def _parse_cached(path: Path, mtime: float) -> Optional[Session]:
    hit = _parsed.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    s = _parse_session(path)
    _parsed[str(path)] = (mtime, s)
    return s


def _parse_session(path: Path) -> Optional[Session]:
    s = Session(path=str(path), session_id=path.stem)
    try:
        with path.open("r", errors="replace") as fh:
            for line in fh:
                if len(line) > MAX_LINE_BYTES:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                rtype = rec.get("type")
                ts = rec.get("timestamp")
                if ts:
                    try:
                        t = calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
                        s.started = s.started or t
                        s.ended = max(s.ended, t)
                    except Exception:
                        pass
                if rec.get("cwd") and not s.cwd:
                    s.cwd = str(rec["cwd"])
                    # the desk agent's own worker sessions are not the operator's work
                    if s.cwd.startswith(str(config.WORKDIR_ROOT)) or s.cwd.startswith(str(config.DATA_DIR)):
                        return None
                msg = rec.get("message") or {}
                text = _blocks_text(msg.get("content"))
                if not text:
                    continue
                if rtype == "user":
                    if text.startswith(("<", "Caveat:", "This session is being continued")):
                        continue
                    s.turns += 1
                    if not s.first_prompt:
                        s.first_prompt = _short(text, MAX_PROMPT)
                    s.prompts.append(_short(text, MAX_PROMPT))
                elif rtype == "assistant":
                    s.last_reply = _short(text, MAX_REPLY)
    except Exception:
        return None
    if not s.first_prompt and not s.last_reply:
        return None
    return s


def scan(days: float = 7, limit: int = 40) -> list[Session]:
    if not SESSIONS_DIR.exists():
        return []
    cutoff = time.time() - days * 86400
    out: list[Session] = []
    paths = []
    for path in SESSIONS_DIR.glob("*/*.jsonl"):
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
