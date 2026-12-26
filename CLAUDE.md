# CLAUDE.md — Qistarah Inventory & Super Shop

Guidance for Claude Code in this repo. Current state and next step: **`docs/HANDOVER.md`**. Product requirements: **`docs/SRS_Features_and_Functionality.md`**. Phased build plan: **`docs/ROADMAP.md`** (read only the phase you are working on).

## What this is

Qistarah Inventory & Super Shop Management System — a **single-company, multi-branch** retail / super-shop system (first deployment: a cookware and kitchenware shop in Bangladesh; BDT, Asia/Dhaka). It is built on a copy of the Qistara Inventory light-ERP (forked 2026-12-23 at Qistara commit `f6cced4`), so the following already exist and are reused: item catalogue, barcodes & label printing, stock ledger with per-warehouse WAC and in-transit transfers, maker-checker stock adjustments, purchase orders → receipt → vendor bill → payment (with vendor advances), expenses (with edit/correction), quotations, sales invoices, customer payments, sales returns, Quick Sale, and accounting (GL, AP, AR, banking reconciliation, recurring templates, fixed assets, financial reports), document attachments.

**Product direction (decided — do not re-litigate):**
- Single company; **no `company_id` / tenancy**. Multi-**branch** is the big new axis (Roadmap Phase 1: `branch_id` keys, users bound to branches, branch-scoped queries).
- Branch scope: `get_branch_scope` (`app/api/deps.py`) resolves the `X-Branch-Id` header into a `BranchScope` (`app/domain/branch_scope.py`: `filter`, `require_write_branch`, `assert_visible` → 404 outside scope). Services take `scope` as an argument; out-of-scope ids must 404, not 403. Every document header, `journal_entries`/`journal_lines` and `stock_movements` carry `branch_id`; `create_and_post_journal_entry(..., branch_id=...)` is required. Inter-branch transfer receipts post through account 1495 Inter-branch Clearing so each branch balances; transit shortfall is charged to the source branch. All visible modules and every report are branch-aware (reports filter journal lines / documents / stock by branch and send `X-Branch-Scope`; the balance sheet is consolidated: "All branches" only, or a single-branch company). The hidden modules (shipments, manufacturing, disassembly) stay head-office only via `branch_guard.assert_location_in_document_branch`. Every journal balances per branch; cross-branch manual journals get auto 1495 clearing lines; bank reconciliation is company-wide (branches:all).
- Posted documents (invoices included) are **never edited or deleted, even by Super Admin**; corrections are cancellations/reversals/returns.
- **Sales masking (SRS §4) is deferred** pending the PM's business/legal justification. Do not build it or reserve schema for it.
- **No bin / rack / shelf location per product** (owner decision, 2026-12-26). Do not build it anywhere.
- Out-of-scope modules (manufacturing, BOM, disassembly, custom modules, finished goods, shipments, recipients) are **hidden in the UI only** via `frontend/src/lib/modules.ts`; their backend code, tables and tests stay and must keep passing.
- VAT fields are captured only; no statutory filing. Bank feeds/bKash API, SMS and offline POS come in later roadmap phases.

Historical specs of the original product: `qistarah-inventory-prompt.md`, `writing-block.md` (not current truth). User manual: `USER_GUIDE.md` (still describes the inherited modules; update it as features change).

## Stack

- **Backend:** Python ≥3.12 (host 3.13), FastAPI, Pydantic v2, SQLAlchemy 2.x **sync** (`Session`), Alembic, psycopg 3, PostgreSQL 16. Cookie-session auth (`qistarah_session`, HttpOnly) + double-submit CSRF (`qistarah_csrf` cookie → `X-CSRF-Token` header); Argon2id hashes. No JWT.
- **Frontend:** React 18 + TypeScript (strict) + Vite 6 + Tailwind + shadcn/ui (Radix) + React Router 7 + TanStack Query 5 + React Hook Form + Zod. `pnpm`. No frontend test runner configured (typecheck / lint / build only).
- **Ops:** Docker Compose (`postgres` + `backend` + Caddy serving `frontend/dist` and proxying `/api/*`), backup scripts in `deploy/backup/`.

