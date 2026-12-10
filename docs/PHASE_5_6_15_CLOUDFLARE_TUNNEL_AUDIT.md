# Phase 5.6.15 — Cloudflare Tunnel Preparation Audit

## Status

READ-ONLY preparation audit. cloudflared **not installed**, no tunnel/auth/DNS created,
no config/env/DB changes. Proposed configuration below is **not applied**.

## 1. Verified current network topology (facts)

- Host: Ubuntu 24.04.5 LTS, Linux x86_64.
- `docker compose ps` (verified):
  - `gateway` — `127.0.0.1:8080->80/tcp` (loopback only) ✅
  - `web` — `127.0.0.1:8000->8000/tcp` (loopback only) ✅
  - `db` — `5432/tcp` container-internal, **no host port** ✅
- Gateway allowlist (verified `gateway/nginx.conf`, Phase 5.6.10/5.6.14):
  only `POST /api/v1/leads/{positive_integer}/qualify/` proxied; other methods 405, other paths 404.
- Local probes via `127.0.0.1:8080`: `GET /` → 404, `GET .../qualify/` → 405 ✅
- Django runs behind Gateway via Docker network (`web:8000`, Gunicorn, base settings DEBUG=False).

Target path: `Cloudflare → cloudflared (host) → http://localhost:8080 → Nginx → Django`.
Django (`:8000`) is never the tunnel origin.

## 2. cloudflared installation assessment

- `cloudflared`: **NOT INSTALLED** on this host (`which` empty) — verified.
- Recommended: **host-level process** (keeps Compose stack unchanged; tunnel must reach
  host loopback `localhost:8080`, which a container could also do via host-gateway but adds complexity).
- Exact installation command for Ubuntu 24.04 x86_64 (**documented only, NOT executed**):

  ```bash
  curl -fsSL https://pkg.cloudflare.com/cloudflared-linux-amd64.deb -o /tmp/cloudflared.deb
  sudo dpkg -i /tmp/cloudflared.deb
  cloudflared --version   # verify
  ```

  (Equivalent alternative: official `cloudflare-linux-amd64` binary from GitHub releases
  placed in `/usr/local/bin`, with checksum verification. Prefer the `.deb` for updates.)

## 3. Proposed ingress configuration (PROPOSAL — not applied)

Place tunnel config **outside the repo**: `~/.cloudflared/config.yml` (credentials stay out of Git;
`.gitignore` has no cloudflared entry, so repo-local config/credentials must be avoided).

```yaml
tunnel: <TUNNEL_ID>                 # generated at tunnel creation (not a secret value to print)
credentials-file: /home/<user>/.cloudflared/<TUNNEL_ID>.json

ingress:
  # Path-scoped rule: only the qualification endpoint reaches the Gateway.
  - hostname: <EXACT_TUNNEL_HOSTNAME>   # filled with the real hostname after creation; never invent now
    path: ^/api/v1/leads/[1-9][0-9]*/qualify/?$
    service: http://localhost:8080
  # Catch-all: everything else rejected at the edge.
  - service: http_status:404
```

**Critical limitation (verified design constraint):** cloudflared ingress rules match
hostname + path only — **there is no HTTP-method matching**. Therefore ingress cannot
enforce "POST only". Method enforcement (405 for non-POST) and the authoritative
allowlist remain the **Nginx Gateway** (already verified). Do not claim ingress
enforces methods. Defense-in-depth: ingress path regex + Nginx path/method allowlist + DRF token auth.

Quick-tunnel alternative for trials: `cloudflared tunnel --url http://localhost:8080`
(random `*.trycloudflare.com` hostname, all paths reach Gateway, Nginx still restricts;
treat the random URL as sensitive — anyone with it can reach the Gateway, though
DRF token auth still applies).

## 4. Hostname → Django ALLOWED_HOSTS procedure (future phase)

1. Create tunnel → obtain **exact** hostname (quick-tunnel URL host, or named-tunnel DNS name). **BLOCKED until then** — no hostname invented in this audit.
2. Set Compose `web.environment.ALLOWED_HOSTS="localhost,127.0.0.1,<exact-hostname>"` (exact names only, never `*`).
3. Recreate `web` only; verify in-container `ALLOWED_HOSTS` and that tunnel-host requests no longer 400 DisallowedHost.
4. Keep Nginx `Host: $host` forwarding so Django sees the tunnel hostname.

## 5. Operations & security

- **Start/stop (manual, foreground; no auto-start before validation):**
  `cloudflared tunnel --config ~/.cloudflared/config.yml run <tunnel-name>` — stop with Ctrl-C.
  Do **not** install as a systemd service until validated; quick tunnel is likewise foreground-only.
- **Verify connected:** cloudflared logs show `Registered tunnel connection` (EDGE/SJC etc.);
  `cloudflared tunnel list` / `tunnel info <name>`; then curl matrix against the public host.
- **Verify only Gateway reachable:** tunnel probes must mirror local ones —
  POST qualify no-auth → 401, GET qualify → 405, `/admin/` → 404, `/api/v1/health/` → 404,
  random path → 404. Direct `https://<host>:8000` must not connect (no such ingress/port).
- **Credentials safety:** `~/.cloudflared/cert.pem` and tunnel credentials JSON are secrets —
  keep outside repo, `chmod 600`, never commit/print/copy into docs or workflow JSON.
  Rotate by deleting/recreating tunnel credentials in Cloudflare dashboard if leaked.
- **Log inspection:** cloudflared logs contain connection/edge metadata, no DRF tokens
  (tokens travel only in `Authorization` headers to Django, not logged by Gateway per Phase 5.6.14).
  Still scan bounded log outputs for `Token`/key patterns before sharing screenshots.

## 6. Validation checklist (for implementation phase)

- [ ] cloudflared installed (`--version`), tunnel created, config at `~/.cloudflared/config.yml`
- [ ] `ALLOWED_HOSTS` contains exact tunnel hostname; recreate `web`; `manage.py check` PASS
- [ ] Public-host curl matrix matches local matrix (401/405/404s above), incl. forbidden paths/methods
- [ ] Direct Django `:8000` unreachable via tunnel host; PostgreSQL has no route
- [ ] Mocked-pipeline smoke via tunnel (no Gemini), then separately approved real call only if desired
- [ ] Gateway log scan repeated after first real tunnel traffic

## 7. Risks and blockers

- **BLOCKED:** tunnel hostname does not exist yet (final ALLOWED_HOSTS step pending).
- Ingress cannot enforce HTTP methods — Nginx is authoritative (documented, verified behavior).
- Quick-tunnel random hostnames: exposure-by-URL risk mitigated by Nginx allowlist + DRF token + short lifetime.
- Host process lifecycle is manual (no auto-restart) — availability depends on operator keeping it running; acceptable for trial.

## 8. Exact next steps (separate approved phases)

1. Install cloudflared via §2 command; `cloudflared tunnel login` (operator interactive).
2. Create tunnel (quick for trial, or named with operator domain), write `~/.cloudflared/config.yml` per §3.
3. Add exact hostname to Compose `ALLOWED_HOSTS`, recreate `web`, run §6 checklist.
4. Configure n8n Header Auth credential (existing service token) + `Idempotency-Key` nodes.

## Confirmation

Read-only audit: nothing installed/created/modified, no external application API calls,
no DB/user/token changes, no commit/push. Only this report was created.
