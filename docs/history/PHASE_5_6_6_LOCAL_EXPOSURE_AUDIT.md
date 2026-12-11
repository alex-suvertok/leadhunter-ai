# Phase 5.6.6 — Local Django Exposure Readiness Audit

## Status

READ-ONLY audit. No tunnel created, no tools installed, no `.env`/source/config modified, no ports changed.

## 1. Current Django host/port (confirmed)

- Single compose file (`docker-compose.yml`), no overrides, no Nginx/reverse proxy, no Redis/Adminer/Celery services.
- `web`: runs Django **dev server** `runserver 0.0.0.0:8000`, publishes **`0.0.0.0:8000->8000/tcp`** (all host interfaces, IPv4+IPv6). Reachable from host: `GET http://127.0.0.1:8000/api/v1/health/` → `200 {"status":"ok"}`.
- Settings module: `config.settings.development` → `DEBUG=True`, `ALLOWED_HOSTS=['localhost','127.0.0.1','0.0.0.0']` (+ BrowsableAPI renderer in dev).
- `CSRF_TRUSTED_ORIGINS=[]` (unset), `SECURE_PROXY_SSL_HEADER=None` (unset), `USE_X_FORWARDED_HOST=False`.
- Routes include `/admin/` plus `/api/v1/...` (health, companies, leads incl. `POST .../qualify/`, research, automation).

## 2. Reverse proxy

**None present** (no nginx/conf/cloudflare files, no proxy service). Cloudflare Tunnel would talk directly to Django dev server — acceptable for a controlled trial, but dev server is not a production server (note in §5).

## 3. Exact local URL suitable for tunnel origin

```
http://localhost:8000
```
(cloudflared runs on host; origin service `http://localhost:8000`). Restrict tunnel ingress to the qualify path only, e.g. hostname `leadhunterQualify.example`/`*.trycloudflare.com` → path `/api/v1/leads/*/qualify` (regex ingress rule) → catch-all `404`. Do **not** tunnel `/admin/` or full `/api/v1/*` reads.

## 4. Required minimal configuration changes (for future approved phase; none made here)

1. **ALLOWED_HOSTS**: add the exact tunnel hostname (e.g. `your-tunnel-host`) to `ALLOWED_HOSTS` (specific host only, never `*`). Without this, Django returns 400 DisallowedHost for tunnel Host header. Keep localhost entries.
2. **Bind web port to loopback**: change compose `ports: ["127.0.0.1:8000:8000"]` (currently `0.0.0.0:8000` exposes Django on LAN/Wi-Fi). Loopback suffices for host-side cloudflared.
3. **CSRF**: token-authenticated JSON API POSTs from n8n are CSRF-exempt via DRF; setting `CSRF_TRUSTED_ORIGINS=["https://<tunnel-host>"]` is only needed if browser/session flows through tunnel — since Admin must NOT be exposed, CSRF trusted origins may stay empty for the API-only tunnel. Do not disable CSRF globally.
4. **Proxy headers**: no change required for token API. If redirects/absolute URLs misbehave behind tunnel, consider `SECURE_PROXY_SSL_HEADER` + `USE_X_FORWARDED_HOST` in a future phase.
5. Keep `TokenAuthentication + IsAuthenticated` on qualify (already enforced). Optionally add Cloudflare Access service-token policy as defense-in-depth (does not replace DRF token).

## 5. Security risks & mitigations

| Risk | Mitigation |
|---|---|
| Public tunnel host also serves `/admin/` + all read APIs if ingress is hostname-wide | Path-restricted ingress (qualify only) + catch-all 404; optionally Cloudflare Access |
| Django dev server (`runserver`, DEBUG=True) exposed | Trial-only; keep tunnel path-scoped, short-lived trycloudflare URL; migrate to gunicorn/production settings before durable exposure |
| `0.0.0.0:8000` LAN exposure today | Rebind to `127.0.0.1:8000` |
| `ALLOWED_HOSTS` widening to `*` | Add exact tunnel hostname only |
| Token leakage via n8n/logs | Header Auth credential only; rotate on compromise (Phase 5.6.5 procedure) |
| Browsable API in dev settings | Path restriction mitigates; production settings exclude it |

## 6. Recommended Cloudflare Tunnel setup (future phase; not executed)

1. Install `cloudflared` on host (separate approved step).
2. Quick tunnel for trial: `cloudflared tunnel --url http://localhost:8000` → use printed `https://<random>.trycloudflare.com` as n8n base host; add that exact host to `ALLOWED_HOSTS`, restart web.
3. Preferred (named tunnel): ingress rules —
   ```yaml
   ingress:
     - hostname: <your-host>
       path: ^/api/v1/leads/[^/]+/qualify/?$
       service: http://localhost:8000
     - service: http_status:404
   ```
4. n8n HTTP Request: `POST https://<host>/api/v1/leads/{lead_id}/qualify/` with Header Auth credential + `Idempotency-Key`; timeout ≥130s; no auto-retries without same key.

## 7. Ports/services that must remain private (never tunnel/publish)

| Service/port | Status today | Requirement |
|---|---|---|
| PostgreSQL `db:5432` | internal Docker network only, **no host port published** ✅ | Keep private; never add tunnel/`ports:` |
| Redis | no service exists | N/A — do not add/expose |
| Adminer/other tools | none exist | Do not add/expose |
| Django `8000` | published `0.0.0.0` ⚠️ | Rebind loopback; expose **only** via path-scoped tunnel |
| Host SSH 22, CUPS 631, local 5432/6379 listeners (non-project host services) | present on host, unrelated to compose | Not project services; never tunnel |

Note: host listeners on 5432/6379 observed are **not** published by this compose project (compose db has no host mapping).

## Confirmation

Read-only only: no tunnel, no installs, no config/source/.env/DB changes, no external calls beyond local health check to 127.0.0.1.
