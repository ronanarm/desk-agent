"""Review and land a session's branch (commit, merge, PR, discard), and best-of-N runs of one prompt.

Everything works on the session's worktree and merges into the main checkout only when it is clean.
Nothing is forced: no force-push, no force-merge, and a running turn blocks every change.
"""
from __future__ import annotations

import asyncio
import re
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from .. import accounts, groups, providers, worktrees
from ..db import TERMINAL

_git = worktrees._git
DIFF_CAP = 400_000
_locks: dict[str, asyncio.Lock] = {}


def _run(args: list[str], cwd: str) -> tuple[bool, str]:
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=120)
        return r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr or r.stdout).strip()
    except FileNotFoundError:
        return False, f"{args[0]} is not installed"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


RUN = _run  # push and gh go through this, so tests inject a fake


def _fail(code: int, msg: str):
    raise HTTPException(code, msg)


def _merge_tree(repo: str, base: str, branch: str) -> bool | None:
    """True when merging would conflict, None when git is too old to say."""
    try:
        rc = subprocess.run(["git", "merge-tree", "--write-tree", base, branch], cwd=repo, capture_output=True, timeout=60).returncode
    except (OSError, subprocess.SubprocessError):
        return None
    return {0: False, 1: True}.get(rc)


def _lines(path: Path) -> tuple[int, bool]:
    """(line count, is binary) of a file, for untracked files that git diff doesn't list."""
    try:
        data = path.read_bytes()[:2_000_000]
    except OSError:
        return 0, True
    return (data.count(b"\n") + (not data.endswith(b"\n") and bool(data)), b"\0" in data)


def _changes(wt: dict, mb: str) -> list[dict]:
    """The branch's changes since it forked, working tree included (committed, uncommitted and new files)."""
    path = wt["path"]
    status = {p: s[0] for s, p in (l.split("\t", 1) for l in _git(["-c", "core.quotepath=off", "diff", "--name-status", "--no-renames", mb], path)[1].splitlines() if "\t" in l)}
    files = {}
    for l in _git(["-c", "core.quotepath=off", "diff", "--numstat", "--no-renames", mb], path)[1].splitlines():
        a, d, p = l.split("\t", 2)
        files[p] = {"path": p, "status": status.get(p, "M"), "additions": int(a) if a.isdigit() else 0, "deletions": int(d) if d.isdigit() else 0}
    for p in _git(["-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard"], path)[1].splitlines():
        files[p] = {"path": p, "status": "A", "additions": _lines(Path(path) / p)[0], "deletions": 0}
    return sorted(files.values(), key=lambda f: f["path"])


def summary(wt: dict) -> dict:
    repo, path, branch = wt["repo"], wt["path"], wt["branch"]
    if not Path(path).is_dir():
        return {"gone": True, "branch": branch}
    base = _base(repo)
    ok = bool(base)
    out = {"branch": branch, "base": base, "ahead": 0, "behind": 0, "files": [], "additions": 0, "deletions": 0,
           "uncommitted": bool(_git(["status", "--porcelain"], path)[1]), "main_dirty": False, "conflicts_predicted": None, "can_merge": False, "why": ""}
    mb_ok, mb = _git(["merge-base", base, branch], repo) if ok else (False, "")
    if not mb_ok:
        out["why"] = "the main checkout is not on a branch" if not ok else "the branch shares no history with the base"
        return out
    ahead_behind = _git(["rev-list", "--left-right", "--count", f"{base}...{branch}"], repo)[1].split()
    out["behind"], out["ahead"] = (int(n) for n in ahead_behind) if len(ahead_behind) == 2 else (0, 0)
    out["files"] = _changes(wt, mb)
    out["additions"], out["deletions"] = sum(f["additions"] for f in out["files"]), sum(f["deletions"] for f in out["files"])
    out["main_dirty"] = bool(_git(["status", "--porcelain", "-uno"], repo)[1])
    out["conflicts_predicted"] = _merge_tree(repo, base, branch) if out["ahead"] else False
    out["why"] = ("the main checkout has uncommitted changes" if out["main_dirty"] else
                  f"merging would conflict with {base}" if out["conflicts_predicted"] else
                  "" if out["ahead"] or out["uncommitted"] else "nothing to merge")
    out["can_merge"] = not out["why"]
    return out


def _base(repo: str) -> str:
    return _git(["symbolic-ref", "--short", "HEAD"], repo)[1]


