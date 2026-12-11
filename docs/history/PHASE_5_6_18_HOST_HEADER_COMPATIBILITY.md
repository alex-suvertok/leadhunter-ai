# Phase 5.6.18 — Safe Upstream Host Header (Option B)

## Change implemented

`gateway/nginx.conf` (allowed qualification location only):

```nginx
proxy_set_header Host 127.0.0.1;
proxy_set_header X-Forwarded-Host $host;
```

Previously `Host $host` forwarded the random Quick Tunnel hostname
(`california-rebate-real-kits.trycloudflare.com`) to Django, which would fail
`ALLOWED_HOSTS` validation. Now Django always sees upstream `Host: 127.0.0.1`
(allowed), while the external host is preserved in `X-Forwarded-Host` for
observability. Path/method allowlist, Authorization/Idempotency-Key/Content-Type
forwarding, timeouts, no-cache/no-retry settings unchanged. Gateway reloaded
in place (`nginx -s reload`); Quick Tunnel process untouched and still running.

## Security reasoning

- Django `USE_X_FORWARDED_HOST` remains **False** — Django does not trust
  `X-Forwarded-Host` for host validation; the fixed upstream Host is not
  client-controlled beyond the gateway allowlist.
- No `ALLOWED_HOSTS` wildcard added; random hostnames never enter Django config.
- Gateway remains the only tunnel origin; logs unchanged (`gateway_safe` format,
  no header logging — Phase 5.6.14), no retries/caching/body changes introduced.

## Verification results (actual)

- `nginx -t` → PASS; gateway reloaded; `docker compose config -q` → PASS.
- Quick Tunnel process: still **RUNNING** (not stopped/restarted).
- Local (`127.0.0.1:8080`): GET qualify → **405**; POST `/admin/` → **404**;
  unrelated path → **404**; POST qualify no-token → **401**
  (`Authentication credentials were not provided.` — DRF auth, not Django host error).
- Public (`https://california-rebate-real-kits.trycloudflare.com`):
  GET qualify → **405**; POST `/admin/` → **404**; unrelated path → **404**;
  POST qualify no-token → **401** (same DRF response — Host compatibility fixed,
  **not** 400 DisallowedHost).
- Django settings verified in container: `config.settings.base`, `DEBUG=False`,
  `ALLOWED_HOSTS=['localhost','127.0.0.1']`, `USE_X_FORWARDED_HOST=False`.
- `python manage.py check` → **PASS**; full `pytest -q` → **362 passed, 3 warnings**.
- No valid-token request sent; Gemini not invoked (401 occurs before pipeline).

## Confirmation

Changed files: `gateway/nginx.conf`, this doc. No `.env`/Django settings/Compose/DB/user/token
changes, no new ports, no named tunnel/DNS, no commit/push.
