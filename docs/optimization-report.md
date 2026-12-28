# Optimization report (2026-12-28)

## Summary

The 16 optimization commits (`36c1858..3df091f`) and the seven findings left over from the survey are done.
Nothing is merged or deployed, so the live desk still runs the old code.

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

## Verification of the 16 commits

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

## Survey findings, now fixed

All seven are done on `desk/desk-agent-s-done-7b12`, which also contains the 16 commits above and `origin/main`.

| # | Finding | Fix |
|---|---|---|
| 1 | Step logs made up most of the database | Long event payloads are stored compressed; existing ones are converted once at startup. Nothing is deleted. On a copy of the live database: 56.8 → 35.3 MB in 1.2 s |
| 2 | Two updates to one task could overwrite each other | Every change to a task's or goal's details reads and writes under one lock |
| 3 | Every connect sent all goals with their reports | Reports and director's notes are left out and fetched when a goal is opened (138 → 90 KB on the live data) |
| 4 | The running turn was redrawn whole on each step | Only the parts that differ are changed |
| 5 | Wake-word detection ran on the server loop | It runs on its own thread |
| 6 | The browser view re-downloaded events every 3 s | It asks only for events after the last one it has |
| 7 | A cron with day-of-month and weekday needed both | Either fires, as in standard cron. The live desk had no schedules when checked |

Tests: `tests/test_findings.py` and two in `tests/test_ui_browser.py`. Python 3.11 with Chromium: 301 passed (with `origin/main` at `72e9e68` merged in).
The CI command on Python 3.10 and 3.12 runs on pull request 25.

One full run early in this work hung and was stopped. It did not recur in 14 further runs with stack dumps armed, and
the cause is unknown.

## Release

Merge, then deploy with a deferred restart (restarting desk kills running sessions).

Going back to the old code after deploying would leave it unable to read the compressed log rows. Back up
`desk.db` first if a rollback must stay possible.

## Caveats

- Not tested on a real phone or with live voice; the wake-word change is tested with a stand-in model.
- Some old-code test failures may come from functions that did not exist yet, so 14 failures do not prove 14 separate bugs.
- CI installs no Playwright or `numpy`, so it skips the browser tests and the tests that need `numpy`.
- The work session reported that the new session lookup matched the old one on a copy of the live database
  (171 sessions). That was not repeated here.
- "Claim all" belongs to the game project, not desk. The work session reported an unmerged fix there
  (`9e5c8d01`); it was not checked here.
