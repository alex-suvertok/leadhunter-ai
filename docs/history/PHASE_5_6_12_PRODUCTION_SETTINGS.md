# Phase 5.6.12 — Production-like Django Settings

## Result

Production-like settings implemented and verified in the running `web` container.
`.env` unchanged; no migrations, tokens, external calls, or commits.

## Changed files

- `docker-compose.yml` — `web.environment` +=
  - `DJANGO_SETTINGS_MODULE=config.settings.base`
  - `DEBUG="False"` (overrides `.env` DEBUG=True for the container)
  - `ALLOWED_HOSTS="localhost,127.0.0.1"` (overrides `.env` list that included `0.0.0.0`)
- `docs/PHASE_5_6_12_PRODUCTION_SETTINGS.md` (this report, new)

No source/settings-module code, Gateway config, ports, or DB configuration changed.
`SECRET_KEY` verified present in container env before applying (value never printed);
no fallback introduced. Gateway/nginx.conf, loopback bindings
(`127.0.0.1:8000`, `127.0.0.1:8080`), PostgreSQL internal-only networking preserved.

## Effective settings (verified in container after recreating only `web`)

- `DJANGO_SETTINGS_MODULE` env + `settings.SETTINGS_MODULE`: `config.settings.base` ✅
- `DEBUG=False` ✅
- `SECRET_KEY configured: True` (value hidden) ✅
- `ALLOWED_HOSTS=['localhost','127.0.0.1']`, wildcard present: **False** ✅
- Renderers: JSON only (no BrowsableAPI) ✅
- `SECURE_PROXY_SSL_HEADER=None`, `USE_X_FORWARDED_HOST=False` (minimal per audit; not added/enabled) ✅
- No `SECURE_SSL_REDIRECT`, no CSRF additions.

## WSGI server status

- Gunicorn: **not installed** and not in `requirements.txt` (verified:
  `find_spec('gunicorn') -> None`). Per restrictions no dependency added this phase.
- Runtime remains Django `runserver` (now under base settings). **Separate future step**
  required to add gunicorn + minimal config before durable production exposure.

## Validation results

- `python manage.py check` → **PASS**
- Full `pytest -q` → **362 passed, 3 warnings**
  (note: `pytest.ini` still selects `config.settings.development` for tests — suite unaffected;
  base-settings behavior verified via container check + runtime probes below)
- Direct loopback health `127.0.0.1:8000/api/v1/health/` → `200 {"status":"ok"}`
- Gateway (`127.0.0.1:8080`):
  - POST qualify without auth → **401** `{"detail":"Authentication credentials were not provided."}`
  - GET qualify → **405**
  - POST `/admin/` → **404**
- No real qualification/Gemini call made; no valid-token request sent.

## Runtime log scan

**NOT VERIFIED.** Bounded attempt (`docker compose exec gateway grep -c ...` under `timeout 15`)
again produced no completed counts (wrapper exit 124). No log lines/values printed.
By construction the `gateway_safe` format contains no header variables, but runtime scan
remains outstanding — repeat with a working bounded method before tunnel exposure.

## Remaining blockers before Cloudflare Tunnel

1. Exact tunnel hostname unknown → add it to `ALLOWED_HOSTS` (compose env) then; never wildcard/placeholder.
2. Gateway runtime log secret scan NOT VERIFIED — complete before exposure.
3. Gunicorn (separate approved step) to replace dev `runserver` for durable exposure;
   trial exposure risk accepted only short-term/path-scoped if explicitly approved.
4. Tunnel creation/ingress + mocked smoke test via tunnel (separate phases).

## Confirmation

Only `web` recreated. No `.env` edits, no DB migrations/data changes, no user/token creation/rotation,
no Gemini/SerpApi/external calls, no new ports/public exposure, Gateway restrictions intact, no commit/push.
