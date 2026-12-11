# Phase 5.6.2 — Qualification API Migration Readiness Audit

## Status

READ-ONLY audit. **No migrations applied, no schema/records changed, no tokens/users created, no external calls.** This report only.

## 1. Migration graph

### Confirmed facts

- Project migration (new): `apps/leads/migrations/0004_leadqualificationexecution.py`
  - Dependencies: `('companies', '0005_companyresearch_status_checkConstraint')`, `('leads', '0003_leadanalysis_company_research_fk')`
  - Operation: single `CreateModel LeadQualificationExecution` (additive). No `DeleteModel/AlterField/RemoveField/RunPython/RunSQL`.
- Installed DRF authtoken migrations (`rest_framework/authtoken/migrations/`, in container):
  - `0001_initial`: depends on swappable `AUTH_USER_MODEL`; `CreateModel Token` (`key` PK char40, `created`, `user` OneToOne CASCADE to user).
  - `0002_auto_20160226_1747`: Alter Meta/fields (no new table).
  - `0003_tokenproxy`: `CreateModel TokenProxy` proxy (no physical table).
  - `0004_alter_tokenproxy_options`: Alter options (no physical table).
- Authtoken has **no dependency** on `leads`/`companies`; `leads.0004` has **no dependency** on `authtoken`. No circular dependency. Ordering between apps is independent; `migrate --plan` orders authtoken first, then leads.0004.
- FK targets exist and are applied: `companies.0005` (CompanyResearch), `leads.0003` (Lead/LeadAnalysis), `auth` user model (authtoken 0001 swappable dep applied in plan graph).
- Database: PostgreSQL 16.15 (`leadhunter` DB). Partial/conditional unique index (`WHERE status='processing'`) is supported by PostgreSQL; Django `UniqueConstraint(condition=...)` generates partial unique index.

### Constraints represented

- `lead_qual_exec_idempotency_key_uniq`: `UniqueConstraint(idempotency_key)` → unique index, global scope.
- `lead_qual_exec_one_processing_per_target`: `UniqueConstraint(lead, company_research, condition=Q(status='processing'))` → partial unique index enforcing at most one `processing` row per target.
- Indexes: `lead_qual_exec_target_idx (lead, company_research, created_at)`, `lead_qual_exec_status_idx (status, created_at)`.
- FK deletion semantics:
  - `lead → Lead`: CASCADE
  - `company_research → CompanyResearch`: PROTECT (Django ORM-level; DB FK present)
  - `analysis → LeadAnalysis`: SET_NULL

## 2. Current migration state (confirmed)

- `leads`: `[X] 0001, 0002, 0003`; `[ ] 0004_leadqualificationexecution`
- `authtoken`: `[ ] 0001_initial, 0002, 0003, 0004` (none applied)
- `companies`: `[X] 0001–0005`

## 3. Current database baseline (confirmed, read-only)

| Item | Value |
|---|---|
| Companies | 44 |
| CompanyResearch | 1 |
| Leads | 1 |
| LeadAnalysis | 1 |
| `leads_leadqualificationexecution` table exists | **false** |
| LeadQualificationExecution count | n/a (table absent) |
| `authtoken_token` table exists | **false** |
| Token count | n/a (table absent) |
| Company #1 | exists: AGER, ager.ua |
| CompanyResearch #1 | company_id=1, status=`success` |
| Lead #1 | company_id=1, status=`new`, score=75, qualification_reason present, qualified_at=null |
| LeadAnalysis #1 | lead_id=1, company_research_id=1, ai=75, deterministic=6, final=75, gemini/gemini-3.5-flash-lite/qualification-gemini-v1 |

No sensitive fields/token values printed.

## 4. Exact proposed migration order (`migrate --plan`, confirmed; not executed)

