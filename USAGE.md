# Using desk

desk is an orchestrator on top of Claude Code, Codex and Gemini. You talk to one place; it picks
the executor and model, runs agents in parallel, answers their questions from your goal, and
reports back.

## The model: Project → Task → Thread

- **Project** = a folder (or *General* for no folder, *Personal* for mail/calendar/money).
- **Task** = a group of related work inside a project ("Quest tracker redesign"). New work is filed
  under the best-matching task automatically (shared words with its name and threads), or starts a new
  one. Rename a task from its page; move a thread with **Move** in the thread header.
- **Thread** = one thing you asked for: a chat, an agent run, or a goal. Open it to see the
  conversation and reply in it.
- **Agents** = the executor runs a goal's director starts. A goal thread lists them live (executor, model, cost);
  click one for its report. *Agent runs* in the sidebar lists every run across projects.
- **Artifacts** = files an agent created. They show as cards in the thread; click to open the right-hand pane.
  HTML runs live (scripts work, no network).

## Day to day

1. Open a project and type in the box at the bottom (filed automatically), or open a task first to
   start the thread inside it. Pick **Auto** (it decides), or **Ask** (quick answer),
   **Task** (one job), **Goal** (many steps, hours/days, with a budget).
2. Work appears as a thread under its task. **Needs you** means an agent or the director has a question only you can answer.
3. Reply in the thread's box. On a goal it answers the director, steers it, or (when done) asks for changes.
4. Goal controls are in the thread header: Pause / Resume / Plan next step. *Details* has budget, notes and timeline.

## Choosing models and executors

- Default: `fast` = Haiku, `standard` = Sonnet, `deep` = Opus (or the equivalent elsewhere); the router picks per task.
- Pin a kind to an executor, set preference order and budgets in **Settings → Executors / Budget**.
- Per-task override: `desk-agent ask "…" --kind code` or the `kind`, `tier`, `provider` fields on `POST /api/command`.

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
