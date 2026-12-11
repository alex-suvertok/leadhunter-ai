# LeadHunter AI — MVP v0.1

LeadHunter AI discovers Ukrainian e-commerce companies, researches their public homepages,
and uses an LLM (Google Gemini) to produce evidence-grounded business-automation
qualification analyses stored as auditable LeadAnalysis records. An n8n workflow triggers
qualification through a token-authenticated Django API.

## Architecture (implemented)

```
SerpApi discovery ──► Company / CompanySource
Website research (SafeHTTPClient, homepage only) ──► CompanyResearch (append-only history)
Research quality evaluator (shared) ──► qualification eligibility gate
Django API POST /api/v1/leads/{id}/qualify/  (DRF token auth + Idempotency-Key)
  └─► orchestration ──► Gemini provider ──► semantic/evidence validation
                        └─► deterministic scoring ──► atomic persistence (LeadAnalysis + Lead snapshot)
Nginx Gateway (loopback :8080, qualify-path only) ──► Cloudflare Quick Tunnel ──► n8n Cloud
Gunicorn + WhiteNoise serve Django (:8000, loopback-bound; Admin is local-only)
```

Current scope is the complete MVP pipeline (Phases 1–10): discovery, research, quality
audit/gating, AI qualification with idempotent API, Nginx gateway, and n8n workflow
(`docs/n8n/leadhunter-qualify.workflow.json`).

## Architecture & Technology Decisions

Component responsibilities:

- **Django (backend core)** — business logic, Pydantic/semantic validation, evidence
  registry handling, deterministic scoring, and persistence (append-only research and
  analysis history). It is the sole owner of business rules and data integrity.
- **Gemini (via Django)** — AI-powered qualification: Django sends prepared,
  evidence-grounded input to Gemini and validates its structured output before
  persistence. Gemini identifies potential automation opportunities; it never writes data.
- **n8n (workflow orchestration)** — trigger and orchestration layer. The workflow calls
  the Django qualification API over HTTP with a service credential and idempotency key,
  then normalizes the result and branches on its status.
- **PostgreSQL** — persistent application data (companies, research, leads, analyses,
  execution/idempotency records), with Django migrations as the schema source of truth.

Why n8n instead of orchestrating everything inside Django:

- Workflow orchestration stays separated from core business logic.
- Automation flows can be modified and extended visually, without changing Django code.
- n8n provides convenient integration with external services (messaging, CRM, webhooks).
- Django remains responsible for business rules, validation, scoring, and persistence.

n8n does not replace Django or Gemini: Django owns the Gemini integration, and n8n
orchestrates qualification through the Django API.

## Technology stack

- Python 3.12+
- Django 5.2 LTS
- Django REST Framework
- PostgreSQL 16
- psycopg (PostgreSQL driver)
- django-environ (environment-based settings)
- Docker / Docker Compose
- pytest + pytest-django

## Project structure

```text
leadhunter/
├── config/
│   ├── settings/
│   │   ├── base.py
│   │   └── development.py
│   ├── asgi.py
│   ├── urls.py
│   └── wsgi.py
├── apps/
│   ├── companies/      # company domain (models in Phase 2)
│   ├── leads/          # lead domain (models in Phase 2)
│   └── automation/     # automation/integration domain + health endpoint
├── integrations/       # external API/LLM clients (later phases)
├── tests/
│   └── test_health.py
├── .env.example
├── docker-compose.yml
├── Dockerfile
├── manage.py
├── pytest.ini
├── requirements.txt
└── README.md
```

## Environment setup

1. Copy the example environment file:

   ```bash
   cp .env.example .env
   ```

2. Review `.env` values. At minimum, set a real `SECRET_KEY` for any non-local/shared environment.

Environment variables used:
- `SECRET_KEY` — Django secret key (required outside development)
- `DEBUG` — `True`/`False`
- `ALLOWED_HOSTS` — comma-separated hosts
- `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`
- `LOG_LEVEL`, `LANGUAGE_CODE`, `TIME_ZONE`
- `SERPAPI_API_KEY`, `SERPAPI_REQUEST_BUDGET` (default 5, hard-capped), `SERPAPI_REQUEST_BUDGET_HARD_MAX`
- `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_TIMEOUT_SECONDS` (default 120)

Never commit a real `.env`; copy `.env.example` and fill values locally.

## Run with Docker Compose

Build and start the application:

```bash
docker compose up --build
```

