# Backend

The backend is a modular monolith. It exposes the public API and owns all domain calculations. A context is a business boundary, not a deployable microservice.

## Dependency direction

```text
api -> application -> domain
                  ^
infrastructure ----+
```

`domain/` is framework-free. `application/` contains use cases and ports. `infrastructure/` contains PostgreSQL, Qdrant, object-store and provider adapters. API routers only translate HTTP DTOs to application commands.

## Context ownership

| Context | Owner | First responsibility |
|---|---|---|
| market | Member A | typed market query and read-only repository |
| portfolio | Member A | append-only ledger and deterministic PnL |
| backtesting | Member A | snapshot reader and next-session simulator |
| financial | Member B | report parse, table facts and retrieval |
| news | Member B | snapshot news retrieval and deduplication |
| evaluation | Member B | gold dataset and scoring harness |
| query/evidence/datasets | Both | shared contracts and review required |

Do not import another context's infrastructure package. Cross-context calls go through a port in `application/ports.py` or an API contract.
