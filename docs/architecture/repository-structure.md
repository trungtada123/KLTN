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
data/                  fixtures and snapshot manifests, never runtime cache
experiments/            reviewed research inputs, not application state
docs/                   decisions and reproducibility instructions
infra/                  deploy/runtime configuration only
```

## Context rule

Each backend context has exactly three layers:

- `domain`: entities, value objects and deterministic policies; no FastAPI, SQLAlchemy, Qdrant or provider imports.
- `application`: commands, queries and ports; orchestrates use cases through interfaces.
- `infrastructure`: implementations of ports, persistence mappings and provider clients.

`query` may orchestrate agent ports. `evidence` validates claims. `portfolio` and `backtesting` calculate numbers without LLM calls. `telegram` only translates updates to API calls.

## Parallel work map

| Workstream | Primary owner | Allowed paths | Review required |
|---|---|---|---|
| Market + PIT | A | `backend/app/contexts/market`, `datasets`, market fixtures | DB/contracts |
| Portfolio + simulator | A | `portfolio`, `backtesting`, backtest tests/configs | Finance protocol |
| Financial + news | B | `financial`, `news`, ingestion fixtures | Evidence/contracts |
| Evaluation | B | `evaluation`, `experiments/datasets`, scorer tests | Statistical protocol |
| Website | B | `frontend/src/features`, components and tests | API contract |
| Shared integration | Both | `contracts`, `query`, `evidence`, migrations, infra | Both approvals |

## Physical deployment profiles

`core` runs API + PostgreSQL + frontend and supports the first market vertical slice. `full` adds Valkey/arq, Qdrant and MinIO for P0b/P1. Prometheus/Grafana, Telegram, live crawl, Airflow and RabbitMQ remain optional profiles.

## What must never be committed

Provider keys, `.env`, raw dumps, model weights, database volumes, generated runs, nested reference repositories and temporary document-rendering folders.
