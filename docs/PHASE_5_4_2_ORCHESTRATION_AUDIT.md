# Phase 5.4.2 — Qualification Orchestration Integration Audit

## Status

READ-ONLY audit/design. No implementation performed.

This report inspects the current LeadHunter AI qualification code and proposes a controlled orchestration design for a future Phase 5.4.3 implementation. It does **not** change source code, tests, models, serializers, admin, migrations, environment settings, or database records.

## 1. Current architecture and actual call graph

### Components inspected

- `integrations/qualification/service.py`
- `integrations/qualification/providers/gemini.py`
- `integrations/qualification/persistence.py`
- `integrations/qualification/scoring.py`
- `integrations/qualification/validators.py`
- `integrations/qualification/evidence.py`
- `integrations/qualification/schemas.py`
- `integrations/qualification/gemini_schema.py`
- `integrations/qualification/reporting.py`
- `integrations/qualification/exceptions.py`
- `integrations/research/service.py`
- `integrations/research/persistence.py`
- `integrations/research/schemas.py`
- `apps/companies/models.py` (`Company`, `CompanySource`, `CompanyResearch`)
- `apps/leads/models.py` (`Lead`, `LeadAnalysis`)
- `apps/leads/serializers.py`, `apps/leads/admin.py`
- `apps/automation/models.py` (`AutomationRun`)
- `docs/AI_QUALIFICATION_CONTRACT.md`
- Tests: `tests/test_qualification_service.py`, `tests/test_gemini_provider.py`, `tests/test_qualification_persistence.py`, `tests/test_qualification_scoring.py`, `tests/test_qualification_reporting.py`, `tests/test_gemini_schema.py`

### Existing behavior confirmed in code

#### A. Request preparation / validation / DTO mapping (`integrations/qualification/service.py`)

`prepare_qualification_request(*, company, company_research, lead=None)`:
- Validates types (`Company`, `CompanyResearch`, optional `Lead`).
- Validates IDs are present.
- Validates identity:
  - `company_research.company_id == company.id`
  - if lead provided: `lead.company_id == company.id`
- Uses **one explicit** `CompanyResearch` record only.
- No DB writes, no HTTP, no LLM, no scoring.
- No implicit latest-research selection.
- Collects company source types from `company.sources` (DB read) for discovery context.
- Builds `QualificationInput` + evidence registry from persisted research data.
- Does **not** check `CompanyResearch.status` eligibility for qualification (it maps status into `ResearchContext` and includes deterministic limitation `research_status_<status>` for non-success statuses).

`validate_provider_output(output, prepared)`:
- Requires `PreparedQualificationRequest`.
- Validates provider output against the **exact prepared** input/registry via `validate_qualification_output()`.
- Prevents cross-company/cross-research evidence validation mistakes by using `prepared.evidence_registry`.

`build_analysis_payload(validated, prepared, *, provider=None, model=None, prompt_version=None)`:
- Requires validated result and prepared request.
- Requires `prepared.lead_id`, `company_id`, `company_research_id` to be present.
- Returns `QualificationAnalysisPayload` (frozen dataclass) with:
  - identity: `lead_id`, `company_id`, `company_research_id`
  - result: `ai_score`, `confidence` (Decimal), `reason`, `opportunities`, `evidence`
  - policy/audit: `manual_review_required`, `manual_review_reasons`, `warnings`, `provider`, `model`, `prompt_version`
- Evidence envelope includes `company_research_id`, `source{company_research_id,company_id,lead_id}`, `resolved_evidence`, `evidence_registry`, `manual_review{required,reasons}`, `warnings`.
- No deterministic score. No DB writes.

`run_gemini_qualification(*, company, company_research, lead=None, provider=None)`:
- Flow: `prepare_qualification_request -> provider.qualify(prepared) -> validate_provider_output -> build_analysis_payload`.
- If provider is `None`, constructs `GeminiQualificationProvider()` (settings-backed).
- Returns `QualificationAnalysisPayload`.
- No persistence. No deterministic scoring. No Lead updates.
- Practical constraint: although signature allows `lead=None`, `build_analysis_payload()` raises `QualificationInputError("prepared.lead_id is required for analysis payload mapping")` when `lead_id` is missing. Current tests call it with a real `Lead`.

