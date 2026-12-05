# ClipCascade on Tailscale

Recommended way to self-host ClipCascade across your devices **without** opening ports on the public internet.

Tailscale provides wire encryption and private addressing (`100.64.0.0/10` CGNAT + MagicDNS `*.ts.net`). ClipCascade clients treat those as trusted private mesh and allow **HTTP** there. For any server reachable on the public internet, use **HTTPS**.

## 1. Install Tailscale

Install and log in on:

- The machine that will run the ClipCascade **server**
- Every desktop / phone client

Confirm nodes see each other:

```bash
tailscale status
tailscale ip -4   # on the server: its 100.x.y.z address
# note the server's MagicDNS name too
```

## 2. Run the server (Docker)

The server must publish its port on the server's Tailscale address. Every compose file here
takes that address from `CC_BIND_ADDRESS`; the plain `docker-compose.yml` falls back to
`127.0.0.1` when it is unset, which tailnet clients cannot reach.

### Ready-to-run file (recommended)

The same steps as the README Quick start:

```bash
cd ClipCascade_Server/docker-compose
cp .env.tailscale-ghcr.example .env
```

Edit `.env`:

```bash
# Pin a release tag rather than latest.
CLIPCASCADE_IMAGE=ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2
# The server's Tailscale address: tailscale ip -4
CC_BIND_ADDRESS=100.x.y.z
# Every origin clients and browsers will open, comma separated. Prefer MagicDNS.
CC_ALLOWED_ORIGINS=http://homeserver.tail-XXXX.ts.net:8080,http://100.x.y.z:8080
# Two random values separated by one space. Keep a copy: the database cannot be
# opened without it. Generate with:
#   echo "$(openssl rand -hex 24) $(openssl rand -hex 24)"
CC_SERVER_DB_PASSWORD=<file-password> <user-password>
# First boot only.
CC_INITIAL_ADMIN_PASSWORD=<a long random password>
```

The server refuses to start while `CC_SERVER_DB_PASSWORD` still holds the example placeholder.
Then:

```bash
docker volume create clipcascade-data   # once; the file declares the volume external
docker compose -f docker-compose.tailscale-ghcr.yml --env-file .env pull
docker compose -f docker-compose.tailscale-ghcr.yml --env-file .env up -d
curl -sS http://100.x.y.z:8080/health   # -> OK
```

### Base file plus the Tailscale overlay

`docker-compose.tailscale.yml` adds tailnet defaults to `docker-compose.yml`: it requires
`CC_ALLOWED_ORIGINS` and turns P2P, signup and the update check off unless you set them. It does
not set the bind address. Compose appends `ports` from an overlay instead of replacing them, so an
overlay port would leave the base file's binding live as well; the base file's `CC_BIND_ADDRESS`
is the only binding.

```bash
cd ClipCascade_Server/docker-compose
export CLIPCASCADE_IMAGE=ghcr.io/ysalitrynskyi/clipcascade:v3.5.1-hardened.2
export CC_BIND_ADDRESS="$(tailscale ip -4)"
export CC_ALLOWED_ORIGINS="http://homeserver.tail-XXXX.ts.net:8080,http://$CC_BIND_ADDRESS:8080"
export CC_INITIAL_ADMIN_PASSWORD='<a long random password>'
export CC_SERVER_DB_PASSWORD="$(openssl rand -hex 24) $(openssl rand -hex 24)"
echo "$CC_SERVER_DB_PASSWORD"   # store it somewhere safe; later starts need the same value

docker compose -f docker-compose.yml -f docker-compose.tailscale.yml up -d
```

### Origins

`CC_ALLOWED_ORIGINS` is a **comma-separated** list. Include every origin the browser will use:

```text
http://100.64.1.10:8080,http://clipcascade.tail-abc123.ts.net:8080
```

Do **not** use `*`; the server refuses to start with it.

### Optional: Tailscale Serve (HTTPS name on the tailnet)

If you terminate TLS with Tailscale Serve:

```bash
sudo tailscale serve --bg 8080
# clients use https://<machine>.ts.net
```

Serve forwards to `127.0.0.1:8080`, so bind the server to loopback (`CC_BIND_ADDRESS=127.0.0.1`);
the tailnet then reaches it only through Serve. Then set:

```bash
CC_ALLOWED_ORIGINS=https://homeserver.tail-XXXX.ts.net
```

And point clients at `https://homeserver.tail-XXXX.ts.net` (no port if Serve uses 443).

## 3. Desktop client

Server URL examples (HTTP allowed on mesh):

| URL | Notes |
|-----|--------|
| `http://100.64.1.10:8080` | Tailscale IP |
| `http://homeserver.tail-XXXX.ts.net:8080` | MagicDNS |
| `http://[fd7a:115c:a1e0::1]:8080` | Tailscale IPv6 (desktop only) |
| `http://192.168.1.50:8080` | LAN |
| `https://clipcascade.example.com` | Public / reverse proxy |

