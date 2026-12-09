# Phase 5.6.0 — Qualification API Design Audit

## Status

READ-ONLY audit. No implementation performed.

This document inspects the existing Django/DRF codebase and proposes a safe API design for exposing the existing qualification pipeline (`run_qualification_pipeline`) for future n8n HTTP Request usage. No source code, tests, migrations, settings, `.env`, or database records were changed.

## 1. Existing API architecture summary

### Confirmed facts (code)

- **Framework/config**: Django 5.2 + DRF (`config/settings/base.py`), PostgreSQL, Docker Compose.
- **DRF settings** (`config/settings/base.py`): only renderer/parser/pagination configured:
  - `DEFAULT_RENDERER_CLASSES = JSONRenderer`
  - `DEFAULT_PARSER_CLASSES = JSONParser`
  - `DEFAULT_PAGINATION_CLASS = PageNumberPagination`
  - `PAGE_SIZE = 20`
  - No `DEFAULT_AUTHENTICATION_CLASSES`, no `DEFAULT_PERMISSION_CLASSES`, no custom `EXCEPTION_HANDLER`.
- **URL routing** (`config/urls.py`):
  - `admin/`
  - `api/v1/health/` -> `HealthCheckView` (APIView)
  - `api/v1/companies/` -> `apps.companies.urls` (router + nested research history path)
  - `api/v1/leads/` -> `apps.leads.urls` (router)
  - `api/v1/automation/` -> `apps.automation.urls` (router)
  - `api/v1/research/` -> `CompanyResearchViewSet` registered on root router (`basename=company-research`)
- **Existing endpoints/resources**:
  - Companies: read-only `CompanyViewSet` (`list`, `retrieve`) via `DefaultRouter` (`/api/v1/companies/`, `/api/v1/companies/{id}/`).
  - Nested company research history: read-only list (`GET /api/v1/companies/{company_id}/research/`).
  - Company research: read-only `CompanyResearchViewSet` (`list`, `retrieve`) (`/api/v1/research/`, `/api/v1/research/{id}/`).
  - Leads: read-only `LeadViewSet` (`list`, `retrieve`) (`/api/v1/leads/`, `/api/v1/leads/{id}/`).
  - Automation runs: read-only `AutomationRunViewSet` (`list`, `retrieve`) (`/api/v1/automation/runs/...`).
  - Health: `GET /api/v1/health/` returns `{"status":"ok"}`.
- **Implementation style**:
  - Read resources use `ModelViewSet`-style composition as `mixins.ListModelMixin + mixins.RetrieveModelMixin + GenericViewSet`.
  - Health uses `APIView`.
  - Serializers are explicit `ModelSerializer`s with `read_only_fields = fields`.
  - Views use simple query-param filters (`status`, `company`, `domain`, etc.); invalid `min_score` is silently ignored.
  - No custom DRF exception handler; DRF default error payloads apply.
- **Auth/permissions (current)**:
  - No global auth/permission defaults.
  - `HealthCheckView` explicitly sets `authentication_classes = []`, `permission_classes = []`.
  - Other viewsets do not declare auth/permissions; with DRF defaults this means they are effectively unauthenticated/AllowAny unless global settings change.
- **Existing API test patterns** (`tests/test_models_api.py`): pytest + `@pytest.mark.django_db` + `rest_framework.test.APIClient`, assert HTTP status codes and JSON payload shape/field exposure.
- **Qualification pipeline (current, confirmed)**:
  - `run_qualification_pipeline(lead, company_research, provider=None)` composes preflight identity/eligibility (`CompanyResearch.status == success` only), calls `run_gemini_qualification()` once, then `persist_qualification_analysis()`; returns `QualificationPipelineResult` (status `completed|ineligible|failed`, failure category, safe error message, IDs/scores/metadata/duration).
  - Pipeline does not select latest research; it requires explicit objects.
  - Persistence is atomic, locks Lead row (`select_for_update`), appends `LeadAnalysis`, updates only `Lead.score` and `Lead.qualification_reason`.
  - No API endpoint currently triggers qualification.

### Constraints relevant to API design

- Each real request may trigger a paid Gemini call (external side effect, cost).
- No idempotency key model/field/endpoint exists.
- No execution-lock mechanism exists; DB lock in persistence only protects persistence, not duplicate provider calls.
- Existing response conventions are DRF-default JSON; there is no project-wide envelope.
- Existing read endpoints expose `LeadAnalysis.evidence`/`opportunities` (current behavior) — the new qualification trigger response should still avoid returning full raw evidence/prompts/provider payloads.

