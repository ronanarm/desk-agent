# Backlog

A To-do queue agents pull work from. Drop cards in; desk starts each as a normal session (its own worktree for
code work) up to a concurrency limit, and the card follows the session.

**Add:** the Backlog box on the Inbox (one task per line, <kbd>↵</kbd> adds, <kbd>⌘↵</kbd> adds and starts),
`/todo fix X` in any message box, or ⌘K → *Add to backlog…*.

**Lifecycle:** `todo` → `running` → `review` (finished; ✓ moves it to `done`) · `failed` (retried once automatically) ·
`paused`. A running card is flagged *needs you* while its agent waits on a question. Cards survive restarts; a session
interrupted by a restart counts as failed and gets its one retry. A card with `depends_on` waits until that card is `done`
(review is not enough). Higher priority (0-2) starts first, then oldest.

**Settings** (`backlog` in `data/config.json`): `max_parallel` 0 · `per_project` 0 (running cards per project; 0 = no limit) ·
`paused` false · `auto_retry` true. Pause/resume the whole queue from the UI or the API.

**API**

| | |
|---|---|
| `GET /api/backlog` | `{cards, settings}` |
| `POST /api/backlog` | `prompt`, or `prompts` (newline separated, one card each); optional `title project priority depends_on model provider tier access autopilot` |
| `PATCH /api/backlog/{id}` | edit fields; `status` may be set to `todo` or `paused` on a card that isn't running |
| `DELETE /api/backlog/{id}` | |
| `POST /api/backlog/{id}/start` | run now, ignoring limits and pause (also retries a failed card) |
| `POST /api/backlog/{id}/done` | |
| `POST /api/backlog/pause` · `/resume` | whole queue |

`project` is a folder; empty lets desk route it by what the prompt mentions. `autopilot` starts a goal instead of a task.