This starts:
- `db` (PostgreSQL) with a persistent named volume (`postgres_data`)
- `web` (Gunicorn; waits for DB health, runs migrations + collectstatic on startup;
  production-like settings via Compose env: `config.settings.base`, `DEBUG=False`,
  `ALLOWED_HOSTS=localhost,127.0.0.1`, WhiteNoise serves collected static files)
- `gateway` (Nginx, loopback `127.0.0.1:8080`, proxies only the qualification POST path)

The API will be available at: `http://localhost:8000`

## Migrations

Migrations run automatically on container startup. To run manually:

```bash
docker compose exec web python manage.py migrate
```

To create new migrations after model changes (Phase 2+):

```bash
docker compose exec web python manage.py makemigrations
```

## Create a Django superuser

```bash
docker compose exec web python manage.py createsuperuser
```

Then sign in at: `http://localhost:8000/admin/`

## Run tests

Run the test suite inside the web container:

```bash
docker compose exec web pytest
```

Or run locally (with a configured Python environment and reachable DB settings):

```bash
pytest
```

## Access points

- Health endpoint: `http://localhost:8000/api/v1/health/`
- Django Admin: `http://localhost:8000/admin/`

Health response:

```json
{
  "status": "ok"
}
```

## Local development notes

- The default Django settings module is `config.settings.development` (see `manage.py`).
- PostgreSQL data persists in the Docker named volume `postgres_data`.
- Phase 1 intentionally does **not** include AI integration, n8n, scraping, business models, or a frontend.

## Discovery (Phase 3.1 — SerpApi)

LeadHunter AI includes a budget-protected company discovery command that uses SerpApi (Google engine) to find Ukrainian e-commerce candidate websites.

### Configure SerpApi

Add your key to `.env` (never commit it):

```bash
SERPAPI_API_KEY=your_real_key_here
# Optional safety settings (defaults shown)
SERPAPI_REQUEST_BUDGET=5
SERPAPI_REQUEST_BUDGET_HARD_MAX=5
```

The key is read from the environment (`SERPAPI_API_KEY`). It is never hardcoded, not logged, and not accepted as a CLI argument.

### Seed discovery categories

Seed the initial 10 Ukraine-focused e-commerce categories (idempotent):

```bash
docker compose exec web python manage.py seed_discovery_categories
```

This creates:
- 5 active categories (Clothing, Cosmetics, Furniture, Pet Supplies, Footwear)
- 5 inactive categories (Home Goods, Electronics, Kids Products, Auto Products, Groceries)

Re-running the command does **not** create duplicates and does **not** overwrite user-modified category settings unnecessarily.

You can add/edit/activate/deactivate categories in Django Admin: `/admin/` → **Discovery categories**.

### Run discovery

Dry-run (recommended first; performs real SerpApi searches, but writes nothing to DB):

```bash
docker compose exec web python manage.py discover_companies --dry-run
```

Real ingestion run:

```bash
docker compose exec web python manage.py discover_companies
```

Useful options:
- `--dry-run` — show what would be ingested without DB writes (**still consumes SerpApi requests**).
- `--max-results=50` — stop after N unique candidate domains (default: 50).
- `--request-budget=5` — max SerpApi requests for the run (default from settings; hard-capped).

### Quota protection (important)

- Default/hard max is **5 SerpApi requests per run**.
- The command uses **one request per selected active category query** (up to budget).
- Each request uses SerpApi Google search with `gl=ua`, `hl=uk`, `google_domain=google.com`, `num=10`.
- No pagination / no extra result pages are requested.
- Results are deduplicated by normalized domain.
- Collection stops at 50 unique candidate domains (or earlier if results/budget end).
- If results are insufficient, the command reports actual counts and does **not** make extra API calls.
- Dry-run mode still consumes real SerpApi quota.

### Ingestion behavior

- Reuses existing `Company` / `CompanySource` models and domain normalization/deduplication.
- Creates/links a `CompanySource` with `source_type=serpapi` and preserves raw search metadata.
- Skips obvious non-store/irrelevant domains (social networks, marketplaces/directories, etc.) using conservative heuristics.
- Does not invent company data; stores only discovered fields (name/title-derived, URL/domain, snippet, Ukraine country).


## Website research

Homepage-only research with SSRF protections (safe client: public URLs only, DNS/private-IP
blocking, redirect validation, 10s timeout, 2 MB limit, 1 fetch/domain, redirect-loop
detection). Empty HTML stubs are classified `unsupported`/`empty_content`.

