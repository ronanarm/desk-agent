"""Calendar connector: ICS subscriptions (Google/Outlook/Fastmail private URLs, Nextcloud)
and authenticated ICS (basic auth). No vendor SDK, one small VEVENT parser.

A compact digest is what the voice router sees — never a full calendar dump.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from typing import Any

import httpx

from server import settings_store


def _unfold(text: str) -> list[str]:
    return re.sub(r"\r?\n[ \t]", "", text).splitlines()


def _parse_dt(value: str) -> dt.datetime | None:
    value = value.strip()
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d"):
        try:
            parsed = dt.datetime.strptime(value.split(";")[-1].replace(":", ""), fmt)
            return parsed.replace(tzinfo=dt.timezone.utc) if fmt.endswith("Z") else parsed
        except Exception:
            continue
    return None


def _events_from_ics(text: str) -> list[dict]:
    events: list[dict] = []
    current: dict[str, Any] | None = None
    for raw in _unfold(text):
        line = raw.strip()
        if line == "BEGIN:VEVENT":
            current = {}
            continue
        if line == "END:VEVENT":
            if current and current.get("start"):
                events.append(current)
            current = None
            continue
        if current is None or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.split(";")[0].upper()
        if key == "SUMMARY":
            current["summary"] = value.replace("\\,", ",").replace("\\n", " ")[:140]
        elif key == "DTSTART":
            current["start"] = _parse_dt(value)
        elif key == "DTEND":
            current["end"] = _parse_dt(value)
        elif key == "LOCATION":
            current["location"] = value.replace("\\,", ",")[:80]
    return events


def _fetch(entry: dict) -> str:
    headers: dict[str, str] = {}
    user, password = entry.get("username"), settings_store.get_secret("calendar", entry["id"], "password")
    auth = (user, password) if user and password else None
    url = entry["url"]
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    with httpx.Client(timeout=25, follow_redirects=True, auth=auth, headers=headers) as client:
        r = client.get(url)
        r.raise_for_status()
        return r.text


def test(entry: dict) -> dict:
    start = time.time()
    try:
        text = _fetch(entry)
        events = _events_from_ics(text)
        return {"ok": True, "events": len(events), "ms": int((time.time() - start) * 1000)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def upcoming(days: int = 2, limit: int = 8) -> list[dict]:
    now = dt.datetime.now()
    horizon = now + dt.timedelta(days=days)
    out: list[dict] = []
    for entry in settings_store.get().get("calendar", []):
        try:
            events = _events_from_ics(_fetch(entry))
        except Exception as exc:  # noqa: BLE001
            out.append({"error": str(exc)[:120], "calendar": entry.get("label")})
            continue
        for ev in events:
            start = ev["start"]
            if start.tzinfo:
                start = start.astimezone().replace(tzinfo=None)
            if now - dt.timedelta(hours=1) <= start <= horizon:
                out.append(
                    {
                        "calendar": entry.get("label") or entry["id"],
                        "summary": ev.get("summary", "(no title)"),
                        "start": start,
                        "location": ev.get("location", ""),
                    }
                )
    out.sort(key=lambda e: e.get("start") or dt.datetime.max)
    return out[:limit]


def digest(days: int = 1) -> str:
    entries = settings_store.get().get("calendar", [])
    if not entries:
        return "No calendars configured."
    events = upcoming(days=days)
    if not events:
        return f"Nothing on the calendar in the next {days} day(s)."
    lines = []
    for ev in events:
        if ev.get("error"):
            lines.append(f"- {ev['calendar']}: unavailable")
            continue
        when = ev["start"].strftime("%a %H:%M")
        line = f"- {when} {ev['summary']}"
        if ev.get("location"):
            line += f" @ {ev['location']}"
        lines.append(line)
    return "\n".join(lines)