#### B. Gemini provider (`integrations/qualification/providers/gemini.py`)

- Uses `google-genai` `client.models.generate_content()` (not Interactions API).
- Uses simplified JSON schema from `build_gemini_response_json_schema()` (projection of `QualificationOutput` schema; Pydantic/semantic validation remains source of truth).
- Configurable via settings/constructor: `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_TIMEOUT_SECONDS` (default 120s), explicit constructor args override settings.
- Passes timeout as `http_options.timeout` milliseconds.
- No application-level retries.
- No DB writes, no scoring, no status changes.
- Parses `response.text` as JSON object; empty/missing/invalid/non-object => `QualificationProviderResponseError`.
- Maps exceptions to:
  - `QualificationProviderConfigError`
  - `QualificationProviderAuthError`
  - `QualificationProviderQuotaError`
  - `QualificationProviderTimeoutError`
  - `QualificationProviderNetworkError`
  - `QualificationProviderResponseError`
- Logs safe metadata only (provider/model/prompt_version/company_id/company_research_id), no API keys/prompt/raw response.

#### C. Validation (`integrations/qualification/validators.py`)

- Validates output schema (Pydantic) and semantic rules.
- Validates evidence references against exact registry.
- Enforces business-type consistency, hypothesis/inference validation rules, manual review semantics.
- Forces effective manual review when research status is not `success` (`research_status_failed/blocked/unsupported` reasons/warnings).
- Returns `SemanticValidationResult` with normalized output, effective manual-review policy, resolved evidence, warnings.

Important implication: semantic validation can *accept* a model output for non-success research but will force manual review/warnings. This is not the same as orchestration eligibility policy.

#### D. Deterministic scoring (`integrations/qualification/scoring.py`)

`calculate_deterministic_score(company_research)`:
- Pure/read-only; no DB writes/HTTP/LLM.
- Requires `CompanyResearch` instance with id and status.
- If research status is not `success`, returns score `0` with explanation “insufficient website research evidence…” (not a poor-lead assessment).
- For `success`, extracts/validates signals and computes transparent rubric-based score (max 100).
- Malformed signals for a success record raise `QualificationInputError` (hard validation error).

#### E. Persistence (`integrations/qualification/persistence.py`)

`persist_qualification_analysis(*, lead, company_research, payload)`:
- Validates input types and identity before writes:
  - payload.lead_id == lead.id
  - payload.company_id == lead.company_id
  - payload.company_id == company_research.company_id
  - payload.company_research_id == company_research.id
  - lead.company_id == company_research.company_id
  - payload.evidence is dict
- Uses one `transaction.atomic()` block.
- Locks lead row with `Lead.objects.select_for_update().get(pk=...)`.
- Revalidates identity after lock.
- Computes deterministic score inside persistence from the exact supplied `CompanyResearch`.
- Deep-copies evidence (does not mutate DTO evidence) and adds:
  - `evidence["deterministic"] = deterministic_result.to_dict()`
  - `evidence["final_score_policy"] = "ai_score_mvp"`
- Creates new `LeadAnalysis` (append-only) with `company_research` FK, AI/deterministic/final scores, confidence, reason, opportunities, merged evidence, provider/model/prompt_version.
- `final_score = payload.ai_score` (MVP policy).
- Updates only `Lead.score` and `Lead.qualification_reason`; saves with `update_fields=["score","qualification_reason","updated_at"]`.
- Never changes `Lead.status` or `Lead.qualified_at`.
- Any exception rolls back transaction.

#### F. Reporting (`integrations/qualification/reporting.py`)

`build_qualification_run_report(payload, *, duration_seconds=None, error=None)`:
- Read-only, JSON-safe sanitizer for a `QualificationAnalysisPayload`.
- Uses only actual DTO attributes; does not access nonexistent `payload.output`.
- Includes sanitized evidence summary (counts/keys), not full evidence.
- Does not include analysis_id, deterministic score, final score policy, or persisted lead snapshot. It is payload-oriented, not orchestration-result-oriented.

