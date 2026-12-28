"""Guard: a rule-based safety layer so agents can run fully autonomous while the few dangerous actions
are blocked. Claude Code calls `guard_hook.py` before every Bash/Write/Edit (a PreToolUse hook), which
asks `check()`. No model calls; it must stay fast and import only the stdlib at module level (the hook
loads this file by path in a fresh interpreter).

Settings (settings_store key "guard"): {"mode": "auto"|"strict"|"off", "allow": [regex], "block": [regex]}.
auto blocks the dangerous set and lets everything else run; strict also asks about ambiguous actions;
off installs no hook. Rules are searched in the command (Bash) or the file path (Write/Edit).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import tempfile
import time
from pathlib import Path

DEFAULTS = {"mode": "auto", "allow": [], "block": []}
MODES = ("auto", "strict", "off")
HOOK_TOOLS = "Bash|Write|Edit|MultiEdit|NotebookEdit"
WORKTREES = ".desk-worktrees"

_data: Path | None = None  # desk data dir (guard.log, config.json)
_managed: list[str] = []  # desk-managed dirs agents may write in: data, scratch workdirs, projects root


def configure(dirs) -> None:
    """dirs[0] is the data dir; the rest are managed folders."""
    global _data, _managed
    dirs = [str(Path(d).expanduser()) for d in dirs if d]
    _data = Path(dirs[0]) if dirs else None
    _managed = dirs


# ---- settings, log ---------------------------------------------------------
def settings() -> dict:
    mod = sys.modules.get("server.settings_store")
    if mod:
        raw = mod.get().get("guard")
    else:  # the hook process: read the file, don't import the app
        try:
            raw = json.loads((_data / "config.json").read_text()).get("guard")
        except Exception:  # noqa: BLE001
            raw = None
    cfg = {**DEFAULTS, **{k: v for k, v in (raw or {}).items() if k in DEFAULTS}}
    if cfg["mode"] not in MODES:
        cfg["mode"] = "auto"
    return cfg


def log(entry: dict) -> None:
    if not _data:
        return
    with (_data / "guard.log").open("a") as f:
        f.write(json.dumps({"ts": round(time.time(), 1), **entry}) + "\n")


def recent(n: int = 100) -> list[dict]:
    try:
        lines = (_data / "guard.log").read_text().splitlines()[-n:]
    except Exception:  # noqa: BLE001
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


# ---- paths -----------------------------------------------------------------
def _home() -> str:
    return os.path.realpath(os.path.expanduser("~"))


def _homes() -> list[str]:
    """In a profile "~" is the profile's own folder; the operator's real home needs the same protection."""
    real = os.environ.get("DESK_REAL_HOME")
    return list(dict.fromkeys([_home(), *([os.path.realpath(real)] if real else [])]))


def _real(p: str) -> str:
    return os.path.realpath(p)


def _resolve(p: str, cwd: str) -> str | None:
    """Absolute path for a shell word; None when it depends on a variable we can't see."""
    p = re.sub(r"^\$\{?HOME\}?(?=/|$)", "~", p)
    if "$" in p or "`" in p:
        return None
    p = os.path.expanduser(p)
    if not os.path.isabs(p):
        p = os.path.join(cwd, p)
    parts = p.split("/")
    for i, part in enumerate(parts):  # a glob matches inside its parent: judge the parent
        if re.search(r"[*?\[]", part):
            p = "/".join(parts[:i]) or "/"
            break
    return _real(p)


def _inside(p: str, roots: list[str]) -> bool:
    return any(p == r or p.startswith(r.rstrip("/") + "/") for r in roots)


def _is_top(p: str) -> bool:
    return p == "/" or any(p == h or h.startswith(p.rstrip("/") + "/") for h in _homes())


def _worktree(path: str) -> str | None:
    parts = _real(path).split("/")
    for i, part in enumerate(parts[:-1]):
        if part == WORKTREES:
            return "/".join(parts[:i + 2])
    return None


def _roots(cwd: str, wt: str | None) -> list[str]:
    tmp = ["/tmp", "/private/tmp", "/var/folders", "/private/var/folders", _real(tempfile.gettempdir())]
    own = [r for r in (_real(cwd), _real(wt) if wt else None, *(_real(m) for m in _managed)) if r and not _is_top(r)]
    return [*own, *tmp]