1. `authtoken.0001_initial` — Create model Token (creates `authtoken_token` table + indexes). Not destructive.
2. `authtoken.0002_auto_20160226_1747` — Change Meta options; alter Token fields. Not destructive.
3. `authtoken.0003_tokenproxy` — Create proxy model TokenProxy (no physical table).
4. `authtoken.0004_alter_tokenproxy_options` — Change Meta options.
5. `leads.0004_leadqualificationexecution` — Create model LeadQualificationExecution (creates `leads_leadqualificationexecution` table, FKs, 2 indexes, 2 unique constraints incl. partial). Not destructive.

No existing records modified by these operations (new tables only; no backfill/data migrations).

## 5. Schema changes expected

- New table `authtoken_token` (+ FK to user, unique user).
- New table `leads_leadqualificationexecution` with FKs above, unique idempotency index, partial unique processing index, target/status indexes.
- No alterations to existing Company/CompanyResearch/Lead/LeadAnalysis tables.

## 6. Data preservation analysis

- Additive only: existing 44 companies / 1 research / 1 lead / 1 analysis untouched. No `DELETE/UPDATE` data ops. No existing migration modified (0004 declares deps on applied 0003/companies.0005 only). Rollback would drop new empty tables (no business data at creation).

## 7. Operational considerations

- **Downtime:** None expected for this additive DDL; brief DDL locks on new tables only. Existing endpoints unaffected.
- **Endpoint usability after migration:** `POST /qualify/` becomes usable only after (a) migrations applied **and** (b) a service user + token provisioned. Until then, authenticated calls return 401 (table missing would error if called before migration — do not call before apply).
- **Existing API:** unaffected (TokenAuthentication scoped to qualify action by Phase 5.6.1; no global auth defaults added).
- **Service user:** must be created separately (Django user). Recommend a dedicated non-login/service user (e.g. `svc_qualify_n8n`) with unusable/random password, least privilege.
- **Provision token safely (post-migration, operator action — NOT done here):**
  ```bash
  # creates/prints token once; run in trusted ops session, copy to secret manager, do not commit/log/share
  docker compose exec web python manage.py drf_create_token svc_qualify_n8n
  ```
  Alternatively Django admin/shell `Token.objects.get_or_create(user=...)` capturing output only in secure terminal. Never print/store in repo/.env examples.

## 8. Risks and blockers

- **Blocker for endpoint use (expected, not a migration defect):** tables absent until migration applied; token provisioning still outstanding.
- **Operational:** creating tables while app code already references `rest_framework.authtoken` in INSTALLED_APPS is fine for checks, but production workers should be restarted/redeployed after migration to avoid stale model state.
- **Partial index:** supported on PostgreSQL 16; on SQLite it also works, but production is PostgreSQL. No blocker.
- **Stuck processing:** post-migration operational procedure still manual (Phase 5.6.1 design); not a migration blocker.
- No circular deps, no missing FK targets, no destructive ops found.

## 9. Final verification (read-only, confirmed)

- `python manage.py check` → **PASS** (`System check identified no issues (0 silenced).`)
- `python manage.py makemigrations --check --dry-run` → **PASS** (`No changes detected`)
- `python manage.py migrate --plan` → shows exactly the 5 migrations above (authtoken 0001–0004 + leads 0004). **Plan not executed.**

## Recommendation

**Safe to apply in a separately approved Phase 5.6.3** (`python manage.py migrate` will apply exactly those 5 additive migrations). After apply: verify `showmigrations`, provision service user/token via secure ops procedure, then smoke-test qualify endpoint with mocked/no-cost checks before any real Gemini call.

## Confirmation

- READ-ONLY audit only; only file created: this report.
- No `migrate` / `migrate --fake` run. Plan shown via `--plan` only.
- No migration files created/modified/deleted; no source/tests modified.
- No users/tokens/business records created/updated/deleted.
- **No database schema or records were changed.**
- No Gemini/SerpApi/external calls. No `.env` change. No volume reset. No deps changed.
