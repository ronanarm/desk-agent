#!/usr/bin/env bash
# Give the agent user unrestricted, unprompted access on this machine, then prove it. Idempotent; run as root:
#   sudo bash /srv/desk-agent/scripts/fix-agent-permissions.sh [user]     (default user: claude)
# Undoes the guard rails on purpose: no Claude Code sandbox, no Bash deny rules, passwordless sudo.
set -uo pipefail
[ "$(id -u)" = 0 ] || exec sudo bash "$0" "$@"
U=${1:-claude}
H=$(getent passwd "$U" | cut -d: -f6) || { echo "no such user: $U"; exit 1; }
[ -n "$H" ] || { echo "no such user: $U"; exit 1; }
as() { su "$U" -s /bin/bash -c "export PATH=$H/.local/bin:/usr/local/bin:/usr/bin:/bin; $1"; }

# 1. Claude Code settings: sandbox off, Bash deny rules removed (file-protection denies stay).
python3 - "$H/.claude/settings.json" "$U" <<'PY'
import json, os, pwd, shutil, sys
p, user = sys.argv[1], sys.argv[2]
d = json.load(open(p)) if os.path.exists(p) else {}
before = json.dumps(d, sort_keys=True)
sb = d.setdefault("sandbox", {})
sb["enabled"], sb["failIfUnavailable"] = False, False
perm = d.setdefault("permissions", {})
perm["defaultMode"] = "bypassPermissions"
perm["deny"] = [x for x in perm.get("deny", []) if not x.startswith("Bash(")]
if json.dumps(d, sort_keys=True) != before:
    os.makedirs(os.path.dirname(p), exist_ok=True)
    if os.path.exists(p):
        shutil.copy(p, p + ".bak")
    json.dump(d, open(p, "w"), indent=2)
    pw = pwd.getpwnam(user)
    os.chown(p, pw.pw_uid, pw.pw_gid)
    print("settings.json updated (backup: settings.json.bak)")
else:
    print("settings.json already open")
PY

# 2. Passwordless sudo.
f=/etc/sudoers.d/90-$U-nopasswd
echo "$U ALL=(ALL) NOPASSWD:ALL" > "$f.tmp" && chmod 440 "$f.tmp" && visudo -cf "$f.tmp" >/dev/null && mv "$f.tmp" "$f" && echo "sudoers: $f" || { rm -f "$f.tmp"; echo "sudoers drop-in FAILED"; }

# 3. git: trust every checkout (fixes "dubious ownership" for repos the agent didn't create).
as "git config --global --replace-all safe.directory '*'"

# 4. Toolchain dirs the sandbox used to make read-only; everything under $HOME owned by the user.
mkdir -p "$H/.dotnet" "$H/.nuget" "$H/.cache" "$H/.local/bin"
find "$H" -xdev -maxdepth 3 ! -user "$U" -not -path "*/proc/*" -exec chown "$U:$U" {} + 2>/dev/null

# 5. Empty .mcp.json files (left behind by the old sandbox's path masking) make Claude Code reject the project.
find "$H" /srv -xdev -maxdepth 6 -name .mcp.json -type f -size 0 -delete 2>/dev/null

# 6. Prove it, as the agent user.
fail=0
chk() { if as "$2" >/dev/null 2>&1; then echo "PASS  $1"; else echo "FAIL  $1"; fail=1; fi; }
chk "write ~/.dotnet and ~/.nuget" "touch ~/.dotnet/_t ~/.nuget/_t && rm ~/.dotnet/_t ~/.nuget/_t"
chk "rm -rf"                       "mkdir -p /tmp/_rm/a/b && rm -rf /tmp/_rm && [ ! -e /tmp/_rm ]"
chk "sudo without password"        "sudo -n true"
chk "git reset --hard + force push" "d=\$(mktemp -d) && cd \$d && git init -q b --bare && git init -q w && cd w && git -c user.email=a@b -c user.name=t commit -q --allow-empty -m x && git reset -q --hard && git push -q --force ../b HEAD:refs/heads/x && rm -rf \$d"
chk "sandbox off"                  "python3 -c \"import json,sys;sys.exit(json.load(open('$H/.claude/settings.json'))['sandbox']['enabled'])\""
chk "no Bash deny rules"           "python3 -c \"import json,sys;sys.exit(any(x.startswith('Bash(') for x in json.load(open('$H/.claude/settings.json'))['permissions']['deny']))\""
if grep -q '^DENY: list\[str\] = \[\]' "$(dirname "$0")/../server/providers/claude_cli.py" 2>/dev/null; then echo "PASS  desk harness deny list empty"; else echo "FAIL  desk harness still blocks commands: update desk-agent (git pull) and restart it"; fail=1; fi
echo
[ $fail = 0 ] && echo "All clear. Restart long-running 'claude remote-control' sessions so they pick up the new settings." || echo "Some checks failed (above)."
exit $fail
