# LeadHunter AI (Django Foundation)

LeadHunter AI is an automated lead generation system for AI automation service providers.

This repository currently contains **Phase 1: Django foundation** — a runnable backend skeleton with Dockerized local development, PostgreSQL configuration, and a basic health API. Business logic (company/lead models, scraping, AI qualification, n8n workflows) will be added in later phases.

## Project purpose

LeadHunter AI is intended to:

- Discover e-commerce businesses.
- Collect publicly available company information.
- Analyze companies using an external LLM API.
- Identify potential business automation opportunities.
- Score and store qualified leads.

## Architecture overview (planned)

- **Django + Django REST Framework** — backend API and business logic.
- **PostgreSQL** — primary data store.
- **n8n** — workflow automation (later phase).
- **External LLM API** — AI-powered company qualification (later phase).
- **Docker Compose** — local development environment.

Current Phase 1 scope:
- Django project/config split (`base` / `development`).
- Three domain apps registered: `companies`, `leads`, `automation` (empty models/admin for now).
- Health endpoint: `GET /api/v1/health/`.
- Docker Compose setup for `web` (Django) + `db` (PostgreSQL).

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

## Run with Docker Compose

Build and start the application:

```bash
docker compose up --build
```

This starts:
- `db` (PostgreSQL) with a persistent named volume (`postgres_data`)
- `web` (Django) which waits for DB health, runs migrations, then starts the dev server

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
