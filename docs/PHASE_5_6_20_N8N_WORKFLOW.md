# Phase 5.6.20 — n8n Workflow: LeadHunter AI — Qualify Lead

## ⚠️ Creation status (explicit)

**The workflow was NOT created in n8n Cloud.** This environment has no access path to
the workspace (`leadhunter-ai.app.n8n.cloud`): no n8n tools/API credentials/CLI available,
and browser login to the workspace cannot be performed from here (credentials must never
be pasted into chat). Instead, a ready-to-import workflow definition was prepared:
**`docs/n8n/leadhunter-qualify.workflow.json`** — import it in the workspace UI
(Workflows → ⋯ → Import from File), then select the existing credential on the HTTP node.

No live API request was sent; no valid-token request; Gemini not invoked.

## Node sequence (as prepared)

1. **Manual Trigger**
2. **Edit Fields** (Set node) — sets `lead_id` and `company_research_id` as **Number**
   fields with example/test values `1` / `1`. ⚠️ These are placeholder test values:
   replace them with the real IDs for actual executions (the live cloud workflow
   uses this node; it was aligned into the prepared JSON in Phase 5.6.22).
3. **Input / Validate** (Code) — requires both IDs to be integers ≥ 1; throws otherwise
   (workflow stops before HTTP). Normalizes to `{lead_id, company_research_id}` numbers.
4. **Generate Idempotency Key** (Code) — once per execution:
   ``idempotency_key = `leadhunter:{lead_id}:{company_research_id}:{$execution.id}` ``
   stored in the item; HTTP retries/replays reuse the item, so the same key is resent.
   A new manual execution gets a new `$execution.id` ⇒ new key.
5. **HTTP Request — Django Qualification API** (configuration below).
6. **Normalize Response** (Code) — defensive parser (handles DRF error items and
   `{body}` wrappers) → `{category, http_status, api_status, analysis_id, scores,
   confidence, manual_review_required, manual_review_reasons, warnings, provider,
   model, prompt_version, duration_ms, idempotent_replay, error_code, error_message}`.
7. **Switch — Result Status** — rules on `category`:
   `completed | invalid_request (400) | auth_error (401) | not_found (404) |
   conflict (409) | provider_error (502/503/504) | server_error (500)`.
8. **Return Result** (Set, pass-through) — single sink for all Switch outputs;
   extend per-branch downstream as desired. (Minimal addition beyond the 6 specified nodes.)

## HTTP Request configuration (prepared)

- Method `POST`; URL expression:
  `=https://<TUNNEL_HOST>/api/v1/leads/{{ $json.lead_id }}/qualify/`
- Authentication: Generic → Header Auth, credential **`Django LeadHunter API`** (by name
  only in the JSON; on import select the existing credential — token never in expressions/JSON).
- Custom header: `Idempotency-Key = {{ $json.idempotency_key }}`.
- Body: JSON `={{ { company_research_id: $json.company_research_id } }}`.
- Options: `timeout 180000`; response format JSON.
- Node settings: `retryOnFail: false`; `continueOnFail: true` (expected HTTP errors flow
  to Normalize/Switch instead of aborting opaquely).
- No automatic retries anywhere; 409-processing replay must reuse the same persisted key.

## Mocked test results (local logic simulation — NOT n8n execution, NOT live API)

The Code-node logic (validation, key generation, normalization/routing) was executed locally
against mocked inputs/responses:

- Input validation: **PASS** — 2 valid pairs accepted; 5 invalid (0, negative, string, None) rejected.
- Idempotency key: **PASS** — same execution ⇒ identical key `leadhunter:1:1:exec-123`;
  new execution ⇒ different key.
- Normalize/routing matrix: **PASS (11 cases)** — 200 completed (+replay flag),
  400 invalid_request, 401 auth_error, 404 not_found, 409 ×2 conflict
  (`duplicate_processing_execution`, `ineligible_research_status`),
  502/503/504 provider_error, 500 server_error — categories and error codes preserved.
- Workflow JSON checks: **PASS** — valid JSON, 7 nodes, `retryOnFail=false`,
  timeout 180000, credential referenced by name only.

These verify the *logic*, not n8n Cloud runtime behavior (expression evaluation,
credential binding, continue-on-fail output shape) — **NOT VERIFIED in n8n** until import+test there.
No live API/Gemini test was performed (by design).

## Updating the Quick Tunnel URL

The host `<TUNNEL_HOST>` is a placeholder: replace it with the currently active tunnel hostname before execution (temporary Quick Tunnel hosts change on restart and must not be committed as permanent URLs).
To update: edit the HTTP node's URL (or the JSON before re-import) with the new
`https://<new-host>/api/v1/leads/...`. No Django change needed (Gateway sends upstream
`Host: 127.0.0.1` — Phase 5.6.18). For a stable named tunnel + domain, set the URL once permanently.

## Remaining limitations / next steps

1. Import `docs/n8n/leadhunter-qualify.workflow.json` in the workspace; bind the
   `Django LeadHunter API` credential on the HTTP node (import cannot bind credential IDs).
2. Run mocked tests inside n8n (dummy IDs against... only with a mock/stub endpoint or
   unauthenticated probes) — do **not** use a valid-token live request until separately approved.
3. Expression syntax (`$execution.id`, header/body expressions) verified only by inspection —
   confirm on first test execution in the workspace UI.
4. Quick Tunnel process must keep running on this host; URL changes require URL update above.

## Confirmation

No Django/DB/`.env`/user/token changes, no Gemini/SerpApi/live API calls, no new tunnels,
no credentials exposed (credential referenced by name only), no commit/push.
Changed files: `docs/n8n/leadhunter-qualify.workflow.json`, this doc.
