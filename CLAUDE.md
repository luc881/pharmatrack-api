# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install dependencies
poetry install

# Run development server (auto-reload)
uvicorn pharmatrack.main:app --reload

# Run all tests
poetry run pytest

# Run a single test file
poetry run pytest tests/test_sales.py -v

# Run a single test by name
poetry run pytest tests/test_products.py::test_create_product -v

# Database migrations
alembic upgrade head
alembic revision --autogenerate -m "description"
alembic downgrade -1

# Dev-only scripts (require ENVIRONMENT=development)
poetry run reset-db          # truncates data and re-runs seeds
poetry run reset-migrations  # drops and regenerates the initial migration
```

## Architecture

### Module layout

Every domain module lives under `src/pharmatrack/models/<module>/` with two files:
- `orm.py` — SQLAlchemy ORM model (inherits `Base` from `db/session.py`)
- `schemas.py` — Pydantic v2 Create / Update / Response schemas

Routes live in `src/pharmatrack/api/routes/<module>.py` and are registered in `src/pharmatrack/api/v1.py`.

### Request lifecycle

```
Request → CORS middleware → rate limiter → router → permission dependency → endpoint → SQLAlchemy session → response
```

All endpoints are mounted under `/api/v1`. The `get_db` dependency (in `db/session.py`) yields a SQLAlchemy session that is closed in a `finally` block.

### Auth and permissions

- Login (`POST /api/v1/auth/token`) returns a short-lived **JWT access token** (HS256) and an opaque **refresh token** stored in `users.remember_token`.
- The JWT payload includes `sub` (email), `id`, `role`, and `permissions`.
- `utils/security.py` exposes `require_permission(name)`, a dependency factory. Per-resource permission lists are pre-built in `utils/permissions.py` (e.g. `CAN_READ_SALES`) and applied via `dependencies=` on router decorators.
- Permission checks hit the DB each request to verify the user still has the role and that the role has the required permission string (e.g. `"sales.read"`).
- A permission's `name` is the authorization key, so `PUT /permissions/{id}` refuses to rename it (400).
- With `users.create`/`users.update` you can only assign a role whose permissions are a subset of yours, and you can't edit a user whose role has more (403).
- Login also locks an account for 15 min after 10 failures (in-memory per worker, `_failed_logins` in `auth.py`); `forgot-password` sends at most 3 live links per account.
- Customer (shop) tokens are checked against the DB in `decode_customer_token`: a deleted account's token gets 401 everywhere.
- A blocked customer can't delete their own account (409): deleting and signing in with Google again would open a fresh, unblocked account. Deleting keeps `client_ip` on orders from the last 24 h so the per-network daily cap still holds. `client_ip` is wiped from every order after 7 days (`IP_KEEP_DAYS`, run by `_expire_stale_orders`); the privacy notice promises it.
- Access JWTs carry `sid` (first 16 chars of the stored refresh hash); `require_permission` rejects a token whose `sid` no longer matches `users.remember_token`, so logout, password change/reset or a new login elsewhere end it at once. Refresh does not rotate the refresh token.
- Who did something always comes from the token, never the body: `user_id` sent to sales, purchases or refunds is overwritten with the caller's id.
- Role-based checks read the role from the DB (e.g. checkout `unit_price`, admin only), not the `role` claim in the JWT.

### Pagination

All list endpoints use the shared `paginate(query, params)` helper from `utils/pagination.py`. It receives a filtered `SQLAlchemy Query` and `PaginationParams` (defined in `models/products/schemas.py` and reused everywhere). Returns a dict matching `PaginatedResponse[T]`.

### Sale flow (stateful)

Sales follow a state machine: `draft → completed` (or `cancelled`, `refunded`, `partially_refunded`).

1. `POST /sales` creates a `DRAFT` sale with zero totals.
2. `POST /sales/{id}/sale-details` adds line items to the draft.
3. `POST /sales/{id}/complete` triggers:
   - `allocate_batches_for_sale_detail` (`utils/sales_stock.py`) — FIFO batch deduction from `product_batches.quantity`
   - `recalc_sale_totals` (`utils/sales_calculations.py`) — recomputes subtotal, tax, discount, total on the `Sale`
4. Refunds set status to `refunded` or `partially_refunded` automatically via the refund system; these values cannot be set manually via `PUT /sales`.

The POS does not use steps 1–3 for new sales: `POST /sales/checkout` takes branch, items and payments and does all of it in one transaction (all or nothing; the seller comes from the token). An optional `idempotency_key` (unique column on `sales`) makes a retried request return the sale already made. The step-by-step endpoints remain for editing drafts. Payments (`/salepayments`) and batch usages (`/sale-batch-usages`) can only be created, changed or deleted while the sale is `draft`; a batch usage must be of the line's product and the line's usages can't add up to more than its quantity (cancel and refund return stock from them). A refund's `is_reintegrable` and `sale_detail_id` can't change after creation: delete and redo it. Refunds only apply to charged sales (completed / partially refunded / refunded) and their `product_id` must be the line's product. A line discount can't exceed the line amount. Checkout `sold_at` older than 7 days (`SOLD_AT_MAX_AGE_DAYS`) is admin-only.

### Stock history

Every change to `product_batches.quantity` is recorded in `stock_movements` (delta, quantity after, user, route) by a session `after_flush` listener in `models/stock_movements/orm.py` — no per-route code. Bulk `query.update()` on batches and DB-level cascades bypass it.

### Shipping labels (Envia.com)

Internal dashboard tool, never customer-facing: `POST /orders/{id}/shipping/rates` quotes every carrier (Envia takes one carrier per request, so `utils/envia.py` fans out in threads) and `POST /orders/{id}/shipping/label` buys the label and stores carrier, tracking and PDF on the order. An order with `tracking_number` never buys a second label. Off (503) unless `ENVIA_API_TOKEN` and `ENVIA_ORIGIN` are set; `ENVIA_SANDBOX=true` by default. No tracking webhooks: order status is still changed by hand.

### Backups

Daily backups to Cloudflare R2 run from a separate repo and Railway service (`pharmatrack-backup`: `pg_dump` custom format + rclone, cron, one service per project), so the bucket keys never live in the API service. `scripts/backup-prod.ps1` keeps a local copy on the laptop.

### Product model

Products support two sale modes controlled by `is_unit_sale`:
- **Pack** (`is_unit_sale=False`): has `base_unit_name` + `units_per_base` (e.g. "caja" of 10 "tabletas")
- **Unit** (`is_unit_sale=True`): sold individually; `base_unit_name` and `units_per_base` must be `None`

Validation is enforced in `utils/validators.py` (`validate_units_schema`, `validate_unit_name_for_sale`). Slugs are auto-generated from `title + sku` via `@model_validator`.

Stock is tracked via `ProductBatch` records (FIFO). `sale_batch_usage` records the per-batch deductions for traceability.

### Animals

Taxonomy: `animal_groups (recursive parent_id tree, e.g. Arácnidos → Tarántulas) → genera → species → morphs` (morphs belong to a species; an animal can have several morphs via `animal_has_morphs`). `genera.group_id` is nullable; `GET /animals?group_id=` and `GET /genera?group_id=` include descendant groups. Each `Animal` is a unique individual with a **twin Product** (category "Animales", `is_unit_sale=True`) plus one `ProductBatch` of `quantity=1` and no expiration, so animals sell through the normal POS/sale flow with no changes to it. `POST /sales/{id}/complete` rejects (400) sales containing `reserved` animals, and marks sold animals as `status="sold"`; a reintegrable refund sets them back to `available`. `status="sold"` cannot be set manually. Status lifecycle: `deceased` comes from a death in the husbandry log; `DELETE /animals/{id}` on an animal whose twin product appears in any sale does not delete it but sets `status="archived"` with stock 0 and returns 200 `{"archived": true}` (no sales history is ever lost); `sold`, `deceased` and `archived` cannot be set via `PUT`, and the public endpoints hide `deceased` and `archived`. Animals also carry optional SEMARNAT legal-doc fields (`requires_legal_doc`, `legal_doc`, `legal_doc_url`) and multiple photos (`animal_photos` table, replace-all via `photos` on create/update; first photo becomes the main `image` if none is given). All in `models/animals/` and `api/routes/{animals,animal_taxonomy}.py`.

Site visibility: an animal for sale appears in the shop (`/public/animals`, its detail, and orders/prices in `shop.py`) when **its own** `show_public` is true and its root group is not hidden — nothing else. Catalog cards come only from those animals (a sold-out card stays as «Agotado» through its sold ones). `species.show_public` / `morph.show_public` are no longer used (the dashboard doesn't show them; the columns remain); `/public/species` returns every species outside hidden groups with all its morphs, for the care-sheet pages.

Shop closing mode: site setting `checkout_mode` (`settings/site`, default `"whatsapp"`). With `whatsapp`, `POST /shop/orders/{id}/checkout` returns 409, `/shop/cart/validate` returns `max_qty: null`, and the public animal `stock` is null (the site only shows available / sold out). With `online`, Mercado Pago opens for pickup orders and exact stock is published. `shipping_enabled` (same settings) turns shipping off in the API and across the site.

Orders pause (holidays): `orders_paused` + `orders_resume_on` (`AAAA-MM-DD`, `""` = no end date) + `orders_pause_message` in the same settings. While paused, `POST /shop/orders` returns 409 with the message and return date. On `orders_resume_on` (Mexico day) `get_site_settings` reads the pause as off (the dashboard switch shows off; the row is fixed on the next PUT, never written on read), and a PUT that turns it on with a date that is today or past returns 422. Existing orders are left as they are (checkout of a pending order still works).

### Seeds (run at startup)

`main.py` lifespan calls `seeds/init_db.py` on every startup. Seeders are idempotent (they skip records that already exist). They populate permissions, roles, a superuser, branches, and a full product catalog. Catalog data (products, insumos, sample articles) is seeded **only when the products table is empty**: a seeder that runs on every deploy must never update or recreate rows the admin can edit or delete (the insumos seeder used to switch «En el sitio» back on at every deploy). Animal groups and sample animals are never seeded at startup (they recreated groups the admin deleted or moved, duplicated by the 2 workers seeding at once); for a new DB run `python -m pharmatrack.seeds.seed_animal_groups` and `seed_animals` by hand. Existing roles only receive permissions created in this same startup (`seed_permissions` returns them), so a permission removed from a role through the API stays removed. The superuser is created only when no active user has the `admin` role; a generated password (no `SUPERUSER_PASSWORD`) is printed once to the log.

### Rate limiting

SlowAPI (`utils/rate_limit.py`) decorates endpoints with `@limiter.limit(LIMIT_*)`. Constants: `LIMIT_READ = "60/minute"`, `LIMIT_SEARCH = "40/minute"`, `LIMIT_WRITE = "30/minute"`, auth is `"5/minute"`.

### Settings

`config.py` uses `pydantic-settings`. All settings come from `.env`. `settings.is_production` gates docs exposure, CORS wildcard, and dev scripts.

- `SENSOR_DEVICE_KEY`: the ESP32 sends it in `X-Device-Key` to `POST /sensor-readings`. Empty = that endpoint answers 503.
- The business data / email template (`PUT /settings/email-ticket`) needs `settings.update`; every template value is HTML-escaped in `utils/email.py` (`_safe_tpl`).

## Test setup

Tests require a real PostgreSQL database. The URL defaults to `postgresql://luc:1278972@localhost/pharmatrack_test` and can be overridden via a `.env.test` file.

`tests/conftest.py` creates tables once per session, then truncates all tables and resets identity sequences before each test. A single `Session` is shared between pytest fixtures and the FastAPI `TestClient` via a dependency override (`override_get_db` in `tests/utils.py`). This ensures fixtures and endpoint handlers see the same transaction.

Fixtures for each domain are in `tests/fixtures/<module>.py` and wildcard-imported into `conftest.py`.

## Cargar guías de cuidados en lote (Sitio → Fichas)

`scripts/import_care_sheets.py fichas.json --email <correo>` revisa el archivo contra el API (por omisión producción; `--api http://localhost:8000` para la local) y dice qué crearía, qué reemplazaría y qué tiene errores, sin escribir. Con `--aplicar` escribe. La contraseña se pide en la terminal. Busca la especie por nombre científico (`"especie"`) o `species_id`; nunca crea especies. Las fichas nuevas quedan sin publicar salvo con `--publicar`; las existentes conservan su slug (y su estado, salvo `--publicar`). Formato y estilo de las dos fichas (Animales y Sitio): `fichas/GUIA.md`; ejemplo: `scripts/fichas-ejemplo.json`.

