# Phase 5.6.10 — Nginx Gateway (Secure Local API Gateway)

## Реалізовані зміни

- Створено `gateway/nginx.conf` — вузький Nginx reverse proxy.
- `docker-compose.yml`:
  - Додано сервіс `gateway` (`nginx:alpine`, depends_on `web`,
    `./gateway/nginx.conf:/etc/nginx/conf.d/default.conf:ro`).
  - `web.ports`: `127.0.0.1:8000:8000` (було `8000:8000`).
  - `gateway.ports`: `127.0.0.1:8080:80`.
  - PostgreSQL без змін: внутрішня мережа, host port не публікується.

## Схема доступу

```
n8n Cloud
  -> Cloudflare Tunnel (майбутня фаза; origin http://localhost:8080)
  -> Nginx gateway 127.0.0.1:8080 (контейнер :80)
  -> Django web (Docker network) web:8000
       POST /api/v1/leads/{positive_integer}/qualify/
```

## Allowlist (підтверджено по `gateway/nginx.conf`)

- Дозволено лише: `location ~ ^/api/v1/leads/[1-9][0-9]*/qualify/?$`
  - ID: лише позитивне десяткове ціле без ведучих нулів (`0` відхиляється на gateway → 404, перевірено).
  - Методи: лише `POST`; інші методи на дозволеному URL → **405** (`if ($request_method != POST) return 405`).
- Усі інші шляхи (`location /`) → **404**, у т.ч. `/admin/`, `/api/v1/health/`, інші API.
- Проксирування: `proxy_pass http://web:8000`.
- Передаються заголовки: `Authorization`, `Idempotency-Key`, `Content-Type`,
  `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`.
- Ліміти: `client_max_body_size 16k`; `proxy_connect/send/read_timeout 150s`.
- Без кешування: `proxy_cache off`, `proxy_no_cache 1`, `expires off`.
- Без retry: `proxy_next_upstream off`.
- Логи: `log_format gateway_safe` містить лише
  `remote_addr, request_method, uri, status, body_bytes_sent, request_time` —
  змінні заголовків у форматі відсутні; `access_log` використовує цей формат,
  `error_log ... warn`.

## Результати перевірок (фактичні)

| Перевірка | Результат |
|---|---|
| `nginx -t` | **PASS** — `syntax is ok`, `test is successful` |
| `docker compose config -q` | **PASS** (exit 0) |
| `docker compose ps` | db (healthy, `5432/tcp` internal), web (`127.0.0.1:8000->8000`), gateway (`127.0.0.1:8080->80`) — усі Up |
| GET qualify через gateway | **405** |
| POST `/admin/` | **404** |
| POST `/api/v1/health/` | **404** |
| POST qualify без токена | **401** (від Django — запит дійшов до застосунку) |
| POST qualify з недійсним токеном | **401** (`Authorization` форвардиться) |
| POST qualify з `id=0` | **404** (gateway) |
| GET `/api/v1/leads/` через gateway | **404** |
| Прямий Django health `127.0.0.1:8000/api/v1/health/` | `200 {"status":"ok"}` |
| `python manage.py check` | **PASS** |
| `pytest -q` (повний, Phase 5.6.9; gateway Python-код не змінює) | **362 passed, 3 warnings** |
| Фокусні тести цієї фази (qualify API + orchestration + persistence) | **65 passed** |
| Скан логів на витік секретів | **NOT VERIFIED** — runtime-перевірка логів не завершилась у межах сесії (docker exec перевищив тайм-аут); за конструкцією формату логування заголовки не записуються, але це не замінює фактичний скан |

Примітка: усі gateway-перевірки виконано з недійсним/відсутнім токеном —
реальний Gemini-виклик не виконувався, бізнес-записи не створювались.

## Відомі обмеження

- Runtime-скан логів на витік секретів не завершено (NOT VERIFIED вище);
  перед публічним доступом повторити `grep` по access/error логам.
- Django досі dev server (`runserver`) із `DEBUG=True`
  (`config.settings.development`) — не публікувати широко без
  production-like конфігурації (див. Phase 5.6.7: перехід на
  `config.settings.base` + `DEBUG=False`).
- Nginx не додає rate limiting / Cloudflare Access — потребує окремого рішення.
- Gateway не термінує TLS (це робить Cloudflare Tunnel у майбутній фазі).

## Що ще потрібно перед Cloudflare Tunnel

1. Повторити скан логів gateway на відсутність токенів/заголовків (NOT VERIFIED).
2. Production-like Django settings (DEBUG=False, точний tunnel hostname в ALLOWED_HOSTS, ніколи `*`).
3. Встановити cloudflared, створити tunnel з origin `http://localhost:8080`
   та ingress лише для `/api/v1/leads/*/qualify` (catch-all 404).
4. Smoke-test через tunnel з існуючим сервісним токеном у Header Auth credential
   (mocked pipeline або контрольований реальний виклик — окреме затвердження).

## Підтвердження

Не змінено `.env`, Django settings/permissions, схему БД (міграції не виконувались),
користувачів/токени не створено/змінено. Gemini/SerpApi не викликались.
Контейнери не перезапускались у фінальній перевірці, `docker compose down`/volumes не видалялись.
Commit/push не виконувався.
