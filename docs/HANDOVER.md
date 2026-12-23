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
- Alembic head `c7e2a9f4d150` (phase 24). The dev DB is migrated and **empty** (no users yet).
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

## Verification baseline (2026-12-23, Phase 0)

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run mypy app` | Success, 132 source files |
| `uv run pytest -q` | 63 passed |
| `pnpm typecheck`, `pnpm lint`, `pnpm build` | exit 0 (chunk-size warning only) |

## Open items outside the code

- GitHub repo secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` are needed for the publish workflow (push to `release`).
- PM questions in ROADMAP §4 (masking, deployment model, bKash API access, SMS provider, VAT-inclusive prices, Android/PWA, and others).
- `deploy/backup/dumps/` holds database dumps copied from the original project (its real data). They are gitignored; delete them if not needed.