### Actual call graph (current)

```text
Caller (manual/test code)
  -> run_gemini_qualification(company, company_research, lead, provider?)
       -> prepare_qualification_request(company, company_research, lead)
            -> _collect_source_types(company)                [DB read: company.sources]
            -> build CompanyContext/ResearchContext/WebsiteResearchContext
            -> build_evidence_registry(...)
            -> resolve_evidence_ids(...)
            <- PreparedQualificationRequest
       -> GeminiQualificationProvider() if provider is None
       -> provider.qualify(prepared)
            -> build_prompt(prepared)
            -> google-genai models.generate_content(...)      [external API call]
            -> parse JSON response
            <- GeminiProviderResult(output/provider/model/prompt_version)
       -> validate_provider_output(result.output, prepared)
            -> validate_qualification_output(...)             [schema + semantic + evidence refs]
            <- SemanticValidationResult
       -> build_analysis_payload(validated, prepared, provider/model/prompt_version)
            <- QualificationAnalysisPayload
       <- QualificationAnalysisPayload

Separate/manual step (not wired)
  -> persist_qualification_analysis(lead, company_research, payload)
       -> validate inputs/identity
       -> transaction.atomic + select_for_update(lead)
       -> revalidate identity
       -> calculate_deterministic_score(company_research)
       -> build merged evidence copy
       -> LeadAnalysis.objects.create(...)
       -> lead.score/reason update + save(update_fields=...)
       <- LeadAnalysis
```

### Gaps / architectural observations

- No single application service currently composes Gemini qualification + persistence.
- No orchestration-level eligibility gate for `CompanyResearch.status`.
- No orchestration-level idempotency/duplicate-run policy.
- No unified execution result DTO/report for “qualified + persisted” outcome.
- `run_gemini_qualification()` can be called with non-success research; preparation will succeed and semantic validator will force manual review, but Gemini would still be called. This is currently possible because no orchestration gate exists.
- `build_qualification_run_report()` cannot represent persisted analysis id / deterministic score / final score / lead snapshot.

## 2. Proposed orchestration flow

### Proposed behavior (Phase 5.4.3 design target)

Introduce a dedicated application-level orchestration service, e.g.:

```python
run_qualification_pipeline(
    *,
    lead: Lead,
    company_research: CompanyResearch,
    provider: GeminiQualificationProvider | None = None,
) -> QualificationPipelineResult  # name illustrative; design only
```

Recommended location: `integrations/qualification/orchestration.py` or a clearly named function in `integrations/qualification/service.py` (prefer a separate module to keep `service.py` focused; but this is an implementation-choice detail).

### Responsibilities (compose, do not duplicate)

The orchestration service should:
1. Accept explicit domain objects (no latest-research lookup).
2. Perform cheap pre-flight identity/eligibility checks before any Gemini call.
3. Call `run_gemini_qualification()` exactly once for eligible input.
4. Call `persist_qualification_analysis()` only after successful qualification payload creation.
5. Catch/classify known failures into a unified execution result; do not swallow unexpected programming errors silently.
6. Return a stable result suitable for future Django API/n8n.

The orchestration service should **not**:
- duplicate prompt/schema/validation/persistence logic;
- select latest CompanyResearch;
- mutate `Lead.status` / `Lead.qualified_at`;
- call SerpApi/website research;
- add automatic retries.

### Proposed call graph

```text
Future caller (management command / Django API / n8n webhook adapter)
  -> run_qualification_pipeline(lead, company_research, provider?)
       -> preflight_validate(lead, company_research)
            - identity checks (same company, IDs present)
            - eligibility checks (status == success, MVP policy)
            - optional freshness/duplicate checks (policy-driven)
       -> run_gemini_qualification(company=lead.company, company_research=..., lead=..., provider?)
            -> prepare -> Gemini -> validate -> payload
       -> persist_qualification_analysis(lead=lead, company_research=..., payload=payload)
            -> atomic lock + deterministic + create LeadAnalysis + update Lead snapshot
       -> build unified success result
       <- QualificationPipelineResult
```

### Pre-flight validation recommendation

