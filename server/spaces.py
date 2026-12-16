"""Where a request belongs: one of your project folders, your personal space, or nowhere in particular.

The personal space is a folder (statements, notes, exports) plus read access to your mail and calendar,
handed to the executor as bounded context so it works on any executor, with or without tools.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

from loguru import logger

from . import config, settings_store

MAIL_RE = re.compile(r"\b(e-?mails?|mail|inbox|unread|replied|reply to|newsletters?|sender|from [A-Z][a-z]+)\b", re.I)
CAL_RE = re.compile(r"\b(calendar|meetings?|agenda|appointments?|schedule[ds]?|today|tomorrow|this week|next week|free time|busy)\b", re.I)
MONEY_RE = re.compile(r"\b(financ\w*|bank|budget\w*|spend\w*|spent|bills?|invoices?|receipts?|subscriptions?|tax(es)?|salary|pay(check|slip)|"
                      r"rent|mortgage|credit card|statements?|transactions?|expenses?|refunds?|savings|net worth|insurance)\b", re.I)
PERSONAL_RE = re.compile(rf"{MAIL_RE.pattern}|{CAL_RE.pattern}|{MONEY_RE.pattern}|\b(my (doctor|dentist|family|kids?|wife|husband|partner|car|house|trip|flight|health))\b", re.I)
TEXT_EXT = {".csv", ".txt", ".md", ".json", ".tsv", ".ofx", ".qif"}


def personal_dir() -> Path:
    custom = (settings_store.get().get("personal") or {}).get("folder", "")
    path = Path(custom).expanduser() if custom else config.DATA_DIR / "personal"
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def is_personal(cwd: str) -> bool:
    return bool(cwd) and Path(cwd).expanduser().resolve() == personal_dir().resolve()


def _variants(path: str) -> set[str]:
    name = Path(path.rstrip("/")).name.lower()
    return {name, name.replace("-", " "), name.replace("_", " "), name.replace("-", ""), name.replace("_", "")} - {""}


COMMON_ROOTS = ("", "code", "projects", "src", "dev", "repos", "git", "work", "workspace", "Developer", "Documents", "Projects")


def resolve_folder(path: str) -> tuple[str, list[str]]:
    """(folder, candidates) for a project path that may be stale, mistyped or written for another machine.

    An existing folder is returned as is. Otherwise folders with the same name among your projects,
    recent Claude Code folders and the usual places under home are candidates; exactly one wins.
    """
    path = (path or "").strip().strip("'\"")
    if not path:
        return "", []
    p = Path(path).expanduser()
    if p.is_dir():
        return str(p), []
    name = p.name.lower()
    if not name:
        return "", []
    known = [str(x) for x in settings_store.get().get("projects", [])]
    try:
        from . import claude_sessions
        known += [s.cwd for s in claude_sessions.scan(days=90, limit=200) if s.cwd]
    except Exception:  # noqa: BLE001 — candidates are a convenience
        pass
    home = Path.home()
    known += [str(home / root / p.name) for root in COMMON_ROOTS]
    found: dict[str, None] = {}
    for k in known:
        kp = Path(k).expanduser()
        if kp.name.lower() == name and kp.is_dir():
            found[str(kp.resolve())] = None
    cands = list(found)
    return (cands[0] if len(cands) == 1 else ""), cands


def route(text: str) -> tuple[str, str]:
    """(folder, reason). A project wins when named; else personal topics go to the personal space."""
    low = f" {text.lower()} "
    best, why = "", ""
    for proj in settings_store.get().get("projects", []):
        full = str(Path(proj).expanduser()).lower()
        if proj.lower() in low or full in low:
            return proj, f"mentions {proj}"
        for v in _variants(proj):
            if len(v) >= 3 and re.search(rf"(?<![\w/-]){re.escape(v)}(?![\w-])", low) and len(v) > len(why):
                best, why = proj, v
    if best:
        return best, f"mentions “{why}”"
    if PERSONAL_RE.search(text):
        return str(personal_dir()), "personal topic"
    return "", ""


PICK_SYSTEM = """You file a request into one of the operator's places. Reply with JSON only: {"pick": "<id>", "why": "<a few words>"}.
Pick the project the request is about (by name, topic, or what its recent sessions cover). Pick "personal" for mail,
calendar, money and private life. Pick "none" for general questions and research that belong to no project."""


async def pick(text: str, recent: dict[str, list[str]]) -> tuple[str, str]:
    """(folder, reason) chosen by the fast model (Haiku) from your projects; string matching when it can't answer."""
    projects = [str(p) for p in settings_store.get().get("projects", [])]
    low = text.lower()
    if not projects or any(str(Path(p).expanduser()).lower() in low for p in projects):
        return route(text)
    options = {f"p{i}": p for i, p in enumerate(projects, 1)}
    lines = []
    for k, p in options.items():
        seen = recent.get(str(Path(p).expanduser()), [])[:8]
        lines.append(f"{k}: {Path(p).name} ({p})" + (" — recent sessions: " + "; ".join(t[:80] for t in seen) if seen else ""))
    lines += ["personal: mail, calendar, money, personal files", "none: no project"]
    from . import providers
    from .director import parse_json
    try:
        res = await providers.complete("PLACES:\n" + "\n".join(lines) + f"\n\nREQUEST:\n{text[:2000]}", PICK_SYSTEM,
                                       tier="fast", kind="plan", timeout=45, prefer="claude")
        got = parse_json(res.text)
        choice, why = str(got.get("pick", "")).strip(), str(got.get("why", "")).strip()[:80]
    except Exception as exc:  # noqa: BLE001 — routing must never block a request
        logger.info(f"project pick fell back to name matching: {exc}")
        return route(text)
    if choice in options:
        return options[choice], why or "picked by Haiku"
    if choice == "personal":
        return str(personal_dir()), why or "personal topic"
    if choice == "none":
        return "", ""
    return route(text)


