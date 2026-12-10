# Review and land

A session that works in a git project runs on its own branch (`desk/<name>`) in a worktree. When it
finishes, a **Review** bar appears under the session header: branch, files changed, `+added −removed`,
and **Review** (file list with a colored diff), **Commit**, **Merge ▾** (merge or squash), **Open PR**, **Discard**.

- **Merge** commits any uncommitted work on the branch, merges it into the branch checked out in the main
  checkout, then removes the worktree and branch. It refuses when the main checkout has uncommitted changes to
  tracked files, when the merge would conflict (`git merge-tree`), or while a turn is running. Nothing is forced.
- **Open PR** pushes the branch and runs `gh pr create --fill`. It needs a git remote and the GitHub CLI.
- **Discard** stops the session's turn, then deletes the worktree and branch.

## Best of N

`/bestof 3 <prompt>` (or ⌘K → *Best of N*) runs the same prompt in 2–5 isolated worktrees, with the project and
model currently selected (no model selected: spread across the available executors). A comparison shows each
run's status, cost, time, files and diff size, live, with **Review** and **Pick this one**. Picking merges that
run and discards the others.

## API

| | |
|---|---|
| `GET /api/sessions/{id}/review` | branch, base, ahead/behind, files, uncommitted, `can_merge`, `conflicts_predicted` |
| `GET /api/sessions/{id}/diff?path=` | unified diff against the fork point (all files without `path`; capped) |
| `POST /api/sessions/{id}/commit` | `{message?}` |
| `POST /api/sessions/{id}/merge` | `{strategy: merge\|squash, delete_branch, message?}` |
| `POST /api/sessions/{id}/pr` | `{message?}` → `{url}` |
| `POST /api/sessions/{id}/discard` | |
| `POST /api/bestof` | `{text, cwd, n, variants: [{provider?, tier?, model?, access?}]}` |
| `GET /api/bestof/{group}` | the N sessions with status, cost, duration, files, additions/deletions |
| `POST /api/bestof/{group}/pick` | `{session_id, strategy?}` |

Landed sessions get `meta.landed` (`merged`, `squashed`, `discarded`).
