# Phase 5.6.5 — Service Account Provisioning

## Result

Service user `leadhunter_n8n` created once; exactly one DRF token generated once (value **not** recorded here or in any file/report/log copy).

## User properties (verified)

- username: `leadhunter_n8n`
- `is_active=True`, `is_staff=False`, `is_superuser=False`
- password: **unusable** (`has_usable_password=False`)
- groups: 0, direct permissions: 0
- tokens for user: exactly 1

Preflight confirmed user/token did not pre-exist; authtoken migrations applied; no other users/tokens modified (total users 1→2 including pre-existing admin user; total tokens 0→1).

## Authentication verification (no token printed)

Against qualification endpoint (`SERVER_NAME=localhost`, dev DB, missing-lead probe — creates no execution/pipeline call):

- No Authorization header → **401** ✅
- Invalid token → **401** ✅
- Valid service token → **404** (auth passed, lead not found; 0 executions created) ✅

Mocked success/idempotency behavior verified in test DB via existing suite:
- Same key+payload replay without second pipeline call; same key+different payload 409; no duplicate analysis on replay (covered by `tests/test_leads_qualify_api.py`).

## Test suite

- `pytest -q tests/test_leads_qualify_api.py tests/test_qualification_orchestration.py tests/test_qualification_persistence.py` → **65 passed** (3 pre-existing DRF warnings)
- `python manage.py check` → **PASS**

## Business data unchanged

Companies 44, CompanyResearch 1, Leads 1 (AGER Lead #1 status `new`, score 75), LeadAnalysis 1, executions 0. No persistent test records created in dev DB.

## n8n Credentials setup (operator action)

1. In n8n: **Credentials → New → Header Auth**
2. Name: e.g. `LeadHunter Qualification API`
3. Header name: `Authorization`
4. Header value: `Token <token copied from the one-time provisioning output>`
5. Use this credential in HTTP Request nodes; never paste token into node parameters/workflow JSON/Git.

## Token rotation / revocation

- Revoke: `Token.objects.filter(user__username="leadhunter_n8n").delete()` (next auth fails 401).
- Rotate: delete old token, generate new one once, update n8n credential.
- Emergency lockout: set `is_active=False` on the user.
- Never regenerate without operator approval; never log token value.

## Confirmation

- No `.env`/source/permission changes. No other users created. Token generated exactly once, not re-printed in verification. No Gemini/SerpApi/external calls. No DB/volume reset. n8n not configured in this phase.
