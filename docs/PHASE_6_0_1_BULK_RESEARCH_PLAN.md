# Phase 6.0.1 — Safe Bulk Website Research Plan

## Status

READ-ONLY inspection/planning. **No research executed, no external requests, no DB/source changes.**

## Existing reusable implementation (verified)

| Component | Location | Reuse |
|---|---|---|
| `WebsiteResearchService.research_company(company)` | `integrations/research/service.py` | Homepage-only fetch/parse/signals; returns `ResearchResult` with status `success/failed/blocked/unsupported` |
| `research_and_persist_company(company, service=...)` | `integrations/research/persistence.py` | Runs service + persists append-only `CompanyResearch` history row (page_data, signals, sanitized metadata, error code/message, duration) |
| `SafeHTTPClient` | `integrations/research/client.py` | SSRF protections: public-URL validation, private/localhost/redirect-to-private blocked, timeout **10s**, max **1 MB**, max **5 redirects**, **1 request per domain** (per client instance), UA `LeadHunterAI/0.1` |
| Single-company command | `apps/companies/management/commands/research_company.py` | `--company-id` required; `--dry-run` = fetch but **do not persist** |
| Tests | `tests/test_research.py`, `test_research_persistence.py`, `test_research_signals.py` | SSRF blocks, timeouts, size limits, per-domain limit, service/persistence behavior (mocked) |

**A reusable bulk command does NOT exist.** Only single-company research is implemented.
Per instructions, bulk must compose `research_and_persist_company()` / `WebsiteResearchService`
— no duplicated fetch/parse/persist logic, no new client.

## Database baseline (read-only count, verified)

- Companies total: **44**; with any research: **1** (AGER #1, `success`)
- **Eligible (no successful research): 43** (IDs 2–44)
- All 44 have website+domain values; CompanyResearch statuses: `success ×1` only.

## Proposed bulk command (exact design, NOT implemented this phase)

New management command `apps/companies/management/commands/research_missing_companies.py`:

```
python manage.py research_missing_companies [--limit N] [--dry-run] [--delay SECONDS]
```

Behavior:
1. Select: `Company.objects.exclude(research_runs__status="success").order_by("id")`
   → **AGER (#1) skipped** (has success); 43 eligible at current state.
2. Sequential loop (no concurrency), **one shared `WebsiteResearchService`/`SafeHTTPClient`
   instance** for the whole batch (per-domain 1-request limit then covers the batch).
3. Per company: call existing `research_and_persist_company(company, service=service)`;
   **never create Leads, never call Gemini/SerpApi**.
4. Per-company failures do not stop the batch: fetch failures are already returned as
   `failed/blocked/unsupported` results by the service and persisted as history rows;
   any unexpected exception per company is caught, counted as `error`, and the loop continues.
5. Progress line per company (`[i/N] company_id=… domain=… -> status (ms)`) + final summary:
   `processed, success, failed, blocked, unsupported, skipped, errors`.
6. `--delay` (default propose 0.5–1s) pacing sleep between companies.
7. `--limit N`: process at most N eligible companies (ordered by id).

### Dry-run semantics (proposed, differs deliberately from single-company command)
Bulk `--dry-run` = **preview only**: list eligible companies + counts, **no HTTP requests,
no persistence**. Rationale: at batch scale an accidental "dry-run" must not fire up to 43
external fetches. The existing single-company `--dry-run` (fetch-without-persist) semantics
are left unchanged for one-off use; this difference must be flagged in `--help`.

### Duplicate/repeat semantics
- Success is the skip key: re-running skips every company that now has a `success` row.
- Non-success outcomes (`failed/blocked/unsupported`) remain eligible on re-run and will
  append **new history rows** — this matches existing append-only `CompanyResearch` history
  semantics (no de-duplication exists today and none is proposed).
- Optional future flag `--skip-any-existing` could limit to never-researched companies;
  not in MVP scope unless approved.

### Failure persistence
All four statuses persist via the existing path (empty signals structure + `error_code`/
`error_message` for non-success). Unexpected exceptions produce no row (counted as `error`
in summary) so a later re-run can retry them.

## Request volume estimate

- Nominal: **1 homepage fetch per company** (per-domain limit = 1) → max **43 website requests**
  for the full batch, **5** for the limited run.
- Worst case with redirects: ≤ 5 redirects/company → ≤ 258 HTTP requests total (still 1 domain each).
- Timeouts: 10s/company worst case ⇒ full batch ≤ ~7–8 min sequential (+ pacing delay).

## Examples (proposed — do NOT execute in this phase)

```bash
# 1) Dry-run preview (no requests, no writes):
docker compose exec web python manage.py research_missing_companies --dry-run

# 2) Limited real run (≤5 companies, sequential, persisted):
docker compose exec web python manage.py research_missing_companies --limit 5

# 3) Full batch (43 eligible; AGER skipped):
docker compose exec web python manage.py research_missing_companies
```

## Implementation steps (next phase)

1. Add `research_missing_companies` command composing existing services (above).
2. Unit tests with mocked `SafeHTTPClient`/`WebsiteResearchService`:
   selection/skip-success, limit, dry-run preview (no fetch), per-company failure continues,
   summary counts, no Lead/Gemini side effects.
3. Run limited real batch (`--limit 5`) only after explicit approval; review statuses, then full batch.

## Confirmation

Read-only phase: only this plan document created. No website/SerpApi/Gemini requests,
no DB writes, no source/migration/env changes, no commits.