## 2. Recommended endpoint and implementation approach

### Recommended endpoint

`POST /api/v1/leads/{lead_id}/qualify/`

Request body (JSON):

```json
{
  "company_research_id": 1
}
```

Optional header (recommended for MVP contract, enforcement design in section 6):

```http
Idempotency-Key: <opaque-client-generated-key>
```

### Recommended implementation approach (MVP)

**Recommendation: custom action on existing `LeadViewSet`** (DRF `@action(detail=True, methods=["post"], url_path="qualify")`).

Why this fits best:
- Matches existing project conventions: resource endpoints are implemented as DRF viewsets/router routes (`leads`, `companies`, `research`, `automation runs`).
- The operation is lead-scoped and naturally addressed by existing lead detail URL (`/api/v1/leads/{id}/...`).
- Reuses existing router/URL mounting (`apps/leads/urls.py` already registers `LeadViewSet` at `""` under `/api/v1/leads/`).
- Keeps qualification trigger close to Lead resource without introducing a new URL module pattern.
- Allows dedicated request/response serializers and explicit permission/auth classes on the action.

Why not the alternatives for MVP:
- **Dedicated APIView**: viable, but adds separate URL wiring/style divergence; less consistent with existing resource routing.
- **New standalone viewset/resource (`/api/v1/qualification-runs/`)**: cleaner for long-term execution tracking, but requires new model/serializer/routes and broader design than needed for Phase 5.6.1. Good future evolution path if idempotency/execution audit becomes first-class.
- **Function-based view**: not used in codebase; poorer fit.

### Proposed location (for Phase 5.6.1 implementation)

- View action: `apps/leads/views.py` (`LeadViewSet.qualify`)
- Request/response serializers: `apps/leads/serializers.py` (e.g. `LeadQualifyRequestSerializer`, `LeadQualifyResponseSerializer`) or a small `apps/leads/api.py`/service-adapter module if serializers become crowded.
- URL: no manual URL change expected; router should expose action automatically.
- API tests: `tests/test_leads_qualify_api.py` (new), following `test_models_api.py` style.

## 3. Request schema

### Proposed request (JSON)

```json
{
  "company_research_id": 123
}
```

Rules:
- `company_research_id` is **required**.
- Must be a positive integer.
- No other fields accepted for MVP (`company_id`, `lead_id` in body, `force`, `latest=true`, raw research payload, provider/model overrides must be rejected/ignored by strict validation; prefer reject).
- No implicit "latest research" selection.
- Server resolves Lead by URL path `{lead_id}` only.

### Optional transport field (recommended)

- Header: `Idempotency-Key` (string, opaque, client-generated, max length bounded e.g. 128).
- For n8n, this should be a deterministic workflow execution key (see section 9).

### Proposed request serializer (design)

`LeadQualifyRequestSerializer`:
- `company_research_id = IntegerField(required=True, min_value=1, strict type)`

Validation performed in serializer/view before pipeline call:
- parse/validate integer.
- reject missing/null/empty/non-integer.

## 4. Request validation rules

### Confirmed existing behavior

- `run_qualification_pipeline()` validates types/IDs/identity and rejects non-`success` research before Gemini.
- It does not accept raw IDs; it expects `Lead` and `CompanyResearch` objects.
- It does not enforce idempotency.

### Proposed API validation order (before calling Gemini)

1. **Authentication/permission** (section 5).
2. **Request body schema**: `company_research_id` present, integer, `>=1`; no unknown fields (recommended strictness).
3. **Lead existence**: resolve `Lead` by `{lead_id}` from URL. Missing -> 404.
4. **CompanyResearch existence**: resolve `CompanyResearch` by `company_research_id`. Missing -> 404 (or 400; prefer 404 for missing resource, see section 7).
5. **Identity match**: `company_research.company_id == lead.company_id`. Mismatch -> 409/400 (recommend 409 conflict/domain mismatch) and **no Gemini call**.
6. **Eligibility**: `company_research.status == CompanyResearch.Status.SUCCESS`. Not success -> 422/409 (recommend 422 with explicit ineligible code) and **no Gemini call**.
7. **Idempotency key validation** (if adopted): required/optional by policy; validate format/length.
8. **Duplicate/idempotency check** (section 6) before provider call.
9. Only then call `run_qualification_pipeline(lead=lead, company_research=company_research, provider=None)`.