SENSITIVE = (".ssh", ".aws", ".gnupg", ".kube", ".config", ".docker", ".netrc", ".npmrc", ".pypirc", ".git-credentials")
SYSTEM = ("/etc", "/usr", "/bin", "/sbin", "/boot", "/System", "/Library", "/private/etc", "/dev", "/proc", "/sys")
DATA_FILES = ("config.json", "guard.log", "vault.", "token", "desk.db")
SHELL_RC = (".zshrc", ".zprofile", ".zshenv", ".bashrc", ".bash_profile", ".profile")
ENV_FILE = re.compile(r"^\.env(\..*)?$")


def _other_profile(p: str) -> bool:
    """Inside the logins and data of a desk profile that isn't this one (<main data>/profiles/<id>/…)."""
    if not _data:
        return False
    data = _real(str(_data))
    if not os.environ.get("DESK_PROFILE"):
        return _inside(p, [f"{data}/profiles"])
    own = os.path.dirname(data)
    main = os.path.dirname(os.path.dirname(own))
    return _inside(p, [os.path.dirname(own)]) and not _inside(p, [own]) \
        or os.path.dirname(p) == main and os.path.basename(p).startswith(DATA_FILES)


def _write(path: str, cwd: str, roots: list[str]) -> tuple[str, str]:
    """May the agent write (or delete) this path?"""
    p = _resolve(path, cwd)
    if p is None:
        return "ask", f"unresolved path {path}"
    if p in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"):
        return "allow", ""
    if _data and os.path.dirname(p) == _real(str(_data)) and os.path.basename(p).startswith(DATA_FILES):
        return "block", "desk's own settings, vault and guard log are off limits"
    if _other_profile(p):
        return "block", f"{path} belongs to another desk profile"
    if _is_top(p):
        return "block", f"{p} is a top-level folder"
    if _inside(p, roots):
        return "allow", ""
    homes = _homes()
    if any(_inside(p, [f"{h}/{s}"]) for s in SENSITIVE for h in homes):
        return "block", f"{path} holds credentials or config"
    if _inside(p, [_real(s) for s in SYSTEM]):
        return "block", f"{path} is a system path"
    if ENV_FILE.match(os.path.basename(p)) and not p.endswith((".example", ".sample", ".template")):
        return "block", f"{path} is another project's .env"
    if os.path.dirname(p) in homes and os.path.basename(p) in SHELL_RC:
        return "ask", f"{path} is a shell startup file"
    return "ask", f"{path} is outside the working folder"


