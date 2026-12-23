# Qistarah Inventory & Super Shop Management System

Single-company, multi-branch inventory and super-shop system (POS, inventory, purchasing, wholesale credit, warehouses, expenses, accounting, reports) for a Bangladesh retail business. Requirements: [docs/SRS_Features_and_Functionality.md](docs/SRS_Features_and_Functionality.md). Build plan: [docs/ROADMAP.md](docs/ROADMAP.md). Current status: [docs/HANDOVER.md](docs/HANDOVER.md).

## Architecture
- **Frontend:** React + TypeScript (strict) + Vite + Tailwind CSS + shadcn/ui + React Router + TanStack Query + React Hook Form + Zod
- **Backend:** Python 3.13 + FastAPI + Pydantic v2 + SQLAlchemy 2.x + Alembic
- **Database:** PostgreSQL 16 (persistent volume)
- **Reverse Proxy:** Caddy (serves frontend build and proxies `/api/*` to FastAPI)

## Local Development Setup

### 1. Environment
Copy `.env.example` to `.env` and update secrets/passwords:
```bash
cp .env.example .env
```

### 2. PostgreSQL (via Docker Compose)
```bash
docker compose up -d postgres
```

### 3. Backend
```bash
cd backend
uv sync --dev
uv run alembic upgrade head
uv run python -m app.cli create-admin --username admin --email admin@qistarah.local --full-name "Admin User" --password "<strong-password>"
uv run uvicorn app.main:app --reload --port 8001
```

Run backend checks:
```bash
cd backend
uv run ruff check .
uv run mypy app
uv run pytest
```

### 4. Frontend
```bash
cd frontend
pnpm install
pnpm dev
```

Run frontend checks:
```bash
cd frontend
pnpm typecheck
pnpm lint
pnpm build
```

## Full Stack Deployment (Docker Compose)
```bash
docker compose up --build -d
```

## Database Backup & Restore Procedures

### Automated Backup
- Linux/macOS cron (runs `pg_dump -Fc` + SHA-256 + retention pruning):
  ```bash
  ./deploy/backup/backup.sh
  ```
- Windows Task Scheduler:
  ```powershell
  .\deploy\backup\backup.ps1
  ```

### Restore & Verification Procedure
1. Verify checksum (`sha256sum -c <file>.dump.sha256` or `Get-FileHash`).
2. Restore into a clean verification database first before replacing production:
   ```bash
   docker compose exec -T postgres psql -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE qistarah_restore_check;"
   docker compose exec -T postgres pg_restore -U "$POSTGRES_USER" -d qistarah_restore_check --clean --if-exists < deploy/backup/dumps/qistarah_inventory_YYYYMMDDTHHMMSSZ.dump
   ```
3. Verify schema & table counts:
   ```bash
   docker compose exec -T postgres psql -U "$POSTGRES_USER" -d qistarah_restore_check -c "SELECT count(*) FROM stock_movements;"
   ```
4. For production restore, stop `backend` (`docker compose stop backend`), run `pg_restore --clean --if-exists` against `$POSTGRES_DB`, run `alembic upgrade head`, and restart `backend`.
