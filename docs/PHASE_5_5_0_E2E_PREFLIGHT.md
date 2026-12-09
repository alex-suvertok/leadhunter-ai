# Phase 5.5.0 — Controlled E2E Preflight Audit (AGER)

## Status

READ-ONLY preflight audit. No DB writes, no migrations applied, no Gemini/API/network calls, no `.env` changes.

Target records (requested): Company `AGER` (ID=1), `CompanyResearch` ID=1, `Lead` ID=1.

## 1. Migration state

### Confirmed facts (inspected)

- Migration file exists: `apps/leads/migrations/0003_leadanalysis_company_research_fk.py`.
  - Dependencies: `('companies', '0005_companyresearch_status_checkConstraint')`, `('leads', '0002_add_validation_constraints')`.
  - Operations (additive only):
    - `AddField leadanalysis.company_research` -> nullable FK (`null=True`, `blank=True`, `on_delete=PROTECT`, `related_name='lead_analyses'`, to `companies.companyresearch`).
    - `AddIndex lead_analysis_research_idx` on `(company_research, created_at)`.
  - No destructive operations, no data backfill, no deletes.

- Applied migrations (`showmigrations leads`, read-only):
  - `[X] 0001_initial`
  - `[X] 0002_add_validation_constraints`
  - `[ ] 0003_leadanalysis_company_research_fk` (**not applied**)

- DB schema check (read-only, PostgreSQL catalog/introspection):
  - `leads_leadanalysis.company_research_id` column: **not present**.
  - `lead_analysis_research_idx` index: **not present**.
  - company_research-related constraints on `leads_leadanalysis`: **none found**.

- Migration plan/state consistency:
  - Expected by code: `LeadAnalysis.company_research` exists in model code (`apps/leads/models.py`) and persistence writes it.
  - Actual DB schema: missing column/index from migration 0003.
  - **Schema does not match expected migration state for current code.**

### Additivity/safety assessment (confirmed from migration content)

- Migration is additive (nullable FK + index). Existing `LeadAnalysis` rows would remain valid with `company_research=NULL`.
- No existing-row rewrite/backfill is defined.
- Applying it would be structurally safe for existing records **in isolation** (additive DDL), but this audit did **not** apply it.

### Blocker

- **BLOCKER (confirmed):** `leads.0003_leadanalysis_company_research_fk` is not applied. Current DB lacks `company_research_id` on `leads_leadanalysis`, while persistence/orchestration code expects to set it.

## 2. AGER record inspection (read-only ORM/SQL)

### Company (confirmed)

| Field | Value |
|---|---|
| exists | yes |
| id | 1 |
| name | AGER |
| domain | ager.ua |
| website present | yes (value not printed) |

### CompanyResearch (confirmed)

| Field | Value |
|---|---|
| exists | yes |
| id | 1 |
| company_id | 1 |
| company_name | AGER |
| status | `success` |
| created_at | `2026-12-08T20:53:09.690698+00:00` |
| started_at | `2026-12-08T20:53:09.064867+00:00` |
| completed_at | `2026-12-08T20:53:09.649416+00:00` |
| requested_url present | yes |
| final_url present | yes |
| error_code | null |
| error_message present | no |
| page_data is dict | yes |
| page_data keys count | 12 |
| has title | yes |
| has visible_text | yes |
| visible_text length | 907 chars |
| h1 count | 1 |
| internal_links count | 100 |
| signals is dict | yes |
| signals keys count | 3 |
| signal_items count | 29 |
| metadata is dict | yes |

Data sufficiency for qualification (fact-based assessment): **sufficient for a controlled attempt**. Research is `success`, belongs to Company 1, and contains structured page_data (title/visible text/headings/links) and 29 signal items. (No full evidence/personal payload printed.)

### Lead (confirmed)

| Field | Value |
|---|---|
| exists | yes |
| id | 1 |
| company_id | 1 |
| company_name | AGER |
| status | `new` |
| score | null |
| qualification_reason present | no |
| qualification_reason length | 0 |
| qualified_at | null |
| created_at | `2026-12-09T14:13:59.187873+00:00` |
| updated_at | `2026-12-09T14:13:59.187893+00:00` |

## 3. Existing LeadAnalysis history (confirmed)

