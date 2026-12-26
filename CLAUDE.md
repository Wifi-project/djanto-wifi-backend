# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

DjantoWifi: a Django + django-ninja REST API for managing paid WiFi zones. Network owners manage Grandstream GWN Cloud ("GDMS") networks; end customers buy WiFi vouchers via mobile money (Djomy) and receive them by SMS (Nimba) / email. Code, comments, and API error messages are in French.

## Commands

```sh
# Local dev (SQLite at ./db.sqlite3, .env loaded from repo root; see exemple.env)
python manage.py migrate
python manage.py runserver                     # or: uvicorn config.asgi:application --reload
python manage.py makemigrations <app_label>    # app labels: users, gdms, clients, ...

# Bootstrap data (same sequence entrypoint.sh runs on container start)
python manage.py loaddata app/permissions/initial_group.json
python manage.py add_permissions       # sync PermissionsEnum -> Permissions table
python manage.py create_admin          # admin@djanto.com superuser
python manage.py delete_permissions    # remove DB permissions no longer in the enum

# Tests (Django test runner). `app/` has no __init__.py, so bare `manage.py test`
# and `manage.py test app.clients` find nothing: pass the tests module path.
python manage.py test app.gdms.tests app.transactions.tests app.permissions.tests app.finances.tests app.dashboard.tests app.users.tests app.dashboard.tests_health_failures app.gdms.tests_invitations app.reports.tests
python manage.py test app.transactions.tests.VoucherPurchaseWebhookTests.test_duplicate_webhook_does_not_credit_or_deliver_twice

# Celery (broker: RabbitMQ via CELERY_BROKER_URL)
celery -A config worker --loglevel=info
celery -A config beat --loglevel=info

# Full stack: postgres + rabbitmq + web + celery worker/beat
docker compose up --build
```

API docs (OpenAPI/Swagger) are served by ninja at `/api/docs`. Health check: `/health/`.

Notes:
- `requirements.txt` is UTF-16 encoded; edit it with an encoding-aware tool.
- `config/settings.py` currently hardcodes SQLite; the Postgres / `DATABASE_URL` blocks are commented out, so the Docker `db` service is not actually used until they are re-enabled.
- `render.yaml` sets `DJANGO_SETTINGS_MODULE=config.settings.production`, but `config/production.py` is a standalone fragment (not a settings package), so that path does not currently resolve.

## Architecture

**Routing:** `config/urls.py` mounts a single `NinjaAPI` from `core/main.py` at `/api/`. Each Django app under `app/` exposes a ninja `Router` in its `urls.py`, registered in `core/main.py`. JWT auth endpoints come from `ninja_simple_jwt` (`/api/auth/web/`, `/api/auth/mobile/`).

**Per-app layering:** `urls.py` (thin ninja endpoints, mostly `async def`) → `services.py` (business logic, usually a `XxxService` class of async static/class methods or module-level async functions) → `models.py`. Request/response shapes live in `schemas.py`. Services signal errors with `ninja.errors.HttpError`. Shared abstract model `app/commone/models.py::Base` provides a random `slug` (used as the public identifier in URLs instead of PKs) plus timestamps.

**Authorization (`app/permissions/checker.py`):** every protected endpoint uses `auth=PermissionsChecker(permissions=[PermissionsEnum.X], owner=..., has_subscription=...)`. It decodes the JWT, loads the user, then optionally:
- `owner=True` → `IsOwnerNetwork` resolves `network_slug` from the URL path, checks ownership (ADMIN/OWNERSYSTEME bypass), and sets **`request.network`** — endpoints read the network from there rather than querying it.
- `has_subscription=True` → requires the network to have an active subscription and paid configuration fees.
- `permissions` → union of the user's global permission groups and the per-network groups on `NetworkOwner`; superusers bypass.

Permission codes are defined in `app/permissions/enum_permissions.py` (`PermissionsEnum`, `"resource:action"` strings). After adding/removing enum members, run `add_permissions` / `delete_permissions` to sync the DB; default groups are in `app/permissions/initial_group.json`.

**Domain models:** `users.User` (custom `AUTH_USER_MODEL`, with `user_type` such as ADMIN / OWNERSYSTEME) owns `gdms.Network` through `gdms.NetworkOwner` (which carries network-scoped permission groups). A Network maps to a GWN Cloud network (`network_id`, `site_id`), has `Profil`s (voucher plans with price), wallet balance and commission rate. `clients` holds voucher groups/clients; `transactions` records payments (`Transaction`, `PaymentMethod`); `subscriptions` handles owner subscriptions.

