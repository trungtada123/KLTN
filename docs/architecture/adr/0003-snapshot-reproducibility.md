# ADR-0003: Immutable Snapshot Inputs

## Status

Accepted

## Decision

Every query experiment and backtest resolves and persists an immutable `dataset_snapshot_id`, selection predicate/hash, code/config revision and availability policy. Published rows are append-only; corrections create new versions.

## Consequences

Live discovery is separated from reproducible evaluation. A missing or unverifiable `available_at` excludes a fact from the primary PIT backtest.
