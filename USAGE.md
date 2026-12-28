# Using desk

desk is an orchestrator on top of Claude Code, Codex and Gemini. You talk to one place; it picks
the executor and model, runs agents in parallel, answers their questions from your goal, and
reports back.

## The model: Project → Session

- **Project** = a folder (or *General* for no folder, *Personal* for mail/calendar/money). The sidebar lists
  every project with its sessions underneath (on a phone: the **Sessions** tab). Collapse a project with its arrow; **＋** starts a session in it.
- **Session** = one conversation with an agent, like a terminal Claude Code or Codex session. Every follow-up
  continues the same executor session, so it keeps its context. A session in a git project that does code work
  gets its **own worktree and branch** (`desk/<name>`), so parallel sessions never edit the same checkout.
- **Autopilot** = a session handed to the director: it plans, runs agents in parallel, answers their questions
  from your goal and keeps going (with a budget) until it's done. Its agents are listed live inside it.
  Agents that go silent for 20 minutes or hit the time limit are resumed where they stopped, up to 3 times
  (`DESK_TASK_STALL_SECS`, `DESK_TASK_CONTINUES`); goal agents also resume after desk restarts.

Status: spinner = working · amber diamond = needs you · green dot = finished since you last looked · red ✕ = failed.
*Active* filters the list to sessions that are working, waiting or unread.
Read and unread are kept by the server, so reading a session on one device clears its dot on all of them.

## Profiles

A profile is a separate desk: its own accounts, logins, chats, projects, memory, schedules and settings. The round button
at the foot of the sidebar (bottom left on a phone) switches between them, adds one, and signs Claude Code, Codex and
GitHub in. A number on it means something in *another* profile is waiting for you. Each browser tab remembers its profile,
so two tabs can sit in two of them.

- A new profile starts signed out. *Folders* in the dialog picks where its projects go (`~/Projects-<name>`) or points it
  at a Claude Code config folder you already use.
- Any other tool signs in from a terminal: `desk-agent profile work aws configure`. Git uses the profile's own
  `~/.gitconfig` and SSH keys (`data/profiles/<id>/home/.ssh`), so set a name, email and key there.
- A profile with nothing running, scheduled or waiting goes to sleep after 15 minutes and wakes when you open it.
  Your phone notification settings are copied when you create one, and its notifications start with its name.
- Removing one sets its folder aside in `data/profiles/.removed/`; delete that yourself when you're sure.

## Working in a session

- **Live transcript.** Every tool call (command, file read/edit, search, MCP call) streams in as it happens,
  collapsed into a *steps* line once the turn finishes. Click a step to see its full input and output.
  The agent's full reply is shown in place, not a summary.
- **Images and files**: paste, drop or 📎 them into the message box (up to 50 MB each). The agent opens them from disk.
- **Controls under the message box** apply to the next message and stick for the session:
  - *Model*: Auto, or a specific executor and model (Claude Code · Opus, Codex · …).
  - *Access*: **Plan** (read-only, proposes a plan; an *Approve & run* bar appears under it),
    **Edit** (file edits and core tools), **Full access** (every tool, unattended; the default).
- **While it works**: <kbd>↵</kbd> queues your message (it sends as soon as the turn ends; remove it with ✕),
  <kbd>⌘↵</kbd> interrupts and sends now, <kbd>Esc</kbd> or **■** stops. A stopped turn keeps its context:
  the next message resumes the same executor session.
- **Fork** (header, or *Fork from here* on any turn) starts a new session from a copy of the conversation;
  the original is untouched. Good for trying a second approach in parallel.
- **Questions**: when an agent needs you, the session turns amber and the message box answers it.
- Right-click a session (or **⋯**) to rename, fork, stop, archive or delete it.

### Slash commands

`/plan` `/edit` `/full` (access, optionally followed by a message) · `/model` · `/autopilot <goal>` ·
`/fork [message]` · `/stop` · `/retry` · `/rename <name>` · `/archive` · `/new` · `/help`

### Keyboard

| key | |
|---|---|
| <kbd>⌘K</kbd> | search sessions, projects and actions |
| <kbd>C</kbd> | new session (in the current project) |
| <kbd>J</kbd> / <kbd>K</kbd> | next / previous session |
| <kbd>I</kbd> | Inbox |
| <kbd>⌘.</kbd> / <kbd>Esc</kbd> | stop the running turn |
| <kbd>?</kbd> | all shortcuts |

## Inbox

Everything that needs you, what's working, and what finished, across all projects, live. **By status** or
**By space**. Questions waiting on you are pinned at the top and can be answered in place.

## Git worktrees

To land a session's work, ask for it in the session ("merge this into main") or run `git merge desk/<name>` in
the project. Once a branch is merged, clean and idle for 2 days, its worktree and branch are removed. Turn
worktrees off with `"worktrees": false` in `data/config.json`.

## Directing many agents

- **Backlog** (Inbox): paste one task per line; agents pick cards up by priority, all at once unless you set a parallel limit, each in its
  own worktree. Finished cards wait in *Review* for a one-click done. `/todo <task>` works from any message box.
  [docs/backlog.md](docs/backlog.md)
- **Review & land** (under the session header): files changed, colored diff, commit, merge or squash into main,
  open a PR, discard. `/bestof 3 <prompt>` runs one prompt in 3 isolated worktrees; compare and pick the winner.
  [docs/review.md](docs/review.md)
- **Guard**: agents run fully autonomous; only dangerous actions (sudo, `rm -rf` outside the project, force-push,
  credential files, `curl | sh`) are blocked. Modes auto / strict / off, `/guard` to switch. Claude Code only.
  [docs/guard.md](docs/guard.md)
- **Take over** (session header): the exact `claude --resume` / `codex resume` command, open it in Terminal or tmux
  (the desk run stops first), and a QR code to open the session on your phone. [docs/takeover.md](docs/takeover.md)

## Choosing models and executors

- Default: `fast` = Haiku, `standard` = Sonnet, `deep` = Opus (or the equivalent elsewhere); the router picks per task.
- Pin a kind to an executor, set preference order and budgets in **Settings → Executors / Budget**.
- Per-session: the model picker under the message box. API: `kind`, `tier`, `provider`, `model`, `access` on
  `POST /api/command`; `POST /api/sessions/{id}/send` (`text`, `now`, `access`, `provider`, `tier`) to continue one.

## Browsing, tools, MCP

- **Web tasks** ("log in and download my bill") use the browser worker; it asks you before irreversible
  steps and you can take over its browser live (Watch browser on the task).
- **MCP servers for agents:** Settings → *MCP servers for desk's tasks* (add remote servers; enable Claude Code's own).
- **desk as an MCP server** (so Claude Code/Desktop can delegate to it):
  `claude mcp add desk -- desk-agent mcp`. Tools: `delegate`, `status`, `needs_you`, `answer`, `follow_up`, `cancel`, `manage_goal`, `recent`.

## From anywhere

`desk-agent ask "…"` · `desk-agent goal "…" --budget 3` · voice ("Hey Jarvis") · phone app · ntfy pushes.
See [integrations/README.md](integrations/README.md).

## Updating the server

```bash
git push origin main     # on your dev machine
desk-agent update        # on the server; --check to only look
```

Or Settings → Updates in the app.
