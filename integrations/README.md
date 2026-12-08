# Hand work to desk from anywhere

| From | How |
|---|---|
| Terminal | `desk-agent ask "…"` · `echo "…" \| desk-agent ask -` · `desk-agent ask --clip "summarise this"` (appends the clipboard) · `desk-agent goal "…"` |
| Raycast / Alfred / any launcher | Use `raycast-ask-desk.sh` (Raycast script command), or run `desk-agent ask --no-wait "$QUERY"` from an Alfred Run Script |
| macOS Shortcuts / global hotkey | New Shortcut → "Ask for Input" → "Run Shell Script": `/path/to/desk-agent ask --no-wait "$1"`; assign a keyboard shortcut in the Shortcut's settings |
| Claude Code / Desktop | `claude mcp add desk -- desk-agent mcp` — tools `delegate`, `status`, `needs_you`, `answer`, `follow_up`, `cancel`, `recent`. Settings → Connect your tools has copy-ready commands and a JSON config. Remote desk: `claude mcp add --transport http desk https://desk.example.com/mcp --header "Authorization: Bearer $TOKEN"` |
| Phone | Open the dashboard URL → Share → Add to Home Screen. It runs full-screen like a chat app: menu top-left, composer pinned to the bottom above the keyboard, drafts kept if the app is closed. Sharing text or a link to Desk from any app drops it in the composer. |
| Phone notifications | Settings → Notifications: set an ntfy server + topic and install the ntfy app. With a public URL set, "needs you" pings carry Approve / Reject / Reply buttons. |
| Recurring | Dashboard or a project's Overview → Recurring (5-field cron, or hourly / daily / weekdays / weekly) |

Risky autonomous steps (send, publish, deploy, delete, pay) wait for approval; change it in Settings → Approvals.
