# Whole-market collector and durable checkpoints

Keep the modular monolith; add one supervised collector child and PostgreSQL
leader election rather than a mandatory queue/scheduler service. Discover the
source universe, checkpoint each symbol, reuse immutable per-symbol revisions,
then publish an aggregate snapshot. This avoids re-downloading all history and
copying all-market rows on every incremental update.

Serve cached paginated market data to browsers. Subscribe explicit stock-symbol groups,
bounded quote coalescing and batch persistence. Persist progress and source
limitations. API health does not wait for a multi-thousand-symbol cold load.

Research: SSI's current V3 documentation confirms market streaming does not need
OTP, supports exchange subscriptions, and communicates request quotas via headers:
https://developers.ssi.com.vn/en/docs/tutorials/streaming-advanced
https://developers.ssi.com.vn/en/docs/api-reference/subscribeUnsubscribeMarketData
https://developers.ssi.com.vn/en/docs/faq/service-overview

Observed read-only probe on the receiving machine: 870 HOSE + 418 HNX + 848 UPCOM
symbols; a DATA subscription to all three boards acknowledged `ok` using only an
FCData token. A Saturday acknowledgement is not proof of live trade arrival.

The board master includes non-equity instruments. The user's clarified scope
is equities only: require `stockType=Stock` on HOSE/HNX/UPCOM. Do not infer an
equity from its ticker shape, and do not include unknown types. No index-list
requests or index/futures streams are started. The observed equity universe is
1,517 symbols (409 HOSE, 299 HNX, 809 UPCOM). Earlier mixed-asset discovery is
retained only as historical audit data, excluded from active lists and defaults.

HTTP 200 with business code 204 and null data is confirmed no-content; arbitrary
null/error responses are not. A real BNW observation had open greater than high.
Quarantine invalid source rows with an explicit receipt/manifest warning while
retaining valid history. Never repair the values or call all-invalid data empty.
