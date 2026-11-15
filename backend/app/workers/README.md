# Workers

`python -m app.workers --news --interval-seconds 1800` runs a bounded RSS refresh loop.
Use `--once` for a single refresh. It calls the same collector/repository as live
news queries, freezes exact snapshots, preserves provider warnings and stores
only retention-approved content. No queue, model weights or paid API is required.

Start one refresh process per database. Future expensive embedding/evaluation jobs
can use the optional ARQ/Valkey runtime; they are not enabled by the RSS worker.

`python -m app.workers --market --history-days 1000 --interval-seconds 30`
runs SSI FCData history capture and the v3 WebSocket trade stream. The current
default is `SSI_FCDATA_PROTOCOL=v3`; set `SSI_LIVE_ENABLED=true` and configure
`SSI_FCDATA_API_KEY` plus `SSI_FCDATA_API_SECRET` for the v3 REST data token.
The token endpoint payload uses `apiKey` and `apiSecret`. `ConsumerID`,
`ConsumerSecret`, and `PublicKey` are not required for that REST token. REST
market-data history also does not need OTP. `PrivateKey` is for signing Trading
order requests and is not used by this read-only market-data worker. Do not map
fields by guessing from credential labels.

The worker reads historical OHLC through `/api/v3/data/ohlc`, then waits for
OTP before opening the v3 realtime WebSocket. It subscribes to
`DATA/trade.<symbol>` for matched-trade events and reports a waiting-for-OTP
state until the existing Connections flow at `/connections` completes. Use that
page to start and verify the short-lived Trading/Stream session; never put OTP
in worker arguments, `.env`, or logs. The app uses this session for read-only
portfolio queries and streaming; it does not submit orders. The worker reports
missing credentials and retries; it never substitutes fixture bars, bid/ask
prices or fabricated fundamentals.

FCData v2 remains an explicit legacy mode: set `SSI_FCDATA_PROTOCOL=v2` and
configure the v2 ConsumerID/ConsumerSecret pair only when using that contract.
The legacy `DailyOhlc` and SignalR `X-TRADE`/`X-QUOTE` channels are not used by
the default v3 worker. Do not mix v2 and v3 credentials or protocol settings.

On Windows, `scripts/start-real-data.ps1` starts both workers in the background
and reuses their verified process IDs. Its market status file lives at
`.runtime/ssi-market.status.json`. The application exposes actual persisted
history/quote counts at `/api/v1/market/ingestion-status`. REST observations keep
their REST channel; only v3 `DATA/trade.<symbol>` messages supply stream price
events. A closed market may have no new ticks, even when the transport is
connected. Check the app's live status and worker status before describing the
stream as active; a worker waiting for OTP has not received stream ticks.

Official contract references: [SSI v3 auth-token](https://developers.ssi.com.vn/docs/api-reference/auth-token),
[SSI SDK overview](https://developers.ssi.com.vn/docs/sdk/overview), and
[Trading order signing](https://developers.ssi.com.vn/docs/api-reference/trade-order-place).