## Repo map

```
backend/
  app/main.py              app factory; every router mounted under /api; global AppError handler
  app/api/*.py             thin routers: Depends(require_permission("x:y")), Depends(get_db)
  app/services/*_service.py  ALL business rules + transactions (sync Session)
  app/models/*.py          SQLAlchemy models (ALL must be imported in models/__init__.py for Alembic)
  app/schemas/*.py         Pydantic v2 *Request / *Out schemas
  app/domain/              enums.py (all StrEnums/statuses), permissions.py (PERMISSION_CATALOG, SYSTEM_ROLES), *_rules.py
  app/core/                config.py (reads repo-root .env), database.py (engine/SessionLocal/get_db),
                           security.py (cookies/hashing), exceptions.py, logging.py
  app/reports/*.py         report queries exposed by api/reports.py (21 endpoints) and
                           api/financial_reports.py (9: P&L, balance sheet, trial balance,
                           account ledger, AR/AP aging, sales by customer/item, purchases by vendor)
  app/cli.py               `create-admin` CLI;  app/seed_demo.py: idempotent demo dataset seeder
  alembic/versions/        36 migrations (through phase 35, barcodes);
                           head = c3e8a1f5d702.
  tests/                   49 pytest files, 533 tests, real PostgreSQL test DB; run_parallel.py runs
                           them in up to 4 groups, one database per group
frontend/src/
  routes/router.tsx        all app routes
  features/<domain>/       pages: accounting, items, payables, purchasing, sales (incl. QuickSale),
                           banking, fixed-assets, recurring, shipments, scanner, manufacturing,
                           boms, reports (incl. FinancialReportsPage), users, inventory,
                           movements, auth
  components/ui/           shadcn primitives; components/common (QuickAddSelects, ConfirmDeleteDialog...)
  lib/modules.ts           HIDDEN_MODULE_PATHS: out-of-scope modules hidden from nav + redirected routes
  lib/api.ts               apiRequest(): prefixes /api, credentials include, adds CSRF header, ApiError
  types/api.ts             hand-written TS types mirroring backend schemas
deploy/                    Caddyfile, Caddy.Dockerfile, backup/backup.ps1 + backup.sh
docs/HANDOVER.md           state, commands, gotchas, next step (read this for current work)
docs/ROADMAP.md            architect plan: decisions D1-D5, architecture, Phases 0-7, risks, PM questions
docs/SRS_Features_and_Functionality.md   the client SRS (requirements source)
docs/SESSION-NOTES.md      historical brief from the original Qistara project (stale)
```

## Commands

```powershell
# Backend (run from backend/)
uv sync --dev
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8001     # docs at http://127.0.0.1:8001/docs
uv run pytest -q            # needs Postgres up; uses DB qistarah_inventory_test from root .env
uv run pytest tests/test_payables.py -q             # targeted
uv run python tests/run_parallel.py                 # full suite in 4 groups (fails if any test was missed)
uv run ruff check .         # line-length 100, rules E,F,I,B,UP
uv run mypy app             # strict
uv run python -m app.cli create-admin --username admin --email admin@qistarah.local --full-name "Admin User" --password "<pw>"
uv run python -m app.seed_demo                      # demo data (idempotent)

# Frontend (run from frontend/)
pnpm install
pnpm dev                    # :5174, proxies /api -> http://127.0.0.1:8001
pnpm typecheck              # tsc -b --noEmit
pnpm lint                   # eslint .
pnpm build                  # tsc -b && vite build

# Full stack
docker compose up -d postgres
docker compose up --build -d   # project 'qistarah': caddy host :8080, backend internal :8000, postgres host 5434
```

## Architecture & conventions (actual codebase — follow these)

