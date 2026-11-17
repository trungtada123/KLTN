# Market ETL and snapshot API v1

ETL scope: daily unadjusted OHLCV, discovered Stock equities on HOSE/HNX/UPCOM,
400 calendar days. A run records requested bounds, provider, timestamps,
received/accepted/rejected/duplicate row counts, per-symbol outcomes and
revision/snapshot lineage. Terminal states: complete, partial, failed.
A full-universe snapshot requires every member to be ready/no_data at the requested
cutoff. Quarantined rows may yield a published snapshot with explicit partial quality.
Retrying identical facts reuses revisions and snapshot IDs. Cycles with no new
history jobs do not create empty receipts. Publication and receipt finalization commit
in one transaction.
`available_at` is observation time, not inferred historical publication time.

- `GET /api/v1/admin/market/etl-runs?limit=20`: authenticated admin API only
  (separate service, port 8001); the former public receipts endpoint returns 404.
- `GET /api/v1/market/snapshots`: published market snapshots with source,
  content hash, as_of, actual tickers, row count, date bounds and replay policy.
  Response `{mode, snapshots}`; fixture is only offered in fixture mode.
- `GET /api/v1/market/snapshots/{id}/history/{ticker}`: snapshot-pinned OHLCV,
  source, manifest hash, observation cutoff and `available_at` for each bar.
  Unknown snapshot/ticker: 404; no fallback to live or synthetic data.
- `POST /api/v1/backtests`: `dataset_snapshot_id` selects the same immutable
  history. Required outside fixture mode; a live/database deployment rejects
  `fixture-core-v0`. Omitted tickers use actual snapshot coverage, not all
  instruments in the security master. No common timestamp => 422, no relabeling.
  Response adds source/data_kind/availability_policy and calendar alignment
  diagnostics. Results explicitly disclose retrospective replay: observed SSI
  history cannot establish the historical publication time of revisions.

Failures are sanitized codes; never include provider payloads/credentials.
Snapshot history is public market data. Run listings and operational diagnostics
require an authenticated admin session on the separate admin service.
