# Phase 5.6.19 — n8n Integration Design Audit

## Status

READ-ONLY design audit. No API requests made, no n8n workspace/workflow/credential
accessed or modified, no token displayed/requested. Contract below is **verified from
source** (`apps/leads/views.py`, `apps/leads/serializers.py`); workflow configuration is **proposed**.

## Verified Django API contract (source of truth: code)

Endpoint: `POST /api/v1/leads/{lead_id}/qualify/`
(`LeadViewSet.qualify`, `TokenAuthentication` + `IsAuthenticated` on the action only;
Gateway allows only this POST path — Phase 5.6.10/5.6.18, via Quick Tunnel origin
`http://localhost:8080` → Nginx → Django/Gunicorn).

Request:
- Header `Authorization: Token <token>` (n8n Header Auth credential; never hardcode).
- Header `Idempotency-Key` **required**, pattern `^[A-Za-z0-9._:-]{1,128}$`
  (missing → 400 `missing_idempotency_key`; invalid → 400 `invalid_idempotency_key`).
- JSON body strictly `{"company_research_id": <int >= 1>}`
  (`LeadQualificationRequestSerializer`; missing/wrong type → 400; unknown fields → 400).
- Lead resolved by URL `{lead_id}` (missing → 404); research by body id (missing → 404).
- Preflight before any Gemini call / execution claim:
  company mismatch → 409 `identity_mismatch`;
  research not `success` → 409 `ineligible_research_status`.
- No implicit latest-research selection.

Success response (200, `status="completed"`):
```json
{
  "status": "completed",
  "lead_id": 1, "company_id": 1, "company_research_id": 1,
  "analysis_id": 1,
  "scores": {"ai": 75, "deterministic": 6, "final": 75},
  "confidence": "0.850",
  "manual_review_required": false,
  "manual_review_reasons": [],
  "warnings": [],
  "provider": "gemini", "model": "gemini-3.5-flash-lite",
  "prompt_version": "qualification-gemini-v1",
  "duration_ms": 4308
}
```
(`confidence` is a string like `"0.850"` or `null`.)

Error response shape (all handled errors):
```json
{"status": "failed|ineligible",
 "error": {"code": "<failure_category>", "message": "<safe message>"},
 "lead_id": 1, "company_research_id": 1}
```
(+ safe extras such as `duration_ms`, provider metadata on failed pipeline results.)

HTTP status mapping (verified `_status_for_pipeline_result` + preflight):
- 200 completed (incl. completed idempotent replay, adds `"idempotent_replay": true`)
- 400 invalid body / missing-invalid Idempotency-Key / `invalid_input|identity_mismatch|qualification_input` categories
- 401 unauthenticated, 404 missing lead/research
- 409 identity mismatch, ineligible research, `idempotency_key_conflict` (same key, different payload),
      `duplicate_processing_execution` (same key still processing, or another key processing same lead+research)
- 502 `provider_response|output_validation|semantic_validation|evidence_validation`
- 503 `provider_config|provider_auth|provider_quota|provider_network`
- 504 `provider_timeout`
- 500 `deterministic_scoring|persistence|unexpected`

Idempotency/persistence semantics (verified):
- Execution claim is persisted **before** the Gemini call; same key + same payload
  (fingerprint of lead+research) replays the stored response — completed → 200,
  failed → stored HTTP status, both with `idempotent_replay: true` — **without a second pipeline/Gemini call**.
- Same key + different payload → 409, no call. Processing → 409, no call.
- Failed execution replay does **not** silently re-run Gemini.
- A deliberate new run requires a **new key** (new append-only LeadAnalysis; allowed when nothing is processing).

## Proposed n8n workflow (minimal node sequence)

```
Manual Trigger (input: lead_id, company_research_id[, idempotency_key?])
  -> Validate & Set (Code/Set node)
       - assert both IDs are positive integers; stop with visible error otherwise
       - idempotency_key = input key if supplied
                           else `leadhunter:{lead_id}:{company_research_id}:{$execution.id}`
         (generated ONCE here and stored in the item; HTTP retries reuse the item field)
  -> HTTP Request: Qualify Lead
  -> Normalize (Code/Set node): flatten to {ok, status, analysis_id, scores, ...} /
                                  {ok:false, http_status, error_code, error_message}
  -> Switch on result class (completed / replay / 409-processing / other error)
  -> Return/Persist Result (respond to webhook or log/store node as chosen by operator)
```

