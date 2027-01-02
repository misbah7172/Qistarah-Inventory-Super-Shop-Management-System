# Qistarah Inventory & Super Shop Management System: Roadmap

Source of truth: `D:/Qistarah_Cox/docs/SRS_Features_and_Functionality.md` (SRS dated 20 Dec 2026), checked against the codebase in `D:/Qistarah_Cox` (Alembic head `c7e2a9f4d150`, phase 24 attachments/expense edit). This plan follows `D:/Qistarah_Cox/CLAUDE.md`: single company, sync services, `resource:action` permissions, GL posting only through `accounting_service.create_and_post_journal_entry`, stock changes only through `inventory_service.apply_stock_movement`, and posted documents are immutable.

> Note: `CLAUDE.md` and `docs/HANDOVER.md` in the copy still describe the old "Qistara Inventory" product and say head = `a9b4c7d6e380`. The real head is `c7e2a9f4d150`. Phase 0 must fix both.

---

## 0. Resolved decisions and conflicts with the SRS

| # | Topic | Decision |
|---|---|---|
| D1 | SRS 15 "multi-tenant schema" | **Single company. No `company_id`.** Multi-**branch** uses `branch_id` keys. SRS 2.3 "FIFO configurable per company" is treated as a single system setting. |
| D2 | SRS 1 "Super Admin edits/deletes posted invoices" (Appendix #5) | **Rejected.** Posted invoices are cancelled (reversal journal, stock returned) or returned/exchanged. Super Admin has no edit/delete path. The audit report "invoice edits and deletions" becomes "invoice cancellations and reversals". |
| D3 | Sales masking (SRS 4, Appendix #6/#7) | **Deferred.** It is not in any phase. See Open questions Q1. No schema is reserved for it. |
| D4 | Out-of-scope modules | Manufacturing, BOM, disassembly, serial genealogy and shipments are hidden in the UI. Their code, tables and tests stay. Their permissions are removed from the new default roles. |
| D5 | VAT | Capture only: item HS code, VAT rate, branch BIN, invoice VAT lines. No Mushak filing. |
| D6 | Money type | The codebase uses `Numeric(14,4)` everywhere (e.g. `models/sales.py`, `models/inventory.py`). The global `erp-*` skill asks for `NUMERIC(18,4)`. **Keep `Numeric(14,4)` for consistency.** It holds up to about 10^10 BDT. A schema-wide widen can come later if the PM wants it. |
| D7 | Permission naming | The codebase uses `resource:action` (`sales:post`). The skill uses `module.resource.action`. **Keep the codebase format.** |
| D8 | Costing | Per-warehouse WAC stays (`inventory_service.update_weighted_average_cost`). FIFO is deferred (Q9), because it needs cost layers. |

---

## 1. Architecture decisions

### 1.1 Branches

**New table `branches`** (`backend/app/models/branch.py`, imported in `models/__init__.py`):
- Columns: `id uuid`, `code varchar(16) unique`, `name varchar(128)`, `name_bn varchar(128)`, `address text`, `phone varchar(48)`, `logo_attachment_id` (FK `document_attachments`, nullable), `invoice_prefix varchar(16) unique`, `vat_bin varchar(32)`, `opening_hours jsonb`, `price_lock bool default false`, `is_head_office bool`, `is_active`, `created_at`, `updated_at`.
- Partial unique index: at most one `is_head_office`.

**Locations and warehouses.** The existing `locations` tree (`LocationType` warehouse/rack/shelf/box, `models/catalogue.py`) stays the physical model. **Owner decision (2026-12-26): no bin, rack or shelf location per product. Do not build it, in goods receiving, item forms, picking lists or reports.**
- Add `locations.branch_id uuid NOT NULL FK branches`. The service enforces that a child's branch equals its parent's. The column is denormalized onto every level so filters need one join.
- Add warehouse-only fields:
  - `warehouse_kind varchar(24)`: `central | branch_store | sales_floor | transit | quarantine`
  - `keeper_user_id` (FK users)
  - `address text`
- The central warehouse belongs to the head-office branch.
- In-transit stays as it is today (`inventory_balances.quantity_in_transit` plus the in-transit GL account). A `transit` warehouse kind is optional, for physical transit depots only.

**`branch_id` on transaction headers.** Add `branch_id NOT NULL`, indexed `(branch_id, <date>)`, to:
- Sales: `sales_invoices`, `quotations`, `customer_payments`, `sales_returns`
- Purchasing and AP: `purchase_orders`, `purchase_order_receipts`, `vendor_bills`, `vendor_payments`, `vendor_advances`, `expenses`, `purchase_returns`
- Stock and banking: `stock_adjustments`, `bank_transactions`, `bank_reconciliations`, `recurring_templates`
- Fixed assets: `fixed_assets` (nullable)

Two special cases:
- `stock_transfers` gets `source_branch_id` and `dest_branch_id`.
- `stock_movements` gets a denormalized `branch_id` (set inside `apply_stock_movement` from the location). This lets 50-branch reports avoid the location join.
- `inventory_balances` derives branch through `location_id`. No column is added.

**GL dimension.**
- Add `journal_entries.branch_id NOT NULL` and `journal_lines.branch_id NOT NULL`. `journal_lines` already has `location_id`, `recipient_id` and `item_id` dimensions.
- `create_and_post_journal_entry` gets a required keyword `branch_id`. Lines default to the header branch. `JournalLineInput` gets an optional `branch_id`, used by inter-branch transfers.
- The balance check stays company-level. **v1 reports branch P&L only.** The balance sheet is consolidated (Q7).
- `accounts.branch_id` is nullable. A null value means the account is shared. A set value restricts posting to that branch (counter cash, petty cash).

**Users and branches.**
- New table `user_branches(user_id, branch_id, is_default bool, PK(user_id, branch_id))`.
- Group scope comes from the permission `branches:all` (all branches, consolidated views). Users without it see only their assigned branches.

**Active branch per request.**
- The frontend keeps the active branch in `sessionStorage`, so each browser tab has its own.
- `frontend/src/lib/api.ts` `apiRequest` adds the header `X-Branch-Id` (or `all`).
- The server validates the header against the user's `user_branches` and `branches:all`. If the header is missing, the server uses the user's default branch.
- This avoids two tabs fighting over a session-stored branch.

**Scoping helper** (`backend/app/api/deps.py`):
- `get_branch_scope() -> BranchScope(active_branch_id | None, allowed_ids: frozenset, is_group: bool)`.
- Services take a `scope` keyword argument and use:
  - `scope.filter(stmt, Model.branch_id)` for lists and reports.
  - `scope.require_write_branch()` for mutations. It raises `ValidationDomainError` 422 when the scope is "all" and a write needs one branch.
  - `scope.assert_visible(obj.branch_id)` inside the existing `_load_*` helpers. A branch outside scope returns `NotFoundError` 404, not 403, so cross-branch ids leak nothing.
- Every referenced location, account, counter and payment mode in a payload must belong to the document branch.

**Migration and backfill** (one Alembic revision `phase25_branches`):
1. Create `branches` and `user_branches`.
2. Insert the default branch `HO` ("Head Office", `is_head_office=true`, prefix taken from current settings).
3. Add nullable `branch_id` columns.
4. `UPDATE ... SET branch_id = HO` on every table. Journals are backfilled from HO directly, because everything existing lives in one branch.
5. `SET NOT NULL`, then add FKs and indexes.
6. Assign every user to HO as their default branch. Users with role `admin` get `branches:all` through the role mapping (1.2).

Downgrade drops the columns. Test on a copy of the demo seed (`app/seed_demo.py`).

### 1.2 User-definable roles (DB-backed)

**Permission catalogue stays in code.**
- `app/domain/permissions.py` becomes `PERMISSION_CATALOG: dict[str, PermissionDef(module, action, label_en, label_bn, sensitive: bool)]`.
- The DB stores only assignments. An unknown code is rejected with 422.
- Today's `ROLE_PERMISSIONS` becomes the seed for system roles.

**Tables.**
- `roles`:
  - `id`, `code varchar(48) unique`, `name`, `name_bn`, `description`
  - `is_system bool`
  - `data_scope varchar(16)`: `all | assigned | single`
  - `max_line_discount_pct numeric(7,4)`, `max_invoice_discount_pct numeric(7,4)`, `max_discount_amount numeric(14,4)`
  - audit columns
- `role_permissions(role_id, permission varchar(64), PK)`.
- `users.role_id FK roles NOT NULL` replaces `users.role` (string). Drop `users.role` after the backfill in the same migration, or keep it one release as a read-only mirror.

**Seeded system roles** and how existing users map to them:

| Existing role | New system role |
|---|---|
| `admin` | `super_admin` |
| `inventory_manager` | `branch_manager` |
| `operator` | `cashier` |
| `viewer` | `viewer` |

`owner_admin`, `warehouse_keeper` and `accountant` are new roles with no existing users.

**Rules for system roles.**
- `super_admin` permissions are not editable.
- At least one active `super_admin` must exist. The last one cannot be deactivated or demoted (409).
- Role changes are audited through `audit_service.record_audit`.

**Permission lookup.**
- `has_permission(user, perm)` loads the role's permissions once per request: `get_current_user` eager-loads `role.permissions` into a frozenset on the auth context.
- `require_permission("x:y")` stays the router dependency, so routers do not change.

**New permission codes** (SRS 1 actions view/create/edit/delete/approve/print map to `read/write/delete/approve/print`):
- `costs:read` gates cost price, margin and COGS fields in item, stock, sales and report schemas. It is separate from `inventory:read`. Schemas get a `redact_costs(out, user)` step in the service layer.
- Sales: `sales:price_override`, `sales:discount_override`, `sales:min_price_override` (super_admin only), `sales:cancel`, `sales:print`
- POS: `pos:sell`, `pos:hold`, `pos:open_drawer`, `pos:close_drawer`, `pos:day_close`
- Stock: `stock:negative_allow` (super_admin), `stock:count`, `stock:count_approve`
- Purchasing: `purchasing:approve`, `purchasing:requisition`
- Expenses: `expenses:approve`
- Accounting: `accounting:journal_manual`, `accounting:reopen_period` (split from `close_period`, super_admin)
- Admin: `branches:manage`, `branches:all`, `roles:manage`, `counters:manage`, `payment_modes:manage`
- Other: `cheques:manage`, `wholesale:write`, `principal_orders:write`

**Frontend.**
- `/api/auth/me` returns `permissions`, `branches`, `default_branch_id`, `role.limits` and `must_change_password`.
- `useAuth().hasPermission` does not change.
- New page `features/users/RolesPage.tsx` shows a permission matrix grouped by module.

### 1.3 Units of measure and conversion

Built in phase 33 (migrations `b6f1d8a3c724`, `c7e2a4b9d835`). It differs from the first plan in two ways: base columns are kept, and there is no base row.

- `item_units` holds **packs only**: `item_id`, `unit_code varchar(24)`, `factor_to_base numeric(14,6)` (> 0, not 1), `is_purchase_default`, `is_sale_default`, `is_active`. Unique `(item_id, unit_code)`. The base unit is `inventory_items.unit_of_measure` (factor 1). In later tables `item_unit_id NULL` means the base unit.
- **Every existing quantity, price and cost column stays per base unit**, so stock, WAC, matching and reports did not change meaning. Document lines gain nullable `entered_unit_code`, `unit_factor`, `entered_quantity` and `entered_unit_price` / `entered_unit_cost`; NULL means typed in the base unit. A CHECK ties them to the base quantity.
- Line money is typed quantity x typed price, rounded once and stored. It is never rebuilt from base quantity x base price. Rounding between bill and stock value goes to Purchase Price Variance.
- `inventory_items.whole_units_only` replaces the "unit is pcs" tests.
- Still base unit only: stock adjustments and counts, direct receive/transfer on the item page, opening import, BOM, manufacturing, shipments, subscriptions.

### 1.4 Price tiers

Built in phase 34 (migrations `f3a9c5d7e214`, `a8c2e6f4b917`). It differs from the first plan: `inventory_items.selling_price` was moved into `item_prices` and the column dropped, so there is one source of prices; the unit is `item_unit_id NULL` for the base unit; a pack without its own price costs piece price x factor. Prices include VAT.

- `price_tiers(id, code unique: retail|wholesale|dealer|corporate, name, name_bn, is_system)`.
- `item_prices`:
  - `id`, `item_id`, `item_unit_id`, `tier_id`, `branch_id NULL` (null = central)
  - `price numeric(14,4)`, `min_price numeric(14,4) NULL`
  - `effective_from date`, `effective_to date NULL`
  - Partial unique index on `(item_id, item_unit_id, tier_id, coalesce(branch_id, ...), effective_from)`
- `inventory_items.price_locked bool` blocks branch overrides. `branches.price_lock` blocks all overrides for that branch.
- `recipients.price_tier_id` (customer default tier). Walk-in customers use `retail`.
- `inventory_items.selling_price` was migrated into retail/base-unit `item_prices` and dropped; reading it gives today's head-office retail price.
- New `services/pricing_service.py` resolves prices in this order: branch price (if not locked), then head-office price, for the customer's tier and then for retail. It is the single source for POS, wholesale and quotations.

### 1.5 Batch and expiry

Built in phase 37 (migration `a4e7c1d9b536`). It differs from the first plan, which put `batch_id` into `inventory_balances` and its unique key: several balance rows per item and location would have broken the average cost, the below-zero checks and the row lock every document takes.

- Item flags `track_batch` and `track_expiry`, only for goods without serial numbers. `shelf_life_days` is not built; add it when somebody needs it.
- `item_batches` (company-wide): `id`, `item_id`, `batch_no`, `batch_key`, `mfg_date`, `expiry_date`, `is_placeholder`, unique `(item_id, batch_key)`.
- `batch_balances` (quantity per batch and location) and `stock_batch_entries` (append-only) below the one balance row. One document line stays one stock movement with one or more batch entries.
- **WAC stays per warehouse across batches.** Batches track quantity and expiry only; there is no new accounting.
- Order at sale (`batch_service.plan_out`): older stock without a date, then the earliest expiry. Expired batches are skipped. A batch can be chosen by hand.
- Quarantine is still open (Phase 6): a `quarantine`-kind location per warehouse; moving goods there becomes a transfer of a chosen batch. `quantity_quarantined` is kept but not extended.

### 1.6 Counters and cash drawer sessions

- `counters`: `id`, `branch_id`, `code`, `name`, `cash_account_id` (FK accounts, branch-restricted, subtype `cash_drawer`), `device_token_hash varchar(128) NULL`, `is_active`. Unique `(branch_id, code)`.
- `cash_drawer_sessions`:
  - `id`, `counter_id`, `branch_id`, `business_date date` (Asia/Dhaka)
  - `opened_by`, `opened_at`, `opening_float`
  - `status`: `open | closed | voided`
  - `expected_cash`, `counted_cash`, `variance`, `variance_note`
  - `denominations jsonb`, `closed_by`, `closed_at`, `closing_journal_entry_id`
  - Partial unique index `(counter_id) WHERE status='open'`
- `branch_day_closings(branch_id, business_date, status, totals jsonb, closed_by, closed_at, unique(branch_id, business_date))`. Every drawer session for that date must be closed first. After the day is closed, POS rejects sales dated on it (422).
- **Device binding.** A manager with `counters:manage` registers a browser as a counter. This sets an HttpOnly cookie `qistarah_counter` (random token, stored as a hash). POS endpoints require that cookie when the cashier's role `data_scope=single`.
- **Invoice numbering per counter.** Use the prefix `<branch.invoice_prefix>-<counter.code>` with the existing `sequence_service.next_sequence_codes` (keyed by prefix, row lock). No schema change is needed, and it prepares for offline number blocks (1.9).

### 1.7 Payment modes, MFS and split payments

- `payment_modes`:
  - `id`, `code unique`, `name`, `name_bn`
  - `kind`: `cash | card | bank | cheque | mfs | due | gift_voucher | advance`
  - `provider varchar(24)` (bkash/nagad/rocket/visa...)
  - `settlement_account_id` (FK accounts; MFS kind = one GL account per wallet, new subtype `mfs_wallet`)
  - `charge_pct numeric(7,4)`, `charge_account_id` (new subtype `payment_charges`)
  - `requires_reference bool`, `branch_id NULL`, `is_active`
- The `PaymentMethod` enum stays for legacy rows. New rows carry `payment_mode_id`.
- **Split payment uses the existing AR machinery.**
  - A POS or wholesale sale posts the invoice (Dr AR / Cr Sales).
  - Then it creates one `customer_payments` row per non-due tender, each fully allocated to that invoice (`customer_payment_allocations`), all in one transaction and one idempotency guard.
  - The due remainder stays open on AR. This keeps `reconcile_receivables` valid.
- `customer_payments` gets: `payment_mode_id`, `reference varchar(64)`, `tendered_amount`, `change_amount`, `drawer_session_id NULL`, `cheque_id NULL`. `vendor_payments` gets `payment_mode_id` and `reference`.
- **MFS uniqueness.** New registry table `mfs_transaction_refs(provider, txn_id, source_type, source_id, unique(provider, txn_id))`, written in the same transaction by customer and vendor payments. On collision, return 409 "bKash TrxID 9AB... already used on QST-RCPT-000123".
- **Charges.** Charge = amount × `charge_pct`, posted at payment time: Dr Charges / Cr Wallet. It is corrected at statement reconciliation (Phase 6) if the actual charge differs.

### 1.8 Internationalization (Bangla)

- Frontend: `react-i18next` with `frontend/src/locales/{en,bn}/<namespace>.json`.
  - `users.locale varchar(8) default 'en'`, with a toggle in the header. (Moved here from Phase 1 item 3: nothing used it yet, so the column is added with the Bangla / i18n work.)
  - Bundle the Noto Sans Bengali font (UI and print).
  - Money uses lakh grouping in `lib/currency.ts`: `Intl.NumberFormat('en-IN' | 'bn-BD', {currency:'BDT'})`.
- Backend:
  - Error responses gain an optional `code` (`{"detail": "...", "code": "stock.insufficient", "params": {...}}`). The `AppError` handler in `app/main.py` stays backward compatible, and the UI translates by code with a fallback to `detail`.
  - Master data gets `name_bn`: items, categories, branches, payment modes, roles.
- Dates:
  - `system_settings.timezone = 'Asia/Dhaka'`, currency BDT/৳ (seeded by Phase 0).
  - **Business dates are computed in Asia/Dhaka** (`app/core/timeutil.business_today()`). POS dates, drawer sessions, day closings and period resolution use it, not the UTC date. 00:00 to 06:00 Dhaka is the previous UTC date.
- Rollout: string extraction is done page by page alongside each phase. POS, invoice print and the dashboard come first (Phase 3).

### 1.9 Offline POS (realistic option)

This depends on Q3 (local-network vs cloud).

- **Recommended v1:** offer a **local-network deployment** (on-prem mini-server at the branch with the same Docker Compose, plus UPS) for branches with unreliable internet, and cloud for HQ/backoffice.
  - This covers internet outages with zero sync complexity.
  - The existing Compose stack already supports it.
- **True offline PWA** (only if the PM requires cloud-only plus outage selling). It is a dedicated phase (Phase 7), and Phase 3 designs for it:
  - Per-counter invoice numbers, so no central sequence is needed offline.
  - A server-authoritative pricing endpoint that can be cached.
  - An idempotency key per sale.
  - Implementation would use: a service worker, an IndexedDB product/price/barcode cache, an offline sale queue with pre-reserved number blocks (`counter_number_blocks(counter_id, start, end, issued_at)`), and replay through the existing idempotent quick-sale endpoint.
- **Stock conflict rule (Appendix #4).** Offline sales are always accepted on sync, even if they drive stock negative. Each such line is flagged in `negative_stock_exceptions` for resolution by a stock count or adjustment. Price and scheme conflicts keep the offline price and log an audit.
- **Accepting outage risk in writing** is the alternative if neither option is approved.

---

## 2. Phase plan

The SRS phases are re-sequenced. The original SRS "Phase 1" is too large and depends on branches and roles, so it is split into Phases 1 to 3.

- Warehouse basics already exist and stay available from Phase 1 (Appendix #8).
- SMS moves to Phase 5, together with credit and due reminders (Appendix #3).
- The offline decision is made in Phase 1, and the build happens in Phase 7 only if it is still needed (Appendix #1).

General rules for every work item:
- Each item lists models/migration → service → endpoints (permission) → frontend → tests.
- Tests mirror `backend/tests/test_erp_phase*.py`, using `make_user`/`login_client` from `tests/conftest.py`.

### Phase 0: Foundation (in progress, listed only)

- Rename the product to Qistarah: app title, Docker/Compose names, DB names `qistarah_*`, cookie names (if changed, verify `core/security.py` and tests), and `.env.example`.
- Settings: BDT/৳, Asia/Dhaka.
- Hide manufacturing, BOM, disassembly, serials, shipments and devices/modules routes in `frontend/src/routes/router.tsx` and the sidebar, behind a feature flag (`system_settings.enabled_modules jsonb` or `VITE_` flag). The backend routers stay mounted but are permission-less for new roles.
- Add a retail item type: either a new `ItemType.GOODS = "goods"` or relabel `COMPONENT` (Q10).
- Docs: rewrite `CLAUDE.md` and `docs/HANDOVER.md` (correct head `c7e2a9f4d150`), save this roadmap as `docs/ROADMAP.md`, and keep the SRS in `docs/`.
- Fresh git repo.
- Exit: `uv run pytest -q`, `ruff`, `mypy`, `pnpm typecheck/lint/build` all green, and no hidden module reachable from the nav.

### Phase 1: Branch and access foundation

**Goal:** branches with isolation, DB-backed roles, users bound to branches, and the SRS 1 mandatory security controls.

1. **Branches** (1.1).
   - Migration `phase25_branches` with backfill.
   - `services/branch_service.py` (CRUD, deactivate guarded if open drawers or stock exist).
   - `api/branches.py`: `GET/POST/PATCH /api/branches` (`branches:manage`; `GET` for any authenticated user, filtered to their own branches).
   - `BranchScope` in `api/deps.py`.
   - Thread `scope` through every list/get/create in: `sales_service`, `quick_sale_service`, `sales_return_service`, `purchasing_service`, `payables_service`, `expense_return_service`, `vendor_advance_service`, `transfer_service`, `stock_adjustment_service`, `banking_service`, `recurring_service`, `fixed_asset_service`, `inventory_service` read paths, `app/reports/*.py`, `app/reports/financial_reports.py`.
   - `accounting_service.create_and_post_journal_entry(..., branch_id=...)` becomes a required keyword argument. Every caller listed in `CLAUDE.md` is updated.
   - Frontend:
     - Branch selector in the app shell, with an `all` option only for `branches:all`.
     - `apiRequest` adds `X-Branch-Id`.
     - Query keys include the branch, and switching branch calls `queryClient.removeQueries()`.
     - Branch master page `features/branches/BranchesPage.tsx`.
2. **Roles** (1.2).
   - Migration `phase26_roles`: `roles`, `role_permissions`, `users.role_id`, seed and map existing roles.
   - `services/role_service.py` and `api/roles.py`: `GET/POST/PATCH/DELETE /api/roles` (`roles:manage`). Deleting a role is blocked while users hold it (409).
   - `has_permission` reads from the DB.
   - Cost redaction (`costs:read`) in item, stock, invoice and report outputs.
   - Frontend: `RolesPage.tsx`, and a branch multi-select plus role picker in `features/users`.
3. **Security controls.** Done (phases 30 and 31, migrations `c9f1a4d7e362` and `d4b8e2c6f173`).
   - `users.must_change_password bool`, `password_changed_at`. (`locale` was left out: it moves to the Bangla / i18n work.)
   - `user_sessions.last_seen_at`, with idle timeout from `system_settings.idle_timeout_minutes` (default 30). The sliding update is throttled to once per minute.
   - `system_settings.single_active_session bool`: login revokes other sessions. Also per role (`roles.single_active_session`, on for `cashier` as question 16 recommends).
   - Audit login success/failure (`login_attempts` exists, plus an `audit_logs` entry).
   - Forced password change: every route except `/api/auth/me`, `/api/auth/change-password` and `/api/auth/logout` returns 403 `code=password_change_required`.
   - Counter/device binding is deferred to Phase 3 (needs `counters`).
4. **Deployment decision recorded** (Q3), plus backup automation scheduled (`deploy/backup/backup.sh` via cron/systemd timer, off-site copy, documented restore drill), because the NFR requires it before go-live.

**Tests**
- `tests/test_branch_isolation.py`:
  - A user in B1 gets 404 on a B2 invoice, PO, transfer or expense.
  - List endpoints never return B2 rows.
  - `X-Branch-Id` for an unassigned branch returns 403.
  - `all` without `branches:all` returns 403.
  - A write with `all` returns 422.
  - A payload location in another branch returns 422.
  - The journal `branch_id` equals the document branch.
- `tests/test_roles.py`:
  - A custom role grants and denies exactly.
  - The last super_admin cannot be demoted.
  - An unknown permission code returns 422.
  - Without `costs:read`, cost fields are null.
- `tests/test_security_controls.py`: forced password change, idle expiry, single session.
- Migration test: upgrade on seeded demo data leaves `reconcile_general_ledger`, `reconcile_balances`, `reconcile_receivables` and `reconcile_payables` all clean.

**Exit:** all existing tests pass with branch scope, two branches are demonstrably isolated, and permissions are editable from the UI.

### Phase 2: Catalogue, barcodes and stock control

**Goal:** a retail-grade product master and stock control (SRS 2).

1. **Product master.** Done (phase 32, migration `e5c7a9d2b418`; photos use `item_images`, not `image_attachment_id`).
   - Item columns: `name_bn`, `sub_category` (via the existing `categories.parent_id`), `hs_code varchar(16)`, `vat_rate numeric(7,4) default 0`, `image_attachment_id`, `status`.
   - `brand` is promoted to a `brands` table, backfilled from the existing text column (Q11 if they want free text).
   - Update `catalogue_service` and the items page `features/items`.
2. **Variants.** Done (same migration).
   - `item_variant_groups(id, name, name_bn, attributes jsonb)`, plus `inventory_items.variant_group_id` and `variant_attributes jsonb` (size/colour/material).
   - Each variant is its own SKU/item, so the stock ledger is unchanged.
   - The UI offers "generate variants" from an attribute matrix by cloning, reusing the existing clone workflow.
3. **Units** (1.3). Done (phase 33, migration `b6f1d8a3c724`). Units are edited in the item form.
4. **Price tiers** (1.4). Done (phase 34, migration `f3a9c5d7e214`): `price_tiers`, `item_prices`, `pricing_service`, a price-list page (bulk grid, CSV import), and a min-price guard that applies everywhere a sale price is set.
5. **Per-branch reorder.** Done (phase 36, migration `d8b5f2c4e917`): `reorder_service`, levels edited on the item page or as a grid under Purchase Orders. Export and import of levels as CSV: done with item 11.
   - `item_branch_settings(item_id, branch_id, reorder_level, reorder_qty, max_level, unique)`. `min_stock_threshold` stays as the default.
   - Low-stock report and dashboard count per branch.
   - Purchase suggestions are computed when available + open PO + incoming transfers ≤ reorder level, rounded up to the purchase pack; draft orders are shown, not counted.
6. **Barcodes.** Done (phase 35, migrations `b9d4f7a1c286` and `c3e8a1f5d702`). Differences from the first plan:
   - `barcode_kind` is `manufacturer|internal|legacy`. Carton is not a kind: it means `barcodes.item_unit_id` is set.
   - Scale labels: one list `system_settings.scale_barcode_formats` (prefix, digits, weight or price, divisor) and `inventory_items.scale_code`, instead of `scale_barcode_prefixes`.
   - `barcode_service.find_scan` is the light lookup for POS; `resolve_barcode` adds the details for screens.
   - Owner decision: cashiers scan and print, but do not add, change or delete product barcodes.
   - Barcode CSV import and export moved to item 11 (opening stock import).
7. **Batch/expiry** (1.5). Done (phases 37 and 38): batch numbers and expiry dates on receipts, sales, returns, transfers, adjustments and the opening import; "Expiry Dates" page, dashboard tile, report and warning days. Available stock no longer includes expired goods.
8. **Negative stock.** Done (phase 36): only sales can cross zero; goods sold before arrival settle their cost difference in account 5050. First plan: `system_settings.allow_negative_stock bool` plus per-item override, both changeable only with `stock:negative_allow` and audited. `apply_stock_movement` already rejects insufficient stock (`inventory_service.py:501`). It gains an explicit `allow_negative` flag passed by the caller.
9. **Adjustment reasons.** Done (phase 36): `sample` posts to 6300, `expiry` and `loss` to 5100, with a report by reason. First plan: extend `StockAdjustmentReason` with `expiry`, `sample`, `loss`. The approval flow stays in `stock_adjustment_service` (maker-checker exists).
10. **Stock take.** Done (phase 39). Differences from the first plan:
    - No snapshot of the stock at the start. The expected quantity is calculated per item from the movements: stock now − what moved after the item was counted. Selling goes on during the count, and an item that moved while it was being counted is counted again. The approval posts the difference, it does not set the stock to the counted number.
    - Tables `stock_counts`, `stock_count_lines` (one per item) and `stock_count_entries` (who counted what, when, in which unit and batch; entries are taken back, never changed).
    - States `counting → submitted → posted`, or `cancelled`. Approving and posting are one step.
    - Items that track batches are counted per batch. A shortage in one batch and a surplus in another become a move between batches, without a journal; the rest goes into the adjustment. This is also how batch quantities that drifted are put right.
    - Items that were not counted keep their stock; items with serial numbers are left out.
    - Variance = counted − snapshot. At posting, the variance is applied as a delta, so sales after the snapshot are not double-counted.
    - Posting creates **one** stock adjustment through `stock_adjustment_service` (reuses GL and approvals).
    - Blind mode hides `system_qty` from users without `stock:count_approve`.
    - Endpoints:
      - `POST /api/stock-counts` (`stock:count`)
      - `PUT /api/stock-counts/{id}/lines` (`stock:count`, batch upsert)
      - `POST .../submit` (`stock:count`)
      - `POST .../approve` (`stock:count_approve`, idempotent)
      - `POST .../cancel`
    - UI `features/stock-counts/` (count sheet print, scan-to-count, variance report).
11. **Opening stock import.** Done (phase 40, migration `f5c1a8e3d746`): products, packs and barcodes (also as export), opening stock, account balances and reorder levels, each with a check that lists every problem by row and a download of that list; undo of an opening stock import. Differences from the first plan:
    - No branch column in the stock file: the warehouse says the branch, and an empty warehouse means the main place of the active branch. The stock file has a unit column (pack or base unit).
    - Files are CSV only; Excel workbooks are refused with a hint. Texts and numbers that Excel damaged are refused, never guessed.
    - The page has no box to paste text any more.
    - New categories and brands of the product file need `categories:write`; products need `items:write`; packs and barcodes need `barcodes:write`, `items:write` and `items:read`.
    - Undo is also refused when a supplier bill changed the cost since. It gives a product without other stock its earlier cost back. Goods that are expired by then need `stock:batch_correct`.
    - Account balances are not undone on the page: their journal is reversed with the same date.
    - Limits: 5 million characters and 20,000 rows (stock 10,000); at most 20,000 serial numbers made by the system in one file.

**Postings**
- Count shortage of 3 pcs @ WAC 450 = 1,350: Dr Inventory Adjustment (shrinkage) 1,350 / Cr Inventory 1,350.
- Surplus: the reverse at current WAC.
- Expiry write-off uses the same accounts with reason `expiry`.

**Tests**
- Unit conversion: buy 2 cartons × 12 gives +24 base, and WAC per base piece is correct.
- A carton barcode sells 12.
- A duplicate barcode message contains the SKU.
- Weight barcode `2012345012509` resolves to 1.250 kg.
- FEFO picks the earliest expiry, splits across batches and skips expired stock.
- Stock count with a concurrent sale between snapshot and post gives a correct final balance.
- Blind count hides `system_qty`.
- The balance-equals-sum-of-movements invariant holds per batch.
- Min price is blocked without `sales:min_price_override`.

**Exit:** catalogue loaded for the shop (import), a test count matches the physical count, and all reconciliations are clean.

### Phase 3: Retail POS, cash and dashboard (SRS Phase 1 core)

**Goal:** sell all day at counters with split payments, and close the drawer and day.

Order of work: 3a (items 1 and 2, day close), 3b (item 3), 3c (items 5, 7, 8 and the 80 mm receipt), 3e (item 6), 3d (item 4), 3f (items 9 to 12).

1. **Counters and drawers** (1.6). Built (step 3a, phase 41, migration `a9d4e7b2c581`), without device binding; see HANDOVER for the differences.
   - `services/pos_session_service.py`: open, close, void.
   - Endpoints:
     - `POST /api/counters` (`counters:manage`)
     - `POST /api/counters/{id}/bind-device` (`counters:manage`)
     - `POST /api/drawer-sessions/open` (`pos:open_drawer`)
     - `POST /api/drawer-sessions/{id}/close` (`pos:close_drawer`, idempotent)
     - `POST /api/branch-day-closings` (`pos:day_close`)
2. **Payment modes and MFS** (1.7). Built in step 3a, split payments in 3b; cheques and advances are open: `payment_modes`, `mfs_transaction_refs`, new account subtypes `CASH_DRAWER`, `MFS_WALLET`, `PAYMENT_CHARGES`, `CHEQUES_IN_HAND`, `CUSTOMER_ADVANCE`, `GIFT_VOUCHER_LIABILITY`, `CASH_OVER_SHORT`, and a seed in `bootstrap_accounting_defaults`. Settings page section.
3. **POS engine.** Built (step 3b, phase 42, migration `b3f7a1c9e264`), without schemes (3d); see HANDOVER for the differences. First plan: evolve `services/quick_sale_service.create_quick_sale` into `pos_service.checkout`:
   - Requires an open drawer session for the bound counter.
   - Calls `pricing_service.price_cart` (tier price, schemes, then manual line discount, then invoice discount distributed proportionally across lines by net value; the last line takes the rounding remainder).
   - Enforces role limits from `roles.max_*`. Over-limit lines return 422 `code=discount.approval_required` unless a supervisor's approval token is supplied. The token comes from `POST /api/pos/approvals` with supervisor credentials and is scoped to cart hash and amount, so it cannot be reused.
   - Checks min price.
   - FEFO batch allocation.
   - Posts the invoice, then the split tenders, under one idempotency key.
   - Endpoints:
     - `POST /api/pos/price-preview` (`pos:sell`; read-only, the server is authoritative)
     - `POST /api/pos/checkout` (`pos:sell`, `Idempotency-Key` required)
4. **Schemes.** Built (step 3d, phase 46, migration `e5a1c9f3d728`) as "Offers"; kinds `percent`, `fixed_price`, `buy_get`, `slab`, each with dates, products or categories, and branches. No priority: the best offer for the customer counts. First plan:
   - `promotions`:
     - `id`, `code`, `name`, `name_bn`
     - `kind`: `bogo | slab | category_pct | fixed_price | campaign`
     - `rules jsonb` (validated by a Pydantic discriminated union)
     - `branch_ids uuid[] NULL`, `starts_at`, `ends_at`, `priority`
     - `stackable_with_manual bool`, `is_active`
   - Invoice lines get `scheme_discount`, `manual_discount`, `invoice_discount_alloc`, `promotion_id`, `discount_by_user_id`.
   - Page `features/promotions/`.
5. **Hold/recall.** Built (step 3c, phase 44, migration `d7e3b9a1f548`); the table is `pos_held_bills`, without a counter. First plan:
   - `pos_held_carts(id, branch_id, counter_id, held_by, customer_id NULL, customer_label, cart jsonb, held_at, recalled_at, status)`. Not a posted document, and holding never reserves stock.
   - Endpoints: `POST/GET/DELETE /api/pos/holds` (`pos:hold`). Recall by number or customer name.
6. **Returns and exchange.** Built (step 3e, phase 45, migration `b8f2c6d4a917`). First plan: extend `sales_return_service`:
   - Returns go against the original invoice line and batch.
   - Exchange = a return plus a new checkout in one transaction (net tender).
   - Refund through payment mode, or a credit note (AR credit or customer advance).
   - `sales:cancel` gives a full invoice cancellation (reversal, the existing `reversal_journal_entry_id` pattern), approval-gated.
7. **Customer at POS.** Built (step 3c): `/api/pos/customers`. First plan: walk-in by default (`_walk_in_customer` exists), phone lookup (index `recipients.phone`), quick create.
8. **POS UI.** Built (step 3c) inside `QuickSalePage.tsx`, so branches without counters keep one page; see HANDOVER for the differences. First plan: rewrite `features/sales/QuickSalePage.tsx` into `features/pos/PosPage.tsx`:
   - Barcode input always focused, under 300 ms line add (local item cache through a TanStack Query prefetch of the barcode→item map per branch).
   - Keyboard map: F2 search, F4 hold, F6 recall, F8 tender, F9 pay exact cash, Esc void line, Ctrl+Enter complete.
   - Touch category grid.
   - Tender dialog with split rows and change.
   - Supervisor approval modal.
9. **Prints.** Built (step 3f, phase 47, migration `f7c2a8e4b615`). Different from the first plan: React papers in `features/prints/`, prints counted in `document_prints`, the Bangla font is the one of the computer, and VAT lines are open until VAT is captured.
   - 80mm thermal and A4 invoice templates in `lib/printHtml.ts`, with branch logo, BIN, VAT lines and Bangla font.
   - "COPY" watermark on reprint (`sales:print`; reprints counted on `sales_invoices.print_count`).
10. **Cash book and bank book.** Built (step 3f, second part), see HANDOVER. First plan: a report over `journal_lines` for cash/drawer/bank/MFS accounts with running balance, per branch.
11. **Dashboard** (branch and consolidated): today's sales, cash in hand (drawer + safe), bank/MFS balances, AR, AP, low-stock count, top sellers, 14-day trend. There is no masking.
12. **i18n:** POS, invoice prints and dashboard in Bangla.

**Postings** (example: invoice 1,000 BDT, COGS 650, tenders cash 500, bKash 400 at 1.85%, due 100)

| Event | Dr | Cr |
|---|---|---|
| Invoice | AR 1,000.00 | Sales 1,000.00 |
| COGS | COGS 650.00 | Inventory 650.00 |
| Cash tender | Counter Cash B1-C1 500.00 | AR 500.00 |
| bKash tender | bKash Wallet 400.00 | AR 400.00 |
| MFS charge | MFS Charges 7.40 | bKash Wallet 7.40 |
| Remaining | AR open 100.00 | |
| Drawer close (float 2,000, expected 2,500, counted 2,480) | Branch Safe Cash 480.00; Cash Over/Short 20.00 | Counter Cash 500.00 |

- The drawer close moves takings to the safe and leaves the float of 2,000 in the drawer.
- VAT (if `vat_rate > 0`, prices VAT-inclusive per Q6) splits the credit: Sales net / Output VAT Payable.
- Cancellation posts a full reversal of the invoice, COGS and tenders (refund via original modes).

**Tests**
- Checkout is idempotent (same key gives one invoice).
- Concurrent checkouts of the last unit: one succeeds, the other gets 409/422.
- Split totals must equal the net payable minus the due part.
- Duplicate bKash TrxID returns 409.
- Over-limit discount without approval returns 422. With a valid approval token it passes, and a reused token is rejected.
- Proportional invoice discount sums exactly to the header.
- Sale without an open drawer returns 422. Sale dated on a closed day returns 422.
- Drawer close variance journal balances.
- Cashier without `costs:read` sees no cost.
- Exchange nets correctly.
- `reconcile_receivables` and `reconcile_balances` are clean after a day.

**Exit (SRS gate):** one branch live for 14 days, stock matches the physical count, daily drawer and day close reconcile, backups verified with a restore drill.

### Phase 4: Buying and payables (SRS Phase 2)

**Goal:** the requisition → PO → GRN → bill → payment flow, with landed cost.

1. **Requisitions.**
   - `purchase_requisitions` + `_lines`, with status `draft | submitted | approved | rejected | converted | cancelled`.
   - Auto-fill from `item_branch_settings` reorder levels and 30-day sales velocity.
   - Endpoints: `/api/requisitions` (`purchasing:requisition`; approve with `purchasing:approve`). Convert to one or more POs grouped by supplier.
2. **PO statuses.**
   - Extend `PurchaseOrderStatus` (`domain/enums.py:111`) with `approved`, `sent`, `closed`. `ordered` maps to `sent`, with a data migration.
   - Add `po.approved_by`, `approved_at`, `sent_at`, `expected_date`, `payment_terms_days`.
   - Approval threshold `system_settings.po_approval_threshold`.
   - Last-3-rates panel: `GET /api/purchase-orders/rate-history?item_id&vendor_id` (`purchasing:read`, `costs:read`).
3. **GRN.**
   - Extend `purchase_order_receipt_lines` with batch/expiry/unit, `short_qty`, `excess_qty`, `damaged_qty`, and `variance_reason`.
   - Damaged quantity goes to quarantine.
   - Rate/quantity variance beyond tolerance (`system_settings.grn_variance_pct`) puts the GRN in `pending_variance_approval`. `over_received_approved_by` exists and is generalized.
4. **Landed cost.**
   - `landed_cost_allocations(bill_id, receipt_id, method value|quantity, amount, lines...)`.
   - A vendor bill line of type `landed_cost` (freight, carrying, other) allocates to GRN lines.
   - The service increases WAC for quantity still on hand and sends the sold portion to COGS.
5. **Suppliers.**
   - `recipients` columns: `trade_name`, `tin`, `bin`, `bank_details jsonb`, `mfs_details jsonb`, `credit_period_days`, `supplied_category_ids uuid[]`, `vendor_kind` (`goods|service`).
   - Service vendors' bills default to expense accounts.
   - Supplier statement (`GET /api/vendors/{id}/statement?from&to`, print/PDF).
   - Performance report: on-time % (GRN date vs `expected_date`), short-supply %, return %.
   - Aging buckets 0–30/31–60/61–90/90+ (extend `financial_reports` AP aging) and due alerts on the dashboard.
6. **Payments.** bKash/MFS vendor payments through `payment_modes`. Auto allocation is oldest-first, and the manual allocation UI already exists in `features/payables`.
7. **Direct purchase** without a PO, gated by `purchasing:direct`.

**Postings** (GRN 100 pcs @ 200 = 20,000, freight bill 1,000 allocated by value, 30 pcs already sold)

| Event | Dr | Cr |
|---|---|---|
| GRN | Inventory 20,000 | GRNI 20,000 (existing) |
| Supplier bill | GRNI 20,000 | AP 20,000 (existing) |
| Freight bill | Inventory 700; COGS 300 | AP (transporter) 1,000 |

- Freight adds +10 per piece to WAC on the 70 pieces still on hand.
- A rate variance at bill time goes to PPV (existing `default_ppv_account_id`).
- Purchase return: Dr AP / Cr Inventory (existing, `expense_return_service`).

**Tests**
- Requisition → PO conversion.
- PO cannot be received before `approved/sent`.
- Variance blocks GRN posting until approved; the approver must differ from the receiver (SoD).
- Landed cost splits between inventory and COGS when partially sold.
- WAC after landed cost is correct.
- AP subledger equals GL (`reconcile_payables`).
- Duplicate MFS ref on a vendor payment returns 409.

**Exit:** landed cost and supplier balances match the manual records for one month of purchases.

### Phase 5: Wholesale, credit, quotations and SMS (SRS Phase 3)

**Goal:** a separate wholesale channel with credit control and collections.

1. **Wholesale invoice.**
   - `sales_invoices.channel` (`retail|wholesale`), `price_tier_id`, `delivery_due_date`, `previous_balance` (snapshot), `sales_rep_id`, `territory_id`.
   - Separate prefix per branch (`<prefix>-WS`).
   - Carton plus piece rate on print. Cash/due/split in one entry (reuses 1.7).
   - Page `features/wholesale/`.
2. **Credit control.**
   - Extend the existing credit-limit check (`sales:override_credit_limit`) to also block when any invoice is overdue beyond `credit_period_days`.
   - The override reason is logged (existing `credit_limit_override_reason`).
   - Opening due balances come through `opening_import_service`.
3. **Reps and territories:** `territories`, `sales_reps` (user or contact), and recipient FKs.
4. **Delivery challan.** `delivery_challans` + lines (vehicle no, driver name/phone, from invoice or quotation). Stock is moved by the invoice, not the challan (Q8).
5. **Cheques.**
   - `cheques`:
     - `direction`, `number`, `bank_name`, `branch_name`, `cheque_date`, `amount`
     - `status`: `received | post_dated | deposited | cleared | bounced | cancelled`
     - `customer_payment_id`, `deposit_account_id`, `bounce_charge`, journal FKs
   - `services/cheque_service.py` with transition guards. Endpoints `/api/cheques/{id}/deposit|clear|bounce` (`cheques:manage`, idempotent).
6. **Principal/dealer orders** (e.g. RFL).
   - `principal_orders` + lines (`ordered`, `confirmed`, `lifted`, `pending` quantities, credit period, lifting schedule).
   - Lifting = GRN against the principal order.
   - Principal ledger = the vendor ledger plus `principal_credits` (scheme/incentive/rebate/target discount) posting Dr AP (principal) / Cr Purchase Rebates & Incentives (other income or a COGS contra; Q12).
7. **Collections.** One payment allocated across many invoices (exists), plus cheque/bKash modes. Receivable aging by customer/territory/rep, customer statement, rep daily/weekly due lists.
8. **Quotations.**
   - `quotations.version`, `parent_quotation_id`, `price_tier_id`, `channel`.
   - Automatic expiry via a scheduled job, following the existing recurring scheduler pattern.
   - Revise → new version (the old one becomes `superseded`).
   - Margin-below-threshold approval.
   - Convert to invoice/challan (exists for invoice).
   - Per-line stock availability. Win/loss report, follow-up date and reminder.
9. **SMS gateway.**
   - `services/sms_service.py` with a provider adapter interface (`send(to, text_bn|text_en)`), plus `sms_outbox(id, to, template, body, status, provider_ref, attempts, error)` sent by a background worker with retry.
   - Templates: due reminder, invoice confirmation, cheque bounce. Opt-out per customer.
   - The provider is chosen per Q5.

**Postings**

| Event | Dr | Cr |
|---|---|---|
| Cheque received (10,000) | Cheques in Hand 10,000 | AR 10,000 |
| Cheque cleared | Bank 10,000 | Cheques in Hand 10,000 |
| Cheque bounced | AR 10,000 | Cheques in Hand 10,000 |
| Bounce charge recovered from customer (200) | AR 200 | Other Income (bounce fees) 200 |
| Bounce charge from bank | Bank Charges | Bank |

- Deposit makes no entry. Status only, or optionally Dr Cheques Deposited (clearing) / Cr Cheques in Hand, if the PM wants the bank-pending view.

**Tests**
- Overdue blocks a new due invoice, and the override is logged.
- Cheque transitions: illegal ones return 409, bounce after clear returns 409.
- AR equals GL after a bounce.
- Quotation expiry and versioning.
- SMS outbox retries without duplicate sends (idempotent per event).
- Rep aging totals equal customer aging totals.

**Exit:** the accountant accepts the receivable statement for the wholesale customers.

### Phase 6: Warehouse, expenses, full accounting and reports (SRS Phase 4)

**Goal:** multi-warehouse operations, branch expenses and petty cash, statement reconciliation, and a complete report set.

1. **Branch requisition → transfer.**
   - `stock_requests` (request → approve → issue) creates a `stock_transfers` row (existing draft → in_transit → received in `transfer_service`).
   - Challan print and receipt acknowledgement.
   - Picking list sorted by category, then item name (no bin/rack/shelf locations, see 1.1).
   - Inter-branch reconciliation report extends `reconcile_transfers`.
2. **Inter-branch GL.** Transfer lines carry source/destination branch on `journal_lines.branch_id`: Dr In-Transit (dest) / Cr Inventory (src), then on receipt Dr Inventory (dest) / Cr In-Transit (dest). Branch balance sheets are out of v1 (Q7).
3. **Quarantine:** move damaged/expired batches to the quarantine location, with release or write-off through an adjustment.
4. **Expenses.**
   - `expense_heads(id, code, name, name_bn, account_id)` mapped to GL accounts.
   - Expense: `branch_id` (Phase 1), `payment_mode_id`, `payee`, `receipt_no`, bill photo (attachments exist).
   - Status flow `draft → pending_approval → posted`, with an approval limit per role (`roles.max_expense_amount`, `expenses:approve`).
   - Recurring expenses: `recurring_service` already creates drafts.
5. **Petty cash.**
   - A per-branch petty-cash GL account (`accounts.branch_id`) and `petty_cash_floats(branch_id, account_id, float_amount)`.
   - Top-up: Dr Petty Cash / Cr Bank or Safe. Expense paid from petty cash: Dr Expense head / Cr Petty Cash. Running balance report.
6. **MFS and bank statement import.**
   - CSV import into `statement_import_lines`, auto-matched by amount + date ± 2 days + TrxID against `bank_reconciliation_lines` (`banking_service`), with unmatched items flagged.
   - MFS wallets reuse the reconciliation sessions. Charge correction: Dr/Cr MFS Charges / Wallet for the difference.
7. **Accounting.**
   - Manual journal restricted to `accounting:journal_manual` (accountant, super_admin).
   - Period reopen restricted to `accounting:reopen_period` and audited.
   - Daily profit report, branch P&L (journal_lines.branch_id).
8. **Reports gap fill** (`app/reports`):
   - Sales by category/brand/counter/user/hour, discounts by user/product/customer.
   - Gross/net profit by day/product/category/branch/invoice (requires `costs:read`).
   - Slow/non-moving stock, batch expiry.
   - GRN register, pending PO, supplier price comparison.
   - MFS register, day closings, expense vs sales, MoM expenses.
   - Audit report (logins, price/discount overrides, cancellations, adjustments).
   - Common filters: date, branch, warehouse, category, brand, user.
   - Export: CSV exists (`lib/csvExport.ts`). Add XLSX (`openpyxl` server-side or SheetJS client-side) and PDF via print-to-PDF.
9. **Consolidated dashboard** with branch comparison.

**Tests**
- Request → issue → receive keeps in-transit at zero after full receipt.
- A shortfall needs `stock:transfer_shortfall` (exists).
- Expense over the limit stays pending, and the approver must differ from the creator.
- Petty cash cannot go negative.
- Statement import matches and flags correctly.
- Re-importing the same file is idempotent (file hash).
- Branch P&L across all branches equals consolidated P&L.
- Reopening a period without the permission returns 403.

**Exit:** one-month parallel run, trial balance and stock valuation match, and a second branch can be opened by configuration only.

### Phase 7: Integrations and resilience (SRS Phase 5)

1. **bKash merchant API** (Q4): payment request/callback, `mfs_transaction_refs` auto-filled, and webhook signature verification. The endpoint is public but HMAC-verified (document it as the third public route).
2. **Offline POS PWA** (1.9), only if cloud-only is chosen: number blocks, IndexedDB cache, sync endpoint `POST /api/pos/offline-sync` (idempotent per invoice number), negative-stock exception queue.
3. **Android/tablet companion:** recommend an installable PWA of stock take, requisition and collection screens (responsive views of the Phase 2/5/6 pages) instead of a native app (Q2).
4. **Security:**
   - TOTP 2FA for super_admin (`user_mfa(user_id, secret_enc, enabled_at, recovery_codes_hash)`).
   - IP allow-list for admin permissions (`system_settings.admin_ip_allowlist`).
   - HTTPS through Caddy (already exists).
5. Scheduled daily summary by email/SMS (reuses `sms_outbox`).
6. Customer display and cash drawer kick through ESC/POS (`printHtml` or a small local agent; optional).
7. Audit dashboard.

**Exit:** gateway receipts reconcile with the bKash statement, and offline sync passes the chaos test (kill the network mid-sale, replay twice, get one invoice).

---

## 3. Risks and invariants to protect

**Riskiest changes**
1. **The `branch_id` retrofit touches every service and report.** A missed filter leaks data across branches.
   - Mitigation: `BranchScope` is a required keyword argument (mypy enforces it).
   - Mitigation: a test that enumerates every GET list route in `app.main` and asserts that a B1 user never sees B2 fixtures.
   - Mitigation: grep-audit of `select(` in services/reports.
2. **Batches below the balance row** (the unique key was not changed, see 1.5). A path that brings stock in without batches is refused (422), so it fails loudly instead of losing the batch. The box sold can differ from the box the system took: totals stay right, batch quantities drift until "Move between batches" or a stock take per batch.
   - Mitigation: `reconcile_balances` compares batches, entries and movements.
3. **Replacing `users.role` with DB roles** risks locking everyone out.
   - Mitigation: migration seeds and maps roles before dropping the column.
   - Mitigation: last-super-admin guard.
   - Mitigation: the `cli.py create-admin` path keeps working (assigns super_admin and HO).
4. **Split payments and POS throughput.** A one-transaction checkout locks AR, inventory balances and sequence rows.
   - Mitigation: lock in a fixed order (sequence → balances sorted by id → accounts sorted, as `create_and_post_journal_entry` already locks accounts), so there are no deadlocks.
   - Load test: 20 counters, 300 ms scan target.
5. **Asia/Dhaka business dates vs UTC timestamps** at midnight, period boundaries and day closing.
6. **Landed cost on already-sold stock** (COGS split) and WAC unwind on reversal of a landed-cost bill.

**Invariants** (from `CLAUDE.md`, all stay in force)
- Balanced journals, posted only into open periods.
- Posted documents immutable. Cancellation = reversal, including for Super Admin (D2).
- Stock balance = sum of movements per (item, location), and = sum of its batches for items that track them.
- Exact Decimal.
- Every route authenticated and permission-gated, with CSRF.
- Idempotency on checkout, payments, cheque transitions, counts, GRN, imports and offline sync.
- Audit on every override, cancellation, role/permission change, period reopen, negative-stock toggle and drawer variance.
- Each model change ships with an Alembic migration and a `models/__init__.py` import.
- New: every transactional row has a `branch_id`, and every GL line carries the branch dimension. Cross-branch references are rejected, and cross-branch ids return 404.
- New: cost and margin fields are never serialized without `costs:read`.

---

## 4. Open questions for the PM (recommended answer in brackets)

1. **Sales masking (SRS 4):** what is the business and legal reason for showing the Owner/Admin reduced sales? It risks misreporting to lenders, partners, auditors and the tax authority, and cash/due tiles let users infer true sales (Appendix #6, #7). [Deferred. If approved later: presentation layer only, Super Admin only, exports/prints always true or watermarked, immutable config log.]
2. **"Multi-tenant schema" (SRS 15, Appendix #9):** is more than one company in scope? [No. Single company, multi-branch.] Is the Android companion native or a PWA? [PWA in Phase 7.]
3. **Deployment (Appendix #2):** cloud only, local-network server per branch, or hybrid? This decides whether an offline PWA is built at all. [Hybrid: local server option for outage-prone branches, offline PWA only if cloud-only is mandated, or outage risk accepted in writing.]
4. **bKash merchant API:** does the client have merchant/PGW credentials and sandbox access? Nagad/Rocket APIs too? [Manual TrxID entry in Phase 3, API in Phase 7.]
5. **SMS provider** (SSL Wireless, BulkSMSBD, Alpha, etc.), sender ID approval, Bangla Unicode cost? [Choose by Phase 5 start, adapter-based.]
6. **VAT:** are shelf prices VAT-inclusive? Should output VAT post to a VAT payable liability even though filing is manual? [VAT-inclusive, posted to VAT Payable when the rate is above 0.]
7. **Branch accounting:** are branch P&L plus a consolidated balance sheet enough for v1, or are per-branch balance sheets (inter-branch due-to/due-from) needed? [P&L only in v1.]
8. **Delivery challan:** does stock leave at challan or at invoice? Can a challan come before its invoice? [At invoice. A challan-first flow would reuse the hidden shipments SNI pattern later.]
9. **FIFO:** is it really needed, or is WAC acceptable for cookware? [WAC only in v1.]
10. **Item types:** replace the manufacturing-oriented `ItemType` values with `goods`/`service` for this product? [Add `goods`, hide the others.]
11. **Brands:** managed list or free text? [Managed `brands` table.]
12. **Principal rebates and incentives:** reduce inventory cost/COGS or count as other income? [COGS contra "Purchase rebates", confirm with the accountant.]
13. **Discounts:** report revenue net of discount, or gross plus a "Sales Discounts" contra account? [Gross plus contra, for discount reporting in the GL, as a backward-compatible option.]
14. **Gift vouchers and customer advances:** needed in v1? [Advances yes (Phase 5, Dr Cash / Cr Customer Advances, then Dr Advances / Cr AR). Gift vouchers deferred.]
15. **Negative stock policy for online POS:** is it ever allowed in normal operation? [Off, Super Admin toggle only.]
16. **Single active session and device binding:** mandatory for cashiers? [Yes for cashier role, optional for others.]
17. **Retention and backup:** RPO/RTO targets and off-site location for point-in-time restore (WAL archiving)? [RPO 15 min with WAL archiving, daily base backup, off-site object storage.]
