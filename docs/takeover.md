# Take over

Continue a desk session in the agent's own terminal CLI, or open it on your phone.

**Terminal.** On a session, *Take over* (or `/takeover`, or ⌘K → *Take over in terminal*) shows the command that resumes the
same executor session, e.g. `cd '/path/to/worktree' && claude --resume <id>` (Codex: `codex resume <id>`). Copy it, or
**Open in Terminal / iTerm / tmux**. Opening stops the session's running turn first, so two processes never write
one session. Whatever you do in the terminal is part of the session; the next message you send from desk resumes it
as usual. *Back in desk* only clears the "continued in terminal" note.

Opening a terminal works only when desk runs on the same Mac as your browser (the request must come from loopback,
not through a proxy). Otherwise you just get the command to copy. Gemini sessions and sessions that haven't
started an executor yet can't be resumed. Autopilot goals have no single session to take over.

- tmux creates (or reuses) a session named `desk-<id>` running the command, then attaches to it in Terminal.

**Phone.** `/phone` or the *Phone* tab shows a QR code and link for the session. The link uses `public_url`
(Settings → Remote) if set, otherwise this machine's LAN address and port, which only works if desk listens beyond
localhost (`DESK_HOST=0.0.0.0`). When a token or password is required, the link is a signed 15-minute link
(`/s/<id>?sig=…`, same HMAC as the reply links) that signs the phone in and opens the session; no token is shown in the QR.
Treat the QR like a password for those 15 minutes.

API: `GET /api/sessions/{id}/takeover` · `POST /api/sessions/{id}/takeover/open {app}` · `POST /api/sessions/{id}/handback` ·
`GET /api/sessions/{id}/phone`. Code: `server/ext/takeover.py`, `server/ext/qr.py` (small self-contained QR encoder, byte mode, ECC L/M,
versions 1-10), `ui/ext/takeover.js`.
