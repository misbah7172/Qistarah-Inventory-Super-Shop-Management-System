# HANDOVER.md — Qistarah Inventory

> Living handover doc. Update it whenever project state or priorities change. Keep it factual and current: stale notes are worse than none.
> Detailed rules for working in this repo live in `../CLAUDE.md`.

**Last updated:** 2026-12-21 (evening) · **Handed over from:** Antigravity (Gemini) → Claude Code · **Repo:** `D:\Qistarah_Tech`

> **The repo was moving concurrently.** Another session committed ERP Phases 5b, 5c, 6, the demo seed and inline quick-add while this doc was refreshed. Re-check `git log --oneline -10` and `git status --short` before relying on details below.

## 1. What this is

Qistarah Inventory is Qistarah Tech's internal, **single-company** inventory and light-ERP web app. It tracks a catalogue of components, custom modules, factory modules, finished devices and services; runs BOMs, manufacturing/assembly/disassembly with serial genealogy, barcodes and label printing, a stock ledger with per-warehouse weighted-average cost and in-transit warehouse transfers, shipments and returns, purchase orders and receiving, sales (quotations, sales invoices, customer receipts, sales returns, quick sale), and accounting (chart of accounts, journals, fiscal periods, opening balances, accounts payable, accounts receivable, banking & statement reconciliation, fixed assets & depreciation, recurring templates, financial statements and reports).

It is **not multi-tenant** (no company/organisation scoping).

## 2. Current state (verified 2026-12-21 at commit `f8f218a`)

