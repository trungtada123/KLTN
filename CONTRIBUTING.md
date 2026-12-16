# Contributing to FinAgent

## Branches

Use `main` only for reviewed, reproducible work. Create short-lived branches:

```text
feature/<context>-<short-name>
fix/<context>-<short-name>
research/<topic>-<short-name>
```

Examples: `feature/market-query-contract`, `feature/financial-table-parser`.

## Ownership boundaries

- Member A owns `market`, `portfolio`, `backtesting` and database/PIT integration.
- Member B owns `financial`, `news`, evaluation annotation and `frontend`.
- Both members review `contracts`, `query`, `evidence`, migrations and final experiments.
- A context may depend on `shared` and declared ports, but must not import another context's infrastructure module.
- API routers map DTOs only; business rules belong to application/domain code.
- Frontend features call `frontend/src/api`; they must not build URLs or database assumptions locally.

## Change rules

1. Add or update an ADR for a new dependency, service, or cross-context contract.
2. Change API schemas in `contracts/` first, then update backend and frontend together.
3. Add an Alembic migration for schema changes. Never edit a published snapshot in place.
4. Keep fixtures small and synthetic/ licensed. Create `artifacts/` or `experiments/runs/` locally when needed. Git ignores generated results there. Keep the manifest, commit, model and prompt versions, seed and checksums with each published run. See [News evaluation cases](data/evaluation/news/).
5. A pull request must state owner, acceptance test, data snapshot, and rollback/cut-scope plan.

## Local checks

```powershell
./scripts/check_structure.ps1
uv run --project backend pytest
pnpm --dir frontend lint
pnpm --dir frontend test
```

The full Docker/Qdrant/MinIO suite runs in CI or before a release. Do not make a provider key a prerequisite for unit tests.