### Rules to enforce explicitly

- `company_research_id` is mandatory.
- Never select latest CompanyResearch.
- Never infer company from research when lead mismatches.
- Never call Gemini when request validation fails.
- Never call Gemini when research is ineligible.
- Never expose whether API key exists except maybe admin diagnostics (not needed; avoid).

### Edge cases

- Lead exists but has no successful research: valid request only if caller passes a specific `company_research_id` that is success and belongs to same company.
- Research belongs to another company: reject.
- Research status `failed/blocked/unsupported`: reject as ineligible.
- Duplicate POST with same payload: may trigger duplicate Gemini calls unless idempotency/lock is implemented.

## 5. Authentication recommendation

### Confirmed facts

- No DRF auth/permission defaults are configured.
- Existing endpoints are effectively open in current settings (except no special protection declared). Health is explicitly public.
- Project has no token/API-key auth mechanism in code.

### Recommendation (MVP)

**Do not expose qualification endpoint publicly.** Require authentication.

Preferred MVP path, in order:

1. **Use DRF built-in token auth (`rest_framework.authtoken`) + `IsAuthenticated` on the qualification action/endpoint** if acceptable for this project.
   - Simple for n8n HTTP Request node (`Authorization: Token <token>`).
   - Fits Django/DRF stdlib ecosystem; no custom crypto/auth protocol.
   - Requires small settings/app/migration addition (authtoken app) — implementation phase, not this audit.

2. **If token auth is not wanted, use a dedicated static service API key** read from env (e.g. `N8N_QUALIFICATION_API_KEY`) checked by a small custom DRF permission/auth class.
   - Simpler operationally for single n8n integration.
   - Must compare in constant time, never log key, keep only in env.
   - Still requires code/config change.

3. **Do not rely on browser session auth for n8n**.

### What not to do

- Do not leave endpoint unauthenticated.
- Do not pass Gemini keys to n8n.
- Do not add complex OAuth/JWT/multi-tenant auth without a real requirement.
- Do not reuse Django admin session as the n8n mechanism.

### Open decision

- Project currently has no auth model for API clients. Phase 5.6.1 must include an explicit auth decision before exposing the endpoint.

## 6. Duplicate execution/idempotency recommendation

### Confirmed facts

- `run_qualification_pipeline()` has no idempotency check.
- `persist_qualification_analysis()` locks Lead with `select_for_update()` inside transaction, but this happens **after** Gemini qualification returns (persistence stage only).
- `LeadAnalysis` is append-only; no uniqueness constraint on `(lead, company_research)` or idempotency key.
- Repeated runs can create multiple analyses and overwrite Lead snapshot by last successful commit.
- Existing AGER E2E showed an operational duplicate Gemini execution was possible (manual/script error) while DB ended with one committed analysis; this is exactly the risk to control.

### Risk

A naive endpoint can cause duplicate paid Gemini calls by:
- n8n retry on timeout/network failure
- user/operator manual retry
- double-click/duplicate workflow execution
- concurrent requests

### Recommendation (simplest reliable MVP)

**MVP recommendation: require a client-supplied `Idempotency-Key` and persist an execution claim record before calling Gemini.**

Minimal reliable design:
- New small DB table (Phase 5.6.1/5.6.2): `QualificationExecution` / `QualificationIdempotency` (name TBD).
- Unique constraint: `unique(idempotency_key)` (global) or `unique(lead_id, company_research_id, idempotency_key)`; prefer global unique key for simplicity.
- Store: idempotency key, lead_id, company_research_id, status (`pending|completed|failed`), analysis_id nullable, request_hash (hash of normalized request), result payload snapshot (safe JSON), error category/message, timestamps.
- Flow:
  1. Validate request.
  2. Insert claim row with `pending` status in transaction (or `get_or_create` with uniqueness).
  3. If row exists and same request hash -> return stored result/202 pending status (no Gemini call).
  4. If row exists and different request hash -> 409 conflict.
  5. Only owner of newly created `pending` claim calls Gemini/pipeline.
  6. Update claim row with final safe result.

Why this is the simplest reliable MVP:
- Protects against **sequential retries** and **concurrent requests** (DB uniqueness/transaction claim).
- Prevents duplicate Gemini calls before they happen.
- Gives stable response for n8n retries.

