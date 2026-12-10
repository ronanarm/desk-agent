import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import settings_store
from server.ext import review

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def wait_for(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if v := fn():
            return v
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


@pytest.fixture(scope="module")
def client():
    from server.main import app

    with TestClient(app, base_url="http://localhost:8088") as c:
        yield c


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, request):
    r = tmp_path / request.node.name.replace("[", "_").replace("]", "")
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("one\ntwo\nthree\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    settings_store.update({"projects": [*settings_store.get().get("projects", []), str(r)]})
    return r


def session(client, repo, text="refactor the parser module and fix the failing tests"):
    t = client.post("/api/command", json={"text": text, "mode": "task", "kind": "code", "cwd": str(repo)}).json()["task"]
    wait_for(lambda: client.get(f"/api/tasks/{t['id']}").json()["status"] == "completed")
    return t["id"], Path(t["meta"]["worktree"]["path"]), t["meta"]["worktree"]["branch"]


def test_review_diff_and_commit(client, repo):
    sid, wt, branch = session(client, repo)
    (wt / "a.txt").write_text("one\nTWO\nthree\nfour\n")
    (wt / "new.txt").write_text("hello\nworld\n")
    r = client.get(f"/api/sessions/{sid}/review").json()
    assert (r["branch"], r["base"], r["ahead"], r["uncommitted"], r["can_merge"]) == (branch, "main", 0, True, True)
    assert {f["path"]: (f["status"], f["additions"], f["deletions"]) for f in r["files"]} == {"a.txt": ("M", 2, 1), "new.txt": ("A", 2, 0)}
    assert (r["additions"], r["deletions"]) == (4, 1)
    d = client.get(f"/api/sessions/{sid}/diff").text
    assert "+TWO" in d and "+++ b/new.txt" in d and "+hello" in d
    only = client.get(f"/api/sessions/{sid}/diff", params={"path": "new.txt"}).text
    assert "+hello" in only and "TWO" not in only
    assert client.get(f"/api/sessions/{sid}/diff", params={"path": "../x"}).status_code == 404
    c = client.post(f"/api/sessions/{sid}/commit", json={"message": "my change"}).json()
    assert c["committed"] and git(wt, "log", "-1", "--format=%s") == "my change"
    r = client.get(f"/api/sessions/{sid}/review").json()
    assert (r["ahead"], r["uncommitted"], len(r["files"])) == (1, False, 2)
    assert client.post(f"/api/sessions/{sid}/commit", json={}).json() == {"committed": False}
    assert "+TWO" in client.get(f"/api/sessions/{sid}/diff").text  # committed work still diffs against the fork point


def test_merge_and_squash(client, repo):
    sid, wt, branch = session(client, repo)
    (wt / "new.txt").write_text("hi\n")  # left uncommitted: merge commits it
    out = client.post(f"/api/sessions/{sid}/merge", json={"strategy": "merge"}).json()
    assert out["merged"] and out["removed"] and (repo / "new.txt").read_text() == "hi\n"
    assert not wt.exists() and not git(repo, "branch", "--list", branch)
    assert client.get(f"/api/sessions/{sid}/review").json()["landed"] == "merged"
    assert client.post(f"/api/sessions/{sid}/merge", json={}).status_code == 409

    sid, wt, branch = session(client, repo, "add tests for the parser and fix the lint errors")
    for i in (1, 2):
        (wt / f"f{i}.txt").write_text(f"{i}\n")
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", f"step {i}")
    before = int(git(repo, "rev-list", "--count", "HEAD"))
    assert client.post(f"/api/sessions/{sid}/merge", json={"strategy": "squash", "message": "both steps"}).json()["merged"]
    assert int(git(repo, "rev-list", "--count", "HEAD")) == before + 1 and git(repo, "log", "-1", "--format=%s") == "both steps"
    assert (repo / "f1.txt").exists() and (repo / "f2.txt").exists() and not git(repo, "branch", "--list", branch)


def test_conflict_and_dirty_main_are_refused(client, repo):
    sid, wt, branch = session(client, repo)
    (wt / "a.txt").write_text("one\nbranch\nthree\n")
    git(wt, "commit", "-qam", "branch edit")
    (repo / "a.txt").write_text("one\nmain\nthree\n")
    git(repo, "commit", "-qam", "main edit")
    r = client.get(f"/api/sessions/{sid}/review").json()
    assert r["conflicts_predicted"] is True and not r["can_merge"] and r["behind"] == 1
    head = git(repo, "rev-parse", "HEAD")
    assert "conflict" in client.post(f"/api/sessions/{sid}/merge", json={}).json()["detail"]
    assert git(repo, "rev-parse", "HEAD") == head and not git(repo, "status", "--porcelain") and wt.exists()

    sid, wt, branch = session(client, repo, "add tests for the parser and fix the lint errors")
    (wt / "other.txt").write_text("x\n")
    (repo / "a.txt").write_text("one\nlocal uncommitted\nthree\n")
    assert client.get(f"/api/sessions/{sid}/review").json()["main_dirty"] is True
    r = client.post(f"/api/sessions/{sid}/merge", json={})
    assert r.status_code == 409 and "uncommitted" in r.json()["detail"]
    assert (repo / "a.txt").read_text() == "one\nlocal uncommitted\nthree\n" and not (repo / "other.txt").exists()


def test_running_turn_blocks_changes_and_discard_stops_it(client, repo):
    t = client.post("/api/command", json={"text": "SLOW_ME refactor the parser module", "mode": "task", "kind": "code", "cwd": str(repo)}).json()["task"]
    wt = Path(t["meta"]["worktree"]["path"])
    wait_for(lambda: client.get(f"/api/tasks/{t['id']}").json()["status"] == "running")
    assert client.post(f"/api/sessions/{t['id']}/commit", json={}).status_code == 409
    assert client.post(f"/api/sessions/{t['id']}/merge", json={}).status_code == 409
    assert client.get(f"/api/sessions/{t['id']}/review").json()["busy"] is True
    assert client.post(f"/api/sessions/{t['id']}/discard").json()["discarded"]
    assert not wt.exists() and not git(repo, "branch", "--list", t["meta"]["worktree"]["branch"])
    assert client.get(f"/api/sessions/{t['id']}/review").json()["landed"] == "discarded"


def test_pr_uses_injected_runner(client, repo, monkeypatch):
    sid, wt, branch = session(client, repo)
    (wt / "new.txt").write_text("hi\n")
    calls = []

    def fake(gh_ok):
        def run(args, cwd):
            calls.append(args)
            if args[:2] == ["gh", "--version"]:
                return gh_ok, ""
            return True, "https://github.com/o/r/pull/7" if args[:3] == ["gh", "pr", "create"] else ""
        return run

    monkeypatch.setattr(review, "RUN", fake(True))
    assert client.post(f"/api/sessions/{sid}/pr", json={}).status_code == 400 and not calls  # no remote
    git(repo, "remote", "add", "origin", str(repo))
    monkeypatch.setattr(review, "RUN", fake(False))
    assert client.post(f"/api/sessions/{sid}/pr", json={}).status_code == 400 and calls == [["gh", "--version"]]  # nothing pushed
    calls.clear()
    monkeypatch.setattr(review, "RUN", fake(True))
    assert client.post(f"/api/sessions/{sid}/pr", json={}).json()["url"] == "https://github.com/o/r/pull/7"
    assert ["git", "push", "-u", "origin", branch] in calls and calls[-1][:3] == ["gh", "pr", "create"] and "--fill" in calls[-1]
    assert git(wt, "log", "-1", "--format=%s")  # uncommitted work was committed before pushing
    assert wt.exists()  # a PR leaves the branch to be reviewed


def test_bestof_create_compare_pick(client, repo):
    assert client.post("/api/bestof", json={"text": "x", "cwd": str(repo), "n": 1}).status_code == 400
    assert client.post("/api/bestof", json={"text": "x", "cwd": str(repo.parent), "n": 2}).status_code == 400  # not a git project
    g = client.post("/api/bestof", json={"text": "refactor the parser module and fix the failing tests", "cwd": str(repo), "n": 3}).json()
    ids = [s["id"] for s in g["sessions"]]
    assert len(ids) == 3 and [s["n"] for s in g["sessions"]] == [0, 1, 2]
    tasks = [client.get(f"/api/tasks/{i}").json() for i in ids]
    assert {t["meta"]["bestof"] for t in tasks} == {g["group"]} and len({t["meta"]["worktree"]["path"] for t in tasks}) == 3
    wait_for(lambda: all(client.get(f"/api/tasks/{i}").json()["status"] == "completed" for i in ids))
    for k, t in enumerate(tasks):
        (Path(t["meta"]["worktree"]["path"]) / f"v{k}.txt").write_text("x\n" * (k + 1))
    g = client.get(f"/api/bestof/{g['group']}").json()
    assert [(s["status"], s["files"], s["additions"]) for s in g["sessions"]] == [("completed", 1, 1), ("completed", 1, 2), ("completed", 1, 3)]
    assert all(s["can_merge"] and s["paths"] for s in g["sessions"])
    out = client.post(f"/api/bestof/{g['group']}/pick", json={"session_id": ids[1]}).json()
    assert out["picked"] == ids[1] and sorted(out["discarded"]) == sorted([ids[0], ids[2]])
    assert (repo / "v1.txt").exists() and not (repo / "v0.txt").exists() and not (repo / "v2.txt").exists()
    assert [Path(t["meta"]["worktree"]["path"]).exists() for t in tasks] == [False] * 3
    assert not git(repo, "branch", "--list", "desk/*")
    assert [s["landed"] for s in client.get(f"/api/bestof/{g['group']}").json()["sessions"]] == ["discarded", "merged", "discarded"]
    assert client.post(f"/api/bestof/{g['group']}/pick", json={"session_id": "nope"}).status_code == 404
