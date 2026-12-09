# Phase 5.6.1 — Qualification API Implementation

## Status

Implemented (Phase 5.6.1). **No migrations applied. No real Gemini/API calls made. No n8n workflow built.**

## Endpoint

Authenticated DRF action on existing `LeadViewSet`:

- `POST /api/v1/leads/{lead_id}/qualify/`
- Methods: `POST` only (`GET`/others not allowed)
- Auth (action only): `TokenAuthentication` + `IsAuthenticated`
- Existing read endpoints remain unchanged/unauthenticated as before.

### Request

Headers:
- `Authorization: Token <service-token>` (required)
- `Idempotency-Key: <opaque-key>` (required; `[A-Za-z0-9._:-]`, max 128 chars)
- `Content-Type: application/json`

Body (strict; unknown fields rejected):

```json
{
  "company_research_id": 1
}
```

Rules:
- `company_research_id` is mandatory integer >= 1.
- Explicit CompanyResearch ID only; **no implicit latest-research selection**.
- Lead and CompanyResearch are resolved before pipeline.
- 404 if Lead or CompanyResearch does not exist.
- Identity/eligibility are validated **before** execution claim creation and **before** any Gemini call:
  - CompanyResearch must belong to same company as Lead.
  - CompanyResearch status must be `success`.

## Pipeline integration

The action composes existing logic only (no business-logic duplication):

1. Authenticate/authorize action.
2. Validate request body + `Idempotency-Key`.
3. Resolve Lead + CompanyResearch.
4. Preflight identity/eligibility (no Gemini).
5. Compute stable request fingerprint (`sha256` of canonical JSON `{lead_id, company_research_id}`).
6. Atomically create/resolve execution claim (DB transaction, row lock on same idempotency key).
7. If existing key: replay completed/failed stored result or reject processing/conflicting payload.
8. Block competing active (`processing`) execution for same Lead+CompanyResearch target.
9. Only claim owner calls `run_qualification_pipeline(lead=lead, company_research=research, provider=None)` **outside DB transaction**.
10. Persist sanitized response/status to execution record.
11. Return stable JSON.

No Gemini/provider call happens before claim is secured. No automatic retries.

## Idempotency and duplicate/cost protection

Model: `apps.leads.models.LeadQualificationExecution` (additive migration created, not applied).

Fields (minimal):
- `lead` FK (CASCADE)
- `company_research` FK (PROTECT)
- `idempotency_key` (max 128)
- `request_fingerprint` (sha256 hex)
- `status`: `processing|completed|failed`
- `analysis` FK nullable (SET_NULL)
- `response_payload` JSON (sanitized)
- `http_status`, `error_code`, `error_message`
- timestamps

DB constraints:
- unique `idempotency_key` (`lead_qual_exec_idempotency_key_uniq`)
- conditional unique `(lead, company_research)` where `status='processing'` (`lead_qual_exec_one_processing_per_target`)

Semantics:
- Same key + same payload + completed => returns stored result (`200`) with `"idempotent_replay": true`; **no second Gemini/pipeline call**.
- Same key + same payload + processing => `409 duplicate_processing_execution`; no call.
- Same key + same payload + failed => returns stored failed response; **no silent Gemini retry**.
- Same key + different payload => `409 idempotency_key_conflict`; no call.
- Different key but another `processing` execution exists for same Lead+CompanyResearch => `409 duplicate_processing_execution`; no call.
- New key after completed execution is allowed (intentional rerun) when no competing processing execution exists; this may create a new append-only `LeadAnalysis` and update Lead snapshot by existing pipeline semantics.

Crash behavior:
- If process crashes while `processing`, record remains `processing`; API will reject same-key/active-target duplicates. No automatic stale recovery/retry in this phase (manual operational investigation required).

