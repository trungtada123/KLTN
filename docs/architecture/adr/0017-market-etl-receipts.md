# Durable market ETL receipts and explicit snapshot replay

Retain the existing SSI collector, normalized immutable revision tables and
snapshot links. Add an append-only-per-attempt run receipt (running -> terminal)
so status files are not the only evidence of partial/failed extraction. Keep
partial facts staged and never advertise them as a complete snapshot.

Market history preview and backtest explicitly select the same snapshot.
Current quotes remain a separate live product. Never align disjoint calendars
by ordinal index and never silently use fixture data in live mode.

The collector records observation-time availability. A backtest is a
retrospective price replay, not proof of historically available provider
revisions. Feature computation uses prefixes; order execution remains on the
next session. No new dependency or external service is introduced.
