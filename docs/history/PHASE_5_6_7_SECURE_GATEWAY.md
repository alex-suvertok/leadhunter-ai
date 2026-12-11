# Phase 5.6.7 — Secure Local API Gateway Preparation

## Status

DESIGN/PREPARATION only. **No infrastructure changed in this phase** (no compose/nginx files created or modified, no tunnel, no `.env`/source/DB changes). Implementation requires a following approved phase. Stop point per instructions: report before infra changes.

## Proposed architecture

```
n8n Cloud
  -> Cloudflare Tunnel (future phase; origin http://localhost:8080)
  -> Nginx gateway (new, loopback-bound) 127.0.0.1:8080
  -> Django web service (Docker network) web:8000
       POST /api/v1/leads/{lead_id}/qualify/  only
```

## Exact files to change (proposed, not yet implemented)

1. **NEW `gateway/nginx.conf`** — narrow proxy (below).
2. **`docker-compose.yml`** (modify):
   - `web.ports: ["8000:8000"]` → `["127.0.0.1:8000:8000"]` (loopback only).
   - Add `gateway` service: `nginx:alpine`, `ports: ["127.0.0.1:8080:80"]`, volume `./gateway/nginx.conf:/etc/nginx/conf.d/default.conf:ro`, `depends_on: [web]`.
   - No other services; `db` stays internal (no ports).
3. **No Django code/settings change** for gateway itself. Tunnel hostname handling (future): add exact tunnel hostname to `ALLOWED_HOSTS` **or** have Nginx set `Host: 127.0.0.1` upstream (recommended: preserve client Host + allowlist exact tunnel host later; never `*`).

## Gateway configuration (proposed `gateway/nginx.conf`)

```nginx
# Access log format intentionally excludes Authorization/token headers.
log_format gateway_safe '$remote_addr - $request_method $uri $status $body_bytes_sent $request_time';

server {
    listen 80;
    server_name _;
    client_max_body_size 16k;
    access_log /var/log/nginx/access.log gateway_safe;
    error_log /var/log/nginx/error.log warn;

    # Only qualification trigger: POST /api/v1/leads/{id}/qualify/
    location ~ ^/api/v1/leads/[0-9]+/qualify/?$ {
        limit_except POST { deny all; }
        proxy_pass http://web:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Authorization $http_authorization;   # forwarded unchanged for DRF Token auth (never logged)
        proxy_set_header Idempotency-Key $http_idempotency_key;
        proxy_set_header Content-Type $content_type;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        # Gemini timeout is 120s; allow margin, n8n timeout >=130s
        proxy_connect_timeout 5s;
        proxy_send_timeout 150s;
        proxy_read_timeout 150s;
        proxy_buffering off;
    }

    # Everything else rejected at gateway (incl. /admin/, /api/v1/health/, other APIs, all other methods)
    location / {
        return 404;
    }
}
```

Notes:
- Nginx does not log Authorization by default; custom `gateway_safe` format above contains no header values. Ensure no `log_subrequest`/debug header logging added.
- JSON body/response passed through untouched; small body limit suits `{"company_research_id": N}`.
- `limit_except POST` rejects GET/PUT/DELETE/etc. on the allowed path with 403; non-matching paths hit catch-all 404.

## DEBUG=False assessment (confirmed from code)

- `config/settings/development.py` **hardcodes `DEBUG=True`** and is the default settings module (`manage.py` `setdefault(...development)`; compose web service doesn't override). **Setting `DEBUG=False` in `.env` alone has NO effect** while development settings are used.
- Safe path to `DEBUG=False` without code change: run web with `DJANGO_SETTINGS_MODULE=config.settings.base` + `DEBUG=False` via env. In `base.py`:
  - `DEBUG` from env (default False) ✅ existing env setting.
  - `SECRET_KEY` required when not DEBUG/development (already provided via env in deployment) — verify present before switching (do not print value).
  - `ALLOWED_HOSTS` from env; fallback `["localhost","127.0.0.1"]` when DEBUG=False and unset. Tunnel hostname must be added explicitly (no wildcard).
  - Development-only extras drop away automatically (BrowsableAPI renderer, dev ALLOWED_HOSTS). Static files: runserver won't serve static in DEBUG=False — irrelevant for JSON API behind gateway; Django Admin static would break, but Admin is intentionally not exposed.
- **Recommendation**: do NOT expose `DEBUG=True` through tunnel. In gateway implementation phase: switch web service settings module to `base` with `DEBUG=False` (compose `environment: DJANGO_SETTINGS_MODULE=config.settings.base` or command env), confirm `SECRET_KEY`/`ALLOWED_HOSTS` present, run `manage.py check` (incl. deploy warnings) before starting gateway. Coordinate: local direct dev access then uses production-like settings.

## Security considerations

- Gateway is the only tunnel origin; path+method allowlist at Nginx provides defense-in-depth alongside DRF token auth (kept intact, Authorization forwarded unchanged).
- Loopback bindings (`127.0.0.1:8080`, `127.0.0.1:8000`) prevent LAN exposure; PostgreSQL remains Docker-internal only.
- Headers: Authorization/Idempotency-Key forwarded; never logged (safe log format, no header logging).
- Timeouts sized above Gemini 120s to avoid n8n retry duplication; idempotency keys still mandatory end-to-end.
- Optional future hardening: Cloudflare Access policy on tunnel hostname; rate limiting in Nginx (`limit_req`) if needed.

## Test plan (to execute in implementation phase; mocked pipeline, no Gemini)

Using gateway at `http://127.0.0.1:8080` with mocked `run_qualification_pipeline` (test settings/fake upstream or Django test with nginx in front in compose test):

| # | Request | Expected |
|---|---|---|
| 1 | POST allowed qualify path + valid token/key (mocked) | reaches Django, 200 safe JSON |
| 2 | GET qualify path | rejected (403/404), Django/pipeline not called |
| 3 | POST `/admin/...` | 404 at gateway |
| 4 | POST `/api/v1/health/` | 404 at gateway |
| 5 | POST other `/api/v1/...` paths | 404 at gateway |
| 6 | Authorization forwarded | Django sees token user (401 without, non-401 with valid) |
| 7 | Idempotency-Key forwarded | replay/conflict semantics intact |
| 8 | Body/response preserved | JSON echo fields match mocked result |

**Results: not executed this phase** (no gateway implemented). Existing mocked API tests (Phase 5.6.5, 65 passed) remain the Django-side baseline.

## Confirmation

Read-only/preparation only: no files changed except this document, no tunnel, no installs, no `.env`/DB/source changes, no external calls.
