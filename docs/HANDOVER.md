# Handover — Qistarah Inventory & Super Shop

> Living handover doc. Update it whenever project state or priorities change. Detailed rules live in `../CLAUDE.md`; the phased plan in `ROADMAP.md`.

Last updated: 2026-12-23.

## Where things stand

- This repo is a fork of the Qistara Inventory light-ERP (`D:\Qistara_Tech`, commit `f6cced4`), repurposed for the client SRS in `docs/SRS_Features_and_Functionality.md`.
- **Phase 0 (foundation) is done**:
  - Renamed to Qistarah everywhere (app title, package names, DB names, cookies `qistarah_session` / `qistarah_csrf`, Docker project/volumes/images `misbah7172/qistarah`).
  - Isolated from the original project on the same PC: Postgres 5434, backend 8001, Vite 5174, Caddy 8080/8443; own databases `qistarah_inventory` and `qistarah_inventory_test`; fresh `POSTGRES_PASSWORD` and `SECRET_KEY` in `.env`.
  - Out-of-scope modules hidden in the UI (`frontend/src/lib/modules.ts`): BOM, manufacturing, custom modules, finished goods, shipments, recipients. Their routes redirect to the dashboard, their dashboard tiles are hidden, and the backend is untouched.
  - `CLAUDE.md`, this handover and `README.md` rewritten; the architect plan is saved as `docs/ROADMAP.md`.
- **Phase 1 slice 1 (branch master + branch scope) is done** on branch `phase-1/branches` (not committed yet):
  - `branches` + `user_branches` tables, `locations.branch_id NOT NULL` (backfilled to the seeded head office `HO`); every existing and new user gets HO as default branch (`auth_service.create_user` → `branch_service.assign_initial_branches`).
  - Permissions `branches:read` (all roles), `branches:manage` and `branches:all` (admin).
  - `BranchScope` (`app/domain/branch_scope.py`, re-exported from `app/api/deps.py`) + `get_branch_scope` reading `X-Branch-Id` (branch uuid or `all`); applied so far only to `/api/locations`.
  - `/api/branches` CRUD + `PUT/GET /api/branches/users/{user_id}`; `/api/auth/me` (and login) return `branches`, `default_branch_id`, `can_view_all_branches`.
  - Frontend: `lib/branch.ts` (sessionStorage `qistarah.activeBranch`, `apiRequest` sends `X-Branch-Id`), header branch selector, `features/branches/BranchesPage.tsx` at `/branches`.
  - Security review (erp-security-reviewer) fixes applied: branch-master writes serialized with an advisory lock (no 500 on concurrent head-office/code races), the branch's balance rows are locked during the deactivation stock check, no child locations under a parent in an inactive branch, and user-branch assignment also requires `users:manage`.
  - **Known gap until slice 2:** only `/api/locations` enforces branch scope. Inventory, movements, transfers, items, sales, purchasing, banking and reports still ignore branches, so restricting a user to one branch is not yet a security boundary. Slice 2 must add `assert_location_in_scope` (or equivalent) to every service taking a location id, plus `branch_id` on document headers and journals.
  - Next Phase 1 slices: `branch_id` on transaction headers and journals + scope threaded through services/reports, then DB-backed roles (phase 26), then security controls.
- Alembic head `d1a5b7c3e260` (phase 25, branches).
- Gap analysis against the SRS: roughly 40–45% already exists. The largest gaps are multi-branch, a real POS (counters, cash drawers, hold/recall, keyboard flow), the product model (unit conversion, price tiers, batch/expiry, variants), local payments (bKash/Nagad/Rocket, cheques, split payment) and a Bangla UI.

## Decisions (ROADMAP §0)

- D1 Single company, multi-branch via `branch_id`; no tenancy.
- D2 Posted invoices are never edited or deleted, even by Super Admin (cancel/reverse instead).
- D3 Sales masking is deferred until the PM gives a business and legal reason.
- D4 Out-of-scope modules are hidden, code kept.
- D5 VAT is captured only, no filing.

## Next step

**Phase 1 — Branch and access foundation** (`docs/ROADMAP.md` → "Phase 1"): branches with a backfill migration (phase 25), branch scoping through services and reports, DB-backed roles (phase 26), and forced password change / idle timeout / single session. Work on a feature branch such as `phase-1/branches`. First get the PM's answers to the ROADMAP §4 questions that affect Phase 1 (deployment model Q3, retail item type Q10).

## First run on this PC

```powershell
docker compose up -d postgres                 # qistarah-postgres-1 on host port 5434
cd backend; uv run alembic upgrade head
uv run python -m app.cli create-admin --username admin --email admin@qistarah.local --full-name "Admin User" --password "<pw>"
uv run uvicorn app.main:app --reload --port 8001
cd ../frontend; pnpm dev                        # http://localhost:5174
```

Optional demo data: `uv run python -m app.seed_demo` (it seeds the inherited modules, including the hidden ones).

## Verification baseline (2026-12-23, Phase 1 slice 1)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run mypy app` | Success, 137 source files |
| `uv run pytest -q` | 74 passed |
| `pnpm typecheck`, `pnpm lint`, `pnpm build` | exit 0 (chunk-size warning only) |

## Open items outside the code

- GitHub repo secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` are needed for the publish workflow (push to `release`).
- PM questions in ROADMAP §4 (masking, deployment model, bKash API access, SMS provider, VAT-inclusive prices, Android/PWA, and others).
- `deploy/backup/dumps/` holds database dumps copied from the original project (its real data). They are gitignored; delete them if not needed.
