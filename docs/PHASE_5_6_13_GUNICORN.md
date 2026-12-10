# Phase 5.6.13 — Gunicorn Production-like Runtime

## Changes

- `requirements.txt`: added `gunicorn>=23.0,<24.0` (installed 23.0.0; compatible with Python 3.12,
  no other dependencies upgraded).
- `docker-compose.yml` (`web.command`): replaced
  `python manage.py runserver 0.0.0.0:8000` with:

  ```
  sh -c "python manage.py migrate &&
         gunicorn config.wsgi:application --bind 0.0.0.0:8000
           --workers 2 --worker-class gthread --threads 2
           --timeout 150 --graceful-timeout 30
           --access-logfile - --error-logfile -"
  ```

  The startup `migrate` step is retained from the previous command; on this rebuild it
  reported `No migrations to apply` (no migrations applied this phase).
- No Dockerfile/code/settings changes needed: `config/wsgi.py` already exposes
  `application` (`config.wsgi:application`); its `setdefault` does not override the
  Compose-provided `DJANGO_SETTINGS_MODULE=config.settings.base`.
  (Note: `ps` binary is absent in the slim image; server identity verified via logs below.)

## Worker configuration rationale

- `--workers 2 --worker-class gthread --threads 2`: conservative for a small single-host
  deployment loading one Django app per worker; threaded workers handle concurrent
  gateway health/qualify requests without process-per-request cost.
- `--timeout 150`: aligns with Gateway proxy timeouts (150s) and stays above the
  120s Gemini provider timeout.
- `--graceful-timeout 30`: allows in-flight requests to finish on container stop/restart.
- `--access-logfile - --error-logfile -`: logs to stdout/stderr (container logs).
- Bind `0.0.0.0:8000` inside container only; host publishing remains `127.0.0.1:8000:8000`.
  Gateway untouched (`127.0.0.1:8080`, allowlist intact; PostgreSQL still internal).

## Preserved production-like settings (verified in container)

- `DJANGO_SETTINGS_MODULE=config.settings.base`, `DEBUG=False`,
  `ALLOWED_HOSTS=['localhost','127.0.0.1']` (no wildcard),
  `SECRET_KEY` configured from env (value never printed). `.env` untouched.

## Verification results

- Rebuild/recreate: only `web` rebuilt/recreated; logs show
  `Starting gunicorn 23.0.0`, `Listening at: http://0.0.0.0:8000`,
  `Using worker: gthread`, 2 workers booted. ✅ Gunicorn is the running server.
- `python manage.py check` → **PASS**
- Full `pytest -q` → **362 passed, 3 warnings** (pre-existing DRF warnings;
  tests still run under `config.settings.development` per `pytest.ini`)
- Gateway: POST qualify no-auth → **401**; GET qualify → **405**; POST `/admin/` → **404**
- Direct loopback health → `200 {"status":"ok"}`
- No valid-token qualification request sent; no Gemini/SerpApi calls.

## Remaining blockers before Cloudflare Tunnel

1. Exact tunnel hostname unknown → add to `ALLOWED_HOSTS` (compose env) at tunnel creation; never wildcard.
2. Gateway runtime log secret scan still **NOT VERIFIED** (Phase 5.6.11/5.6.12; not retried here).
3. Tunnel/cloudflared + path-scoped ingress are separate approved phases.
4. Consider static-files handling if Django Admin UI is ever needed locally
   (not exposed via gateway; out of scope).

## Confirmation

No `.env` changes, no migrations applied (none pending), no DB data/user/token changes,
no external API calls, no new ports, Gateway restrictions intact, no commit/push.
Changed files: `requirements.txt`, `docker-compose.yml`, this doc.