### HTTP Request node — exact proposed configuration

| Setting | Value |
|---|---|
| Method | `POST` |
| URL (expression) | `https://california-rebate-real-kits.trycloudflare.com/api/v1/leads/{{$json.lead_id}}/qualify/` ⚠️ temporary host — update when tunnel hostname changes; prefer n8n variable/env for base URL |
| Authentication | Generic Credential Type → **Header Auth**, credential **`Django LeadHunter API`** (existing; workspace `leadhunter-ai.app.n8n.cloud`) |
| Send Body | JSON, expression `={{ { "company_research_id": $json.company_research_id } }}` |
| Headers (custom) | `Idempotency-Key: ={{$json.idempotency_key}}` |
| Timeout | 180000 ms (180s; above Gateway/Gemini 150s/120s timeouts so the API's own error surfaces first) |
| Retry on fail | **OFF** (see §Idempotency) |
| On Error | Continue / Always Output Data, so the Switch can branch on HTTP status + body instead of failing the execution opaquely |

(Expression syntax above is the standard n8n form; verify exact field names in the
workspace UI at build time — UI was not accessed in this audit.)

## Idempotency strategy for n8n

- Generate the key **once, upstream** of the HTTP node (Set/Code node) and carry it in the item.
  n8n HTTP-node retries / execution resume reuse the same item ⇒ same key. Never regenerate per attempt.
- Same logical request retried (network blip, manual re-run of failed node) ⇒ reuse key ⇒
  server replays stored result, no second Gemini call.
- Deliberate new qualification ⇒ new workflow execution (new `$execution.id`-derived key)
  or caller-supplied fresh key. Document this in the workflow description.
- **Do not enable automatic retries** on the HTTP node; on transient errors (503/504/timeout)
  re-run the same execution/item with the same key instead.
- 409 handling:
  - `duplicate_processing_execution` → another execution is running for this key/target:
    wait, then replay with the **same** key to fetch the stored result; never mint a new key to "force" it.
  - `idempotency_key_conflict` → key reused with different payload: operator error; stop and fix inputs.
  - Failed replay (stored 4xx/5xx + `idempotent_replay:true`) → terminal for that key;
    deliberate retry needs a new key (new execution).

## Error handling (proposed branching)

- `200 + status=completed` → success path (optionally flag `idempotent_replay`).
- `401` → credential problem: alert operator, do not retry (check Header Auth credential).
- `404` → bad lead/research id: data error, no retry.
- `409` → as above (processing/conflict/ineligible/mismatch via `error.code`).
- `502/503/504/500` → provider/persistence failure: surface `error.code`/`error.message`
  (already sanitized by Django); retry only by replaying same key after cause is addressed.

## Testing plan (mocked; future implementation phase)

1. Native n8n test with HTTP node pointed at a mock (Code/Webhook returning canned
   200/401/404/409/502/503/504/500 bodies per contract) — verify Normalize/Switch branching.
2. Idempotency-in-n8n test: force HTTP node retry/re-run with same item ⇒ assert key header unchanged.
3. Negative local probe via tunnel **without valid token** (401) — only in an approved test phase;
   no valid-token/real Gemini request until explicitly approved.
4. After adding a named/stable tunnel hostname: update base URL variable once; re-run matrix.

## Risks and blockers

- **Temporary Quick Tunnel host** (`california-rebate-real-kits.trycloudflare.com`):
  random host changes on every restart; cloudflared process must keep running on this host.
  Workflow URL must be treated as configuration, not hardcoded knowledge.
- **NOT VERIFIED here:** exact n8n expression/credential field behavior in the user's
  Cloud workspace (UI not accessed, per restrictions) — confirm at build time.
- Long synchronous request: Gemini up to 120s; n8n timeout must exceed Gateway 150s.
- Server-side failures after successful Gemini (persistence) return 500 with no analysis;
  replay returns the same stored failure — operators must not expect auto-recovery.

## Confirmation

Read-only audit: no API requests sent, Gemini/SerpApi not invoked, n8n workspace/credentials
untouched, no code/env/DB/token changes, no commit/push. Only this document created.
