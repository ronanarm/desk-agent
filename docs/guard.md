# Guard

Agents run unattended (Claude Code in `bypassPermissions`), so nothing asks before a command runs. The guard is a
`PreToolUse` hook (`server/ext/guard_hook.py`, rules in `server/ext/guard.py`) that checks every Bash, Write, Edit,
MultiEdit and NotebookEdit call and blocks the few dangerous ones. It is rule-based, calls no model and fails open: if
the hook itself errors, the tool runs and the error is logged. Claude sees the block reason and picks another way.

## Modes

Set in the session header tag (click to cycle), `/guard auto|strict|off`, or `PUT /api/guard`.

| mode | |
|---|---|
| `auto` (default) | blocks the list below, allows everything else |
| `strict` | also *asks* about ambiguous actions (headless runs treat an ask as a refusal) |
| `off` | no hook is installed |

The mode applies to the next turn. Codex and Gemini are not covered; they have their own sandboxes.

## Default policy

Allowed: reads, builds, tests, package installs, web and MCP tools, edits inside the session folder, its worktree,
`/tmp` and desk's own folders, and git commit/branch/merge in a `desk/*` worktree.

Blocked:
- `sudo`, `su`, `doas`, shutdown/reboot, `killall`, `kill` of pid 1 / 0 / -1
- `rm -r` (and `find -delete`) of `/`, `~`, or anything outside the session folder, worktree and tmp
- `git push` with force, `--mirror`, `--all`, or to `main`/`master`; `git reset --hard` and `git clean -f` on a main checkout
- writes to `~/.ssh`, `~/.aws`, `~/.config`, `~/.gnupg`, `~/.kube`, system folders, another project's `.env`, and desk's own
  `config.json` / vault / `guard.log`; changing guard settings through the API
- `mkfs`, `fdisk`, `diskutil erase*`, `dd of=/dev/…`, fork bombs, `curl | sh` and `bash <(curl …)`

Ambiguous (allowed in `auto`, asked in `strict`): writes outside the working folder, `pkill`, `git commit/merge/rebase`
outside a worktree, discarding changes in a main checkout, paths built from variables.

## Adding rules

Regexes, searched in the command (Bash) or file path (Write/Edit):

```
PUT /api/guard   {"block": ["terraform\\s+destroy", "^make deploy"], "allow": ["^sudo -n systemctl status"]}
```

Your `block` rules always win. An `allow` rule overrides the built-in block and ask results for matching actions, so keep
it narrow. Try a rule without running anything:

```
POST /api/guard/test   {"tool": "Bash", "input": {"command": "git push origin main"}, "cwd": "/path/to/project"}
```

Or edit `"guard"` in `data/config.json`. Blocks and asks are appended to `data/guard.log` and shown by `GET /api/guard`
(last 100, newest first); the UI toasts each block live.

## Limits

A heuristic shell parser, not a sandbox: a determined agent can obfuscate around it (for example by writing a script and
running it). It stops mistakes, not adversaries. For hard isolation turn on Claude Code's sandbox.
