# Optimization report (2026-12-28)

## Summary

The optimization work is real: 16 commits on `desk/find-every-optimization-bug-0646` (`36c1858..3df091f`), and all tests pass.
Nothing is pushed, merged or deployed, so the live desk still runs the old code.

The seven lower-priority findings are still open. They were listed only in the work session's final message, not in the
repo, and are recorded below.

## Implemented

Timings were measured by the work session on a synthetic set of about 900 tasks. They were **not re-measured** here.

### Performance

| Commit | Change |
|---|---|
| `1d6fc4e` | Session turns, results and spend are looked up by index (16 → 0.4 ms) |
| `dd190c3` | Threads are grouped in one pass (577 → 22 ms at startup) |
| `16065f3` | Working-folder snapshots take about half the time |
| `a508e89` | Only the new part of Claude transcripts is read |
| `11c2c99` | Rendered steps are reused (300-step thread: 24 → 1.5 ms); `9d185e2` is its test-compatibility follow-up |

### Responsiveness

| Commit | Change |
|---|---|
| `c06239f` | A long prompt no longer freezes the server (about 1.2 s → 60 ms, off the event loop) |
| `b7c8f3b` | A slow phone or ntfy server no longer holds up agents |
| `b55c63c` | Artifact and project files are read off the event loop |
| `3674631` | Usage answers at once from the last reading |

### Resource use

| Commit | Change |
|---|---|
| `64ce632` | App shell is served from memory, precompressed, with 304s for unchanged files |
| `3674631` | Plan history is bounded; hung `/usage` calls are reaped |
| `11c2c99` | UI polls only while visible; live browser frames are freed |
| `18426ef` | Failed browser, recording or terminal starts are cleaned up |

### Bugs

| Commit | Fix |
|---|---|
| `1d6fc4e` | Sessions older than the newest 2,000 tasks lost turns; goal deletion left older tasks behind |
| `16065f3` | Runs listed files changed by parallel sessions |
| `b7c8f3b` | Events sent during the opening snapshot could arrive out of order |
| `b55c63c` | A dangling link broke the file list |
| `a54663e` | 29 February schedules failed, and one impossible schedule could stop the rest |
| `11c2c99` | Steps missed on reconnect were not fetched; sockets stayed dead after a phone slept |
| `e83240a` | Finished tasks could stay on "queued"; Retry stored the new task under the old id |

Tests: `62af3cf` (new tests), `3df091f` (tests remove their temp folders).

## Verification (run for this report)

| Check | Result |
|---|---|
| Server tests, Python 3.11 | 258 passed |
| Real-browser tests, Python 3.11 | 28 passed |
| **Total** | **286 passed, 0 failed, 0 skipped** |
| CI command (`pytest -q`, `.[dev]` only), Python 3.10 and 3.12 | each 255 passed, 4 skipped |
| Trial merge with `origin/main` (`72e9e68`) | no conflicts; 263 server + 29 browser = 292 passed |
| New `tests/test_performance.py` against the old code (`36c1858`) | 14 failed, 1 passed |
| `compileall` (Python) and `node --check` (UI and edge scripts) | clean |

- The expected count of 283 is the total without `numpy`, where three voice tests skip. With it installed, 286 run.
- The project defines no lint or build step (CI only runs tests). `ruff check --isolated .` reports 319 style
  findings; it is not a project gate and nothing was changed for it.
- `package.sh` builds a release tarball; it was not run.
- A first test run had 8 failures because the runner put the temp folder inside the test `HOME`. With the default
  temp folder all of them passed. No code change was needed.

## Remaining items

The seven findings from the survey. Priorities are assigned by this report.

| # | Priority | Finding | Where | Effort |
|---|---|---|---|---|
| 1 | Medium | Step logs are kept until their task is deleted (33 MB of a 55 MB database at survey time) | `server/db.py` | Small; needs a retention choice |
| 2 | Medium | Two simultaneous updates to one task can overwrite each other's details | `server/orchestrator.py`, `server/db.py` | Medium |
| 3 | Low | Every connect sends all goals with their full reports | `server/main.py`, `ui/index.html` | Medium |
| 4 | Low | The step in progress is still redrawn whole on each update | `ui/index.html` | Medium |
| 5 | Low | Wake-word detection runs on the main server loop | `server/voice.py` | Small to medium |
| 6 | Low | The live browser view re-downloads a task's events every 3 s (up to 200) | `ui/app/workbench.js` | Small |
| 7 | Low | A cron with both day-of-month and weekday needs both to match; standard cron needs either | `server/schedules.py` | Small; changes behaviour |

Release steps still to do:

1. Push the branch and open a pull request. Local `main` is one commit behind `origin/main`.
2. Merge, then deploy with a deferred restart (restarting desk kills running sessions).

## Caveats

- Not tested on a real phone or with live voice.
- Some old-code test failures may come from functions that did not exist yet, so 14 failures do not prove 14 separate bugs.
- CI installs no Playwright or `numpy`, so it skips the browser tests and three voice tests.
- The work session reported that the new session lookup matched the old one on a copy of the live database
  (171 sessions). That was not repeated here.
- "Claim all" belongs to the game project, not desk. The work session reported an unmerged fix there
  (`9e5c8d01`); it was not checked here.