Before calling Gemini:
- Require `lead` is a persisted `Lead` with `company_id`.
- Require `company_research` is a persisted `CompanyResearch` with `company_id`.
- Require `company_research.company_id == lead.company_id`.
- Require `lead.company == company_research.company` (same identity; avoid cross-company object misuse).
- Require `company_research.status == CompanyResearch.Status.SUCCESS` for MVP.
- Require no implicit “latest” substitution.

This is partly redundant with existing lower-layer checks (good defense in depth) but prevents avoidable paid Gemini calls.

## 3. CompanyResearch eligibility policy

### Existing behavior confirmed in code

`CompanyResearch.Status` values (`apps/companies/models.py`):
- `success`
- `failed`
- `blocked`
- `unsupported`

Current system behavior:
- `WebsiteResearchService`/persistence can produce all four statuses.
- `prepare_qualification_request()` accepts any research status (maps to `ResearchContext`).
- `validate_qualification_output()`/semantic validation forces manual review for non-success statuses but does not reject the output solely because of status.
- `calculate_deterministic_score()` returns 0/insufficient for non-success statuses (not an error).
- `persist_qualification_analysis()` does not check status; it will persist whatever payload is passed if identity matches.

### Recommended MVP eligibility policy

| CompanyResearch.status | Eligible for Gemini qualification? | Persist LeadAnalysis? | Recommended orchestration result | Notes |
|---|---:|---:|---|---|
| `success` | Yes (if identity/data checks pass) | Yes, only after successful qualification + validation | `qualified_persisted` / success | Normal path. |
| `failed` | No | No | `rejected_ineligible_research` (failure category `ineligible_research_status`) | Research did not produce usable homepage evidence; do not spend Gemini quota. |
| `blocked` | No | No | `rejected_ineligible_research` (`ineligible_research_status`) | Blocked fetch is not qualification evidence. |
| `unsupported` | No | No | `rejected_ineligible_research` (`ineligible_research_status`) | Unsupported/missing website/content; not eligible. |

### Proposed behavior

- Only `success` is eligible in MVP.
- Eligibility is an explicit orchestration decision before provider execution.
- Non-eligible research returns a structured “blocked/rejected before provider execution” result; no Gemini call; no `LeadAnalysis`; no Lead updates.
- Do not silently pick another research.

### Additional data-quality checks (recommended)

`success` alone is necessary but should be paired with minimal checks:
- `company_research.page_data` is a dict (model normalizes, but defensive check is cheap).
- `company_research.signals` is a dict.
- `company_research.company_id` matches lead company.

Optional stricter checks (not mandatory for MVP): require `final_url` or non-empty `signals["signals"]`/page title/text. Be careful: some successful pages may legitimately produce sparse signals; sparse signals should usually flow to qualification/manual review, not be silently blocked.

### Trade-offs

- Strict “success only” avoids wasted cost and ambiguous analyses.
- It also means failed/blocked/unsupported companies remain unqualified until research is rerun and succeeds.
- A future policy could allow manual “force qualify” for special cases, but that should be explicit and audited.

## 4. Research freshness and identity policy

### Existing behavior confirmed in code

- `prepare_qualification_request()` uses the exact `CompanyResearch` passed in.
- No latest-research selection exists.
- No age/freshness check exists.
- `persist_qualification_analysis()` validates identity but does not check freshness or duplicate prior analyses.
- `LeadAnalysis.company_research` FK exists (nullable for legacy rows), no uniqueness constraint.

### Mandatory identity validation (MVP)

Must be enforced by orchestration before Gemini:
- Exact `lead` and `company_research` objects/IDs supplied by caller.
- `lead.id` and `company_research.id` present.
- `company_research.company_id == lead.company_id`.
- `lead.company_id == payload.company_id` (after qualification, before persistence; already checked by services).
- `company_research.id == payload.company_research_id`.

Must remain true at persistence time:
- `persist_qualification_analysis()` already enforces this and rechecks after `select_for_update()`.

### Freshness policy (recommended)

MVP recommendation: **no implicit freshness window enforced by code**, but record/provide timestamps and make policy explicit.

