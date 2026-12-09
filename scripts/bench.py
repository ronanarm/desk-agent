#!/usr/bin/env python3
"""Benchmark the same prompts through desk and through plain `claude -p`, side by side.

  .venv/bin/python scripts/bench.py -n 3 --repo ~/Projects/foo --check "npm test" "fix the failing test" "add a --json flag"
  .venv/bin/python scripts/bench.py --file prompts.txt --arms desk,goal,claude --model claude-opus-5-5 --out bench.json

Each run gets its own fresh copy of --repo (or an empty folder), so arms never see each other's edits.
Arm `claude` is the default Claude Code harness with the same permission mode desk uses; arm `desk` submits a
task to the running desk (its router, memory, context and full harness); arm `goal` sends it to desk's goal endpoint
(the director plans and runs several tasks; `turns` is then the number of tasks). Compared per prompt: wall time,
cost (list-price value on a subscription), turns, tokens, and whether --check passed. Needs desk running for `desk`.
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics as st
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server import cli  # noqa: E402


def fresh_dir(repo: str) -> str:
    d = Path(tempfile.mkdtemp(prefix="bench-")) / "work"
    shutil.copytree(repo, d, symlinks=True) if repo else d.mkdir()
    return str(d)


def run_claude(prompt: str, cwd: str, model: str, timeout: int) -> dict:
    cmd = ["claude", "-p", "--output-format", "json", "--permission-mode", "bypassPermissions"] + (["--model", model] if model else []) + ["--", prompt]
    t0 = time.time()
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    wall = time.time() - t0
    try:
        r = json.loads(p.stdout)
    except ValueError:
        return {"wall": wall, "error": (p.stderr or p.stdout)[-300:]}
    u = r.get("usage") or {}
    return {"wall": wall, "cost": r.get("total_cost_usd", 0.0), "turns": r.get("num_turns"), "error": r.get("result") if r.get("is_error") else "",
            "tokens": sum(int(u.get(k, 0)) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))}


def run_desk(prompt: str, cwd: str, model: str, timeout: int) -> dict:
    h = cli._headers()
    body = {"text": prompt, "mode": "task", "cwd": cwd}
    t0 = time.time()
    with httpx.Client(base_url=cli._url(""), headers=h, timeout=30) as c:
        task = c.post("/api/command", json=body).raise_for_status().json()["task"]
        while time.time() - t0 < timeout:
            time.sleep(3)
            t = c.get(f"/api/tasks/{task['id']}").raise_for_status().json()
            if t["status"] in ("completed", "failed", "cancelled"):
                wall = time.time() - t0
                return {"wall": wall, "run": (t.get("finished_at") or 0) - (t.get("started_at") or 0), "cost": t.get("cost_usd") or 0.0,
                        "turns": (t.get("meta") or {}).get("turns"), "tokens": (t.get("tokens_in") or 0) + (t.get("tokens_out") or 0),
                        "error": t.get("summary") if t["status"] != "completed" else ""}
    return {"wall": time.time() - t0, "error": "timeout"}


def run_goal(prompt: str, cwd: str, model: str, timeout: int) -> dict:
    """Desk's goal endpoint: the director plans and runs tasks until done, blocked (it needs you) or out of budget."""
    t0 = time.time()
    with httpx.Client(base_url=cli._url(""), headers=cli._headers(), timeout=30) as c:
        g = c.post("/api/goals", json={"objective": prompt, "workspace": cwd}).raise_for_status().json()
        while time.time() - t0 < timeout:
            time.sleep(5)
            g = c.get(f"/api/goals/{g['id']}").raise_for_status().json()
            if g["status"] in ("done", "blocked", "paused", "cancelled"):
                tasks = g.get("tasks") or []
                return {"wall": time.time() - t0, "cost": g.get("spent_usd") or 0.0, "turns": len(tasks),
                        "tokens": sum((t.get("tokens_in") or 0) + (t.get("tokens_out") or 0) for t in tasks),
                        "error": "" if g["status"] == "done" else f"goal {g['status']}: {(g.get('question') or '')[:120]}"}
    return {"wall": time.time() - t0, "error": "timeout"}


ARMS = {"claude": run_claude, "desk": run_desk, "goal": run_goal}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prompts", nargs="*")
    ap.add_argument("--file", help="one prompt per line")
    ap.add_argument("-n", type=int, default=1, help="runs per prompt per arm")
    ap.add_argument("--arms", default="desk,claude")
    ap.add_argument("--repo", default="", help="folder copied fresh for every run")
    ap.add_argument("--check", default="", help="shell command run in the folder afterwards; exit 0 = pass")
    ap.add_argument("--model", default="", help="pin the model for the claude arm, e.g. claude-opus-5-5 (desk routes by itself)")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--out", default="", help="write raw runs as JSON")
    a = ap.parse_args()
    prompts = a.prompts + ([l.strip() for l in Path(a.file).read_text().splitlines() if l.strip()] if a.file else [])
    if not prompts:
        ap.error("give at least one prompt")
    arms = a.arms.split(",")
    runs: list[dict] = []
    for pi, prompt in enumerate(prompts):
        for i in range(a.n):
            for arm in arms:  # interleaved, so time-of-day and cache warmth hit both arms alike
                cwd = fresh_dir(a.repo)
                try:
                    r = ARMS[arm](prompt, cwd, a.model, a.timeout)
                except Exception as e:  # noqa: BLE001
                    r = {"wall": 0.0, "error": f"{type(e).__name__}: {e}"}
                if a.check:
                    r["pass"] = subprocess.run(a.check, shell=True, cwd=cwd, capture_output=True).returncode == 0
                runs.append({"prompt": prompt, "arm": arm, "i": i, **r})
                print(f"[{pi + 1}/{len(prompts)} #{i + 1}] {arm:6} {r['wall']:6.0f}s  ${r.get('cost') or 0:.3f}  turns={r.get('turns')}  "
                      f"{'PASS' if r.get('pass') else 'FAIL' if 'pass' in r else ''} {r.get('error') or ''}"[:160], flush=True)
                shutil.rmtree(Path(cwd).parent, ignore_errors=True)
    if a.out:
        Path(a.out).write_text(json.dumps(runs, indent=2))
    med = lambda xs: st.median(xs) if xs else 0  # noqa: E731
    print(f"\n{'prompt':40} {'arm':7} {'time s':>8} {'cost $':>8} {'turns':>6} {'tokens':>9} {'ok':>5}")
    for prompt in prompts:
        for arm in arms:
            rs = [r for r in runs if r["prompt"] == prompt and r["arm"] == arm]
            good = [r for r in rs if not r.get("error")]
            ok = f"{sum(1 for r in rs if r.get('pass', not r.get('error')))}/{len(rs)}"
            print(f"{prompt[:40]:40} {arm:7} {med([r['wall'] for r in good]):8.0f} {med([r.get('cost') or 0 for r in good]):8.3f} "
                  f"{med([r['turns'] for r in good if r.get('turns')]):6.0f} {med([r.get('tokens') or 0 for r in good]):9.0f} {ok:>5}")
    print("\nmedians over successful runs; ok = passed --check (or finished without error)")


if __name__ == "__main__":
    main()
