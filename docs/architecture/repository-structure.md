# Repository Structure

## Non-negotiable boundaries

The repository is a single deployable modular monolith plus an optional worker. Modularity is enforced through ownership and dependency direction, not through premature microservices.

```text
backend/app/
  api/                 HTTP DTOs and route mapping only
  core/                settings, errors, shared primitives
  contexts/<domain>/   domain/application/infrastructure boundary
  integrations/        Telegram and external channel adapters
  workers/             arq job entry points
  db/                  session, metadata and repository plumbing
frontend/src/
  app/                 app shell, routing and providers
  api/                 typed HTTP client; only place that knows endpoints
  features/<use-case>/ feature state, hooks and views
  components/          reusable presentation without domain calculations
contracts/             versioned API/JSON schemas
data/                  fixtures, dataset manifests and evaluation cases
experiments/            notes for local research inputs and outputs
docs/                   decisions and reproducibility instructions
infra/                  deploy/runtime configuration only
```

## Context rule

Each backend context has exactly three layers:

- `domain`: entities, value objects and deterministic policies; no FastAPI, SQLAlchemy, Qdrant or provider imports.
- `application`: commands, queries and ports; orchestrates use cases through interfaces.
- `infrastructure`: implementations of ports, persistence mappings and provider clients.

Keep changes to table or column definitions in the same pull request as their migrations and update the affected data contracts or runbooks.

`query` may orchestrate agent ports. `evidence` validates claims. `portfolio` and `backtesting` calculate numbers without LLM calls. `telegram` only translates updates to API calls.

## Parallel work map

| Workstream | Primary owner | Allowed paths | Review required |
|---|---|---|---|
| Market + PIT | A | `backend/app/contexts/market`, `datasets`, market fixtures | DB/contracts |
| Portfolio + simulator | A | `portfolio`, `backtesting`, backtest tests/configs | Finance protocol |
| Financial + news | B | `financial`, `news`, ingestion fixtures | Evidence/contracts |
| Evaluation | B | `data/evaluation`, evaluation runners, scorer tests | Statistical protocol |
| Website | B | `frontend/src/features`, components and tests | API contract |
| Shared integration | Both | `contracts`, `query`, `evidence`, migrations, infra | Both approvals |

## Physical deployment profiles

`core` runs API, PostgreSQL and frontend. `full` adds Valkey, Qdrant and MinIO. The Admin console and service health endpoints provide operational status. See the [Compose guide](../../infra/compose/README.md) for the overlays used to run Admin, News, financial reports and Telegram.

## What must never be committed

Provider keys, `.env`, raw dumps, model weights, database volumes, generated runs, nested reference repositories and temporary document-rendering folders.