Rationale:
- There is no product-defined SLA for “fresh enough” research.
- Website content can change at any time; age alone is not correctness.
- Blocking by age may create operational friction without a configured policy.

Optional future rule (configurable): reject or warn when `company_research.created_at/completed_at` is older than N days. If added, it must be explicit and visible in result (`rejected_stale_research` or warning).

### Repeated runs / same research

Existing behavior: `persist_qualification_analysis()` is append-only; it will create a new `LeadAnalysis` every successful call. There is no unique constraint preventing repeated qualification of the same `(lead, company_research)`.

MVP recommendation:
- Allow repeated runs by default (append-only history preserved).
- Do **not** auto-dedupe silently.
- Return metadata that helps caller detect repeats (e.g. previous analysis exists for same research) as an optional warning/future enhancement.
- If product later wants dedupe, require explicit idempotency key or unique policy; do not overload “same research” as “never rerun” because model/prompt/policy may change.

### Newer research invalidation

Recommended: no implicit invalidation/selection.
- Orchestration must not substitute a newer `CompanyResearch`.
- Caller is responsible for choosing the exact research record.
- Future n8n workflow can choose “latest successful research” explicitly, but that selection must be visible in request/audit data.

## 5. Failure matrix (A–I)

| Scenario | LeadAnalysis created? | Lead fields changed? | Safe to retry? | What to return to caller | Logging / manual review |
|---|---:|---:|---:|---|---|
| A. Gemini configuration error (`QualificationProviderConfigError`, e.g. missing key/model/SDK) | No | No | Yes, after config is fixed | `status=failed_provider_config` (or equivalent), safe message, no provider payload | Log error category + context IDs; no secrets. Manual ops action required. |
| B. Gemini auth/quota error (`QualificationProviderAuthError` / `QualificationProviderQuotaError`) | No | No | Auth: yes after credentials fixed. Quota: yes after quota/rate limit window clears; avoid blind rapid retries | `status=failed_provider_auth` / `failed_provider_quota` | Log category/status class only; alert ops. Quota may need manual review/throttling. |
| C. Gemini timeout/network error (`QualificationProviderTimeoutError` / `QualificationProviderNetworkError`) | No | No | Usually safe DB-wise; may repeat external cost. Retry with backoff policy outside this service | `status=failed_provider_timeout` / `failed_provider_network` | Log category/duration/context IDs. Manual review only if repeated. |
| D. Provider response parsing/schema validation error (`QualificationProviderResponseError` for empty/invalid JSON/non-object; `QualificationOutputError`/schema validation path) | No | No | DB-safe; provider may return different output on retry. Treat as retryable only by controlled policy | `status=failed_provider_response` or `failed_output_validation` (distinguish parse vs schema if useful) | Log category; consider sample for debugging without raw prompt/response secrets. Repeated cases require manual review. |
| E. Semantic validation failure (`QualificationSemanticError` / `EvidenceRegistryError`) | No | No | DB-safe. Retry may succeed if model output differs, but repeated failures indicate prompt/model/schema pressure | `status=failed_semantic_validation` with sanitized error category/type | Log category + validation error type; no full evidence payload. Manual review recommended after repeats. |
| F. Gemini qualification succeeds, deterministic scoring fails | No (persistence atomic; score calculated before create) | No | DB-safe, but retry repeats Gemini call and cost; investigate scoring/data issue first | `status=failed_deterministic_scoring` or `failed_persistence_prewrite`; include that qualification completed but persistence did not | Log as data/scoring defect; manual review likely needed because research signals may be malformed. |
| G. Gemini qualification succeeds, LeadAnalysis persistence fails (DB/constraint/transaction error) | No committed analysis (rollback) | No committed lead snapshot change (rollback) | DB-safe after fixing cause; retry repeats Gemini call. Consider future “persist already-obtained payload” recovery path only if payload is durably captured | `status=failed_persistence` with safe message | Log DB/validation category; manual review recommended. This is costly because paid qualification was lost. |
| H. Lead modified concurrently during qualification | Possible: this run may still create a new LeadAnalysis on persistence (append-only). | This run may overwrite `Lead.score`/`Lead.qualification_reason` with its own result if it commits later; it never changes `status`/`qualified_at`. | Retry not needed; decide by business rule. Re-running creates another analysis. | Success/failure as normal; optionally include warning about concurrent update risk in future design | Log execution IDs/timestamps. Manual review if snapshot freshness matters. Existing `select_for_update()` serializes persistence only. |
| I. CompanyResearch no longer eligible or identity changes before persistence | No, when identity mismatch is detected by checks/persistence. If only status changed to non-success but identity same, current persistence would still allow create (status not checked there). | No for identity mismatch. Possible for “status changed but identity same” because current persistence does not recheck status. | Identity mismatch: fix caller/input, then retry. Status drift: operational race; retry with eligible research. | Identity mismatch: `failed_identity_mismatch`. Eligibility drift: should be `rejected_ineligible_research` if orchestration rechecks status before persistence | Log as integrity/race issue. Orchestration should recheck eligibility before Gemini and may also recheck before persistence. |