### What is NOT sufficient alone

- Checking `LeadAnalysis` count/history alone: not sufficient (race window before persistence; also reruns may be legitimate in future; cannot map to request retry).
- `select_for_update()` on Lead in persistence: protects DB snapshot/transaction only, not Gemini calls.
- In-memory cache: not reliable across workers/processes/restarts.

### Fallback (if no migration allowed in 5.6.1)

If product refuses any new table in immediate phase, the only safe behavior is:
- do **not** expose a public auto-retry-prone endpoint yet; or
- expose it only for manually controlled internal use and document duplicate-call risk clearly.

This should be called out as a blocking product/architecture decision because the endpoint triggers paid external side effects.

### Concurrent request policy

- Concurrent same-key same-payload: one wins, others return existing pending/completed result; no second Gemini call.
- Concurrent different-key same lead/research: MVP should either reject with 409 when a pending execution exists for same `(lead, company_research)` or allow only if business explicitly accepts paid reruns. Recommended MVP: reject pending duplicate target to avoid cost.
- Sequential rerun with new key after completed run: product decision. Default recommendation: reject if same lead+research already has successful analysis unless explicit `force` is later introduced; but this requires clear policy. For now, safest is "idempotency key required; same key replay returns same result; different key is a new request" only after explicit approval.

## 7. Response schemas and HTTP status mapping

### Proposed success response (200)

Returned when pipeline completes and persistence succeeded (`status=completed`).

```json
{
  "status": "completed",
  "lead_id": 1,
  "company_id": 1,
  "company_research_id": 1,
  "analysis_id": 1,
  "ai_score": 75,
  "deterministic_score": 6,
  "final_score": 75,
  "confidence": "0.850",
  "manual_review_required": false,
  "manual_review_reasons": [],
  "warnings": [],
  "provider": "gemini",
  "model": "gemini-3.5-flash-lite",
  "prompt_version": "qualification-gemini-v1",
  "duration_ms": 4308
}
```

Notes:
- `confidence` as string to preserve decimal precision (or number if project standardizes; prefer string/Decimal-safe serialization).
- No `evidence`, no prompts, no raw provider response.

### Proposed ineligible response (422)

Pipeline/validation rejects before Gemini (`status=ineligible`).

```json
{
  "status": "ineligible",
  "failure_category": "ineligible_research_status",
  "error_message": "CompanyResearch status 'failed' is not eligible for qualification.",
  "lead_id": 1,
  "company_id": 1,
  "company_research_id": 2,
  "analysis_id": null
}
```

### Proposed invalid request / identity mismatch (400 or 409)

Examples:
- missing `company_research_id`
- invalid type
- company mismatch

```json
{
  "status": "failed",
  "failure_category": "invalid_input",
  "error_message": "company_research.company_id does not match lead.company_id.",
  "lead_id": 1,
  "company_id": 1,
  "company_research_id": 2,
  "analysis_id": null
}
```

### Proposed missing resource (404)

DRF default or explicit:

```json
{
  "detail": "Not found."
}
```

(or equivalent for missing company research; keep consistent with DRF defaults).

### Proposed provider/config/upstream failures

Map to `status=failed` with safe fields; choose HTTP status by category.

Example:

```json
{
  "status": "failed",
  "failure_category": "provider_timeout",
  "error_message": "Gemini request timed out.",
  "lead_id": 1,
  "company_id": 1,
  "company_research_id": 1,
  "analysis_id": null,
  "ai_score": null,
  "deterministic_score": null,
  "final_score": null,
  "manual_review_required": null,
  "manual_review_reasons": [],
  "warnings": [],
  "provider": null,
  "model": "gemini-3.5-flash-lite",
  "prompt_version": null,
  "duration_ms": 120045
}
```

### Proposed duplicate/idempotent replay (200 or 409/202)

Depends on idempotency design:
- Same key + same payload + already completed: 200 with stored safe result.
- Same key + same payload + pending: 202 or 409 with "in progress" (recommend 409/423-like semantics via 409 for simplicity, or 202; must be documented for n8n).
- Same key + different payload: 409 conflict.

### HTTP status mapping recommendation

