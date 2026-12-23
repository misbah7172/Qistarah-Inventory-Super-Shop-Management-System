# SESSION-NOTES.md — continuation brief

> Written 2026-12-21 at the end of the Claude Code setup/handover session, then refreshed when the handover docs were committed. Purpose: let a **new Claude session** continue without the old conversation history. Read `CLAUDE.md` (repo rules) and `docs/HANDOVER.md` (project state) first; this file only records what the setup session did and what to do next. Delete or refresh it once stale.

## What was set up (global, `~/.claude`)

- **Skills** (`~/.claude/skills/`): `erp-core-conventions`, `erp-accounting-rules`, `erp-rbac-permissions`, `erp-module-scaffold` (with `references/templates.md`), `erp-testing`, `erp-security-hardening`, `erp-unit-regression-testing`.
- **Agents** (`~/.claude/agents/`): `erp-architect`, `erp-module-builder`, `accounting-reviewer`, `erp-security-reviewer`, `erp-test-writer`, `erp-unit-regression-tester`, `codebase-explorer` (sonnet, read-only). All use `model: inherit` except explorer.
- **Output discipline** (in `erp-core-conventions` → "Verification output discipline", repeated in every agent): run targeted quiet checks, redirect big logs to a file, print only exit code + last ~40 lines / error lines, report commands + exit codes + counts, never paste full logs.
- **Not moved to project scope.** Skills/agents remain global, so metadata loads in every project. Optional: copy to `D:\Qistarah_Tech\.claude\skills` + `.claude/agents` and update the skill paths inside the agents.
- Kit index and docs: `D:\Claude-Skills\README.md`, `CLAUDE.md.template`, `HANDOVER.md.template`.

## Repo docs (committed)

- `CLAUDE.md` (~4k tokens, always loaded), `docs/HANDOVER.md` (~8k tokens, on demand), `docs/SESSION-NOTES.md` (this file).
- Committed on branch **`docs/claude-code-handover`** (branched from `feat/erp-phase6-reports` at `f8f218a`), not merged to `main`.

## Repo state when docs were refreshed (2026-12-21)

Another session was active all day and committed ERP phases 3–6 plus follow-ups while the handover was being written:

- **Branch:** `feat/erp-phase6-reports` at `f8f218a`, in sync with `origin`, **18 commits ahead of `main`**, not merged.
- **New since the first handover:** `b783ce8` Phase 5b recurring templates; `8cc536d` Phase 5c fixed assets & depreciation; `bdee706` sidebar scroll fix; `a2316b4` recurring scheduled-run owner-status gate + CSV export hardening; `4bdd545` Phase 6 financial statements, aging, sales/purchase reports and Quick Sale; `e143f57` demo seed; `f8f218a` inline "+ Add new" quick-add UI.
- **Schema:** 20 migrations, head `a9b4c7d6e380` (phase 22). Dev DB `qistarah_inventory` verified at `a9b4c7d6e380` (`uv run alembic current`).
- **Docker stack:** running — caddy :80/:443, backend internal :8000 (healthy), postgres host 5433.
- **Tests:** 26 pytest files, 57 test functions. No clean full-suite result for phases 3–6 recorded (last recorded clean run: 39 passed at Phase 2). Ruff/mypy not recorded. Frontend: `pnpm typecheck` clean at Phase 2; lint/build not recorded; no frontend test runner, no CI.

## Key decisions from this session

1. **The repo is single-company** — no `company_id`, no tenancy. The generic `erp-*` skills assume a multi-tenant async template; use them for accounting/immutability/locking/testing/security principles only, and follow this repo's actual conventions (sync SQLAlchemy, `api/` + `services/`, `resource:action` static permissions, cookie+CSRF auth).
2. **Don't over-delegate.** Full 5-agent loop ≈ 2–3× the tokens of working in the main session. Use the builder alone for normal features; one risk-matched reviewer (accounting vs security); test-writer only for gaps/bugs; unit-regression-tester for unit/regression work; explorer for unfamiliar areas.
3. **Handover without reading the codebase:** CLAUDE.md + HANDOVER.md + selective exploration; heavy reading goes to `codebase-explorer`, not the main context.
4. **Antigravity artifact:** `C:\Users\misba\.gemini\antigravity\brain\940f6337-4c1f-4dde-ba82-e23fb04e59c0\implementation_plan.md` (2026-12-19) — original 10-phase plan; **stale for ERP phases 15+**.

## Next steps

1. **Verify checks when the repo is quiet:** `uv run alembic upgrade head`, `uv run pytest -q`, `uv run ruff check .`, `uv run mypy app`, frontend `pnpm typecheck`, `pnpm lint`, `pnpm build`. Record results in `docs/HANDOVER.md`.
2. **Merge** `feat/erp-phase6-reports` (18 commits ahead of `main`) and the docs branch `docs/claude-code-handover` after checks pass. Optional branch cleanup.
3. **Quality hardening:** Vitest + RTL + MSW frontend tests; CI (pytest, ruff, mypy, pnpm typecheck/lint/build); DB-level protection for posted journals / audit logs.
4. **Production hardening:** `.env` review (`SECRET_KEY`, `COOKIE_SECURE=true`, `COOKIE_SAMESITE`, `CORS_ORIGINS`, `SITE_ADDRESS`) and rebuild Docker to match `HEAD`. Decide how `POST /api/recurring/run-due` is scheduled in production.
5. Confirm with the user whether more ERP modules are planned.

## Suggested first prompt in a fresh session (in `D:\Qistarah_Tech`)

```
Read CLAUDE.md and docs/HANDOVER.md, then run git log --oneline -8 and
git status --short. Continue with HANDOVER.md "Immediate next steps".
Scope reads to the diff and affected modules; do not scan the whole repo.
Plan first, wait for approval. Do not run pytest if another session may be testing.
```

## Context hygiene reminder

Keep sessions short per task; start fresh for unrelated work; use `/compact` with a focus instruction if continuing; monitor `/context`; keep heavy exploration in subagents. Fixed overhead from this kit is small (~6–8k tokens); messages dominate. Never run pytest concurrently with another session on this repo — both runs drop/recreate the `public` schema of `qistarah_inventory_test`.