### Notes on partial success

- **Before Gemini success/validation:** no persistence side effects.
- **After Gemini success but before persistence commit:** no committed DB side effects; result is a “qualified but not persisted” failure. This is the main costly partial-success case.
- **After persistence commit:** analysis row exists and Lead snapshot updated; operation is successful even if post-processing/report formatting fails (reporting bug in live diagnostic was post-call only).

## 6. Duplicate execution and concurrency analysis

### Existing behavior confirmed in code

- `persist_qualification_analysis()` locks the `Lead` row (`select_for_update`) and runs in `transaction.atomic()`.
- It creates a new `LeadAnalysis` every time (append-only). No dedupe query.
- `LeadAnalysis` has no uniqueness constraint on `(lead, company_research)` or idempotency key.
- `run_gemini_qualification()` has no locking/dedupe and makes external API call.
- `AutomationRun` exists as a generic workflow model but is not used by qualification code.

### Questions

#### Should repeated qualification of the same CompanyResearch create a new LeadAnalysis?

MVP recommendation: **allow it** (preserve current append-only history).
- Pros: preserves audit history; allows reruns after prompt/model/policy/provider changes; no destructive overwrite.
- Cons: duplicates possible; can update Lead snapshot repeatedly; extra storage.
- If dedupe is needed later, prefer explicit idempotency key or a product rule (“one active analysis per research+model+prompt_version”) rather than silent blocking.

#### Should concurrent requests for the same Lead be allowed?

MVP recommendation: **allow at API boundary cautiously, but serialize persistence and expect duplicate external calls**.
- Current persistence lock serializes DB writes for same Lead.
- It does **not** prevent concurrent Gemini calls.
- Concurrent requests may both spend quota and both append analyses; final Lead snapshot depends on commit order.

#### Is existing `select_for_update()` sufficient?

- Sufficient for **atomic Lead snapshot update + serialized persistence** per Lead.
- Not sufficient for **preventing duplicate Gemini calls**.
- Not sufficient for **global/per-research dedupe**.
- Not sufficient for **idempotent external side effects** (Gemini request already happened).

#### Does it prevent duplicate Gemini calls?

No. Gemini is called in `run_gemini_qualification()` before `persist_qualification_analysis()` acquires the lock.

#### Would a DB uniqueness constraint or execution lock be justified?

Maybe later, not by default now.
- Unique constraint on `(lead, company_research)` would block legitimate reruns (model/prompt change). Too strict for MVP.
- Unique constraint on `(lead, company_research, prompt_version, ai_model, final_score_policy)` could reduce duplicates but still allows reruns on version/model change; needs product decision and careful migration.
- Advisory lock / execution claim row keyed by idempotency key is better for preventing duplicate expensive calls, but adds complexity.

#### Is an idempotency key necessary for MVP or better deferred?

Recommended: **defer hard enforcement to n8n/API integration design, but design the result/contract to carry one**.
- n8n can provide an execution/request idempotency key naturally.
- Internal MVP can operate without DB-enforced idempotency if calls are controlled.
- For future HTTP endpoint, accept optional idempotency key and log it everywhere.

