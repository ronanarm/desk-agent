"""Multi-account IMAP/SMTP connector.

Credentials come from the vault via settings_store; nothing is logged. Read paths are
cheap and bounded (header-only fetches) so the voice LLM can get a compact digest.
"""
from __future__ import annotations

import email
import imaplib
import re
import smtplib
import ssl
import time
from email.header import decode_header
from email.utils import parsedate_to_datetime, parseaddr
from typing import Any

from server import settings_store

MAX_BODY = 4000


def _decode(value: Any) -> str:
    if not value:
        return ""
    parts = decode_header(str(value))
    out = ""
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            try:
                out += chunk.decode(enc or "utf-8", errors="replace")
            except Exception:
                out += chunk.decode("utf-8", errors="replace")
        else:
            out += chunk
    return out.strip()


def _connect(account: dict) -> imaplib.IMAP4_SSL:
    host = account["imap_host"]
    port = int(account.get("imap_port") or 993)
    user = account["username"]
    password = settings_store.get_secret("mail", account["id"], "password") or ""
    conn = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context())
    conn.login(user, password)
    return conn


def test(account: dict) -> dict:
    start = time.time()
    try:
        conn = _connect(account)
        status, data = conn.select("INBOX", readonly=True)
        count = int(data[0]) if data and data[0] else 0
        conn.logout()
        return {"ok": True, "messages": count, "ms": int((time.time() - start) * 1000)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def accounts() -> list[dict]:
    return settings_store.get().get("mail", [])


def _fetch_headers(conn, uids: list[bytes], limit: int) -> list[dict]:
    out = []
    for uid in uids[:limit]:
        try:
            status, data = conn.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] FLAGS)")
            if status != "OK" or not data or not isinstance(data[0], tuple):
                continue
            raw = data[0][1].decode("utf-8", errors="replace")
            msg = email.message_from_string(raw)
            flags = b""
            if len(data) > 1 and isinstance(data[1], bytes):
                flags = data[1]
            out.append(
                {
                    "uid": uid.decode(),
                    "from": _decode(msg.get("From")),
                    "subject": _decode(msg.get("Subject")),
                    "date": _decode(msg.get("Date")),
                    "unread": b"\\Seen" not in (data[0][0] or b"") and b"\\Seen" not in flags,
                }
            )
        except Exception:
            continue
    return out


def list_recent(account_id: str | None = None, limit: int = 8, unread_only: bool = False) -> list[dict]:
    results: list[dict] = []
    for account in accounts():
        if account_id and account["id"] != account_id:
            continue
        try:
            conn = _connect(account)
            conn.select("INBOX", readonly=True)
            criteria = "(UNSEEN)" if unread_only else "ALL"
            status, data = conn.uid("SEARCH", None, criteria)
            uids = (data[0].split() if data and data[0] else [])[::-1]
            for item in _fetch_headers(conn, uids, limit):
                item["account"] = account.get("label") or account["id"]
                item["account_id"] = account["id"]
                results.append(item)
            conn.logout()
        except Exception as exc:  # noqa: BLE001
            results.append({"account": account.get("label"), "error": str(exc)[:160]})
    results.sort(key=lambda m: m.get("date") or "", reverse=True)
    return results[:limit]


def digest(limit: int = 6) -> str:
    """Compact text for the voice router."""
    msgs = list_recent(limit=limit)
    if not msgs:
        return "No mail accounts configured." if not accounts() else "No matching messages."
    lines = []
    for m in msgs:
        if m.get("error"):
            lines.append(f"- {m['account']}: unavailable ({m['error']})")
            continue
        who = parseaddr(m.get("from", ""))[0] or m.get("from", "")
        unread = "UNREAD " if m.get("unread") else ""
        lines.append(f"- {unread}{who}: {m.get('subject', '')[:90]} ({m.get('date', '')[:31]})")
    return "\n".join(lines)


def unread_count() -> int:
    total = 0
    for account in accounts():
        try:
            conn = _connect(account)
            conn.select("INBOX", readonly=True)
            _, data = conn.uid("SEARCH", None, "(UNSEEN)")
            total += len(data[0].split()) if data and data[0] else 0
            conn.logout()
        except Exception:
            continue
    return total


def read_message(account_id: str, uid: str) -> dict:
    for account in accounts():
        if account["id"] != account_id:
            continue
        conn = _connect(account)
        conn.select("INBOX", readonly=True)
        status, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        conn.logout()
        if status != "OK" or not data or not isinstance(data[0], tuple):
            return {"ok": False, "error": "message not found"}
        msg = email.message_from_bytes(data[0][1])
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain" and not part.get("Content-Disposition"):
                    body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
                    break
        else:
            body = msg.get_payload(decode=True).decode(msg.get_content_charset() or "utf-8", "replace")
        return {
            "ok": True,
            "from": _decode(msg.get("From")),
            "to": _decode(msg.get("To")),
            "subject": _decode(msg.get("Subject")),
            "date": _decode(msg.get("Date")),
            "body": re.sub(r"\r\n", "\n", body)[:MAX_BODY],
        }
    return {"ok": False, "error": "unknown account"}


def send(account_id: str, to: str, subject: str, body: str) -> dict:
    for account in accounts():
        if account["id"] != account_id:
            continue
        password = settings_store.get_secret("mail", account["id"], "password") or ""
        host = account.get("smtp_host") or account["imap_host"]
        port = int(account.get("smtp_port") or 587)
        msg = email.message.EmailMessage()
        msg["From"] = account["username"]
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        try:
            if int(account.get("smtp_port") or 587) == 465:
                server = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20)
            else:
                server = smtplib.SMTP(host, port, timeout=20)
                server.starttls(context=ssl.create_default_context())
            server.login(account["username"], password)
            server.send_message(msg)
            server.quit()
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    return {"ok": False, "error": "unknown account"}