Concurrency note:
- Protection is enforced by PostgreSQL-compatible DB uniqueness/transactions for claim creation. The Gemini HTTP call is never inside a DB transaction.
- Persistence-stage Lead lock remains in existing pipeline but is **not** relied on for duplicate prevention.
- Real concurrent-worker race safety is strongest on PostgreSQL; SQLite tests validate constraint/error handling but are not proof of production concurrency.

## Response contract

### Success (200)

```json
{
  "status": "completed",
  "lead_id": 1,
  "company_id": 1,
  "company_research_id": 1,
  "analysis_id": 1,
  "scores": {"ai": 75, "deterministic": 6, "final": 75},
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

Idempotent replay adds `"idempotent_replay": true` (same safe payload).

### Error (stable shape)

```json
{
  "status": "failed",
  "error": {"code": "provider_timeout", "message": "Gemini request timed out."},
  "lead_id": 1,
  "company_research_id": 1
}
```

Ineligible research uses `"status": "ineligible"` with same error shape.

No API keys/secrets, no raw provider responses, no full prompts, no raw evidence payloads, no internal stack traces.

## HTTP status mapping

- `200` completed (including completed idempotent replay)
- `400` malformed request / missing or invalid `Idempotency-Key` / invalid body fields
- `401` missing or invalid authentication
- `404` Lead or CompanyResearch not found
- `409` identity mismatch, ineligible research, duplicate processing/active execution, same key with different payload
- `502` invalid provider output / output-semantic-evidence validation failure / provider response issues
- `503` provider config/auth/quota/network unavailable
- `504` provider timeout
- `500` deterministic scoring/persistence/unexpected internal failure

## Authentication / service token provisioning (admin operation)

This phase adds `rest_framework.authtoken` to `INSTALLED_APPS` (no global DRF auth defaults). Token table migrations belong to the `authtoken` app.

After migrations are explicitly applied in a future approved step, an admin can provision a service token:

```bash
docker compose exec web python manage.py drf_create_token <service_username>
```

Or via Django shell/admin user+token creation. Do not hardcode tokens. Do not expose tokens in logs/docs examples.

## n8n HTTP Request node guidance

- Method: `POST`
- URL: `http://<host>/api/v1/leads/{lead_id}/qualify/`
- Headers:
  - `Authorization: Token <service-token>`
  - `Content-Type: application/json`
  - `Idempotency-Key: <deterministic-unique-key>` (e.g. workflow/run/lead/research composite)
- Body: `{"company_research_id": <id>}`
- Timeout: set >= 130s (Gemini provider timeout is 120s by config; E2E observed ~4.3s).
- Retries: disable automatic retries unless using the same Idempotency-Key and handling 409/processing semantics deliberately.
- Branch on `status` and `error.code`; treat `200 + status=completed + analysis_id != null` as success.

## Admin / operational visibility

`LeadQualificationExecution` is registered in Django admin as read-only (no add/change). List shows ID, Lead, CompanyResearch, masked idempotency key, status, analysis, http_status, timestamps. No secrets/prompts/raw provider responses.

## Migration files (created, NOT applied)

- `apps/leads/migrations/0004_leadqualificationexecution.py` (new, additive)
- `rest_framework.authtoken` app migrations exist in dependency (not project files); **not applied**.

## Operational handling of stuck processing executions

- `processing` means claim was created but final result was not stored (timeout/crash/worker death before update).
- Do not auto-rerun with same key. Investigate logs/DB record.
- Manual recovery requires explicit operator decision; this phase does not implement stale-claim recovery.

## Intentionally running a new qualification

- Use a **new Idempotency-Key** for the same Lead+CompanyResearch after a completed run.
- Expect append-only new `LeadAnalysis` and Lead score/reason snapshot update per existing pipeline behavior.
- Do not reuse a failed key to retry Gemini automatically.

## Validation summary

- Focused API tests: `tests/test_leads_qualify_api.py` (mocked, no real external calls).
- Existing qualification/persistence/orchestration tests run.
- Full pytest run.
- `python manage.py check` and `python manage.py makemigrations --check --dry-run`.
