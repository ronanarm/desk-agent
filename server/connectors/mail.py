"""Multi-account IMAP/SMTP connector.

Credentials come from the vault via settings_store; nothing is logged. Read paths are
cheap and bounded (header-only fetches) so the voice LLM can get a compact digest.
"""
from __future__ import annotations

import email
import email.message
import imaplib
import re
import smtplib
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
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


TIMEOUT = 12
# domain -> (imap host, port, smtp host, port, note)
PRESETS = {
    "gmail.com": ("imap.gmail.com", 993, "smtp.gmail.com", 465, "Use an app password: myaccount.google.com/apppasswords"),
    "icloud.com": ("imap.mail.me.com", 993, "smtp.mail.me.com", 587, "Use an app-specific password: account.apple.com → Sign-In and Security"),
    "fastmail.com": ("imap.fastmail.com", 993, "smtp.fastmail.com", 465, "Use an app password: Settings → Privacy & Security"),
    "yahoo.com": ("imap.mail.yahoo.com", 993, "smtp.mail.yahoo.com", 465, "Use an app password: Account security → Generate app password"),
    "aol.com": ("imap.aol.com", 993, "smtp.aol.com", 465, "Use an app password"),
    "zoho.com": ("imap.zoho.com", 993, "smtp.zoho.com", 465, ""),
    "proton.me": ("127.0.0.1", 1143, "127.0.0.1", 1025, "Needs Proton Mail Bridge running; use the Bridge password"),
    "outlook.com": ("outlook.office365.com", 993, "smtp-mail.outlook.com", 587,
                    "Microsoft has switched off password login for most Outlook.com accounts; this may be rejected"),
}
for _alias, _real in {"googlemail.com": "gmail.com", "me.com": "icloud.com", "mac.com": "icloud.com", "fastmail.fm": "fastmail.com",
                      "protonmail.com": "proton.me", "pm.me": "proton.me", "hotmail.com": "outlook.com", "live.com": "outlook.com",
                      "msn.com": "outlook.com"}.items():
    PRESETS[_alias] = PRESETS[_real]


def guess(address: str) -> dict:
    domain = address.rsplit("@", 1)[-1].lower().strip() if "@" in address else ""
    if domain in PRESETS:
        ih, ip, sh, sp, note = PRESETS[domain]
        return {"known": True, "imap_host": ih, "imap_port": ip, "smtp_host": sh, "smtp_port": sp, "note": note}
    return {"known": False, "imap_host": f"imap.{domain}" if domain else "", "imap_port": 993,
            "smtp_host": f"smtp.{domain}" if domain else "", "smtp_port": 587, "note": ""}


def _tls(host: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if host in ("127.0.0.1", "localhost", "::1"):  # local bridges (Proton) use a self-signed certificate
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _password(account: dict, password: str | None) -> str:
    return password if password is not None else settings_store.get_secret("mail", account["id"], "password") or ""


def _connect(account: dict, password: str | None = None) -> imaplib.IMAP4:
    host, port = account["imap_host"], int(account.get("imap_port") or 993)
    if port in (143, 1143):
        conn = imaplib.IMAP4(host, port, timeout=TIMEOUT)
        conn.starttls(ssl_context=_tls(host))
    else:
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=_tls(host), timeout=TIMEOUT)
    conn.login(account["username"], _password(account, password))
    return conn


def _smtp(account: dict, password: str | None = None) -> smtplib.SMTP:
    host = account.get("smtp_host") or account["imap_host"]
    port = int(account.get("smtp_port") or 587)
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, context=_tls(host), timeout=TIMEOUT)
    else:
        server = smtplib.SMTP(host, port, timeout=TIMEOUT)
        server.starttls(context=_tls(host))
    server.login(account["username"], _password(account, password))
    return server


def _explain(exc: Exception, host: str, port: int) -> str:
    text = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return f"No answer from {host}:{port} within {TIMEOUT}s. Check the host and port."
    if isinstance(exc, socket.gaierror):
        return f"Can't find the server {host}. Check the host name."
    if isinstance(exc, ConnectionRefusedError):
        return f"{host}:{port} refused the connection" + (" (is Proton Mail Bridge running?)" if port in (1143, 1025) else ".")
    if isinstance(exc, ssl.SSLError):
        return f"TLS failed on {host}:{port}. Port 993/465 expect SSL; 143/587 expect STARTTLS."
    if re.search(r"auth|credential|login|password|535|534", text, re.I):
        return "Login rejected. Most providers need an app password here, not your normal one."
    return text[:300]


def _timed(fn) -> dict:
    start = time.time()
    out = fn()
    return {**out, "ok": True, "ms": int((time.time() - start) * 1000)}


def _test_imap(account: dict, password: str | None) -> dict:
    def run() -> dict:
        conn = _connect(account, password)
        _, data = conn.status("INBOX", "(MESSAGES UNSEEN)")  # no SELECT: cheap even on huge mailboxes
        conn.logout()
        nums = dict(re.findall(r"(MESSAGES|UNSEEN) (\d+)", (data[0] or b"").decode()))
        return {"messages": int(nums.get("MESSAGES", 0)), "unseen": int(nums.get("UNSEEN", 0))}
    try:
        return _timed(run)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": _explain(exc, account["imap_host"], int(account.get("imap_port") or 993))}


def _test_smtp(account: dict, password: str | None) -> dict:
    try:
        return _timed(lambda: (_smtp(account, password).quit(), {})[1])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": _explain(exc, account.get("smtp_host") or account["imap_host"], int(account.get("smtp_port") or 587))}


def test(account: dict, password: str | None = None) -> dict:
    """IMAP and SMTP checked in parallel, each bounded by TIMEOUT. Reading working is what counts."""
    with ThreadPoolExecutor(2) as pool:
        imap_f, smtp_f = pool.submit(_test_imap, account, password), pool.submit(_test_smtp, account, password)
        imap, smtp = imap_f.result(), smtp_f.result()
    out = {"ok": imap["ok"], "imap": imap, "smtp": smtp, "ms": max(imap.get("ms", 0), smtp.get("ms", 0))}
    if imap["ok"]:
        out["messages"], out["unseen"] = imap["messages"], imap["unseen"]
    else:
        out["error"] = imap["error"]
    if not smtp["ok"] and imap["ok"]:  # when reading already failed, the sending error is just noise
        out["warning"] = f"Sending won't work: {smtp['error']}"
    return out


def accounts() -> list[dict]:
    return settings_store.get().get("mail", [])


def _fetch_headers(conn, uids: list[bytes], limit: int) -> list[dict]:
    """One FETCH for all messages instead of a round trip each."""
    if not uids:
        return []
    status, data = conn.uid("FETCH", b",".join(uids[:limit]), "(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
    out = []
    for item in data if status == "OK" else []:
        if not isinstance(item, tuple):
            continue
        meta = item[0].decode("utf-8", "replace")
        msg = email.message_from_bytes(item[1])
        uid = re.search(r"UID (\d+)", meta)
        out.append({"uid": uid.group(1) if uid else "", "from": _decode(msg.get("From")), "subject": _decode(msg.get("Subject")),
                    "date": _decode(msg.get("Date")), "unread": "\\Seen" not in meta})
    out.sort(key=lambda m: int(m["uid"] or 0), reverse=True)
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
    return sum(r.get("unseen", 0) for r in (_test_imap(a, None) for a in accounts()) if r["ok"])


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
        msg = email.message.EmailMessage()
        msg["From"] = account["username"]
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        try:
            server = _smtp(account)
            server.send_message(msg)
            server.quit()
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    return {"ok": False, "error": "unknown account"}
