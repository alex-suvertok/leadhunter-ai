# Phase 5.6.11 — Django Production Settings Audit

## Status

READ-ONLY audit. No files/settings/env/DB/containers modified or restarted. Only this report created. Items not verified are marked NOT VERIFIED.

## 1. Current settings configuration (verified facts)

- Settings modules: `config/settings/base.py`, `config/settings/development.py` (no production module).
- `manage.py` defaults via `setdefault` to `config.settings.development`; neither `docker-compose.yml` nor `Dockerfile` sets `DJANGO_SETTINGS_MODULE`.
- **Actual active module in running `web` container: `config.settings.development`**
  (verified in-container: `settings.SETTINGS_MODULE = config.settings.development`, `DEBUG=True`).
- Development overrides: `DEBUG=True` hardcoded; `ALLOWED_HOSTS` fallback
  `["localhost", "127.0.0.1", "0.0.0.0"]`; DRF renderers include `BrowsableAPIRenderer`.
- Active runtime values (in-container): `DEBUG=True`, `SECRET_KEY` configured (value not printed),
  `ALLOWED_HOSTS=['localhost','127.0.0.1','0.0.0.0']`, `CSRF_TRUSTED_ORIGINS=[]`,
  `SECURE_PROXY_SSL_HEADER=None`, `USE_X_FORWARDED_HOST=False`,
  `SESSION_COOKIE_SECURE=False`, `CSRF_COOKIE_SECURE=False`.
- Env loading: `environ` reads container env (Compose `env_file: .env`) and `base.py` also
  reads `.env` file if present. Required names present in container (values hidden):
  `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS`, `POSTGRES_*`, `GEMINI_*`, `SERPAPI_API_KEY`.

## 2. Production-like evaluation

### `config.settings.base` usability — VERIFIED
Ephemeral check (no persistent change):
`DJANGO_SETTINGS_MODULE=config.settings.base DEBUG=False python manage.py check`
→ **PASS** (`System check identified no issues`). All required values can come from env:
`SECRET_KEY` (configured), `DEBUG`, `ALLOWED_HOSTS` (env name exists), DB/Gemini names present.

### Insecure fallbacks — VERIFIED (dev-only)
- `SECRET_KEY`: insecure fallback string is applied **only** when `DEBUG` or settings module
  ends with `.development`; otherwise `ImproperlyConfigured`. Safe for production if base+DEBUG=False.
- `ALLOWED_HOSTS`: fallback `["localhost","127.0.0.1"]` when DEBUG=False and env empty; **no wildcard**
  in code or active config (`0.0.0.0` in dev list is a host literal, not `*`).
- BrowsableAPI renderer exists only in `development.py`; base uses JSON only. ✅

### Proxy-related settings — assessment (not added)
- `SECURE_PROXY_SSL_HEADER`: **not required** for the token-auth JSON API to function
  (no scheme-dependent redirects/cookies in this flow; Nginx→Django is plain HTTP on Docker network,
  TLS terminates at Cloudflare). Needed only if Django must recognize HTTPS
  (e.g. secure cookies, absolute URL generation, `SECURE_SSL_REDIRECT` — the latter is **not**
  recommended here; it can cause redirect loops behind the gateway).
- `USE_X_FORWARDED_HOST`: **not required** while Nginx sends `Host: $host`
  (Django validates that exact host via `ALLOWED_HOSTS`). Enabling it without trusting headers
  broadly would weaken host validation — avoid.
- `CSRF_TRUSTED_ORIGINS`: not required for DRF token POSTs (CSRF-exempt, no session cookies in n8n flow).
  Add exact `https://<tunnel-host>` only if browser/session flows are ever exposed (Admin is not).
- `SESSION_COOKIE_SECURE/CSRF_COOKIE_SECURE`: irrelevant to token API; leave unless session auth is introduced.

### TokenAuthentication under base settings — VERIFIED by configuration inspection
Action-scoped `TokenAuthentication + IsAuthenticated` is in view code, independent of settings module;
base `REST_FRAMEWORK` has no global auth defaults (unchanged). No settings change needed.

## 3. Cloudflare hostname — BLOCKED

Future tunnel hostname does not exist yet → **BLOCKED** (cannot populate `ALLOWED_HOSTS`).
Safe way to obtain: create the tunnel in a future approved phase
(quick tunnel prints `https://<random>.trycloudflare.com`, or named tunnel uses the chosen domain),
then set env `ALLOWED_HOSTS=localhost,127.0.0.1,<exact-tunnel-hostname>` (specific names only, never `*`
or patterns) and restart/recreate `web`. Do not invent/guess a hostname in advance.

## 4. Gateway log scan — NOT VERIFIED (runtime)

- Config inspection (VERIFIED): `gateway_safe` log format contains only
  `remote_addr, request_method, uri, status, body_bytes_sent, request_time`;
  no header variables are logged by construction.
- Runtime scan attempt this audit: `docker compose exec gateway grep -c` on access/error logs
  produced no output within timeout → **NOT VERIFIED**. No token values were printed.
  (Same limitation noted in Phase 5.6.10.) Retry in implementation phase with a short, bounded command.

## 5. Changes required for DEBUG=False (next phase)

1. `docker-compose.yml` `web.environment`: `DJANGO_SETTINGS_MODULE=config.settings.base`, `DEBUG=False`
   (or equivalent command env) — **not done in this audit**.
2. Ensure `.env` provides strong `SECRET_KEY` (already configured name exists; verify non-empty without printing)
   and `ALLOWED_HOSTS=localhost,127.0.0.1[,<tunnel-host>]` once hostname exists.
3. Recreate `web` (and confirm gateway still proxies), then verify:
   `manage.py check`, gateway routing curls (401/404/405 matrix), health direct on loopback.
4. No code changes required; no proxy-header settings added (see §2 rationale).

## 6. Risks and blockers

- **BLOCKED:** exact tunnel hostname unknown → final `ALLOWED_HOSTS` cannot be completed yet.
- **NOT VERIFIED:** runtime gateway log secret scan (timed out twice across phases).
- Dev server (`runserver`) remains the runtime even under base settings — production-like
  settings reduce Django debug exposure but do not make runserver a production server.
- Switching settings module drops static-file serving in runserver (Admin UI static would break);
  Admin is intentionally not exposed through gateway — acceptable, note for local admin use.

## 7. Minimal implementation plan (next phase)

1. Bounded gateway log scan (counts only, no values) — clear NOT VERIFIED.
2. Create tunnel (separate approval) → obtain exact hostname.
3. Set `DJANGO_SETTINGS_MODULE=base`, `DEBUG=False`,
   `ALLOWED_HOSTS=localhost,127.0.0.1,<exact-host>` in `.env` (operator step).
4. Recreate `web`; run `check`, focused/full tests, gateway curl matrix.
5. Smoke-test qualify via tunnel with mocked pipeline first; real Gemini call only if separately approved.

## Confirmation

Read-only only: no `.env`/source/compose/settings changes, no restarts/rebuilds, no migrations,
no DB/user/token changes, no external calls, no tunnel/cloudflared, no commit/push.