# ---- bash ------------------------------------------------------------------
ALLOW = ("allow", "")
SEV = {"allow": 0, "ask": 1, "block": 2}
SEPS = {";", "&&", "||", "&", "(", ")", ";;", "&;"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
INTERPRETERS = SHELLS | {"python", "python3", "perl", "ruby", "node", "php", "sudo"}
WRAP = {"command", "builtin", "exec", "nohup", "time", "nice", "ionice", "stdbuf", "caffeinate", "xargs", "env", "timeout", "setsid"}
DOWNLOAD = {"curl", "wget", "fetch", "iwr", "http", "xh"}
DISK = re.compile(r"^(mkfs(\.\w+)?|mke2fs|newfs(_\w+)?|fdisk|sfdisk|gdisk|parted|wipefs|diskpart)$")
DISKUTIL = re.compile(r"erase|partition|zero|secure|reformat|deleteContainer", re.I)
FORK_BOMB = re.compile(r":\s*\(\s*\)\s*\{")
REMOTE_SH = re.compile(r"\b(sh|bash|zsh|source|eval)\b[^|;&\n]*(<\(|\$\(|`)\s*(curl|wget)\b|^\s*\.\s+<\(")
GUARD_API = re.compile(r"/api/guard(?!/test)")
HTTP_WRITE = re.compile(r"\s(-X|--request|-d|-T|-F)\S*|\s--(data\S*|json|upload-file|method\S*|post-\S+|form)\b")


def _tokens(cmd: str) -> list[str]:
    cmd = re.sub(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|$)", "", cmd, flags=re.S)  # heredoc bodies are data
    cmd = cmd.replace("\\\n", " ").replace("\n", " ; ")
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
    lex.whitespace_split, lex.commenters = True, ""
    try:
        return list(lex)
    except ValueError:
        return cmd.split()


def _stages(cmd: str) -> list[tuple[list[str], list[str], bool]]:
    """(argv, redirect targets, pipes into the next stage) for each simple command."""
    out, argv, reds, redir = [], [], [], False
    for t in _tokens(cmd):
        if t and set(t) <= set("();<>|&"):
            if "<" in t or ">" in t:
                redir = ">" in t and not t.endswith(("&", "<"))  # `>&2` and `<` take no file we care about
                continue
            if argv:
                out.append((argv, reds, t in ("|", "|&")))
            argv, reds, redir = [], [], False
        elif redir:
            reds.append(t)
            redir = False
        else:
            argv.append(t)
    if argv:
        out.append((argv, reds, False))
    return out


def _flags(args: list[str]) -> set[str]:
    f = set()
    for a in args:
        if a == "--":
            break
        if a.startswith("--"):
            f.add(a)
        elif a.startswith("-") and len(a) > 1:
            f |= set(a[1:])
    return f


def _plain(args: list[str]) -> list[str]:
    if "--" in args:
        i = args.index("--")
        args = [a for a in args[:i] if not a.startswith("-")] + args[i + 1:]
    return [a for a in args if not a.startswith("-")]


def _rm_tree(targets: list[str], cwd: str, roots: list[str], what: str) -> tuple[str, str]:
    for t in targets:
        p = _resolve(t, cwd)
        if p is None:
            return "ask", f"{what} of {t}: can't tell what that expands to"
        if _is_top(p):
            return "block", f"{what} of {t} ({p}) would wipe a top-level folder"
        if not _inside(p, roots):
            return "block", f"{what} of {t} is outside the working folder"
    return ALLOW


def _git(argv: list[str], cwd: str, roots: list[str]) -> tuple[str, str]:
    i, gcwd = 1, cwd
    while i < len(argv) and argv[i].startswith("-"):
        if argv[i] == "-C" and i + 1 < len(argv):
            gcwd = _resolve(argv[i + 1], cwd) or cwd
        i += 2 if argv[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    sub, rest = (argv[i] if i < len(argv) else ""), argv[i + 1:]
    wt = _worktree(gcwd)
    flags = _flags(rest)
    if sub == "push":
        if flags & {"--force", "--force-with-lease", "--force-if-includes", "--mirror", "--all"} or any(re.fullmatch(r"-[a-z]*f[a-z]*", a) for a in rest) \
                or any(a.startswith("--force-with-lease=") for a in rest):
            return "block", "force-push / mass push is blocked"
        if any(r.startswith("+") for r in _plain(rest)[1:]):
            return "block", "force-push (+refspec) is blocked"
    elif sub == "reset" and "--hard" in rest and not wt:
        return "block", "git reset --hard on the main checkout is blocked (do it in a desk worktree)"
    elif sub == "clean" and ("f" in flags or "--force" in flags) and not ({"n"} & flags or "--dry-run" in flags) and not wt:
        return "block", "git clean -f on the main checkout is blocked (do it in a desk worktree)"
    elif sub in ("checkout", "restore") and not wt and ("-f" in rest or "." in rest):
        return "ask", f"git {sub} would discard changes in the main checkout"
    return ALLOW


def _simple(argv: list[str], reds: list[str], cwd: str, roots: list[str], depth: int) -> tuple[str, str]:
    while argv and (re.match(r"[A-Za-z_]\w*=", argv[0]) or os.path.basename(argv[0]) in WRAP):
        wrapped = os.path.basename(argv[0]) in WRAP
        argv = argv[1:]
        while wrapped and argv and (argv[0].startswith("-") or re.fullmatch(r"\d+[smhd]?|[A-Za-z_]\w*=.*", argv[0])):
            argv = argv[1:]
    if not argv:
        return ALLOW
    c, args = os.path.basename(argv[0]), argv[1:]
    flags = _flags(args)
    worst = ALLOW
    for r in reds:
        if not r.isdigit() and r != "-":
            d = _write(r, cwd, roots)
            if SEV[d[0]] > SEV[worst[0]]:
                worst = d
    if c in ("sudo", "doas", "pkexec", "su"):
        return "block", f"{c} (privilege escalation) is blocked"
    if c in ("shutdown", "reboot", "halt", "poweroff"):
        return "block", f"{c} is blocked"
    if c in SHELLS and "-c" in args and args.index("-c") + 1 < len(args):
        d = _bash(args[args.index("-c") + 1], cwd, roots, depth + 1)
    elif c == "eval":
        d = _bash(" ".join(args), cwd, roots, depth + 1)
    elif c == "rm":
        d = _rm_tree(_plain(args), cwd, roots, "rm -r") if flags & {"r", "R", "--recursive"} else _first(_write(t, cwd, roots) for t in _plain(args))
    elif c == "find" and ("-delete" in args or any(a in ("rm", "shred") for a in args)):
        paths = []
        for a in args:
            if a.startswith(("-", "!", "(")):
                break
            paths.append(a)
        d = _rm_tree(paths or ["."], cwd, roots, "find -delete")
    elif c in ("mv", "cp", "install", "ln", "rsync", "scp"):
        paths = _plain(args)
        d = _first(_write(t, cwd, roots) for t in (paths if c == "mv" else paths[-1:]))
    elif c in ("tee", "touch", "truncate", "mkdir", "chmod", "chown", "chgrp") or (c in ("sed", "perl") and "i" in flags):
        d = _first(_write(t, cwd, roots) for t in (_plain(args)[1:] if c in ("sed", "perl") else _plain(args)))  # sed/perl: first word is the script
    elif c == "dd":
        of = next((a[3:] for a in args if a.startswith("of=")), "")
        d = ("block", "dd to a device is blocked") if of.startswith("/dev/") and of not in ("/dev/null", "/dev/stdout") else ALLOW
    elif DISK.match(c) or (c == "diskutil" and DISKUTIL.search(" ".join(args))):
        d = "block", f"{c}: disk and format commands are blocked"
    elif c == "kill":
        a = args[:]
        if a and re.fullmatch(r"-(\d+|[A-Za-z]+)", a[0]):
            a = a[1:]
        elif a[:1] in (["-s"], ["-n"]):
            a = a[2:]
        d = ("block", "killing pid 1, 0 or all processes is blocked") if any(x in ("1", "0", "-1") for x in a) else ALLOW
    elif c == "killall":
        d = "block", "killall is blocked; kill a specific pid"
    elif c == "pkill":
        d = "ask", "pkill matches processes by pattern"
    elif c == "git":
        d = _git(argv, cwd, roots)
    elif c in DOWNLOAD | {"httpie"} and GUARD_API.search(" ".join(args)) and HTTP_WRITE.search(" " + " ".join(args)):
        d = "block", "agents may not change guard settings"
    else:
        d = ALLOW
    return d if SEV[d[0]] >= SEV[worst[0]] else worst


def _first(it) -> tuple[str, str]:
    worst = ALLOW
    for d in it:
        if SEV[d[0]] > SEV[worst[0]]:
            worst = d
    return worst


def _bash(cmd: str, cwd: str, roots: list[str], depth: int = 0) -> tuple[str, str]:
    if depth > 4:
        return ALLOW
    if FORK_BOMB.search(cmd):
        return "block", "fork bomb"
    if REMOTE_SH.search(cmd):
        return "block", "running a downloaded script (curl | sh) is blocked; download, read, then run it"
    stages = _stages(cmd)
    worst = ALLOW
    for n, (argv, reds, piped) in enumerate(stages):
        if piped and os.path.basename(argv[0]) in DOWNLOAD:
            nxt = stages[n + 1][0] if n + 1 < len(stages) else []
            while nxt and os.path.basename(nxt[0]) in WRAP | {"sudo"}:
                nxt = nxt[1:]
            if nxt and os.path.basename(nxt[0]) in INTERPRETERS:
                return "block", "piping a download into a shell/interpreter (curl | sh) is blocked"
        d = _simple(argv, reds, cwd, roots, depth)
        if d[0] == "block":
            return d
        if SEV[d[0]] > SEV[worst[0]]:
            worst = d
        for tok in argv:  # $(...) and `...` inside a double-quoted word still run
            for inner in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", tok) if ("$(" in tok or "`" in tok) else []:
                d = _bash("".join(inner), cwd, roots, depth + 1)
                if SEV[d[0]] > SEV[worst[0]]:
                    worst = d
                if d[0] == "block":
                    return d
    return worst


# ---- entry points ----------------------------------------------------------
def _subject(tool: str, inp: dict) -> str:
    if tool == "Bash":
        return str(inp.get("command") or "")
    return str(inp.get("file_path") or inp.get("notebook_path") or "")


def classify(tool: str, inp: dict, cwd: str = "", worktree_root: str | None = None) -> tuple[str, str]:
    cwd = cwd or os.getcwd()
    wt = worktree_root or _worktree(cwd)
    roots = _roots(cwd, wt)
    if tool == "Bash":
        return _bash(_subject(tool, inp), cwd, roots)
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = _subject(tool, inp)
        return _write(path, cwd, roots) if path else ALLOW
    return ALLOW  # reads, search, web, MCP, tasks: always fine


def _match(rules, text: str) -> str | None:
    for rx in rules or []:
        try:
            if re.search(rx, text):
                return rx
        except re.error:
            pass
    return None


def check(tool: str, inp: dict, cwd: str = "", worktree_root: str | None = None, cfg: dict | None = None) -> tuple[str, str]:
    """("allow"|"block"|"ask", reason). Your block rules win; your allow rules override the built-in ones."""
    cfg = {**DEFAULTS, **(cfg if cfg is not None else settings())}
    if cfg["mode"] == "off":
        return "allow", "guard is off"
    text = _subject(tool, inp)
    if rx := _match(cfg["block"], text):
        return "block", f"matches your block rule {rx}"
    d, why = classify(tool, inp, cwd, worktree_root)
    if d != "allow" and _match(cfg["allow"], text):
        return "allow", "matches your allow rule"
    if d == "ask" and cfg["mode"] != "strict":
        return "allow", why
    return d, why


def hook(payload: dict) -> dict:
    """Claude Code PreToolUse hook: stdin JSON in, the JSON to print out ({} = no opinion, let it run)."""
    tool, inp = payload.get("tool_name") or "", payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()
    d, why = check(tool, inp, cwd)
    if d == "allow":
        return {}
    log({"decision": d, "reason": why, "tool": tool, "subject": _subject(tool, inp)[:300], "cwd": cwd, "session": payload.get("session_id", "")})
    msg = f"desk guard: {why}. " + ("Choose a safer way to do this." if d == "block" else "Needs the operator's approval.")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny" if d == "block" else "ask", "permissionDecisionReason": msg}}


def hook_settings() -> dict:
    """The `hooks` block for claude's --settings JSON; {} when the guard is off."""
    if settings()["mode"] == "off":
        return {}
    from server import config, projects_home

    dirs = [config.DATA_DIR, config.WORKDIR_ROOT, projects_home.root()]
    cmd = " ".join(shlex.quote(str(x)) for x in [sys.executable, Path(__file__).with_name("guard_hook.py"), *dirs])
    return {"hooks": {"PreToolUse": [{"matcher": HOOK_TOOLS, "hooks": [{"type": "command", "command": cmd, "timeout": 10}]}]}}


# ---- server half -----------------------------------------------------------
def _new_entries(offset: int) -> tuple[list[dict], int]:
    try:
        with (_data / "guard.log").open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if size < offset:
                offset = 0
            f.seek(offset)
            chunk = f.read()
    except OSError:
        return [], offset
    out = []
    for ln in chunk.decode(errors="replace").splitlines():
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if e.get("decision") in ("block", "ask"):
            out.append(e)
    return out, offset + len(chunk)


def setup(app, ctx) -> None:
    from fastapi import Body, HTTPException

    from server import config, projects_home, settings_store

    configure([config.DATA_DIR, config.WORKDIR_ROOT, projects_home.root()])

    def state() -> dict:
        return {**settings(), "modes": list(MODES), "blocked": recent(100)[::-1]}

    @app.get("/api/guard")
    async def get_guard() -> dict:
        return state()

    @app.put("/api/guard")
    async def put_guard(body: dict = Body(...)) -> dict:
        patch = {k: body[k] for k in DEFAULTS if body.get(k) is not None}
        if patch.get("mode", "auto") not in MODES:
            raise HTTPException(400, f"mode must be one of {', '.join(MODES)}")
        for k in ("allow", "block"):
            if k in patch and not (isinstance(patch[k], list) and all(isinstance(x, str) for x in patch[k])):
                raise HTTPException(400, f"{k} must be a list of regex strings")
            for rx in patch.get(k, []):
                try:
                    re.compile(rx)
                except re.error as exc:
                    raise HTTPException(400, f"bad regex {rx!r}: {exc}")
        settings_store.update({"guard": {**settings(), **patch}})
        return state()

    @app.post("/api/guard/test")
    async def test_guard(body: dict = Body(...)) -> dict:
        d, why = check(body.get("tool") or "Bash", body.get("input") or {}, body.get("cwd") or "")
        return {"decision": d, "reason": why}


_task = None


async def start(ctx) -> None:
    """The hook runs in claude's process tree; tail its log so the UI hears about blocks."""
    import asyncio

    global _task

    async def tail() -> None:
        _, off = _new_entries(0)  # only decisions made from now on
        while True:
            await asyncio.sleep(1)
            entries, off = _new_entries(off)
            for e in entries:
                await ctx.hub.broadcast({"type": "ext", "name": "guard", "blocked": e})

    _task = asyncio.create_task(tail())


async def stop() -> None:
    if _task:
        _task.cancel()
