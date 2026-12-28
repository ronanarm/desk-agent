"""`desk-agent` command line: serve the app, check the machine, or talk to a running desk."""
from __future__ import annotations

import argparse
import os
import json
import sys
import time
import webbrowser

import httpx

from server import __version__, config


def _url(path: str) -> str:
    host = "127.0.0.1" if config.HOST in ("0.0.0.0", "::") else config.HOST
    return f"http://{host}:{config.PORT}{path}"


def _headers() -> dict:
    tok = config.TOKEN or ((config.DATA_DIR / "token").read_text().strip() if (config.DATA_DIR / "token").exists() else "")
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def serve(args: argparse.Namespace) -> None:
    import uvicorn

    if args.host:
        config.HOST = args.host
    if args.port:
        config.PORT = args.port
        if not os.environ.get("DESK_ARTIFACT_PORT"):
            config.ARTIFACT_PORT = args.port + 1
    if args.open:
        import threading

        threading.Timer(1.5, lambda: webbrowser.open(_url("/"))).start()
    uvicorn.run("server.main:app", host=config.HOST, port=config.PORT, log_level="warning",
                proxy_headers=True, ws_ping_interval=30)


def doctor(_: argparse.Namespace) -> None:
    from server import providers
    from server.tools import web
    import asyncio

    print(f"desk-agent {__version__}\n  data: {config.DATA_DIR}\n  bind: {config.HOST}:{config.PORT}\n")
    print("Executors:")
    for p in providers.status():
        print(f"  {'✓' if p['available'] else '·'} {p['name']:<14} {p['detail']}")
    hits = asyncio.run(web.search("python programming language", 3))
    print(f"\nWeb search ({web.backend()}): {'✓ ' + str(len(hits)) + ' results' if hits else '✗ no results'}")
    if not hits:
        print("  → run SearXNG (./install.sh does it when Docker is available) or add a Brave/Tavily key in Settings.\n"
              "    Claude/Codex research tasks still work: they use their own web search.")
    try:
        import playwright  # noqa: F401

        print("Browser worker: ✓ playwright installed (run `playwright install chromium` once)")
    except ImportError:
        print("Browser worker: · playwright not installed")
    from server.tools import computer, recorder

    cu = computer.status()
    print(f"Computer use: {'✓ ' + cu['platform'] if cu['ok'] else '· ' + cu['why']}")
    print(f"Recordings: {'✓ ' + recorder.ffmpeg() if recorder.ffmpeg() else '· install ffmpeg'}")
    from server import voice

    if missing := voice.available():
        print(f"Voice: · {missing}")
    else:
        have = all((config.MODELS_DIR / n).exists() for n in (voice.WAKE_MODEL, *voice.KOKORO))
        print(f"Voice: ✓ say “Hey Jarvis” after clicking 🎙 in the app{'' if have else ' (models download on first use)'}")
    ok = any(p["available"] for p in providers.status())
    print("\nReady." if ok else "\nNo executor available: install Claude Code or Codex, or add an API key in Settings.")


def _submit(path: str, body: dict, wait: bool) -> None:
    try:
        r = httpx.post(_url(path), json=body, headers=_headers(), timeout=30)
    except httpx.ConnectError:
        sys.exit(f"desk agent is not running at {_url('/')} — start it with `desk-agent serve`")
    r.raise_for_status()
    data = r.json()
    item = data.get("task") or data.get("goal") or data
    kind = "goal" if "objective" in item else "task"
    print(f"{kind} {item['id']} queued — {_url('/')}")
    if not wait or kind == "goal":
        return
    while True:
        t = httpx.get(_url(f"/api/tasks/{item['id']}"), headers=_headers(), timeout=30).json()
        if t["status"] in ("completed", "failed", "cancelled"):
            print(t.get("result") or t["summary"])
            return
        if t["status"] == "waiting_for_human":
            reply = input(f"? {t['question']}\n> ")
            httpx.post(_url(f"/api/tasks/{item['id']}/answer"), json={"reply": reply}, headers=_headers())
        time.sleep(1.5)


def _ask_text(args: argparse.Namespace) -> str:
    text = " ".join(args.text)
    if text == "-":
        text = sys.stdin.read()
    if args.clip:
        import subprocess

        for cmd in (["pbpaste"], ["wl-paste"], ["xclip", "-o", "-selection", "clipboard"]):
            try:
                text += "\n\n" + subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
                break
            except (OSError, subprocess.SubprocessError):
                continue
    return text.strip()


