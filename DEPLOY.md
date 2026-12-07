# Deploying desk-agent behind a domain (agent runbook)

Hand this file to a coding agent (Claude Code, Codex…) with a prompt like:

> Read DEPLOY.md in this repo and deploy desk-agent for me. Ask me for anything you need, one
> question at a time, then go.

It is written for the agent and works as a human checklist too. Target: a Linux box or Proxmox CT
running the app, reached at `https://desk.example.com` through a reverse proxy, with the DNS
record kept current by Cloudflare DDNS.

## Rules for the agent

- Never print, log or commit secrets: the Cloudflare API token, `data/token`, `.env`. Ask the user
  to put a secret in a file or environment variable themselves; don't have them paste it into chat.
- Ask before anything that changes network exposure: router port forwards, firewall rules, DNS
  records, publishing a service to the internet. State what and why, then wait for a yes.
- The app must never be reachable without its token. After each change verify step 6.
- Run commands as an unprivileged user (`desk`) unless a step says root. Don't `chmod 777`.
- Use the least invasive option that works. Prefer the choices below in order.

## 0. Ask the user

1. Hostname to use, e.g. `desk.example.com`, and whether the domain is on Cloudflare.
2. Where the app runs (Proxmox CT / VM / bare metal) and where the reverse proxy runs (same
   machine, another CT, a router). Get both IPs.
3. Reachability: from the internet, or only from home/VPN? This picks the path:

| Path | Needs | Pick when |
|---|---|---|
| **A. Tailscale** | Tailscale account | only you use it, any device, simplest, no DNS or ports |
| **B. Caddy + DNS-01** | Cloudflare-hosted domain, API token | LAN/VPN only, or you don't want to open ports; real certs |
| **C. Caddy + port forward + DDNS** | ports 80/443 forwarded, public IP | reachable from anywhere under your own domain |
| **D. Cloudflare Tunnel** | Cloudflare-hosted domain | no open ports, no Caddy; traffic goes through Cloudflare |

Default to A if they only want it for themselves, otherwise B or C. Do the app (step 1) and
the checks (step 6) for every path.

## 1. Install the app

On the app machine (Debian 12 / Ubuntu 24.04, 2 cores, 4 GB RAM, 16 GB disk; for a Proxmox CT use
an unprivileged container with `nesting=1` only if Docker is wanted):

```bash
apt update && apt install -y git curl ca-certificates          # as root
adduser --disabled-password --gecos "" desk
loginctl enable-linger desk                                    # user services survive logout
su - desk
git clone https://github.com/ronanarm/desk-agent && cd desk-agent
./install.sh --service            # add --no-voice to skip ~300 MB of speech models
```

Bind it beyond loopback so the proxy can reach it, and tell it its public URL (this turns the access
token on and writes it to `data/token`):

```bash
printf 'DESK_HOST=0.0.0.0\nDESK_PUBLIC_URL=https://desk.example.com\n' >> .env
systemctl --user restart desk-agent
journalctl --user -u desk-agent -n 20 --no-pager               # expect "API token required"
.venv/bin/desk-agent doctor
```

If the proxy runs on the same machine, `DESK_HOST` can stay `127.0.0.1`; keep it that way when you can.
Executors need a one-time login on this machine: run `claude` (subscription login via URL) and
`codex login` if used, as the `desk` user. `claude auth status` confirms it. The browser worker
needs `.venv/bin/playwright install --with-deps chromium` (root for the deps).

Docker alternative: `cp .env.example .env`, set `DESK_DOMAIN`, then `docker compose up -d`
(add `--profile edge` to include Caddy). On Proxmox this needs `nesting=1,keyctl=1` on the CT.

## 2. Path A: Tailscale

```bash
curl -fsSL https://tailscale.com/install.sh | sh && tailscale up         # user approves the login URL
tailscale serve --bg 8088                                                  # HTTPS on the tailnet
tailscale serve status                                                     # shows https://<host>.<tailnet>.ts.net
```

Set `DESK_PUBLIC_URL` to that URL, restart the service. In an unprivileged CT, `/dev/net/tun` must be
passed through (Proxmox: add `lxc.cgroup2.devices.allow: c 10:200 rwm` and
`lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file` to `/etc/pve/lxc/<id>.conf`, restart
the CT). Done: skip to step 6.

## 3. Cloudflare DDNS (path C only)

Skip for B and D. Needs an API token with **Zone → DNS → Edit** on that one zone (user creates it at
dash.cloudflare.com → My Profile → API Tokens → "Edit zone DNS" template, and puts it in
`/etc/cloudflare-ddns.env` as `CLOUDFLARE_API_TOKEN=...`, mode 600). Then:

```bash
docker run -d --name cloudflare-ddns --restart unless-stopped --network host \
  --env-file /etc/cloudflare-ddns.env -e DOMAINS=desk.example.com -e PROXIED=false \
  favonia/cloudflare-ddns:latest
docker logs cloudflare-ddns --tail 5          # expect it to create/update the A record
```

No Docker? Use `ddclient` or `inadyn` with the same token and record. `PROXIED=false` lets
Caddy get certificates straight away; the orange cloud also works but then use Cloudflare's SSL mode
"Full (strict)". Ask before forwarding 80 and 443 on the router to the Caddy machine.

## 4. Caddy (paths B and C)

Install: `apt install -y caddy` (official repo: https://caddyserver.com/docs/install#debian-ubuntu-raspbian),
or use the compose `edge` profile. `/etc/caddy/Caddyfile`:

```caddyfile
desk.example.com {
	encode zstd gzip
	reverse_proxy 127.0.0.1:8088 {        # or <app-ct-ip>:8088
		flush_interval -1
		transport http {
			read_timeout 1h
			write_timeout 1h
		}
	}
}
```

Path C uses the default HTTP-01 challenge (needs 80/443 reachable). Path B uses DNS-01 so nothing needs
to be exposed: build Caddy with the Cloudflare module (`caddy add-package github.com/caddy-dns/cloudflare`,
or `xcaddy build --with github.com/caddy-dns/cloudflare`), put `CLOUDFLARE_API_TOKEN=...` in the
service's environment (`systemctl edit caddy`), add this inside the site block, and point a local
DNS record (router/Pi-hole/Cloudflare A record to the private IP) at the Caddy host:

```caddyfile
	tls {
		dns cloudflare {env.CLOUDFLARE_API_TOKEN}
	}
```

```bash
caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy
journalctl -u caddy -n 30 --no-pager          # expect "certificate obtained successfully"
```

Websockets need nothing extra in Caddy. Nginx Proxy Manager: new Proxy Host → forward to
`<app-ip>:8088`, enable **Websockets Support**, request an SSL certificate. Plain nginx needs
`proxy_http_version 1.1; proxy_set_header Upgrade $http_upgrade; proxy_set_header Connection "upgrade";
proxy_set_header Host $host; proxy_read_timeout 1h; proxy_buffering off;`. The `Host` header must reach the
app unchanged, or it answers 403 (cross-origin check).

## 5. Cloudflare Tunnel (path D only)

```bash
# install cloudflared (https://pkg.cloudflare.com), then, user approves the browser login:
cloudflared tunnel login && cloudflared tunnel create desk
cloudflared tunnel route dns desk desk.example.com
printf 'tunnel: desk\ncredentials-file: /home/desk/.cloudflared/<id>.json\ningress:\n  - hostname: desk.example.com\n    service: http://127.0.0.1:8088\n  - service: http_status:404\n' > ~/.cloudflared/config.yml
sudo cloudflared service install
```

## 6. Verify (every path)

```bash
URL=https://desk.example.com
curl -sS -o /dev/null -w "%{http_code}\n" $URL/api/health                       # expect 401 (token required)
TOKEN=$(cat ~desk/desk-agent/data/token)                                        # don't echo it
curl -sS -H "Authorization: Bearer $TOKEN" $URL/api/health | head -c 200        # expect {"ok":true,...}
```

Then ask the user to open the URL, paste the token once, open **Settings → Executors** (green dots) and click
**🎙 Jarvis** (the microphone only works over HTTPS). Finally ask them to run a test task. Report the final
URL, where the token lives, how to update (`desk-agent update`) and how to read logs
(`journalctl --user -u desk-agent`, `journalctl -u caddy`).

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| 403 "cross-origin request refused" | the proxy changes `Host`; pass it through unchanged |
| 502 / connection refused | app bound to loopback while proxy is on another host: `DESK_HOST=0.0.0.0` |
| Live view stuck on "connecting…" | websocket blocked or buffered: Caddy `flush_interval -1`; NPM Websockets on |
| Certificate never issues | DNS not pointing here yet, ports 80/443 not reachable (C), or token lacks Zone:DNS:Edit (B) |
| Microphone blocked | not on HTTPS, or the browser's site permission is denied |
| Service stops when you log out | `loginctl enable-linger desk` was skipped |
| Chromium crashes in a CT | `playwright install --with-deps chromium`; raise `/dev/shm` or give the CT more RAM |
| `claude` asks to log in again | run `claude` as the same `desk` user that runs the service |