| Case | Recommended HTTP status | Response status/category |
|---|---:|---|
| Successful qualification + persistence | 200 | `status=completed` |
| Ineligible research (not `success`) | 422 | `status=ineligible`, `failure_category=ineligible_research_status` |
| Malformed JSON/body/type | 400 | DRF parse/validation error or `invalid_input` |
| Missing `company_research_id` | 400 | validation error |
| Lead not found | 404 | DRF not found |
| CompanyResearch not found | 404 | not found |
| Lead/Research company mismatch | 409 | `failed`/`identity_mismatch` (or `invalid_input`) |
| Provider config error | 503 or 500 (prefer 503 for missing config/integration unavailable) | `provider_config` |
| Provider auth error | 502/503 (avoid 401 to not confuse client auth) | `provider_auth` |
| Provider quota/rate limit | 429 or 503 | `provider_quota` |
| Provider timeout | 504 | `provider_timeout` |
| Provider network/upstream unavailable | 502/503 | `provider_network` |
| Provider invalid response | 502 | `provider_response` |
| Output schema/semantic/evidence validation failure | 502 or 422-internal (prefer 502 "bad upstream result") | `output_validation` / `semantic_validation` / `evidence_validation` |
| Deterministic scoring failure | 500 | `deterministic_scoring` |
| Persistence failure after successful qualification | 500 | `persistence` (must indicate not persisted; no analysis_id) |
| Duplicate same idempotency key + same payload (completed) | 200 | stored completed result |
| Duplicate same key + different payload | 409 | `idempotency_conflict` |
| Duplicate request while pending (same target/key) | 409 or 202 | `duplicate_in_progress` |
| Unexpected internal error | 500 | `unexpected` |

### Mapping note

The pipeline currently returns `QualificationPipelineResult` with `status=completed|ineligible|failed` and does not throw for most handled cases. The API layer should map result status/failure_category to HTTP status codes; it should not leak raw exceptions.

## 8. API test plan

All tests must mock provider/pipeline and make no real Gemini/SerpApi/website-research/external HTTP calls.

### Suggested test module

`tests/test_leads_qualify_api.py`

### Cases

1. **Auth required (when auth is added)**
   - unauthenticated POST -> 401/403.
   - wrong token/API key -> 401/403.

2. **Successful qualification (mocked)**
   - mock `run_qualification_pipeline` (or mock provider + real pipeline for integration-style unit test) to return completed result.
   - POST valid body to `/api/v1/leads/{id}/qualify/`.
   - assert 200, JSON contains expected safe fields, no evidence/prompt/api key.

3. **Missing `company_research_id`**
   - POST `{}` -> 400; pipeline not called.

4. **Invalid `company_research_id` type/value**
   - string/null/0/negative -> 400.

5. **Nonexistent Lead**
   - POST to unknown lead id -> 404.

6. **Nonexistent CompanyResearch**
   - body references missing research -> 404; pipeline not called.

7. **Company identity mismatch**
   - research belongs to different company -> 409/400; pipeline not called.

8. **Research status not success**
   - `failed`/`blocked`/`unsupported` -> 422 (or mapped result) ; Gemini/pipeline call either not made by API precheck or made and returns ineligible (prefer API precheck before call; assert no provider call).

9. **Provider config/auth/quota/timeout/network/response failures (mocked)**
   - pipeline returns failed result categories -> correct HTTP mapping and safe body.

10. **Output validation / semantic validation failure (mocked)**
    - pipeline failed result with validation category -> 502 (or chosen code), no analysis_id.

11. **Persistence failure after successful qualification (mocked)**
    - pipeline failed result `failure_category=persistence`, `analysis_id=None`, AI metadata present -> 500 and body must not claim success/persisted.

12. **Duplicate idempotency key, same payload** (if idempotency implemented)
    - first call triggers one pipeline execution.
    - second call returns stored result, zero additional pipeline calls.

13. **Same idempotency key, different payload**
    - second call -> 409; no pipeline call.

14. **Concurrent duplicate requests** (if implemented)
    - simulate race (transactional test or threading with DB constraints mocked carefully) -> only one Gemini/pipeline execution; other gets pending/conflict/replayed result.

15. **No implicit latest research**
    - lead has multiple researches; request without/with different id should only use explicit id.

16. **No side effects on invalid requests**
    - assert no Lead/LeadAnalysis changes; no pipeline call.

## 9. n8n integration considerations

### Confirmed/required for n8n HTTP Request node

