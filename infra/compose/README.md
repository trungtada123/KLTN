# Compose profiles

- `docker compose -f infra/compose/docker-compose.core.yml up --build` starts the P0a API database slice.
- `docker compose -f infra/compose/docker-compose.full.yml up --build` includes Valkey, Qdrant and MinIO for P0b/P1 work.

The full profile is deliberately additive. Do not add Airflow or RabbitMQ to core without an ADR and a measured need.