- **Single-company system. There are no `company_id` / tenant columns. Do not add tenancy scoping.** (The globally installed `erp-*` skills describe multi-tenant async systems; ignore their tenancy/async/layout parts here, keep their accounting, immutability, locking and testing principles.)
- **Layering:** `api/<domain>.py` (thin sync `def` endpoints, `Depends(require_permission(...))`, `Depends(get_db)`) → `services/<domain>_service.py` (business logic, row locking, `db.commit()`). Routers call services directly; there is no repository layer.
- **Errors:** raise `NotFoundError` 404, `ConflictError` 409, `ValidationDomainError` 422, `ForbiddenError` 403, `UnauthorizedError` 401 (`app/core/exceptions.py`); handler returns `{"detail": message}`, plus `"code"` only when the error was raised with `code=...` (`password_change_required`, `session_idle`, `session_replaced`).
- **Auth/RBAC:** session cookie + CSRF enforced in `app/api/deps.py` (`get_auth_context`, `get_current_user`, `require_permission`). Permissions are static strings `resource:action` (e.g. `payables:post`, `accounting:close_period`, `stock:adjust_request`) listed in the code catalogue `PERMISSION_CATALOG` (`app/domain/permissions.py`). **Roles are DB-backed** (`roles` + `role_permissions`, `users.role_id`; `services/role_service.py`, `/api/roles`, `/api/permissions`, UI `features/users/RolesPage.tsx`): 7 system roles seeded from `SYSTEM_ROLES` (`super_admin` = whole catalogue, immutable; `owner_admin`, `branch_manager`, `cashier`, `warehouse_keeper`, `accountant`, `viewer`) plus custom roles. Each role has `data_scope` (`all` iff it holds `branches:all`; `assigned`; `single` = default branch only) and discount limits (stored, enforced from Phase 3). The user's role + permissions are loaded once per request (`User.effective_permissions`; an inactive role grants nothing); check permissions with `has_permission(user_or_role, code)`, never role codes. Guards: unknown code 422, last active super admin 409, role in use 409, privilege escalation 403 (cannot grant permissions / scope / limits beyond one's own role, cannot edit one's own role, may only manage users whose permissions are a strict subset of one's own). Public routes: `/api/health`, `/api/auth/login`. Adding a permission = add it to `PERMISSION_CATALOG` (super_admin gets it automatically via `role_service.ensure_system_roles` at startup) and, if other system roles need it by default, to their seed set and a migration. Tests: `make_user(db, role=UserRole.X or "role_code")` (never forced to change the password; users created through `POST /api/users` are), `set_role_permissions(db, role, add=..., remove=...)`. Frontend permissions come from `/api/auth/me` (`useAuth().hasPermission`; also returns `role` with data scope and limits).
- **Sign-in security (`auth_service`, `api/deps.py`):** `users.must_change_password` (set when an admin creates a user or resets someone else's password, for the env-bootstrapped admin and by CLI `create-admin` unless `--no-force-password-change`; `create_user` itself defaults to off) makes `get_auth_context` answer 403 `password_change_required` on every route. Only `/auth/me`, `/auth/change-password` and `/auth/logout` use `get_auth_context_allow_password_change`; never use that dependency elsewhere. Own password = `POST /auth/change-password` only (current password needed; `PATCH /users/{id}` rejects it with 422). Idle timeout = `system_settings.idle_timeout_minutes` against `user_sessions.last_seen_at`, slid at most once a minute by `touch_session` after CSRF passed (one conditional UPDATE, committed at once). Single active session = system setting OR role flag, applied at login under the user row lock (`_lock_user`); changes work from the next login. Ended sessions keep a `revoke_reason`. Rate limits (`MAX_FAILED_*`): `login_attempts` rows have a `kind` (`LoginAttemptKind`; every limiter must filter on it) and an `identifier_hash` (`hash_login_identifier`), reserved by `_reserve_attempt` under `_lock_attempts` and committed before Argon2 runs. Client address = `deps.client_ip` (right-most `X-Forwarded-For`, only from a private / loopback peer); never read that header elsewhere. Audit: `auth.login`, `auth.login_failed`, `auth.login_blocked`, `auth.logout`, `user.password_change(_failed)`; never store typed identifiers or passwords. The two security settings also need `users:manage`. Frontend: `features/auth/session.ts` (`startSession` / `endSession` / `signOut`, messages to other tabs, the pending state of a failed sign-out, the global 401 / `password_change_required` handler) and `IdleSessionGuard.tsx` (activity shared between tabs, keep-alive, one-minute warning); new sign-in or sign-out code must go through `startSession` / `signOut`.
- **Cost redaction (`costs:read`):** cost prices, stock values, COGS, margins, PO prices and PPV are null (CSV: empty) for users without `costs:read` (held by super_admin, owner_admin, branch_manager, accountant). Routers that serialize item / stock / sales / purchasing data use `route_class=cost_redacting_route(...)` (`app/api/redaction.py`), which nulls the keys in `cost_redaction.INVENTORY_COST_FIELDS` (`PURCHASE_ORDER_COST_FIELDS` on purchase orders) in every JSON response; dict/CSV report rows and other outputs call `cost_redaction.redact_costs(rows, user)` before rendering. A new cost-type output key must be added to the field set (and to `frontend/src/lib/costs.ts` `COST_FIELDS`); a new router exposing costs must use the route class. Writes: call `assert_can_write_costs(payload, user)` (403 when a cost field is sent non-null). GL statements are not redacted (`accounting:read` implies seeing COGS). Payables / purchase returns / recurring templates / PO advances are cost-gated by permission instead: `COST_BEARING_PERMISSIONS` (`app/domain/permissions.py`) require `costs:read` on the same role (role create/update 422); a new permission whose screens show vendor prices must join that set (and `COST_BEARING_PERMISSIONS` in `lib/costs.ts`). Frontend: `useCanSeeCosts()` hides cost columns/inputs and leaves cost fields out of requests; never derive margins from hideable fields.
- **GL posting engine:** `accounting_service.create_and_post_journal_entry(db, *, entry_date, memo, lines: list[JournalLineInput], source_type: JournalSourceType, source_id, actor_id, commit=True, ...)` — validates ≥2 lines, debits == credits, open period (`resolve_open_period_for_date` checks period + fiscal year status), locks accounts `FOR UPDATE`. Used by `payables_service`, `expense_return_service`, `purchasing_service`, `opening_import_service`, `sales_service`, `sales_return_service`, `transfer_service`, `stock_adjustment_service`, `banking_service`, `shipment_service`, `fixed_asset_service`. **Never insert `journal_lines` directly anywhere else.**
- **Immutability:** posted journals, vendor bills, vendor payments, expenses, purchase returns, posted sales invoices, customer payments, sales returns, bank transactions, reconciliations, depreciation runs and fixed-asset disposals are reversed/voided (new linked entry/doc), never edited or deleted; drafts may be updated/deleted. `JournalStatus`: draft/posted/reversed. Period close via `accounting:close_period`, reopen via `accounting:reopen_period` (super_admin only) (`accounting_service.close_accounting_period` / `reopen_accounting_period`).
- **Sales / AR (`sales_service.py`, `sales_return_service.py`):** customers are `recipients` rows (no separate customers table); quotations convert to draft invoices; invoice posting = Dr AR / Cr Sales (+ COGS/Inventory when stock items ship); credit-limit check needs `sales:override_credit_limit`; customer payments carry explicit allocations to open invoices; sales returns restock good items at historical COGS (defective = shrinkage) and reverse revenue/AR. `reconcile_receivables(db)` checks AR subledger vs GL.
- **Transfers (`transfer_service.py`):** draft → in_transit → partially_received/received (or shortfall_closed/cancelled); dispatch moves stock to in-transit, receipt lands it at destination, shortfall needs `stock:transfer_shortfall`; GL postings through `transfer_service`/`stock_adjustment_service`.
- **Banking (`banking_service.py`):** bank accounts are GL accounts with `account_subtype == cash_bank` (`AccountSubtype.CASH_BANK`); `bank_transactions` (deposit/withdrawal/transfer) post journals; statement reconciliation sessions (`bank_reconciliations` + lines) mark cleared journal lines across all modules, then complete/void.
- **Stock ledger:** `inventory_service.apply_stock_movement` is the only writer of `stock_movements` / `inventory_balances`; `lock_or_create_balance` locks balance rows. Per-warehouse WAC cost: `update_weighted_average_cost` / `unwind_weighted_average_cost`. Reconciliation: `reconcile_balances`, `reconcile_general_ledger`, `reconcile_payables`.
- **Serials:** `serial_units` + `serial_genealogy`; received/factory/custom/finished devices get serials via `sequence_service.next_sequence_codes(db, prefix=..., count=..., width=6)` (locks `serial_sequences` row `FOR UPDATE`; prefixes live in `system_settings`).
- **Idempotency:** `idempotency_service.acquire_idempotency_guard(db, scope=..., key=Idempotency-Key header, request_hash=...)` + `store_idempotency_result(...)`; uses `pg_advisory_xact_lock` + `idempotency_keys`. Used by accounting, payables, expenses/returns, purchasing, shipments, manufacturing, opening import. Use it for new critical mutations.
- **Settings singleton:** `system_settings` row id=1 — currency, document prefixes (incl. quotation `QST-QT`, invoice `QST-INV`, receipt `QST-RCPT`, sales return `QST-SRET`, transfer `QST-XFR`), `allowed_units`, `accounting_go_live_date`, and default GL account FKs (inventory, inventory-in-transit, GRNI, AP, AR, sales, COGS, sales returns, opening equity, retained earnings, inventory adj, bank, PPV, unbilled clearing, SNI). `bootstrap_accounting_defaults(db)` (startup) seeds the default chart of accounts and first fiscal year.
- **Recurring templates (`recurring_service.py`):** `recurring_templates` + `recurring_runs`; run-due generates draft documents for approval (never auto-posts); scheduled runs are gated on owner status (fix `a2316b4`); permissions `recurring:read|write`; UI `features/recurring/RecurringPage.tsx`.
- **Fixed assets (`fixed_asset_service.py`):** `fixed_assets`, `depreciation_runs`, `depreciation_entries`; acquisition (journal entry or already recorded), monthly depreciation runs posting `JournalSourceType.DEPRECIATION` against open periods, run reversal, disposal/undo-disposal, void; permissions `fixed_assets:read|write|depreciate`; UI `features/fixed-assets/FixedAssetsPage.tsx`.
- **Financial reports & Quick Sale (Phase 6):** `app/reports/financial_reports.py` + `api/financial_reports.py` expose P&L, balance sheet, trial balance, account ledger, AR/AP aging, sales by customer/item, purchases by vendor; `services/quick_sale_service.py` + `features/sales/QuickSalePage.tsx`; UI `features/reports/FinancialReportsPage.tsx`.
- **Demo seed & inline quick-add:** `app/seed_demo.py` creates an idempotent demo dataset (~5 records per module) through the real services; `components/common/QuickAddEntity.tsx` + `lib/accounts.ts` provide inline "+ Add new" in master-data dropdowns.
- **Product master (phase 32):** shop products are `ItemType.GOODS`; `component`, modules and finished devices are the inherited assembly types and stay readable, but the pickers only offer Goods and Service. `goods` behaves like `component` (no BOM, no disassembly): use `SIMPLE_PRODUCT_TYPES` (`domain/enums.py`). `inventory_items.status` (`active|discontinued|archived`) is the source; `is_archived` is a **generated column**, never write it. Only active items can be put on or submitted with a purchase order; orders placed earlier can still be received.
- **Units (phase 33, `unit_service.py`):** all quantity, price and cost columns are **per base unit** (`inventory_items.unit_of_measure`). `item_units` holds packs only (no base row). A line typed in a pack also has `entered_unit_code`, `unit_factor`, `entered_quantity`, `entered_unit_price|cost` (NULL = typed in the base unit; CHECKs tie them to the base quantity). Requests send either `entry {unit_code, unit_factor, quantity, unit_price|unit_cost}` or the base fields, never both; build lines with `resolve_entry`. A stale `unit_factor` is 409; the factor of the source line (order, receipt, saved draft) wins for the same unit.
- **Locks:** a row that is locked `FOR UPDATE` after it may have been loaded must be read again: `db.flush()`, then `.with_for_update().execution_options(populate_existing=True)`. Without it SQLAlchemy returns the old values and the later commit overwrites the earlier one. `tests/test_concurrent_documents.py` (`overlap`) tests this with two sessions. Documents call `hold_items` / `resolve_quantity` (key-share lock on items), so a base unit cannot change under them; `lock_item` waits for it.
- **Prices (phase 34):** `item_prices` holds dated, VAT-inclusive prices per item, unit (`item_unit_id` NULL = base unit), tier and branch (`branch_id` NULL = head office). `inventory_items.selling_price` is no longer a stored column: it reads today's head-office retail price. **`price_list_service.py` is the only writer** (grid, CSV, item form, variants, import); it closes and opens rows and writes the audit log.
  - Reading: `pricing_service.py` resolves the price: customer's tier, then retail; in each, branch before head office and exact unit before base price x factor ("Calculated"). A missing price stays empty or gives 422. **Never fall back to cost.** Use `business_today()` (Asia/Dhaka) for pricing dates.
  - Minimum price: every path that writes sales lines calls `enforce_minimum`, and `_post_sales_invoice_locked` always calls it again with today's minimum. Below it needs `sales:min_price_override` (super_admin) plus a reason. A blank minimum inherits the next row in the price order, capped at the row's own price; 0 = none (`PriceBook.minimum`, not rounded; `line_minimum` = whole packs x pack minimum + remaining pieces x piece minimum). An approval holds only for an identical line and while the minimum is not raised. Without `costs:read` the refusal lists SKUs only: never add line numbers or counts. The amount is shown only with `costs:read` (error text, exports, history and audit details too).
  - `item_prices.unit_factor` is the pack size a price was made for. Scale a price or minimum from it, never from the unit's current factor.
  - The factor of a pack cannot change while it has a price today or later (`update_item_unit`, under the item lock).
  - Permissions: `prices:manage` = head-office rows, tiers, item locks, customer price group; `prices:write` = rows of the user's own branches, refused when `inventory_items.price_locked` or `branches.price_lock` is set. First prices of a new item need only `items:write`.
  - Lock order for price writes: idempotency, then the price list advisory lock (`lock_price_list`), then `hold_items`, then branch rows `FOR SHARE`. An item update takes the price list lock before the item row. `tests/test_concurrent_prices.py` tests the races.
- **Unbilled Clearing:** per PO item it is `prebilled_by_po_item`; reversing a bill stores what it took out in `vendor_bill_lines.clearing_released_value`. `reconcile_payables` checks it.
- **Line money:** use the stored `line_total` / `line_subtotal`. **Never rebuild it from base quantity x base price** (1,000.00 / 12 = 83.3333); part of a line = `value_of_part`, credits of returns = `return_credit` (the last part takes exactly what is left). Stock, GRNI and COGS stay base quantity x base cost, and the bill posts the difference to PPV. In the frontend use `lib/units.ts` (`lineFields`, `priceInUnit`, `formatQuantity`) and `components/common/UnitPicker.tsx`; edit forms load `entry` when present.
- **Barcodes (phase 35, `barcode_service.py`, `domain/barcodes.py`):** `barcodes.scan_key` is the normalised lookup value, unique among active rows; compare codes by `scan_key`, never by the raw text. Query it with plain `Barcode.is_active` (`.is_(True)` cannot use the partial index). `item_unit_id` = the code is on that pack (NULL = base unit), so "carton" is not a kind.
  - Lookups go through `find_scan` (one query for a normal code; POS will use it) or `resolve_barcode` (with item detail). Order: barcode, serial, SKU, scale label, then QR text; a serial that is the SKU of another item gives the item. Serials outside the branch scope and shipments (also without `shipments:read`) read like unknown codes; without `items:read` the item is a short `ScanItemOut`. Scans are at most `MAX_SCAN_LENGTH`. A QR text with a barcode never falls back to its SKU.
  - A scale price or quantity sent by the client gets no trust: it is a normal line (unit factor and minimum price checks apply).
  - The factor of a pack cannot change, and the pack cannot be deleted, while it has a barcode. The base unit of an item cannot change while it has a barcode. New codes are added under `lock_item`; incoming serials are checked against barcodes and the other way round. Typed serials always go through `validate_received_serials`: no SKU, no scale label, and a valid product number only with `barcodes:write`.
  - `barcodes:write` is not in the seeded cashier role (owner decision). Do not guard a route cashiers need with it.
  - Frontend: every scan box uses `useScan` + `ScanBox` (queue, Enter never submits); add quantities with `addScan` (exact), never clamp silently and never change the unit of a line that has a cost.
- **Whole units:** test `item.whole_units_only`, not `unit_of_measure == "pcs"`.
- **Brands (`brand_service.py`, `/api/brands`):** `inventory_items.brand_id` → `brands`; names are unique by `match_key` (`domain/text.py`: case and spacing ignored). Free text (import, seeds) goes through the brand resolver, never straight to a column. New names need `categories:write`; inactive brands cannot be chosen for new items.
- **Variants (`variant_service.py`, `/api/variant-groups`):** each variant is its own item/SKU in an `item_variant_groups` row (axes size, colour, material); stock, cost and barcodes are per item. New variants start with cost 0 and no stock.
- **Item photos (`item_image_service.py`, `image_storage.py`):** uploads are checked, turned upright, stripped of metadata and re-encoded under generated names; replaced files are kept on disk. `encode_webp` always needs `DimensionLimits` (JPEG 60 megapixels, decoded at a reduced scale; other formats 16) and runs at most two at a time per process, because Pillow needs four bytes per pixel.
- **Request size:** `core/body_limit.py` answers 413 before sign-in above max(`ATTACHMENT_MAX_UPLOAD_MB`, 15) + 5 MB; `deploy/Caddyfile` has the same limit (`request_body max_size 20MiB`), raise both together.
- **Text and price input:** catalogue request bodies inherit `CatalogueRequest` (refuses NUL) and use `ItemName` / `CategoryName` / `BrandName` / `Price` from `schemas/catalogue.py`; outside schemas use `domain.text.clean_name`. Prices round to four decimals and must fit `numeric(14,4)`.
- **Lock order for catalogue writes:** SKU → category → brand (advisory locks) → item row `FOR UPDATE` → `item_units`. VAT % and HS code are only stored; no posting uses them.
- **Audit:** `audit_service.record_audit(db, actor_id=..., action=..., entity_type=..., entity_id=..., details={...})` → `audit_logs` (actor, action, entity, JSON details, created_at).
- **Maker-checker stock adjustments:** `stock_adjustment_service` — requester cannot approve their own request while another active user holding `stock:adjust` exists; sole-approver self-approval is flagged (`self_approved_sole_admin`).
- **Money:** `Numeric` columns + `decimal.Decimal`; quantize with `accounting_service.quantize_money` / `inventory_service.quantize_cost`. Never use float.
- **Frontend:** API calls only through `apiRequest` (`@/lib/api`); server state via TanStack Query; forms RHF + Zod; money via `lib/currency.ts`; CSV export `lib/csvExport.ts`; print via `lib/printHtml.ts`; permission-gated buttons via `useAuth().hasPermission("x:y")`. Pages are large (600–1500 lines) — read ranges, not whole files.
- **Backend tests:** `tests/conftest.py` drops/recreates `public` schema of `qistarah_inventory_test`, runs Alembic `head`, truncates tables before each test. Fixtures: `db_session`, `client` (sync `TestClient`, `get_db` overridden), helpers `make_user(db, username=..., role=UserRole.X)` and `login_client(client, username)` → `{"X-CSRF-Token": ...}` headers. Mirror the phase test closest to your change: `tests/test_erp_phase2_purchasing_ap_expenses.py`, `test_erp_phase3_sales_ar_quotations.py`, `test_erp_phase4_transfers_adjustments.py`, `test_erp_phase5_banking.py`, `test_erp_phase5_recurring.py`, `test_erp_phase5_fixed_assets.py`, `test_erp_phase6_reports_quick_sale.py`, `test_erp_review_fixes.py`.

## Invariants — never break

1. Every posted journal entry balances (sum debits == sum credits) and only posts into an OPEN period/fiscal year.
2. Posted documents/journals are immutable; corrections are reversals/returns referencing the original.
3. Stock balances always equal the sum of their movements; WAC cost is updated on receipt and unwound on reversal.
4. Serial genealogy is append-only: consumed/assembled/shipped/disassembled serials keep their lineage.
5. Exact money: `Decimal`/`Numeric` only, quantized via existing helpers.
6. Every route except `/api/health` and `/api/auth/login` requires auth, and every business route declares a `require_permission(...)` dependency; unsafe requests require CSRF.
7. Critical mutations remain idempotent where already guarded; audit log written for admin/security/accounting actions.
8. Model changes ship with an Alembic migration and an import in `app/models/__init__.py`.

## How to work here

- Read `docs/HANDOVER.md` first for current status and next steps. Build one `docs/ROADMAP.md` phase at a time, on a feature branch (e.g. `phase-1/branches`); keep `main` releasable. For an unfamiliar area, use the `codebase-explorer` subagent or read `api/<domain>.py` → `services/<domain>_service.py` → `models` → page.
- Plan before implementing new modules or accounting flows (`erp-architect` subagent or plan mode). Implement by mirroring the closest existing module: migration → model (+ `models/__init__.py`) → schema → service → router → tests → frontend (types → page → route).
- Useful global agents: `erp-architect`, `erp-module-builder`, `accounting-reviewer` (GL/AP/AR changes), `erp-security-reviewer` (auth/permissions/endpoints), `erp-test-writer` (new-module invariant tests), `erp-unit-regression-tester` (unit tests, bug-fix regression tests, characterization before refactors, suite triage), `codebase-explorer`.
- Verify with `uv run pytest -q`, `uv run ruff check .`, `uv run mypy app`, and on the frontend `pnpm typecheck`, `pnpm lint`, `pnpm build`. Report exact commands and results.
- Update `USER_GUIDE.md` for user-facing changes and `docs/HANDOVER.md` when phase status changes. Do not commit or push unless asked.
- **Verification output discipline:** command output enters context even on success. Run targeted/quiet checks (`uv run pytest tests/<file> -q --tb=short`, `uv run ruff check . --output-format concise`); for big output redirect to a log and show only the exit code + last ~40 lines or error lines, e.g. `pnpm build *> build.log; "exit=$LASTEXITCODE"; Get-Content build.log -Tail 40`. Report command + exit code + counts, not full logs. Details: `erp-core-conventions` → Verification output discipline.

## Gotchas

- **Sibling project on the same PC:** the original Qistara app lives in `D:\Qistara_Tech` and uses ports 80/443 (Caddy), 8000 (backend), 5173 (Vite) and Postgres **5433**. This project is deliberately offset: Postgres **5434** (compose project `qistarah`, container `qistarah-postgres-1`), backend **8001**, Vite **5174**, Caddy **8080/8443**. Never point this repo at 5433 or the `qistara_*` databases, and never hardcode 5432.
- Databases: `qistarah_inventory` (dev) and `qistarah_inventory_test` (pytest). Cookies are `qistarah_session` / `qistarah_csrf`, so both apps can be logged in on localhost at once.
- `pytest` drops and recreates the `public` schema of `qistarah_inventory_test` on session start — never point `DATABASE_URL` at real data when testing, and never run two suites on the same database at once. `QISTARAH_TEST_DB` selects another test database (must start with the default name `qistarah_inventory_test`; created when missing); `tests/run_parallel.py` uses `..._test_1` to `..._test_4`. Tests with their own engine must use `conftest.resolve_test_db_name`, not a fixed name. App startup inside tests no longer touches the dev database.
- Backend on host reads the repo-root `.env`; containers get env from `docker-compose.yml`. `.env` is gitignored — never print or commit secrets. `deploy/backup/dumps/` and `data/` may contain copies of the original project's data: gitignored, never commit them.
- Production compose (`deploy/docker-compose.prod.yml`) uses project `qistarah`, external volumes `qistarah_pgdata` / `qistarah_attachments`, and images `misbah7172/qistarah:backend|web`. CI (`.github/workflows/docker-publish.yml`) publishes on push to `release` and needs `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` secrets in this repo.
- Prettier is **not** a project dependency — don't run `npx prettier` (it downloads one and reformats whole files). ESLint via `pnpm lint` only.
- No frontend tests yet. The Starlette/httpx and Alembic warnings in pytest output are harmless.