def diff(wt: dict, rel: str = "") -> str:
    path = wt["path"]
    mb = _git(["merge-base", _base(wt["repo"]), wt["branch"]], wt["repo"])[1]
    if rel and rel not in {f["path"] for f in _changes(wt, mb)}:
        _fail(404, "no such changed file")
    new = [p for p in _git(["ls-files", "--others", "--exclude-standard"], path)[1].splitlines() if not rel or p == rel]
    text = "" if rel and new else _git(["diff", "--no-color", "--no-renames", mb, *(["--", rel] if rel else [])], path)[1]
    for p in new:
        n, binary = _lines(Path(path) / p)
        head = f"\ndiff --git a/{p} b/{p}\nnew file mode 100644\n"
        text += head + (f"Binary file {p} added\n" if binary else f"--- /dev/null\n+++ b/{p}\n@@ -0,0 +1,{n} @@\n"
                        + "".join("+" + l + "\n" for l in (Path(path) / p).read_text(errors="replace").splitlines()))
    return text[:DIFF_CAP] + ("\n… diff truncated" if len(text) > DIFF_CAP else "")


def commit(wt: dict, msg: str) -> dict:
    path = wt["path"]
    if not _git(["status", "--porcelain"], path)[1]:
        return {"committed": False}
    ok, err = _git(["add", "-A"], path)
    ok, err = _git(["commit", "-q", "-m", msg], path) if ok else (ok, err)
    if not ok:
        _fail(409, f"commit failed: {err[:300]}")
    return {"committed": True, "sha": _git(["rev-parse", "--short", "HEAD"], path)[1]}


def merge(wt: dict, msg: str, strategy: str, delete_branch: bool) -> dict:
    repo, path, branch = wt["repo"], wt["path"], wt["branch"]
    if strategy not in ("merge", "squash"):
        _fail(400, "strategy is merge or squash")
    commit(wt, msg)
    s = summary(wt)
    if s["why"]:
        _fail(409, s["why"][0].upper() + s["why"][1:])
    base = s["base"]
    ok, err = _git(["merge", "--squash", branch], repo) if strategy == "squash" else _git(["merge", "--no-edit", "-m", f"Merge {branch}: {msg}", branch], repo)
    if ok and strategy == "squash":
        ok, err = _git(["commit", "-q", "-m", msg], repo)
    if not ok:
        _git(["reset", "--merge"], repo)  # the main checkout was clean, so this only undoes our attempt
        _fail(409, f"merge failed: {err[:300]}")
    removed = _git(["worktree", "remove", path], repo)[0]
    if removed and delete_branch:
        _git(["branch", "-D" if strategy == "squash" else "-d", branch], repo)
    return {"merged": True, "branch": branch, "base": base, "strategy": strategy, "removed": removed, "head": _git(["rev-parse", "--short", "HEAD"], repo)[1]}


def pr(wt: dict, msg: str) -> dict:
    repo, branch = wt["repo"], wt["branch"]
    if not _git(["remote"], repo)[1]:
        _fail(400, "This project has no git remote to push to.")
    if not RUN(["gh", "--version"], repo)[0]:
        _fail(400, "The GitHub CLI (gh) isn't installed or isn't on PATH.")
    commit(wt, msg)
    ok, err = RUN(["git", "push", "-u", "origin", branch], wt["path"])
    if not ok:
        _fail(502, f"push failed: {err[:300]}")
    base = _base(repo)
    ok, out = RUN(["gh", "pr", "create", "--fill", "--head", branch, *(["--base", base] if base else [])], wt["path"])
    url = re.search(r"https?://\S+", out)
    if not ok and not url:
        _fail(502, f"gh pr create failed: {out[:300]}")
    return {"url": url.group(0) if url else "", "branch": branch, "pushed": True, "existing": not ok}


def discard(wt: dict) -> dict:
    repo = wt["repo"]
    _git(["worktree", "remove", "--force", wt["path"]], repo)
    _git(["worktree", "prune"], repo)
    _git(["branch", "-D", wt["branch"]], repo)
    return {"discarded": True, "branch": wt["branch"]}