Enter only the scheme, host and port (an optional trailing `/` is fine): no path, user name, query
or trailing dot. The full list of hosts allowed over HTTP is in
[`SECURITY_SELF_HOST.md`](../SECURITY_SELF_HOST.md#cleartext-http-allow-list); link-local
`169.254.x.x` addresses need HTTPS.

Keep **Enable Encryption** on, with a long random password (see
[`SECURITY_SELF_HOST.md`](../SECURITY_SELF_HOST.md#what-the-server-learns-from-your-password)).

Env overrides (optional):

| Variable | Default | Meaning |
|----------|---------|---------|
| `CLIPCASCADE_ALLOW_PRIVATE_HTTP` | `true` | `false` limits HTTP to loopback |
| `CLIPCASCADE_ALLOW_INSECURE_HTTP` | unset | `true` allows HTTP to **any** host (not recommended) |

## 4. Mobile client

- Use the APK from this fork's [releases](https://github.com/ysalitrynskyi/ClipCascade/releases), or build it from this fork: this fork's clients refuse messages without the protocol v2 envelope, and upstream builds do not understand it.
- Android: cleartext to private/Tailscale hosts is enabled via `network_security_config` (needed for `http://100.x…`); the app's own check limits it to the same hosts as desktop, IPv4 only.
- Enter the same Server URL as desktop (no IPv6 addresses on mobile).
- Use Share / Quick Settings tile / notification **Share clipboard now** to push clipboard content.

## 5. Mode recommendation

| Mode | On Tailscale |
|------|----------------|
| **P2S** (default) | **Preferred.** Server on one node; all clients WebSocket to it over the tailnet. Simple, works through CGNAT. |
| **P2P** | Optional. Still needs STUN for ICE in many networks; on a clean tailnet host candidates often work. Desktops find each other through this fork's server since v3.5.1-hardened.2, but the mobile app does not sign its P2P signaling yet, so desktops refuse phones in P2P mode. Prefer P2S unless you need server-offload. |

Set `CC_P2P_ENABLED=false` unless you intentionally want P2P.

## 6. ACLs (optional)

Lock ClipCascade to tagged devices in `policy.hujson`:

```json
{
  "tagOwners": {
    "tag:clipcascade": ["autogroup:admin"]
  },
  "acls": [
    {
      "action": "accept",
      "src": ["tag:clipcascade"],
      "dst": ["tag:clipcascade:8080"]
    }
  ]
}
```

Tag the server and clients accordingly.

## 7. Checklist

- [ ] `CC_BIND_ADDRESS` is the server's Tailscale IP (or `127.0.0.1` behind Tailscale Serve)
- [ ] Server reachable on port 8080 via `tailscale ping` and `curl http://100.x.y.z:8080/health`
- [ ] `CC_INITIAL_ADMIN_PASSWORD` and `CC_SERVER_DB_PASSWORD` set, and the DB password stored safely
- [ ] `CC_ALLOWED_ORIGINS` matches exact client origins (scheme + host + port)
- [ ] Desktop/mobile use Tailscale IP or `*.ts.net` URL
- [ ] Client encryption enabled, with a long random password
- [ ] Signup disabled (`CC_SIGNUP_ENABLED=false`) unless you want open registration
- [ ] No public port-forward required

## 8. Troubleshooting

| Symptom | Fix |
|---------|-----|
| Tailnet clients get "connection refused"; `curl` works only on the server | `CC_BIND_ADDRESS` is unset, so the port is on `127.0.0.1`. Set it to `tailscale ip -4` and recreate the container |
| A client refuses the `http://` server URL | Use a `100.x` / `*.ts.net` / LAN address, or HTTPS. Remove any path, user name, query or trailing dot. `169.254.x.x` needs HTTPS |
| Browser WS fails / CORS | Add that exact origin to `CC_ALLOWED_ORIGINS` and restart |
| Android refuses or cannot reach `http://100…` | The app allows HTTP only to the allow-listed hosts, IPv4 only: use the `100.x` address or the `*.ts.net` name, with no path. Check that Tailscale is connected on the phone |
| MagicDNS not resolving | Enable MagicDNS in Tailscale admin; use 100.x IP as fallback |
| Clients are logged out after a server restart | Expected without `CC_SESSION_PERSISTENCE_ENABLED=true`. Clients with a saved login sign in again by themselves, retrying after about 5 s, 15 s and 60 s, then every 5 minutes. A client that shows it is signed out had its saved login refused (or has none): sign in by hand |
| A notice says clipboard updates were rejected because the clocks differ | The devices' clocks are more than 10 minutes apart. Fix the date and time settings (automatic time) on each device |

See also: `SECURITY_SELF_HOST.md`, `ClipCascade_Server/docker-compose/.env.tailscale-ghcr.example`.