**External integrations (`app/api_extern/`, `app/gdms/api_gdms.py`):**
- `gdms/api_gdms.py::GdmsService` (singleton `gdms_service`) wraps the GWN Cloud OpenAPI (networks, APs, SSIDs, clients, vouchers) with signed requests; endpoint names map to paths in `urls()`.
- `api_extern/djomy.py` is the payment provider, accessed only through `adapterPayement.py::adapeter_payement` (adapter so the provider can be swapped).
- `api_extern/auth_manager.py` caches provider OAuth tokens per service `code` with an asyncio lock.
- `api_extern/nimba_sms.py` sends SMS; `commone/email.py` sends email.
- Outbound HTTP helpers are in `app/utils/get_api.py` (httpx).
- `GdmsService` reads the GWN secret from `GWN_SECRET_KEY`, which is separate from Django's `SECRET_KEY`. It caches the token for GWN's `expires_in` (seconds) and retries once on HTTP 401. Captive portals are per network, so get the portal id from `list_portals(network_id)`. The endpoint reference is the apiDoc JSON at `https://doc.grandstream.dev/GWN-API/EN/api_data.json`.
- `app/api_extern/ruijie.py::RuijieService` (Ruijie Cloud) mirrors `GdmsService`'s `{"status", "data"}` return shape. It is not yet wired into `Network`/vouchers. `test.py` at the repo root is a console tester for it.

**Payment webhook flow (`transactions/tasks.py::webhook`):** a short DB transaction locks the `Transaction`, sets its status and, for voucher purchases, credits the wallet with an `F()` update and reserves a `Client` voucher (linked via `Client.transaction`). After commit, `clients/services.py::deliver_voucher` does the network work (GDMS batch generation if stock is empty, then SMS). Never make GDMS/SMS calls inside `atomic()`; a test enforces this. A replayed webhook for an already-completed purchase only retries delivery, which is idempotent.

**Withdrawals (`finances/services.py`):** two routes only: `POST /api/finances/network/{slug}/withdrawals` (make a withdrawal) and `GET` on the same path (list). The request needs a mandatory `Idempotency-Key` header (unique per user; a replay returns the existing withdrawal, the same key with another amount returns 409) and the user's password (3 failures lock withdrawals for 15 min via `WithdrawalPasswordAttempt`). In a short `atomic()` it debits the gross amount with a conditional `F()` update (`wallet_balance >= amount`), freezes the network's commission rate and creates the `Withdrawal` (PROCESSING) plus its `Transaction`. Then, outside `atomic()`, it calls Djomy payOut for `net_amount`. No payout id returned → FAILED + refund. Payout webhook → COMPLETED (creates the `GainSysteme` commission row) or FAILED (refund). Every transition is a conditional UPDATE on PROCESSING, so nothing is paid, refunded or counted twice. There is no admin approval step.

**Dashboards (`app/dashboard/services.py`):** read-only aggregates at `/api/dashboard/network/{slug}` (FINANCE_READ_SUMMARY, owner) and `/api/dashboard/admin` (GAIN_SYSTEME_READ_ALL), with an optional `date_from`/`date_to` period (30 days by default, 366 max). Platform revenue = withdrawal commissions (`GainSysteme`) + subscriptions + configuration fees. Failures (`failures.py`) live in the same app; `health.py` is kept without a route.

**Wallet:** `Network.wallet_balance` is only changed with atomic `F()` updates: credited by `clients/services.py::credit_network_wallet` in the payment webhook, debited/refunded by `finances/services.py`. Voucher sales also freeze `commission_rate`/`commission_amount` on the `Transaction`.

**Network health / failures (`dashboard/health.py`, `dashboard/failures.py`):** health has no route (the service is kept for later); it reads GWN `ap/list` live (`status` 1/0, `clients`) and syncs `Gdms.is_online`. Failures lists failed voucher payments and paid-but-undelivered purchases (no voucher, or SMS not sent). `redeliver` reuses the idempotent `deliver_voucher` behind a cache lock.

**Owner invitations (`gdms/invitations.py`):** `POST /gdms/{slug}/owner/add/` no longer adds an existing user. It creates a `NetworkInvitation` (one pending per network+user, 7-day TTL), which the user accepts or declines via `/gdms/invitations/...`. Accepting creates the `NetworkOwner` with the `gerant-network` group.

**Devices (`gdms/services.py`):** adding a device already on the same GWN network but missing from the DB recovers it. Delete/reboot first check that every MAC belongs to the network, because GWN only checks the account. Adding a device in the Django admin goes through the same `create_gdms_service`; deleting there only removes the DB row.

**Hotspot customization (`gdms/hotspot.py`):** managers send a portal customization request (one pending per network, logo re-encoded to WebP under `media/hotspot/`). Staff copy it to GDMS by hand and set its status in the Django admin.

**Reports (`app/reports/`):** `POST /api/reports/network/{slug}/` (REPORT_CREATE, owner) creates a PENDING `Report` (one pending per network, and at most one non-failed report per network per day, else 429) and queues `reports.tasks.generate_report_task`. The worker reads every GWN voucher group created in the period (`vocherNum`/`usedVoucherNum`/`availableVoucherNum`), prices each group from our `Client.groupid` -> `profil.price` (groups unknown to the DB count as "Forfait inconnu" at 0), adds portal sales (completed VOUCHER_PURCHASE) and completed withdrawals, saves the totals and mails the requester. List/detail use REPORT_READ; the delete route is commented out for now (a deleted report would allow a second one the same day).

**Signup:** `POST /api/users/register/` is public and always creates an inactive `OWNERMICROTIK` user, then emails an activation link without the password.

**Celery:** `config/celery.py` (app name `config`). Only `app.subscriptions.tasks` and `app.commone.tasks` (async email) are live; `clients/tasks.py` and `gdms/tasks.py` are commented out, as is the beat schedule. Tasks use explicit `name=` strings in `@shared_task`.