class Review:
    def __init__(self, ctx: SimpleNamespace):
        self.ctx = ctx

    async def load(self, root_id: str, need_wt: bool = True) -> tuple[dict, list[dict], dict]:
        turns = await self.ctx.orch.session_turns(root_id)
        if not turns:
            _fail(404, "no such session")
        root = await self.ctx.db.get_task(root_id) or turns[0]
        wt = next((m["worktree"] for t in reversed(turns) if (m := t["meta"] or {}).get("worktree")), None) or (root["meta"] or {}).get("worktree")
        if need_wt and not wt:
            _fail(400, "this session has no worktree")
        return root, turns, wt or {}

    @staticmethod
    def busy(turns: list[dict]) -> bool:
        return any(t["status"] not in TERMINAL for t in turns)

    def lock(self, wt: dict) -> asyncio.Lock:
        return _locks.setdefault(wt["repo"], asyncio.Lock())

    async def mark(self, root_id: str, landed: str) -> None:
        root = await self.ctx.db.get_task(root_id)
        if root:
            await self.ctx.db.update_task(root_id, meta=lambda m: {**m, "landed": landed})
            await self.ctx.orch._publish(root_id)
        await self.ctx.hub.broadcast({"type": "ext", "ext": "review", "session": root_id})

    async def idle(self, root_id: str, wt: dict) -> tuple[dict, list[dict]]:
        root, turns, _ = await self.load(root_id)
        if (root["meta"] or {}).get("landed"):
            _fail(409, f"this session was already {root['meta']['landed']}")
        if not Path(wt["path"]).is_dir():
            _fail(404, "the worktree is gone")
        if self.busy(turns):
            _fail(409, "a turn is still running; stop it first")
        return root, turns

    async def get(self, root_id: str) -> dict:
        root, turns, wt = await self.load(root_id)
        landed = (root["meta"] or {}).get("landed", "")
        out = {"landed": landed, "busy": self.busy(turns)} | (await asyncio.to_thread(summary, wt) if not landed else {"gone": True, "branch": wt["branch"]})
        out["can_merge"] = bool(out.get("can_merge")) and not out["busy"]
        return out

    async def act(self, root_id: str, fn, landed: str = "") -> dict:
        """Run a change on the session's branch under the repo lock; `landed` marks the session when it succeeds."""
        _, turns, wt = await self.load(root_id)
        async with self.lock(wt):
            await self.idle(root_id, wt)
            out = await asyncio.to_thread(fn, wt)
        if landed:
            await self.mark(root_id, landed)
        else:
            await self.ctx.hub.broadcast({"type": "ext", "ext": "review", "session": root_id})
        return out

    @staticmethod
    def message(root: dict, given: str = "") -> str:
        return (given.strip() or re.sub(r"^↳\s*", "", root.get("title") or "").strip() or "desk session changes")[:200]

    async def land(self, root_id: str, strategy: str, delete_branch: bool, message: str = "") -> dict:
        root, _, _ = await self.load(root_id)
        msg = self.message(root, message)
        return await self.act(root_id, lambda wt: merge(wt, msg, strategy, delete_branch), landed="squashed" if strategy == "squash" else "merged")

    async def drop(self, root_id: str) -> dict:
        _, turns, wt = await self.load(root_id)
        if self.busy(turns):
            await self.ctx.orch.stop(root_id)
            for _ in range(40):
                if not self.busy(await self.ctx.orch.session_turns(root_id)):
                    break
                await asyncio.sleep(0.1)
        return await self.act(root_id, discard, landed="discarded")


class CommitIn(BaseModel):
    message: str = ""


class MergeIn(CommitIn):
    strategy: str = "merge"
    delete_branch: bool = True


class BestofIn(BaseModel):
    text: str
    cwd: str
    n: int = 2
    variants: list[dict] = []


class PickIn(BaseModel):
    session_id: str
    strategy: str = "merge"