def _mcp_stdio() -> None:
    """Newline-delimited JSON-RPC from the client, forwarded to the running desk's /mcp."""
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            r = httpx.post(_url("/mcp"), content=line, headers={**_headers(), "Content-Type": "application/json"}, timeout=120)
            if r.content:
                print(r.text.replace("\n", " "), flush=True)
        except httpx.HTTPError as exc:
            msg = json.loads(line)
            if msg.get("id") is not None:
                print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": f"desk is not reachable: {exc}"}}), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(prog="desk-agent", description="Autonomous desk agent: ask, delegate, pursue goals.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the web app (default)")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--open", action="store_true", help="open the browser")
    sub.add_parser("doctor", help="check executors, search and browser on this machine")
    a = sub.add_parser("ask", help="send a question or task to the running desk and print the result")
    a.add_argument("text", nargs="+")
    a.add_argument("--kind", default="auto")
    a.add_argument("--tier", default="auto")
    a.add_argument("--no-wait", action="store_true")
    a.add_argument("--clip", action="store_true", help="append the clipboard to the request")
    g = sub.add_parser("goal", help="start a long-running goal")
    g.add_argument("text", nargs="+")
    g.add_argument("--budget", type=float)
    sub.add_parser("passwd", help="set the dashboard username and password (works even when locked out)")
    sub.add_parser("mcp", help="MCP server on stdio, for Claude Code / Desktop (proxies to the running desk)")
    sub.add_parser("brief", help="print the morning briefing")
    u = sub.add_parser("update", help="update desk-agent to the latest version")
    u.add_argument("--check", action="store_true", help="only report whether an update is available")
    sub.add_parser("open", help="open the dashboard")
    pr = sub.add_parser("profile", help="list profiles, or run a command with a profile's logins: desk-agent profile work gh auth status")
    pr.add_argument("name", nargs="?")
    pr.add_argument("command", nargs=argparse.REMAINDER)
    args = ap.parse_args()

    if args.cmd in (None, "serve"):
        if args.cmd is None:
            args = argparse.Namespace(host=None, port=None, open=False)
        serve(args)
    elif args.cmd == "doctor":
        doctor(args)
    elif args.cmd == "passwd":
        import getpass

        from server import auth

        user = input(f"Username [{auth.username() or 'admin'}]: ").strip() or auth.username() or "admin"
        pw = getpass.getpass("New password (8+ characters): ")
        if len(pw) < 8 or pw != getpass.getpass("Again: "):
            sys.exit("Passwords must match and be at least 8 characters.")
        auth.set_credentials(user, pw)
        print("Saved. Restart desk-agent if it is running so it requires sign-in.")
    elif args.cmd == "mcp":
        _mcp_stdio()
    elif args.cmd == "ask":
        _submit("/api/command", {"text": _ask_text(args), "mode": "task", "kind": args.kind, "tier": args.tier}, not args.no_wait)
    elif args.cmd == "goal":
        _submit("/api/goals", {"objective": " ".join(args.text), **({"max_usd": args.budget} if args.budget is not None else {})}, False)
    elif args.cmd == "update":
        from server import update

        info = update._check_sync()
        if info.get("error"):
            print(f"couldn't check: {info['error']}")
        print(f"installed {info['current']} ({info['kind']}); " + (f"update available: {info['latest']}" if info["available"] else "up to date"))
        if info["available"] and not args.check:
            res = update.apply()
            print(res["output"] + ("\nRestart desk-agent to use it." if res["ok"] else ""))
    elif args.cmd == "brief":
        print("\n".join(httpx.get(_url("/api/briefing"), headers=_headers(), timeout=30).json()["parts"]))
    elif args.cmd == "profile":
        from server import profiles

        if not args.name:
            print("\n".join(f"{p['id']:<20} {p['name']}" for p in profiles.items()) or "No profiles yet: add one at the bottom of the sidebar.")
            return
        if not (p := profiles.find(args.name)):
            sys.exit(f"no profile called {args.name}")
        env = profiles.env_for(p)
        cmd = [a for i, a in enumerate(args.command) if i or a != "--"] or [os.environ.get("SHELL", "/bin/sh")]
        try:
            os.execvpe(cmd[0], cmd, env)
        except OSError as exc:
            sys.exit(f"{cmd[0]}: {exc.strerror}")
    elif args.cmd == "open":
        webbrowser.open(_url("/"))


if __name__ == "__main__":
    main()