def _files_block(prompt: str, budget: int = 8000) -> str:
    root = personal_dir()
    files = sorted((p for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")), key=lambda p: -p.stat().st_mtime)[:60]
    if not files:
        return ""
    words = {w for w in re.findall(r"[a-z0-9]{3,}", prompt.lower())}
    lines = [f"- {p.relative_to(root)} ({p.stat().st_size:,} bytes)" for p in files[:40]]
    out = ["FILES IN THE PERSONAL FOLDER (" + str(root) + "):", *lines]
    # inline small text files whose names the request mentions (or all of them for money questions)
    money = bool(MONEY_RE.search(prompt))
    for p in files:
        if budget <= 0:
            break
        if p.suffix.lower() in TEXT_EXT and (money or words & set(re.findall(r"[a-z0-9]{3,}", p.stem.lower()))):
            body = p.read_text(errors="replace")[:budget]
            budget -= len(body)
            out.append(f"\n--- {p.relative_to(root)} ---\n{body}")
    return "\n".join(out)


def _mail_block(prompt: str) -> str:
    from .connectors import mail

    if not mail.accounts():
        return "MAIL: no accounts connected (Settings → Connectors)."
    msgs = [m for m in mail.list_recent(limit=15) if not m.get("error")]
    lines = ["RECENT MAIL (newest first):"]
    for m in msgs:
        lines.append(f"- [{m['account_id']}:{m['uid']}] {'UNREAD ' if m.get('unread') else ''}{m['from'][:60]} — {m['subject'][:100]} ({m['date'][:22]})")
    for m in [m for m in msgs if m.get("unread")][:4]:  # bodies only for the few unread ones
        r = mail.read_message(m["account_id"], m["uid"])
        if r.get("ok"):
            lines.append(f"\n--- {r['subject'][:100]} (from {r['from'][:60]}) ---\n{r['body'][:1500]}")
    return "\n".join(lines)


def _calendar_block() -> str:
    from .connectors import calendar

    return "CALENDAR, NEXT 7 DAYS:\n" + calendar.digest(days=7)


async def context(prompt: str) -> str:
    """Bounded personal context for a request; each source fails soft."""
    wants = [(MAIL_RE, _mail_block), (CAL_RE, lambda _p: _calendar_block()), (MONEY_RE, lambda p: "")]
    picked = [fn for rx, fn in wants if rx.search(prompt)] or [_mail_block, lambda _p: _calendar_block()]
    blocks = []
    for fn in [*picked, _files_block]:
        try:
            text = await asyncio.wait_for(asyncio.to_thread(fn, prompt), timeout=30)
            if text:
                blocks.append(text)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"personal context source failed: {exc}")
    return ("\n\nPERSONAL CONTEXT (private to the operator; read-only — never send, pay or delete anything without asking):\n"
            + "\n\n".join(blocks)) if blocks else ""