```bash
# Single company (performs one external HTTP fetch)
docker compose exec web python manage.py research_company --company-id <ID>
docker compose exec web python manage.py research_company --company-id <ID> --dry-run  # fetch, no persist

# Bulk: only never-researched companies, sequential, shared client
docker compose exec web python manage.py research_missing_companies --dry-run   # preview: no HTTP, no writes
docker compose exec web python manage.py research_missing_companies --limit 5   # real run (external fetches)
docker compose exec web python manage.py research_missing_companies --company-id <ID>  # explicit manual retry
```

Results are append-only `CompanyResearch` history rows (statuses: success/failed/blocked/unsupported).

## Research quality audit

Deterministic classification of the latest successful research per company
(`ready` / `needs_review` / `insufficient_data` / `research_failed`; thresholds:
<200 chars or 0 detected signals = insufficient; ≥500 chars + ≥3 detected + title = ready):

```bash
docker compose exec web python manage.py audit_company_research
docker compose exec web python manage.py audit_company_research --format json --output-file audit.json
```

The same evaluator gates qualification (below), so audit categories predict eligibility.

## AI qualification + API

Prerequisite: a `Lead` must exist for the company (create manually, e.g. Django Admin or ORM;
discovery/research do not create Leads). Qualification requires the selected research record
to be `success` and not `insufficient_data`; `needs_review` proceeds but forces manual review.
Low confidence (<0.60) and inference-without-validation also force manual review.

```bash
# Service-account user + DRF token (operator step; keep the token secret)
docker compose exec web python manage.py createsuperuser   # or create a non-staff service user
docker compose exec web python manage.py drf_create_token <username>
```

Endpoint (TokenAuthentication + `Idempotency-Key` header are mandatory):

```bash
curl -X POST http://127.0.0.1:8000/api/v1/leads/<lead_id>/qualify/ \
  -H "Authorization: Token <token>" \
  -H "Idempotency-Key: <unique-per-intentional-run>" \
  -H "Content-Type: application/json" \
  -d '{"company_research_id": <research_id>}'
```

Responses are sanitized JSON (`status`, scores, confidence, manual-review, provider/model,
duration; errors as `{status,error:{code,message}}` with HTTP 400/401/404/409/500/502/503/504
mapping). Replaying the same key+payload returns the stored result without another Gemini call;
a deliberate new run needs a new key. Each successful call makes exactly one Gemini request
and appends one `LeadAnalysis`; `Lead.status`/`qualified_at` are never changed by qualification.

## n8n + Cloudflare Tunnel

Import `docs/n8n/leadhunter-qualify.workflow.json` (Manual Trigger → Edit Fields →
Validate → Generate Idempotency Key → HTTP Request → Normalize → Switch → Return Result).
Bind the existing Header Auth credential (`Authorization` header) on the HTTP node — never
hardcode the token. Set Edit Fields `lead_id`/`company_research_id` (example values 1/1 are
placeholders) and replace `<TUNNEL_HOST>` in the node URL with the currently active tunnel
hostname. n8n Cloud reaches the local stack only through a Cloudflare Quick Tunnel
(`cloudflared tunnel --url http://127.0.0.1:8080`) terminated at the Nginx Gateway, which
exposes only the qualification POST path. Quick Tunnel hostnames are temporary (new on
restart) and the cloudflared process must keep running; a named tunnel is recommended for
durable deployments (then also add the exact hostname to `ALLOWED_HOSTS`).

## Portfolio

[View LeadHunter AI Portfolio (PDF)](docs/portfolio/LeadHunter_AI_Portfolio.pdf)

## Tests

```bash
docker compose exec web pytest -q
```

All tests are mocked (no real SerpApi/Gemini/HTTP calls). The suite runs under
`config.settings.development` via `pytest.ini`.

## MVP limitations

- Homepage-only research: no crawling, no JS rendering, no anti-bot bypass; JS-challenge/
  empty-stub sites classify as `unsupported`.
- Qualification quality depends on research richness; `needs_review` forces manual review
  and `insufficient_data` is rejected.
- `final_score = ai_score` (MVP policy); deterministic score is stored separately for audit.
- Leads are created manually per company (no automatic lead creation in discovery/research).
- Quick Tunnel URL is temporary; Gateway/API logs never contain credentials by design.
- Single-host Docker Compose deployment (Gunicorn workers=2); not a hardened production HA setup.

See `docs/AI_QUALIFICATION_CONTRACT.md` for the qualification contract. Historical phase notes are archived under `docs/history/` (not required to operate the product).
