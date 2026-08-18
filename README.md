# FinAgent

FinAgent is a greenfield graduation project for evidence-grounded Vietnamese stock-data analysis. The old DataPlatforms repository is a capability/reference baseline only; it is intentionally excluded from this repository.

The canonical implementation plan is [docs/planning/ke_hoach_hien_thuc_hoa_finagent.md](docs/planning/ke_hoach_hien_thuc_hoa_finagent.md). The repository is organized so two developers can work in parallel without sharing mutable infrastructure code.

## Repository map

```text
backend/       FastAPI modular monolith, domain contexts, migrations, workers
frontend/      React application organized by user-facing feature
contracts/     API and JSON schemas shared by backend/frontend/tests
data/          Small committed fixtures and immutable snapshot manifests
experiments/   Evaluation datasets/configs; generated runs are ignored
artifacts/     Exported backtest/evaluation/ingestion outputs; ignored by default
docs/          Architecture, ADRs, research notes, runbooks and plan
infra/         Compose profiles, Dockerfiles, Prometheus and Grafana config
scripts/       Cross-platform bootstrap and structure checks
```

## Profiles

`core` is the default local profile: API, PostgreSQL and frontend. `full` adds Valkey worker, Qdrant and MinIO for P0b/P1 work. Airflow, RabbitMQ and live crawlers are intentionally not core dependencies.

## Start here

1. Copy `.env.example` to `.env` and review every value.
2. Read [docs/architecture/repository-structure.md](docs/architecture/repository-structure.md) and [CONTRIBUTING.md](CONTRIBUTING.md).
3. Run `./scripts/check_structure.ps1`.
4. Start implementation from a vertical slice: market fixture -> API -> `/chat` UI -> trace.

## Safety and reproducibility

No credentials, raw provider dumps, generated experiment runs or local reference repositories are committed. Every backtest/evaluation run must record a dataset snapshot ID, code commit, strategy/config hash and seed.