## 7. Proposed unified execution result

### Design proposal only (no DTO/code changes now)

Proposed shape (JSON-serializable, safe for Django API / n8n):

```json
{
  "status": "qualified_persisted | rejected_ineligible_research | failed_provider_* | failed_validation | failed_persistence | failed_internal",
  "lead_id": 1,
  "company_id": 1,
  "company_research_id": 1,
  "analysis_id": 123,
  "research_status": "success",
  "ai_score": 74,
  "deterministic_score": 33,
  "final_score": 74,
  "final_score_policy": "ai_score_mvp",
  "manual_review_required": false,
  "manual_review_reasons": [],
  "warnings": [],
  "provider": "gemini",
  "model": "gemini-3.5-flash-lite",
  "prompt_version": "qualification-gemini-v1",
  "duration_ms": 3210,
  "failure_category": null,
  "error_message": null
}
```

### Field guidance

- `status`: orchestration-level outcome, not only provider outcome.
- `analysis_id`: null unless `LeadAnalysis` was committed.
- `final_score`: from persisted analysis / policy (`ai_score_mvp`).
- `deterministic_score`: from persisted analysis or deterministic result.
- `manual_review_required/reasons/warnings`: safe summary (no full evidence).
- `failure_category`: stable machine-readable category.
- `error_message`: sanitized, short, no secrets/raw provider payloads.
- Optional future fields: `idempotency_key`, `started_at`, `finished_at`, `duplicate_of_analysis_id`, `retryable`.

### Distinguish these outcomes

1. **Successful qualification and persistence**
   - Gemini call succeeded, output validated, payload built, persistence committed.
   - `analysis_id` present, `status=qualified_persisted`.

2. **Qualification rejected/blocked before provider execution**
   - Identity/eligibility/freshness policy failed.
   - No Gemini call, no persistence.
   - `status=rejected_*`, `analysis_id=null`.

3. **Provider/validation failure**
   - Gemini call failed, or response invalid/schema invalid/semantic invalid.
   - No persistence.
   - `analysis_id=null`.

4. **Persistence failure after successful qualification**
   - Qualification/validation produced payload, but persistence raised/rolled back.
   - `analysis_id=null`, status indicates persistence failure after qualification.
   - Caller must know this is DB-safe but cost was already incurred.

### Exposure rules

Do not expose:
- API keys
- full prompt
- raw provider response
- raw exception stack traces to public callers
- full evidence registry/resolved evidence by default (can be fetched via existing detail API by analysis/lead when needed)

## 8. Logging and observability recommendations

### Existing behavior confirmed in code

- Gemini provider logs one safe info event on response receipt (`provider/model/prompt_version/company_id/company_research_id`).
- No orchestration-level logging exists.
- `build_qualification_run_report()` is a sanitizer helper, not a logger.
- `AutomationRun` exists but is unrelated to qualification pipeline currently.

### Recommended correlation model

Use a generated `execution_id` (UUID/string) per orchestration call and include it in all logs/results.

Minimum structured log fields:
- `execution_id`
- `lead_id`
- `company_id`
- `company_research_id`
- `provider`
- `model`
- `prompt_version`
- `status` / `failure_category`
- `duration_ms`
- `analysis_id` (when persisted)

Recommended log points:
1. orchestration start (after preflight accepted or when rejected)
2. provider call result (success/failure category, duration)
3. validation result (success/failure category)
4. persistence result (analysis_id / rollback/failure category)
5. orchestration final outcome

### AutomationRun recommendation

Do **not** add `AutomationRun` coupling in Phase 5.4.3 MVP.
- Existing `AutomationRun` is discovery/workflow-oriented (`discovered_count`, `qualified_count`, generic status) and has no qualification-specific relation.
- Qualification execution needs per-lead/per-research granularity and analysis linkage.
- For MVP, structured logs + returned execution result are enough.

Future option: add nullable external execution/request id to orchestration result and/or a dedicated qualification execution record if n8n needs durable traceability beyond logs.

## 9. Future n8n integration boundary

### Recommended boundary

n8n should call a Django HTTP endpoint (future) that invokes the application orchestration service. n8n must **not** import/call internal Python functions directly.

