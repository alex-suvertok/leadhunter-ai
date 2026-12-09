# Phase 5.6.4 — Service Account Provisioning Readiness

## Status

READ-ONLY audit. **No user created, no token generated, no permissions/source/.env changed, no external calls.**

## 1. Authentication configuration findings (confirmed)

- `AUTH_USER_MODEL`: not overridden → stock `django.contrib.auth` `User` (`auth.User`), default `UserManager` (`create_user` available).
- `rest_framework.authtoken` is in `INSTALLED_APPS`; migrations applied in Phase 5.6.3. No global `DEFAULT_AUTHENTICATION_CLASSES`/`DEFAULT_PERMISSION_CLASSES` in DRF settings.
- Qualification action (`apps/leads/views.py`, `LeadViewSet.qualify`) is scoped:
  ```python
  @action(detail=True, methods=["post"], url_path="qualify",
          authentication_classes=[TokenAuthentication],
          permission_classes=[IsAuthenticated])
  ```
- `IsAuthenticated` passes for **any active authenticated user** — a normal (non-staff, non-superuser) token-authenticated user **can** execute qualification. No permission change required.
- DRF `TokenAuthentication` validates `Authorization: Token <key>` against `authtoken_token` and requires the linked user be active; password usability is not checked (token-only auth works with unusable password).
- Current DB (read-only, no secrets printed): 1 pre-existing user, **0 tokens**. No `leadhunter_n8n` user exists yet.
- Existing tests use a throwaway user+token fixture (`tests/test_leads_qualify_api.py`, `svc_qualify`) — pattern to reuse for smoke tests; test DB only.

## 2. Service account design

| Property | Recommendation |
|---|---|
| Username | `leadhunter_n8n` |
| Model | stock `auth.User` |
| `is_staff` | `False` (no Django admin) |
| `is_superuser` | `False` |
| `is_active` | `True` (token auth requires active) |
| Password | **unusable** (`set_unusable_password()`) — token-only, no interactive login |
| Permissions/groups | none (no model permissions needed; `IsAuthenticated` only) |
| Email | empty/placeholder internal (not used for auth) |

This is least-privilege for the current permission model. No code change needed.

## 3. Provisioning procedure (for a future approved phase — NOT executed here)

Run inside the web container via secure operator session; capture token output **once** into n8n Credentials, never into shell history/logs/repo:

```bash
# 1) Create service user with unusable password (idempotent guard: skip if exists)
docker compose exec web python manage.py shell
```
```python
from django.contrib.auth import get_user_model
U = get_user_model()
u, created = U.objects.get_or_create(username="leadhunter_n8n", defaults={"is_active": True})
u.is_staff = False; u.is_superuser = False; u.is_active = True
u.set_unusable_password()
u.save()
print("created:", created, "usable_pw:", u.has_usable_password())
```
```bash
# 2) Generate token ONCE (prints key — record immediately into secret store, then close session)
docker compose exec web python manage.py drf_create_token leadhunter_n8n
```
> Prefer interactive `shell` + `Token.objects.get_or_create(user=u)` capturing output only in a secure terminal — see §3 handling rules.

### Token handling
- Store only in **n8n Credentials** (Cloud: encrypted credential store; self-hosted: env/secret manager) as header `Authorization: Token <key>` via n8n Header Auth credential. Never paste into workflow JSON, Git, `.env` examples, screenshots, or logs.
- Avoid shell history: use interactive shell / paste, or read from secure prompt; clear terminal after copying. Do not use `echo $TOKEN` in logged CI.
- **Rotate/revoke if compromised:** delete token row (`Token.objects.filter(user__username="leadhunter_n8n").delete()`), generate new token, update n8n credential. Deactivating user (`is_active=False`) also revokes token auth immediately.
- Token is 40-char hex, single per user (OneToOne) — regenerating replaces it.

Portability: same header/credential works for n8n Cloud Trial and self-hosted; only the credential value/host URL changes.

## 4. API smoke test plan (mocked; no real token/Gemini)

In `tests/test_leads_qualify_api.py` style (test DB users/tokens, `run_qualification_pipeline` mocked, `APIClient`):

| Case | Setup | Expected |
|---|---|---|
| Missing token | no credentials | 401 |
| Invalid token | `Token deadbeef...` | 401 |
| Valid service token | test user (non-staff, unusable pw) + token | request accepted (not 401) |
| Mocked success | mock pipeline → completed | 200, safe JSON |
| Same Idempotency-Key | repeat call | 200 replay, pipeline called once |
| Same key, different payload | change `company_research_id` | 409 |
| Ineligible research | status failed/blocked/unsupported | 409, pipeline not called |
| Missing Lead | unknown `lead_id` | 404 |

Existing tests already cover these with fixture tokens; a dedicated smoke test with an **unusable-password** user should be added in the provisioning phase to prove token-only auth.

## 5. Blockers

- **None for design.** Provisioning requires explicit approval (creates user+token = auth material).
- Operational: Cloud Trial n8n must reach the Django host (tunnel/public URL) — networking decision outside this phase; header-auth contract already portable.
- Pre-existing user `persistcheck` exists (not created here); leave untouched.

## Confirmation

- No users/tokens created (tokens still 0), no permissions/source/.env modified, no business records changed, no Gemini/external calls, no DB/volume reset.
