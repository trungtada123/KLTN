# API contracts

## Shared schemas

- [Query response](json-schema/query-response.schema.json)
- [Financial report Q&A](json-schema/financial-report-qa.schema.json)

Keep shared JSON schemas in `contracts/json-schema/`. Update the versioned contract, backend and frontend together when a stable request or response changes. Generate OpenAPI from [the backend API](../backend/app/api/) at release time. Export to `contracts/openapi/` as needed and keep generated files unchanged.

## Market ETL and snapshot API v1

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

Failures are sanitized codes; never include provider payloads/credentials.
Snapshot history is public market data. Run listings and operational diagnostics
require an authenticated admin session on the separate admin service.

## Autonomous whole-market contract v1

Scope is every equity explicitly classified `stockType=Stock` by SSI for
HOSE/HNX/UPCOM, without a hard-coded display list. Futures, bonds, warrants,
funds/ETFs, indices and unclassified instruments are excluded. The collector
does not request the index list or subscribe to index/derivative streams.
Metadata discovery is atomic across all boards; an incomplete
response cannot deactivate instruments. New listings are queued automatically;
removed symbols retain history and old immutable snapshots.

On live/database API startup, a supervised child collector starts automatically.
A PostgreSQL advisory lock elects one collector per database. Cold history loads
in the background, with durable per-symbol checkpoints. Restart resumes completed
symbols; failures retry with capped backoff, without blocking other symbols.
Daily history excludes unfinished sessions, merges an overlap window and runs a
weekly full reconciliation. Requests have shared throttling and bounded retries.

Market streaming uses an FCData token (no Trading/OTP) and explicit stock-symbol
groups, covering every discovered equity without index/derivative subscriptions.
Reconnect obtains a new token and resubscribes. Connection/acknowledgement and
actual observed trade events are distinct statuses. Latest quotes are coalesced
once per second per symbol; this is not a complete exchange tick archive.
Heartbeat/scope/network errors are visible; no fake realtime or fixture fallback.

GET /api/v1/market/full/status: durable progress, heartbeat/leader state,
coverage (ready/no_data/retry), stream state, gaps, dropped/coalesced counts.
GET /api/v1/market/full/instruments: server pagination/search/board filter over
the full discovered universe, with cached quote/history status and explicit nulls.
GET /api/v1/market/full/history/{ticker}: stored canonical latest history (or a
selected published snapshot), no ad-hoc browser upstream request per symbol.

Whole-market snapshots pin the discovered universe and current revision map.
They only publish when every discovered symbol is ready or explicitly no_data;
the manifest lists no_data rather than pretending those symbols have bars.
Invalid individual OHLCV rows are quarantined verbatim in checkpoint/receipt
quality. A ready symbol can retain valid rows with an explicit rejection count,
warning and quarantine hash pinned by the manifest. Its ETL receipt is partial;
this does not claim complete source coverage. All-invalid responses remain failures.
Backtest still requires explicit snapshot and a bounded, visible ticker selection;
it never assumes every listing has a common trading calendar.

Setup/Start/Stop at repository root are the documented handoff entry points.
Setup installs locked dependencies and provisions only a dedicated local DB
when requested/needed. Existing secrets/configuration are preserved. Startup
migrates the configured DB, starts API/web and the collector; shutdown owns only
its children. Missing credentials are actionable waiting_configuration, not success.
