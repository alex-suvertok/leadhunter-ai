# Phase 5.6.17-QT — Cloudflare Quick Tunnel

## Generated public URL

**https://california-rebate-real-kits.trycloudflare.com**

- Startup command: `~/.local/bin/cloudflared tunnel --url http://localhost:8080`
- Process: running in background session (PID 460902 at startup; still running after URL capture)
- Lifecycle: foreground/background manual process only — no systemd, no auto-start,
  no named tunnel, no login, no DNS records, no stored credentials.
  Stop: terminate the cloudflared process; URL is temporary and dies with it.
- Note: the earlier Phase 5.6.17 `tunnel login` attempt was terminated (SIGTERM)
  before browser authorization completed; this QT phase supersedes it — no login/named tunnel.

## Pre-flight results (verified before start)

- `~/.local/bin/cloudflared` executable, version 2026.12.0 ✅
- Gateway healthy on `127.0.0.1:8080`; Django `127.0.0.1:8000`; PostgreSQL internal only ✅
- Nginx allowlist unchanged: GET qualify → 405, GET `/` → 404 (only POST qualify proxied) ✅
- Connectivity pre-checks by cloudflared: DNS/UDP/TCP/API **PASS**, tunnel connection registered (quic) ✅
- Warnings in cloudflared log (non-blocking): ICMP proxy disabled (ping group range),
  UDP receive-buffer size notice. No impact on HTTP forwarding.

## Host header compatibility — FINDING (change NOT made)

- Current Nginx: `proxy_set_header Host $host;` → Django receives
  `california-rebate-real-kits.trycloudflare.com`.
- Django `ALLOWED_HOSTS=localhost,127.0.0.1` (exact values; no wildcard) →
  requests that pass the Nginx allowlist (POST qualify) will hit Django
  **DisallowedHost (400)** until one fix below is applied.
  (All other paths/methods are rejected by Nginx before Django, unaffected.)

### Recommended safest minimal approach (for next approved phase)

**Option B (recommended for Quick Tunnels):** Nginx sends a fixed local Host upstream
and preserves the external host separately:

```nginx
proxy_set_header Host 127.0.0.1;
proxy_set_header X-Forwarded-Host $host;
```

(`USE_X_FORWARDED_HOST` stays False in Django, so the forwarded host is ignored for
host validation — safe.) Advantages: zero `ALLOWED_HOSTS` changes for each random
quick hostname, no wildcard, no Django restart per tunnel restart.

**Option A (preferred later for a stable named tunnel):** add the exact generated
hostname to `ALLOWED_HOSTS` (compose env) and recreate `web`. Simple and explicit,
but must be repeated for every new quick-tunnel hostname.

## Remaining configuration required before testing

1. Apply Option B (recommended) **or** Option A in a separate approved change.
2. Only then: public-URL probes replicating the local matrix
   (POST no-auth → 401, GET → 405, `/admin/` → 404) — **not sent in this phase**.
3. Mocked pipeline smoke via public URL before any valid-token/real Gemini call
   (separate approval). No application requests were sent through the public URL in this phase.

## Confirmation

No `tunnel login`, no named tunnel, no DNS, no `.env`/Compose/Nginx/Django changes,
no DB/user/token changes, no Gemini/SerpApi calls, port 8000 not exposed,
no commit/push. Only this document created in the repo.
