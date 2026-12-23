# CLAUDE.md — Qistarah Inventory

Guidance for Claude Code in this repo. Current state, open work and next steps: **`docs/HANDOVER.md`**.

## What this is

Qistarah Inventory — internal, **single-company** inventory / light-ERP system for Qistarah Tech: item catalogue, BOMs, manufacturing & disassembly with serial genealogy, barcodes & label printing, stock ledger with warehouse WAC and in-transit transfers, shipments, purchase orders, sales (quotations, sales invoices, customer payments, sales returns, quick sale), and accounting (GL, AP, AR, banking reconciliation, fixed assets & depreciation, recurring templates, financial statements and reports). Original specs (historical, not current truth): `qistarah-inventory-prompt.md` (core app) and `writing-block.md` (shipments). User manual: `USER_GUIDE.md`.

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
  app/domain/              enums.py (all StrEnums/statuses), permissions.py (ROLE_PERMISSIONS), *_rules.py
  app/core/                config.py (reads repo-root .env), database.py (engine/SessionLocal/get_db),
                           security.py (cookies/hashing), exceptions.py, logging.py
  app/reports/*.py         report queries exposed by api/reports.py (21 endpoints) and
                           api/financial_reports.py (9: P&L, balance sheet, trial balance,
                           account ledger, AR/AP aging, sales by customer/item, purchases by vendor)
  app/cli.py               `create-admin` CLI;  app/seed_demo.py: idempotent demo dataset seeder
  alembic/versions/        20 committed migrations (through phase 22, fixed assets);
                           head = a9b4c7d6e380 (phase 22)
  tests/                   26 pytest files, 57 test functions, real PostgreSQL test DB
                           (do not run two suites at once)
frontend/src/
  routes/router.tsx        all app routes
  features/<domain>/       pages: accounting, items, payables, purchasing, sales (incl. QuickSale),
                           banking, fixed-assets, recurring, shipments, scanner, manufacturing,
                           boms, reports (incl. FinancialReportsPage), users, inventory,
                           movements, auth
  components/ui/           shadcn primitives; components/common (QuickAddSelects, ConfirmDeleteDialog...)
  lib/api.ts               apiRequest(): prefixes /api, credentials include, adds CSRF header, ApiError
  types/api.ts             hand-written TS types mirroring backend schemas
deploy/                    Caddyfile, Caddy.Dockerfile, backup/backup.ps1 + backup.sh
docs/HANDOVER.md           state, commands, gotchas, next steps (read this for current work)
docs/SESSION-NOTES.md      continuation brief from the 2026-12-21 setup session (may go stale)
```

## Commands

```powershell
# Backend (run from backend/)
uv sync --dev
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000     # docs at http://127.0.0.1:8000/docs
uv run pytest -q            # needs Postgres up; uses DB qistarah_inventory_test from root .env
uv run pytest tests/test_payables.py -q             # targeted
uv run ruff check .         # line-length 100, rules E,F,I,B,UP
uv run mypy app             # strict
uv run python -m app.cli create-admin --username admin --email admin@qistarah.local --full-name "Admin User" --password "<pw>"
uv run python -m app.seed_demo                      # demo data (idempotent)

# Frontend (run from frontend/)
pnpm install
pnpm dev                    # :5173, proxies /api -> http://127.0.0.1:8000
pnpm typecheck              # tsc -b --noEmit
pnpm lint                   # eslint .
pnpm build                  # tsc -b && vite build

# Full stack
docker compose up -d postgres
docker compose up --build -d   # caddy :80, backend internal :8000, postgres host 5433 (see .env POSTGRES_PORT)
```

## Architecture & conventions (actual codebase — follow these)

- **Single-company system. There are no `company_id` / tenant columns. Do not add tenancy scoping.** (The globally installed `erp-*` skills describe multi-tenant async systems; ignore their tenancy/async/layout parts here, keep their accounting, immutability, locking and testing principles.)
- **Layering:** `api/<domain>.py` (thin sync `def` endpoints, `Depends(require_permission(...))`, `Depends(get_db)`) → `services/<domain>_service.py` (business logic, row locking, `db.commit()`). Routers call services directly; there is no repository layer.
- **Errors:** raise `NotFoundError` 404, `ConflictError` 409, `ValidationDomainError` 422, `ForbiddenError` 403, `UnauthorizedError` 401 (`app/core/exceptions.py`); handler returns `{"detail": message}`.
- **Auth/RBAC:** session cookie + CSRF enforced in `app/api/deps.py` (`get_auth_context`, `get_current_user`, `require_permission`). Permissions are static strings `resource:action` (e.g. `payables:post`, `accounting:close_period`, `stock:adjust_request`) mapped to roles in `app/domain/permissions.py` (`ROLE_PERMISSIONS`; roles: `admin`, `inventory_manager`, `operator`, `viewer`). Public routes: `/api/health`, `/api/auth/login`. Permission groups added by ERP phases: `sales:read|write|post|override_credit_limit`, `sales_returns:write`, `banking:read|write|reconcile`, `stock:transfer_shortfall`, `recurring:read|write`, `fixed_assets:read|write|depreciate`. Adding a permission = add code to `ROLE_PERMISSIONS` for the right roles. Frontend permissions come from `/api/auth/me` (`useAuth().hasPermission`).
- **GL posting engine:** `accounting_service.create_and_post_journal_entry(db, *, entry_date, memo, lines: list[JournalLineInput], source_type: JournalSourceType, source_id, actor_id, commit=True, ...)` — validates ≥2 lines, debits == credits, open period (`resolve_open_period_for_date` checks period + fiscal year status), locks accounts `FOR UPDATE`. Used by `payables_service`, `expense_return_service`, `purchasing_service`, `opening_import_service`, `sales_service`, `sales_return_service`, `transfer_service`, `stock_adjustment_service`, `banking_service`, `shipment_service`, `fixed_asset_service`. **Never insert `journal_lines` directly anywhere else.**
- **Immutability:** posted journals, vendor bills, vendor payments, expenses, purchase returns, posted sales invoices, customer payments, sales returns, bank transactions, reconciliations, depreciation runs and fixed-asset disposals are reversed/voided (new linked entry/doc), never edited or deleted; drafts may be updated/deleted. `JournalStatus`: draft/posted/reversed. Period close/reopen via `accounting:close_period` (`accounting_service.close_accounting_period` / `reopen_accounting_period`).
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
- **Audit:** `audit_service.record_audit(db, actor_id=..., action=..., entity_type=..., entity_id=..., details={...})` → `audit_logs` (actor, action, entity, JSON details, created_at).
- **Maker-checker stock adjustments:** `stock_adjustment_service` — requester cannot approve their own request while another active admin exists; sole active admin self-approval is flagged (`self_approved_sole_admin`).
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

- Read `docs/HANDOVER.md` first for current status and next steps. For an unfamiliar area, use the `codebase-explorer` subagent or read `api/<domain>.py` → `services/<domain>_service.py` → `models` → page.
- Plan before implementing new modules or accounting flows (`erp-architect` subagent or plan mode). Implement by mirroring the closest existing module: migration → model (+ `models/__init__.py`) → schema → service → router → tests → frontend (types → page → route).
- Useful global agents: `erp-architect`, `erp-module-builder`, `accounting-reviewer` (GL/AP/AR changes), `erp-security-reviewer` (auth/permissions/endpoints), `erp-test-writer` (new-module invariant tests), `erp-unit-regression-tester` (unit tests, bug-fix regression tests, characterization before refactors, suite triage), `codebase-explorer`.
- Verify with `uv run pytest -q`, `uv run ruff check .`, `uv run mypy app`, and on the frontend `pnpm typecheck`, `pnpm lint`, `pnpm build`. Report exact commands and results.
- Update `USER_GUIDE.md` for user-facing changes and `docs/HANDOVER.md` when phase status changes. Do not commit or push unless asked.
- **Verification output discipline:** command output enters context even on success. Run targeted/quiet checks (`uv run pytest tests/<file> -q --tb=short`, `uv run ruff check . --output-format concise`); for big output redirect to a log and show only the exit code + last ~40 lines or error lines, e.g. `pnpm build *> build.log; "exit=$LASTEXITCODE"; Get-Content build.log -Tail 40`. Report command + exit code + counts, not full logs. Details: `erp-core-conventions` → Verification output discipline.

## Gotchas

- Host PostgreSQL is on **port 5433** (`.env` → `POSTGRES_PORT=5433`, `DATABASE_URL=...@localhost:5433/qistarah_inventory`) because 5432 is used by another project. Never hardcode 5432.
- `pytest` drops and recreates the `public` schema of `qistarah_inventory_test` on session start — never point `DATABASE_URL` at real data when testing.
- Backend on host reads the repo-root `.env`; containers get env from `docker-compose.yml`. `.env` is gitignored — never print or commit secrets.
- Full stack Docker containers may already be running (`docker ps`): caddy `:80`, backend `:8000` internal, postgres `:5433` host.
- **Dev DB is at Alembic head `a9b4c7d6e380` (phase 22)** as last verified on 2026-12-21. Another session may still be editing the repo: check `git status` / `git log` before building on fresh changes. Never run pytest while another session may be testing — both runs drop/recreate the `public` schema of the shared `qistarah_inventory_test` DB, causing `UndefinedTable`/deadlock failures.
- `No frontend tests / no CI` exist yet. The Starlette/httpx and Alembic warnings in pytest output are harmless.
- `qistarah-inventory-prompt.md` and `writing-block.md` are original specs (historical). Code + `USER_GUIDE.md` are current truth.