- **Git:** branch **`feat/erp-phase6-reports`** at `f8f218a` (`feat(ui): inline "+ Add new" in master-data dropdowns`), in sync with `origin/feat/erp-phase6-reports`, **18 commits ahead of `main`** (`b743951`), not merged. Earlier branches `feat/erp-phase1-*`, `feat/erp-phase2-*`, `feat/erp-phase3-sales-ar-quotations`, `feat/erp-phase4-transfers-adjustments`, `feat/erp-phase5-banking-recurring-fixed-assets`, `fix/erp-review-ledger-integrity`, `feat/item-clone-workflow`, `feat/inline-adds-and-stock-adjustment` are pushed to `origin`. Remote: `github.com/misbah7172/Qistarah-Inventory-Management-System`.
- **Docs branch:** `CLAUDE.md`, `docs/HANDOVER.md`, `docs/SESSION-NOTES.md` are committed on `docs/claude-code-handover` (branched from `feat/erp-phase6-reports`), not merged.
- **Commits on this branch after Phase 5a (`223b9ce`):** `b783ce8` Phase 5b recurring templates; `8cc536d` Phase 5c fixed assets & depreciation; `bdee706` sidebar scroll fix; `a2316b4` gate scheduled recurring runs on owner status + harden CSV exports; `4bdd545` Phase 6 financial statements, aging, sales/purchase reports and Quick Sale; `e143f57` demo seed; `f8f218a` inline "+ Add new" quick-add in master-data dropdowns.
- **Schema:** **20** Alembic migrations (through phase 22, fixed assets). Code head = **`a9b4c7d6e380`** (phase 22). **Dev DB `qistarah_inventory` is at head `a9b4c7d6e380`** (verified with `uv run alembic current`).
- **Docker stack:** running — `qistarah_tech-postgres-1` (postgres:16-alpine, host **5433**→5432), `qistarah_tech-backend-1` (internal :8000, healthy), `qistarah_tech-caddy-1` (:80/:443).
- **Backend checks:** **26** test files, **57** test functions. No clean full-suite result for Phases 3–6 is recorded in this handover (the last recorded clean full run was 39 passed at Phase 2; a run during Phase 5b collided with another session's pytest and was invalid). Ruff/mypy results not recorded. Run `uv run pytest -q`, `uv run ruff check .`, `uv run mypy app` when the repo is quiet.
- **Frontend checks:** `pnpm typecheck` was clean at Phase 2; `pnpm lint`/`pnpm build` not re-run/recorded since. No frontend test runner and no CI workflows exist.
- **Databases in the Postgres container:** `qistarah_inventory` (dev) and `qistarah_inventory_test` (pytest; schema rebuilt from migrations at each test session).

### Module status

| Area | Status | Where |
|---|---|---|
| Auth, users, roles, settings, audit log | Done | `api/auth.py`, `api/users.py`, `api/settings.py`, `api/deps.py`, `domain/permissions.py` |
| Item catalogue & 5 item types, categories, locations, clone/batch, QR add, inline quick-create | Done | `api/items.py`, `api/categories.py`, `api/locations.py`, `services/catalogue_service.py`, `components/common/QuickAddEntity.tsx`, `lib/accounts.ts` |
| Stock ledger, receive/transfer/adjust, reversals, balances, movements, per-warehouse WAC | Done | `services/inventory_service.py`, `api/inventory.py`, `api/movements.py` |
| Serials, genealogy, barcodes, label printing, scanner | Done | `services/manufacturing_service.py`, `barcode_service.py`, `api/barcodes.py`, `api/serials.py`, `features/scanner/` |
| BOMs, compositions, manufacturing, assembly, disassembly | Done | `services/bom_service.py`, `manufacturing_service.py`, `disassembly_service.py` |
| Stock adjustments with maker-checker approval; GL postings (Phase 4) | Done | `services/stock_adjustment_service.py`, `api/inventory.py`, `features/items/StockAdjustmentsPage.tsx` |
| Recurring services / subscriptions | Done (phase 12) | `services/subscription_service.py`, `api/service_subscriptions.py` |
| Shipments, recipients, tracking events, returns, packing slips/labels, shipment reports | Done (phase 8) | `services/shipment_service.py`, `recipient_service.py`, `api/shipments.py`, `api/recipients.py` |
| Purchase orders + receiving, over-receive permission, serial receiving traceability | Done (phases 10, 13) | `services/purchasing_service.py`, `api/purchase_orders.py` |
| **Accounting (ERP Phase 1):** chart of accounts + default bootstrap, fiscal years & periods, manual journals, GL reconciliation, opening CSV import, warehouse WAC views | Done (phase 15) | `services/accounting_service.py`, `opening_import_service.py`, `api/accounting.py`, `api/opening_import.py`, `features/accounting/` |
| **Payables (ERP Phase 2):** vendor bills, vendor payments + allocations, expenses, purchase returns, PO receiving GL, payables reconciliation | Done (phase 16) | `services/payables_service.py`, `expense_return_service.py`, `api/payables.py`, `api/expenses.py`, `features/payables/` |
| **Sales / AR (ERP Phase 3):** customers on `recipients`, quotations, sales invoices (+ COGS), customer payments, sales returns, credit-limit override, receivables reconciliation | Done (phase 17, `b4c8d2e1f930`) | `services/sales_service.py`, `sales_return_service.py`, `api/sales.py`, `features/sales/` |
| **Transfers & GL stock adjustments (ERP Phase 4)** | Done (phase 18, `c5d9e3f2a840`) | `services/transfer_service.py`, `api/transfers.py`, `features/inventory/StockTransfersPage.tsx` |
| **Review fixes (Phase 19):** pre-billed receipt matching, billed-qty on purchase returns, AP segregation / ledger-integrity fixes | Done (`d6e1f4a3b950`) | `tests/test_erp_review_fixes.py`, touches `purchasing_service`, `payables_service`, `expense_return_service`, `inventory_service`, `accounting_service` |
| **Banking (ERP Phase 5a):** bank accounts (GL subtype `cash_bank`), transactions + reversal, bank register, statement reconciliation | Done (phase 20, `e7f2a5b4c160`) | `services/banking_service.py`, `api/banking.py`, `features/banking/` |
| **Recurring transactions (ERP Phase 5b):** templates generate draft journals/bills/invoices for approval; run-due; scheduled runs gated on owner status | Done (phase 21, `f8a3b6c5d270`) | `models/recurring.py`, `services/recurring_service.py`, `api/recurring.py`, `features/recurring/RecurringPage.tsx`, `tests/test_erp_phase5_recurring.py` |
| **Fixed assets & depreciation (ERP Phase 5c):** asset register, acquisition (journal or already recorded), monthly depreciation runs posting `JournalSourceType.DEPRECIATION`, run reversal, disposal/undo, void | Done (phase 22, `a9b4c7d6e380`) | `models/fixed_assets.py`, `services/fixed_asset_service.py`, `api/fixed_assets.py`, `features/fixed-assets/FixedAssetsPage.tsx`, `tests/test_erp_phase5_fixed_assets.py` |
| **Financial reports & Quick Sale (ERP Phase 6):** P&L, balance sheet, trial balance, account ledger, AR/AP aging, sales by customer/item, purchases by vendor; Quick Sale flow | Done (migration unchanged, phase 22 head) | `app/reports/financial_reports.py` (650), `api/financial_reports.py` (9 endpoints), `services/quick_sale_service.py`, `features/reports/FinancialReportsPage.tsx`, `features/sales/QuickSalePage.tsx`, `tests/test_erp_phase6_reports_quick_sale.py` |
| Reports (21 endpoints in `api/reports.py`: stock, genealogy, shipments, valuation, PO, services) | Done | `app/reports/*.py`, `api/reports.py`, `features/reports/` |
| Demo seed + inline "+ Add new" quick-add | Done | `app/seed_demo.py` (`tests/test_seed_erp_demo.py`), `components/common/QuickAddEntity.tsx`, `lib/accounts.ts` |

**Working end-to-end today (committed through `f8f218a`):** sign in → catalogue/items/BOMs (with inline quick-adds) → manufacture/assemble/disassemble → stock + serials + barcodes/labels → purchase order → receive → vendor bill → post to GL → vendor payment → expenses → purchase returns → quotations → sales invoice → post to GL → customer payment → sales returns → quick sale → warehouse transfers → stock adjustments with GL → bank transactions & reconciliation → recurring templates → fixed assets & depreciation → financial statements/aging/sales-purchase reports → accounting pages → shipments/returns.

### Not implemented yet (known gaps)

- No frontend automated tests, no CI pipeline, no DB-level triggers protecting posted journals/audit rows (guard is in the service layer).
- Full-suite/pytest, ruff, mypy, frontend lint/build baseline for Phases 3–6 is not recorded here — verify and record.
- Production hardening items (real `SECRET_KEY`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE`, `SITE_ADDRESS`, explicit `CORS_ORIGINS`, least-privilege DB role) depend on deployment `.env`; not audited here.
- No server-side scheduled job runner is documented for recurring `run-due` (endpoint exists: `POST /api/recurring/run-due`); scheduled runs require an external trigger and owner-status gating is enforced in the service.

## 3. How to run it

Prerequisites: Python 3.12+ with `uv`, Node + `pnpm`, Docker (optional for full stack). The repo-root `.env` already exists locally (gitignored) and points at Postgres on **localhost:5433**.

```powershell
# 1) Database (host port from .env: 5433)
docker compose up -d postgres

# 2) Backend — from backend/
uv sync --dev
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000      # Swagger: http://127.0.0.1:8000/docs

# 3) Frontend — from frontend/  (http://localhost:5173, /api proxied to 127.0.0.1:8000)
pnpm install
pnpm dev

# Checks
cd backend;  uv run pytest -q ; uv run ruff check . ; uv run mypy app
cd frontend; pnpm typecheck ; pnpm lint ; pnpm build

# Admin user / demo data
cd backend
uv run python -m app.cli create-admin --username admin --email admin@qistarah.local --full-name "Admin User" --password "<strong-password>"
uv run python -m app.seed_demo        # idempotent demo dataset (~5 records per module)

# Full stack containers
docker compose up --build -d           # Caddy on :80, backend internal :8000, Postgres host :5433
```

**Environment variables** (names only — values live in the gitignored `.env` / deployment secrets): `APP_NAME`, `APP_ENV`, `APP_HOST`, `APP_PORT`, `LOG_LEVEL`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`, `DATABASE_URL`, `SECRET_KEY`, `SESSION_TTL_HOURS`, `COOKIE_SECURE`, `COOKIE_SAMESITE`, `CORS_ORIGINS`, `BOOTSTRAP_ADMIN_USERNAME/EMAIL/PASSWORD/FULL_NAME`, `SITE_ADDRESS`, `BACKUP_DIR`, `BACKUP_RETENTION_DAYS`.

**Ports:** frontend dev `5173` · backend `8000` · Caddy `80`/`443` · Postgres host `5433` (container `5432`; 5432 on the host belongs to another project — do not reuse it).

**Backup/restore:** `deploy/backup/backup.ps1` (Windows Task Scheduler) / `backup.sh` (cron) → `pg_dump -Fc` + SHA-256 + retention; restore steps in `README.md`.

## 4. Architecture in 10 lines

- **Modular monolith:** FastAPI routers `app/api/*.py` (32 files incl. `deps.py`/`__init__.py`) → 27 service modules `app/services/*_service.py` → SQLAlchemy 2.x **sync** models `app/models/*.py` (19 model modules) → PostgreSQL 16. All endpoints are sync `def`; `get_db` yields a `Session`, services call `db.commit()`. All routes under `/api`.
- **Schemas & domain:** Pydantic v2 request/response models in `app/schemas/`; all statuses/enums in `app/domain/enums.py`; static role→permission map `app/domain/permissions.py`; domain rules in `app/domain/{bom_rules,po_rules,shipment_rules}.py`.
- **Auth:** opaque session token in HttpOnly cookie `qistarah_session`, stored hashed in `user_sessions`; double-submit CSRF (`qistarah_csrf` cookie must equal `X-CSRF-Token` header on non-GET); Argon2id passwords; role checks via `require_permission("resource:action")`.
- **Accounting engine:** `accounting_service.create_and_post_journal_entry(...)` is the single writer of `journal_entries`/`journal_lines` for subledgers; validates open fiscal period, ≥2 lines, debits == credits, account locks; `reverse_journal_entry` mirrors entries; `reconcile_general_ledger` checks ledger ties.
- **Subledgers feeding the GL:** purchasing (PO receipts → GRNI/inventory/PPV), payables (bills, payments, expenses, purchase returns), sales (invoices, customer payments, sales returns, COGS), inventory (WAC, adjustments, transfers), banking (bank transactions), fixed assets (acquisition, depreciation `JournalSourceType.DEPRECIATION`, disposal), opening import; recurring templates create **draft** docs only; default GL account mapping stored in the `system_settings` singleton row (`bootstrap_accounting_defaults` seeds COA + first fiscal year at startup).
- **Inventory ledger:** `inventory_service.apply_stock_movement` writes every `stock_movements` row and updates `inventory_balances` under `FOR UPDATE`; WAC per warehouse (`update_weighted_average_cost` / `unwind_weighted_average_cost`); transfers hold stock in-transit until receipt; serials tracked in `serial_units` + append-only `serial_genealogy`.
- **Numbering & idempotency:** `sequence_service.next_sequence_codes` locks a `serial_sequences` row; prefixes come from `system_settings` (PO, BILL, PAY, EXP, PRET, QT, INV, RCPT, SRET, XFR, BNK, FA..., serials). Critical mutations accept an `Idempotency-Key` header handled by `idempotency_service` (`pg_advisory_xact_lock` + `idempotency_keys`).
- **Audit:** `audit_service.record_audit(...)` appends to `audit_logs` (actor, action, entity_type/id, JSON details) in the same transaction.
- **Frontend:** React Router in `routes/router.tsx`, pages in `features/<domain>/` (several 600–1500 line files), TanStack Query for server state, RHF + Zod forms, shadcn/ui, one `apiRequest` wrapper in `lib/api.ts` (adds CSRF header, parses `detail` errors), hand-written API types in `types/api.ts`, permission checks via `useAuth().hasPermission`.
- **Ops:** multi-stage Dockerfiles; `deploy/Caddy.Dockerfile` builds frontend and serves it with Caddy, proxying `/api/*` to `backend:8000`; backup scripts under `deploy/backup/`.

### Repo map

| Path | Contents |
|---|---|
| `backend/app/api/` | routers: accounting, assemblies, auth, banking, barcodes, boms, categories, disassembly, expenses, financial_reports, fixed_assets, health, inventory, items, locations, manufacturing, movements, opening_import, payables, purchase_orders, recipients, recurring, reports, sales, serials, service_subscriptions, settings, shipments, transfers, users (+ `deps.py`) |
| `backend/app/services/` | business logic: accounting, audit, auth, banking, barcode, bom, catalogue, disassembly, expense_return, fixed_asset, idempotency, inventory, manufacturing, opening_import, payables, purchasing, quick_sale, recipient, recurring, sales_return, sales, sequence, settings, shipment, stock_adjustment, subscription, transfer (27 service modules) |
| `backend/app/models/` | accounting, auth, banking, barcode, bom, catalogue, disassembly, fixed_assets, inventory, manufacturing, payables, purchasing, recurring, sales, service_subscription, settings, shipment, stock_adjustment, transfer (all re-exported in `models/__init__.py`) |
| `backend/app/reports/` | `inventory_reports.py`, `purchasing_reports.py`, `shipment_reports.py`, `financial_reports.py` (+ `api/financial_reports.py`) |
| `backend/alembic/versions/` | 20 phase migrations; head `a9b4c7d6e380` (phase 22, fixed assets) |
| `backend/tests/` | 26 pytest modules, 57 test functions (auth/RBAC, barcodes, BOMs+accounting, costing/valuation, delete endpoints, assembly/disassembly, ERP phases 1–6 incl. `test_erp_phase5_recurring.py`, `test_erp_phase5_fixed_assets.py`, `test_erp_phase6_reports_quick_sale.py`, `test_erp_review_fixes.py`, `test_seed_erp_demo.py`, health, inventory ledger, manufacturing, purchase orders, recurring services, reports, serial traceability, service items, shipments, stock adjustments/settings) |
| `frontend/src/features/` | accounting (AccountingPage, OpeningSetupPage), auth, banking (BankingPage, ReconcilePage), boms, fixed-assets (FixedAssetsPage), inventory (Dashboard, StockTransfersPage), items (catalogue, forms, devices, components, modules, services, serials, stock adjustments), manufacturing, movements, payables (bills, vendors, expenses, returns), purchasing (PO list/create/detail/print), recurring (RecurringPage), reports (incl. FinancialReportsPage), sales (Customers, Quotations, SalesInvoices, SalesLineEditor, SalesReturns, QuickSalePage), scanner, shipments, users (settings) |
| `frontend/src/lib/` | `api.ts`, `accounts.ts`, `currency.ts`, `csvExport.ts`, `printHtml.ts`, `qrItemParser.ts`, `serialUtils.ts`, `specUtils.ts`, `utils.ts` |
| `frontend/src/components/common/` | `QuickAddEntity.tsx`, `QuickAddSelects.tsx`, `ConfirmDeleteDialog`, etc. |
| `deploy/` | `Caddyfile`, `Caddy.Dockerfile`, `backup/backup.ps1`, `backup/backup.sh` |
| Root docs | `README.md`, `USER_GUIDE.md`, `qistarah-inventory-prompt.md` (original core spec), `writing-block.md` (shipments spec), `CLAUDE.md`, `docs/HANDOVER.md`, `docs/SESSION-NOTES.md` |

## 5. Data model & contracts

- **Tables by domain** (see `models/__init__.py`): auth — `users`, `user_sessions`, `login_attempts`; catalogue — `categories`, `inventory_items`, `locations`; inventory/mfg — `stock_movements`, `inventory_balances`, `serial_units`, `serial_genealogy`, `serial_sequences`, `assembly_batches`, `assembly_consumptions`, `idempotency_keys`; BOM — `bom_headers`, `bom_lines`, `factory_module_compositions`; disassembly — `disassembly_records`, `disassembly_recoveries`; barcodes — `barcodes`; adjustments — `stock_adjustments`, `stock_adjustment_lines`; shipments/customers — `recipients` (also serves as **customers**), `recipient_addresses`, `shipments`, `shipment_items`, `shipment_serials`, `shipment_tracking_events`, `shipment_returns`, `shipment_return_items`; purchasing — `purchase_orders`, `purchase_order_items`, `purchase_order_receipts`, `purchase_order_receipt_lines`; payables — `vendor_bills`, `vendor_bill_lines`, `vendor_payments`, `vendor_payment_allocations`, `expenses`, `expense_lines`, `purchase_returns`, `purchase_return_lines`; sales — `quotations`, `quotation_lines`, `sales_invoices`, `sales_invoice_lines`, `customer_payments`, `customer_payment_allocations`, `sales_returns`, `sales_return_lines`; transfers — `stock_transfers`, `stock_transfer_lines`, `stock_transfer_receipts`, `stock_transfer_receipt_lines`; banking — `bank_transactions`, `bank_reconciliations`, `bank_reconciliation_lines`; recurring — `recurring_templates`, `recurring_runs`; fixed assets — `fixed_assets`, `depreciation_runs`, `depreciation_entries`; services — `service_subscriptions`; accounting — `accounts`, `fiscal_years`, `accounting_periods`, `journal_entries`, `journal_lines`, `opening_import_batches`; settings — `system_settings` (singleton, id=1), `audit_logs`.
- **Item types:** `component`, `factory_module`, `custom_module`, `finished_device`, `service`. Serialized items get `serial_units`; services are non-stock.
- **Money:** `Numeric` + `Decimal`, quantized by `quantize_money` / `quantize_cost`; display currency default `USD` from `system_settings`.
- **Status machines:** journals draft→posted→reversed; vendor bills draft→posted→(partially_paid→paid)/reversed; expenses & purchase returns posted/reversed; POs draft→ordered→partially_received→received/cancelled; stock adjustments pending→approved/rejected/cancelled; shipments draft→prepared→dispatched→in_transit→out_for_delivery→delivered (plus failed/returned/cancelled); serials in_stock→reserved/consumed_in_assembly/shipped/delivered/returned_*/damaged/scrapped/disassembled; quotations draft→sent→accepted/converted/cancelled/expired; sales invoices draft→posted→(partially_paid→paid)/reversed; sales returns posted/reversed; customer payments posted/reversed; stock transfers draft→in_transit→partially_received→received/shortfall_closed/cancelled; bank transactions posted/reversed; bank reconciliations in_progress→completed/voided; recurring templates active/paused/ended; fixed assets active→fully_depreciated, or disposed/voided (`FixedAssetStatus`); depreciation runs posted→reversed (`DepreciationRunStatus`).
- **API contract:** all routes under `/api`; errors `{"detail": "..."}`; interactive OpenAPI available at `http://127.0.0.1:8000/docs` when the backend runs on the host. Frontend types are hand-written in `frontend/src/types/api.ts` — keep them in sync with `backend/app/schemas/`.

## 6. Conventions & gotchas

- Sync SQLAlchemy everywhere (`Session`, `def` endpoints); don't introduce async sessions. Services commit; routers stay thin.
- Permission codes are `resource:action` in `ROLE_PERMISSIONS` (not `module.resource.action`, not DB-managed roles). Recent groups: `sales:read|write|post|override_credit_limit`, `sales_returns:write`, `banking:read|write|reconcile`, `stock:transfer_shortfall`, `recurring:read|write`, `fixed_assets:read|write|depreciate`. Frontend `hasPermission` is cosmetic — the backend dependency is the enforcement.
- **Single-company:** no `company_id` anywhere; tenancy sections of the global `erp-*` skills do not apply to this repo.
- **Bank accounts** are `accounts` rows with `account_subtype = cash_bank` (`AccountSubtype.CASH_BANK`), not a separate table.
- **Customers are `recipients`** — no separate customers table; deleting a recipient with quotations/invoices/payments/returns is blocked by `recipient_service`.
- New model → add to `app/models/__init__.py`; schema change → Alembic revision on top of current head **`a9b4c7d6e380`**; never edit an applied migration.
- Posted financial documents/journals are reversed, not edited/deleted; drafts only may be updated/deleted. Period must be OPEN on the entry date. Applies to invoices, payments, returns, bank transactions, depreciation runs/disposals, transfers' dispatched stock.
- Recurring templates only generate **draft** documents (never auto-post); scheduled runs are gated on owner status.
- Maker-checker stock adjustments: if an admin requests an adjustment and another active admin exists, a different admin must approve; a sole active admin's self-approval is audited as `self_approved_sole_admin`.
- Host Postgres is on **5433**; dev DB is at Alembic head `a9b4c7d6e380`. Pytest resets `qistarah_inventory_test` (drops public schema) — don't run it with `DATABASE_URL` pointed at real data, and never run it while another session may be testing.
- `BOOTSTRAP_ADMIN_*` and `bootstrap_accounting_defaults` run at app startup (lifespan).
- Frontend page files are very large (some 600–1500 lines) — read with offsets/grep rather than opening whole files. Inline quick-add for master data lives in `components/common/QuickAddEntity.tsx` + `lib/accounts.ts`.
- Original specs (`qistarah-inventory-prompt.md`, `writing-block.md`) predate the ERP phases and contain outdated plans; treat code + `USER_GUIDE.md` as truth.

## 7. Decisions log

| Date | Decision | Why / alternatives |
|---|---|---|
| 2026-12-19 | Initial build in Antigravity: modular monolith FastAPI + sync SQLAlchemy + PostgreSQL 16 + React/Vite/Tailwind/shadcn; cookie sessions + CSRF instead of JWT | Spec in `qistarah-inventory-prompt.md`; single-company internal tool |
| 2026-12-20 | Shipments & recipients extension; maker-checker stock adjustments; inline quick-create controls | `writing-block.md` + follow-up phases 8, 14 |
| 2026-12-20 | ERP Phase 1: default chart of accounts, GL journals, fiscal periods, opening CSV import, per-warehouse WAC valuation | Phase 15 migration `f2a9d3c4b510`; WAC chosen as inventory costing method |
| 2026-12-20/21 | ERP Phase 2: PO receiving GL (GRNI), vendor bills, payments + allocations, expenses, purchase returns, reconciliations | Phase 16 migration `a3b7c9d1e420`; branch `feat/erp-phase2-purchasing-ap-expenses` |
| 2026-12-21 | ERP Phase 3: customers on `recipients`, quotations, sales invoices (+ COGS), customer payments, sales returns | Phase 17 migration `b4c8d2e1f930`; branch `feat/erp-phase3-sales-ar-quotations` |
| 2026-12-21 | ERP Phase 4: in-transit stock transfers and GL-backed stock adjustments | Phase 18 migration `c5d9e3f2a840`; branch `feat/erp-phase4-transfers-adjustments` |
| 2026-12-21 | Review fixes: pre-billed receipts, billed-qty on returns, AP segregation/ledger integrity | Phase 19 migration `d6e1f4a3b950`; branch `fix/erp-review-ledger-integrity` |
| 2026-12-21 | ERP Phase 5a: bank register, bank transactions, statement reconciliation | Phase 20 migration `e7f2a5b4c160`; branch `feat/erp-phase5-banking-recurring-fixed-assets` |
| 2026-12-21 | ERP Phase 5b: recurring transaction templates that create drafts for approval; scheduled runs gated on owner status; CSV export hardening | Phase 21 migration `f8a3b6c5d270`; commit `b783ce8` + fix `a2316b4` |
| 2026-12-21 | ERP Phase 5c: fixed asset register, monthly depreciation runs, disposal; uses `JournalSourceType.DEPRECIATION` | Phase 22 migration `a9b4c7d6e380`; commit `8cc536d` |
| 2026-12-21 | ERP Phase 6: financial statements (P&L, balance sheet, trial balance, ledger), AR/AP aging, sales/purchase reports, Quick Sale | Commit `4bdd545`; no new migration |
| 2026-12-21 | Demo seed through real services; inline "+ Add new" in master-data dropdowns; sidebar scroll fix | Commits `e143f57`, `f8f218a`, `bdee706` |
| 2026-12-21 | Claude Code handover docs (`CLAUDE.md`, `docs/HANDOVER.md`, `docs/SESSION-NOTES.md`) on `docs/claude-code-handover` | Commit on docs branch; no code change |

## 8. Immediate next steps (priority order)

1. **Verify the Phases 3–6 baseline** when no other session is running tests: `uv run alembic upgrade head` (already at head), `uv run pytest -q`, `uv run ruff check .`, `uv run mypy app`, and frontend `pnpm typecheck`, `pnpm lint`, `pnpm build`. Record results here.
2. **Merge `feat/erp-phase6-reports` into `main`** — 18 commits ahead, remote is in sync, docs branch `docs/claude-code-handover` can ride along or be merged separately. Optional branch cleanup for `feat/erp-phase1..5`, `fix/erp-review-ledger-integrity`.
3. **Quality hardening:** add frontend tests (Vitest + RTL + MSW) and a CI workflow (pytest + ruff + mypy + pnpm typecheck/lint/build); consider DB-level protection (privileges/triggers) for posted journals and `audit_logs`.
4. **Deployment hardening:** review production `.env` (real `SECRET_KEY`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE`, `CORS_ORIGINS`, `SITE_ADDRESS`) and rebuild containers so they match `HEAD`. Decide how `POST /api/recurring/run-due` is scheduled in production.
5. Confirm with the user whether any further ERP increment is planned before starting new modules.

## 9. Open questions / risks

- **Concurrent editing:** another Claude/Antigravity session has been committing into this repo throughout the day; re-check git state before starting work and never discard its uncommitted files. **Never run pytest while another session may be testing** — the shared `qistarah_inventory_test` DB has its schema dropped/recreated and produces `UndefinedTable`/deadlock noise.
- No clean full-suite result for Phases 3–6 is recorded in this doc; the 26-file/57-test suite and the 20 migrations up to `a9b4c7d6e380` need a quiet verification pass before merging to `main`.
- No frontend tests or CI; large UI page files (up to ~1500 lines) have no automated protection against regressions.
- Service-layer immutability/period guards rely on all writes going through services; no DB triggers exist yet.
- The global `erp-*` skills were written for a multi-tenant async ERP template; keep them for accounting/locking/testing principles, but this repo's patterns (single-company, sync Session, `resource:action` static permissions, `api/`+`services/` layout) win wherever they differ.

## 10. Where the original build history lives

- **Antigravity plan:** `C:\Users\misba\.gemini\antigravity\brain\940f6337-4c1f-4dde-ba82-e23fb04e59c0\implementation_plan.md` (2026-12-19) — original architecture analysis and 10-phase checklist for core inventory + shipments. **Stale for ERP phases 15+.**
- Git history on this branch (`git log --oneline main..HEAD`, plus `main` and the `feat/*` branches).
- Specs: `qistarah-inventory-prompt.md`, `writing-block.md`; user manual: `USER_GUIDE.md`; setup/ops: `README.md`.