- Use explicit URL: `POST /api/v1/leads/{lead_id}/qualify/`.
- Use explicit JSON body: `{"company_research_id": <id>}`.
- Use header auth (`Authorization: Token ...` or `X-API-Key: ...`), not cookies/session.
- Expect stable JSON fields and machine-readable `status`/`failure_category`.
- Configure n8n timeout above expected Gemini latency (observed ~4.3s in successful E2E; provider timeout configured 120s). Recommend n8n timeout >= 130s and clear retry policy.
- Disable automatic n8n retries unless idempotency is implemented; otherwise duplicate paid Gemini calls are likely.

### Recommended n8n request contract

```http
POST /api/v1/leads/1/qualify/
Authorization: Token <service-token>
Content-Type: application/json
Idempotency-Key: n8n:${workflowId}:${executionId}:lead:1:research:1

{
  "company_research_id": 1
}
```

### Operational guidance

- n8n should select `company_research_id` explicitly (e.g. latest `success` research from a prior API query) and pass it; the endpoint must not guess.
- n8n should branch on HTTP status and `status/failure_category`.
- Treat `completed` + `analysis_id != null` as success.
- Treat `ineligible` as business-rule stop/no-op.
- Treat 429/5xx/timeout as retryable only with idempotency key.

## 10. Risks and unresolved decisions

### Risks

- **Paid duplicate Gemini calls**: highest risk. No idempotency/claim exists now.
- **Current API is effectively unauthenticated** by default config; qualification endpoint would be dangerous if added without auth.
- **Long-running synchronous request**: Gemini call can take seconds to >120s timeout; n8n/HTTP clients may time out and retry.
- **Persistence failure after paid qualification**: DB stays clean but Gemini cost already spent; API must report clearly.
- **Concurrent/rerun semantics**: append-only analyses and Lead snapshot last-write-wins.
- **Exposure of sensitive internals**: must not return evidence/prompt/raw errors.
- **Existing read serializers expose evidence/opportunities** on lead detail; this is existing behavior but worth noting for data minimization.

### Unresolved decisions (need product/architecture approval)

1. **Authentication mechanism** for n8n (DRF token vs dedicated API key vs other). No existing API auth standard.
2. **Idempotency persistence**: add `QualificationExecution`/idempotency table now (recommended) or accept duplicate-risk constraint.
3. **Duplicate policy** when same lead+research already has analysis: allow rerun with new key or reject as already qualified.
4. **HTTP status convention** for domain failures (`422` vs `200` with failed status vs `409/502/503` mapping).
5. **Sync vs async**: synchronous endpoint is simplest but has timeout/retry risk; async job would require task queue/status polling (not in scope now).
6. **Whether to expose confidence/warnings/manual_review_reasons in trigger response** (safe metadata) — recommended yes.
7. **Rate limiting/throttling** for endpoint (DRF throttle classes) — not configured currently.

## 11. Proposed implementation steps for Phase 5.6.1

1. **Approve auth + idempotency decisions** (blocking for safe production use).
2. **Add request serializer** (`company_research_id` required int) with strict validation.
3. **Add `LeadViewSet` action** `POST qualify` (`detail=True`) or equivalent approved structure.
4. **Enforce auth/permission** on action (and decide whether to harden existing API globally).
5. **Resolve Lead/CompanyResearch explicitly**; reject missing/mismatch/ineligible before pipeline.
6. **Integrate idempotency claim/check** before Gemini call (if approved; includes migration/model).
7. **Call `run_qualification_pipeline()`** with explicit objects; do not pass provider overrides from client.
8. **Map `QualificationPipelineResult` to stable JSON + HTTP status**; include safe fields only.
9. **Add API tests** (mocked pipeline/provider) for success/validation/auth/errors/idempotency.
10. **Document endpoint for n8n** (request/response/errors/timeouts/retry rules).
11. **Run validation**: focused API tests, existing qualification tests, full pytest, `manage.py check`, `makemigrations --check --dry-run`.

### Out of scope for 5.6.1 unless explicitly approved

- n8n workflows/webhooks
- async jobs/Celery/Redis
- public unauthenticated access
- provider/model override by API caller
- bulk qualification
- changing qualification scoring/contract behavior

## Confirmation

- Read-only audit only.
- No Python source files modified.
- No tests modified.
- No migrations created or modified.
- No database schema/records changed.
- No qualification pipeline execution.
- No Gemini/SerpApi/external API calls.
- No `.env` or settings modified.
- No Docker volumes reset.
- No dependencies installed/upgraded.