def setup(app: FastAPI, ctx: SimpleNamespace) -> None:
    rv = Review(ctx)

    @app.get("/api/sessions/{root_id}/review")
    async def review_get(root_id: str) -> dict:
        return await rv.get(root_id)

    @app.get("/api/sessions/{root_id}/diff", response_class=PlainTextResponse)
    async def review_diff(root_id: str, path: str = "") -> str:
        _, _, wt = await rv.load(root_id)
        if not Path(wt["path"]).is_dir():
            _fail(404, "the worktree is gone")
        return await asyncio.to_thread(diff, wt, path)

    @app.post("/api/sessions/{root_id}/commit")
    async def review_commit(root_id: str, body: CommitIn) -> dict:
        root, _, _ = await rv.load(root_id)
        msg = rv.message(root, body.message)
        return await rv.act(root_id, lambda wt: commit(wt, msg))

    @app.post("/api/sessions/{root_id}/merge")
    async def review_merge(root_id: str, body: MergeIn) -> dict:
        return await rv.land(root_id, body.strategy, body.delete_branch, body.message)

    @app.post("/api/sessions/{root_id}/pr")
    async def review_pr(root_id: str, body: CommitIn) -> dict:
        root, _, _ = await rv.load(root_id)
        msg = rv.message(root, body.message)
        return await rv.act(root_id, lambda wt: pr(wt, msg))

    @app.post("/api/sessions/{root_id}/discard")
    async def review_discard(root_id: str) -> dict:
        return await rv.drop(root_id)

    # ---- best of N: the same prompt in N isolated worktrees, then pick one ----
    def spread(n: int, variants: list[dict]) -> list[dict]:
        if variants:
            return [variants[i % len(variants)] for i in range(n)]
        reg = providers.registry()
        names = [k for k, p in reg.items() if providers.available(p)[0] and k != "antigravity" and not accounts.is_extra(k)]
        names = [k for k in names if k != "mock"] or names
        return [{"provider": names[i % len(names)]} if len(names) > 1 else {} for i in range(n)]

    async def members(group: str) -> list[dict]:
        rows = [t for t in await ctx.db.list_tasks(2000, light=True) if (t["meta"] or {}).get("bestof") == group]
        return sorted(rows, key=lambda t: (t["meta"] or {}).get("bestof_n", 0))

    async def candidate(root: dict) -> dict:
        turns = await ctx.orch.session_turns(root["id"])
        last, now = turns[-1], time.time()
        live = [t for t in turns if t["status"] not in TERMINAL]
        status = "waiting" if any(t["status"] == "waiting_for_human" for t in live) else "running" if live else last["status"]
        wt = next((m["worktree"] for t in reversed(turns) if (m := t["meta"] or {}).get("worktree")), {})
        landed = (root["meta"] or {}).get("landed", "")
        s = {"gone": True} if landed or not wt else await asyncio.to_thread(summary, wt)
        return {"id": root["id"], "n": (root["meta"] or {}).get("bestof_n", 0), "status": status, "landed": landed,
                "provider": last["provider"] or (last["meta"] or {}).get("ran_on", ""), "model": last["model"],
                "cost_usd": sum(t["cost_usd"] or 0 for t in turns), "summary": last["summary"],
                "duration": sum(max(0, (t["finished_at"] or now) - t["started_at"]) for t in turns if t["started_at"]),
                "branch": wt.get("branch", ""), "files": len(s.get("files", [])), "paths": [f["path"] for f in s.get("files", [])[:8]],
                "additions": s.get("additions", 0), "deletions": s.get("deletions", 0), "uncommitted": s.get("uncommitted", False),
                "conflicts_predicted": s.get("conflicts_predicted"), "can_merge": s.get("can_merge", False)}

    async def group_view(group: str) -> dict:
        rows = await members(group)
        if not rows:
            _fail(404, "no such best-of group")
        return {"group": group, "sessions": [await candidate(r) for r in rows]}

    @app.post("/api/bestof")
    async def bestof(body: BestofIn) -> dict:
        if not 2 <= body.n <= 5:
            _fail(400, "n is between 2 and 5")
        if not body.text.strip():
            _fail(400, "say something")
        if not worktrees.enabled() or not worktrees.repo_of(groups.scope(body.cwd) or body.cwd):
            _fail(400, "best-of needs a git project with at least one commit (and worktrees on)")
        group, started = uuid.uuid4().hex[:8], []
        try:
            for i, v in enumerate(spread(body.n, body.variants)):
                r = await ctx.run_command(body.text, mode="task", kind="code", tier=v.get("tier") or "auto", provider=v.get("provider") or "",
                                          cwd=body.cwd, access=v.get("access") or "", model=v.get("model") or "", meta={"bestof": group, "bestof_n": i})
                started.append(r["task"]["id"])
                if not (r["task"]["meta"] or {}).get("worktree"):
                    _fail(400, "couldn't create a worktree for this project")
        except Exception:
            for tid in started:  # don't leave half a group running
                try:
                    await rv.drop(tid)
                except HTTPException:
                    pass
            raise
        return await group_view(group)

    @app.get("/api/bestof/{group}")
    async def bestof_get(group: str) -> dict:
        return await group_view(group)

    @app.post("/api/bestof/{group}/pick")
    async def bestof_pick(group: str, body: PickIn) -> dict:
        ids = [r["id"] for r in await members(group)]
        if body.session_id not in ids:
            _fail(404, "that session isn't in this group")
        out = await rv.land(body.session_id, body.strategy, True)  # the rest are only discarded once this landed
        dropped = []
        for i in ids:
            if i != body.session_id and not ((await ctx.db.get_task(i))["meta"] or {}).get("landed"):
                await rv.drop(i)
                dropped.append(i)
        return {"picked": body.session_id, "merge": out, "discarded": dropped}