- Total existing analyses for Lead 1: **0**
- Existing analysis IDs: `[]`
- Existing analysis referencing CompanyResearch ID=1: **unknown by FK column** because `company_research_id` column is not present (migration 0003 not applied).  
  - Confirmed equivalent fact: there are **no LeadAnalysis rows at all** for Lead 1 (count 0), therefore no row can reference CompanyResearch 1.
- Current score/provider metadata for existing analyses: none (no rows).

Note: ORM select on `LeadAnalysis` fails on current DB schema because model includes `company_research` but DB column is missing; history count/IDs were inspected via raw SQL columns that exist.

## 4. Gemini configuration readiness (no secrets)

Confirmed from Django settings (read-only):

- `GEMINI_API_KEY` configured: **yes** (boolean only; key not displayed)
- `GEMINI_MODEL`: `gemini-3.8-flash`
- `GEMINI_TIMEOUT_SECONDS`: `120.0` (valid positive number)

Provider instantiation safety (confirmed by code inspection, no instantiation/call performed):
- `GeminiQualificationProvider.__init__` reads settings/args, validates config, stores timeout; it does **not** make network calls.
- SDK client is created lazily in `_get_client()` (only when `qualify()` needs it), not during `__init__`.
- Therefore provider can be instantiated without making an external request (based on current code). No provider was instantiated/called in this audit.

## 5. Orchestration readiness

Target call (design): `run_qualification_pipeline(lead=lead, company_research=research, provider=provider)`

### Confirmed ready
- CompanyResearch status is eligible for MVP orchestration: `success`.
- Lead and CompanyResearch belong to the same company: Lead.company_id=1, CompanyResearch.company_id=1.
- Required research evidence appears available (structured page_data + 29 signal items).
- Gemini model/timeout config present and timeout valid.
- Provider constructor is side-effect free by code inspection (lazy client creation).

### Not ready / blockers
- **DB schema not ready for persistence path**: migration `0003_leadanalysis_company_research_fk` is unapplied; `company_research_id` column/index absent. A successful qualification that reaches persistence would fail when inserting `LeadAnalysis.company_research`.
- Because `run_qualification_pipeline()` composes qualification then persistence, and current code expects the FK field, E2E execution is **not safe to run now** without an explicit migration decision.

## 6. Data-protection baseline (report-only snapshot)

Baseline captured read-only for post-E2E comparison (if separately approved later):

- Company: id=1, name=AGER, domain=ager.ua, website_present=true
- CompanyResearch: id=1, company_id=1, status=`success`, created_at=`2026-12-08T20:53:09.690698+00:00`, page_data/signals present (29 signal items)
- Lead: id=1, company_id=1, status=`new`, score=null, qualification_reason_present=false, qualified_at=null, updated_at=`2026-12-09T14:13:59.187893+00:00`
- LeadAnalysis (Lead 1): count=0, ids=[]
- Leads migrations applied: `0001_initial`, `0002_add_validation_constraints` only; `0003_leadanalysis_company_research_fk` not applied
- DB schema: `leads_leadanalysis.company_research_id` column absent; `lead_analysis_research_idx` absent

## 7. Exact blockers

1. **BLOCKER — migration not applied / schema mismatch (confirmed):** `leads.0003_leadanalysis_company_research_fk` is not applied; DB has no `company_research_id` column or index for `leads_leadanalysis`. Current persistence code will attempt to write `company_research`.
2. **Risk note (non-blocking by itself):** configured model is `gemini-3.8-flash` (settings) while prior manual diagnostics used `gemini-3.5-flash-lite`; E2E should explicitly confirm intended model before a real paid call (no call made here).

## 8. Recommended next action

1. **Do not run E2E yet.**
2. Get explicit approval for migration application decision (outside this read-only phase). The pending migration is additive (`0003_leadanalysis_company_research_fk`), but applying it is a DB-changing action.
3. After migration is applied and verified, rerun a short read-only preflight to confirm column/index presence and Lead/Research baseline unchanged.
4. Then run one separately approved controlled E2E call using the exact AGER records, with explicit model/timeout/provider choice and no retries.

## Confirmation

- Read-only DB inspection only.
- No DB writes.
- No migrations applied.
- No Gemini API calls.
- No SerpApi / website-research calls.
- No external HTTP requests.
- No `.env` changes.
- No API key output.
- No Docker volume reset.
- No Python source/tests/models/serializers/admin/migration files changed (only this report created).
