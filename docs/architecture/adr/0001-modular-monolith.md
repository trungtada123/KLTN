# ADR-0001: Modular Monolith

## Status

Accepted

## Decision

Use one FastAPI application with explicit bounded contexts and one optional Valkey/arq worker. Keep PostgreSQL as the system of record; add Qdrant and MinIO only for the P0b/full profile.

## Rationale

Two developers and a ten-week window need one debuggable deployment boundary. Context boundaries preserve a future extraction path without the operational cost of microservices, Airflow and multiple brokers.

## Consequences

Cross-context calls use ports/contracts. Infrastructure imports cannot leak into domain code. A later service split is possible only after a measured bottleneck and a new ADR.
