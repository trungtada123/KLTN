# ADR-0004: SSC Ingestion Boundary

## Status

Accepted

## Decision

The SSC adapter belongs to `ingestion`. It verifies and stores immutable PDFs, then emits raw-artifact metadata. The financial context maps verified artifacts to source documents and parses them separately.

## Consequences

The SSC adapter cannot write financial facts, evidence, snapshots or backtest inputs. SSC `published_at` remains provenance. Its reports have `available_at = null` until a versioned availability policy is proven.