### Proposed future request (design only)

`POST /api/qualification/run` (illustrative)

```json
{
  "lead_id": 1,
  "company_research_id": 1,
  "idempotency_key": "optional-n8n-execution-or-business-key"
}
```

Rules:
- No `company_id` required from caller if `lead_id` is authoritative; server resolves and validates ownership.
- No provider secrets/model overrides from public caller by default.
- No raw prompt/HTML/research payload accepted from n8n for this flow.

### Proposed future response

Return the unified execution result (section 7), with safe fields only.

### Error mapping (future HTTP)

- 400: invalid request/identity mismatch
- 409: duplicate/idempotency conflict (if introduced)
- 422: ineligible research/policy rejection (or 200 with rejected status; choose one convention consistently)
- 502/503/504: provider/upstream failures (or mapped domain errors)
- 500: unexpected internal failure

For MVP n8n workflows, a `200` with machine-readable `status/failure_category` can be easier to branch on than transport errors; this is an API design decision to finalize.

## 10. Recommended MVP implementation plan for Phase 5.4.3

1. **Create orchestration service module/function** (no duplicate logic)
   - `run_qualification_pipeline(*, lead, company_research, provider=None)`.
   - Compose existing `run_gemini_qualification()` + `persist_qualification_analysis()`.

2. **Add explicit pre-flight checks**
   - identity validation
   - `company_research.status == success` eligibility gate
   - clear domain exception/result for ineligible research.

3. **Define unified result object/dataclass** (internal first)
   - include execution status, IDs, analysis_id, scores, manual review/warnings, provider metadata, duration, safe error.

4. **Add structured logging with execution_id**
   - no secrets/raw prompt/response.

5. **Handle known exceptions into safe categories**
   - provider config/auth/quota/timeout/network/response
   - schema/semantic/evidence validation
   - persistence/identity errors
   - unexpected exception -> internal failure (log + safe message).

6. **Tests (mocked, no external API/DB reset)**
   - success path composes qualification + persistence once.
   - ineligible research statuses do not call provider/persistence.
   - identity mismatch before Gemini.
   - provider/validation failures produce no DB writes.
   - persistence failure after successful qualification leaves no committed writes and returns persistence-failure result.
   - duplicate run appends second analysis (current policy) or explicit documented behavior.
   - concurrency behavior documented; unit/integration test for select_for_update path where feasible.

7. **Only after service is stable**: expose Django API endpoint for n8n.

## 11. Open decisions requiring product/architecture approval

1. **Ineligible research handling:** hard reject non-`success` statuses in MVP (recommended) vs allow manual override.
2. **Duplicate-run policy:** allow append-only reruns for same research (recommended) vs block duplicates via idempotency/unique key.
3. **Idempotency key:** none now vs optional pass-through vs enforced DB uniqueness.
4. **Concurrent call handling:** accept possible duplicate Gemini calls (current realistic MVP) vs add execution lock/claim before provider call.
5. **Costly partial-success recovery:** accept “Gemini succeeded but persistence failed => retry means new Gemini call” vs persist raw payload/audit row before/around provider result (more complex).
6. **Status drift check:** should orchestration recheck `company_research.status == success` immediately before persistence (defense in depth) even though it checked pre-flight?
7. **Unified result transport:** internal dataclass only vs Django API JSON contract in same phase.
8. **Error taxonomy:** coarse statuses vs detailed stable categories (recommended detailed categories).
9. **AutomationRun integration:** keep separate (recommended MVP) vs create qualification-specific execution record.

## Summary of key risks

- **Duplicate expensive Gemini calls**: current lock protects DB persistence, not provider-call dedupe.
- **Partial success cost**: qualification can succeed then persistence can fail; DB remains clean but Gemini cost is spent.
- **Status loophole**: current lower layers do not enforce “only success research is eligible for qualification”.
- **Snapshot overwrite**: concurrent/rerun executions can overwrite `Lead.score`/`qualification_reason` (last commit wins), though history is append-only.
- **No orchestration result contract yet**: current report helper is payload-only and insufficient for API/n8n.

