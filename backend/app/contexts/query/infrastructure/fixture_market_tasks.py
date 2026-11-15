"""Execute typed daily price lookups on the local demonstration dataset."""

from zoneinfo import ZoneInfo

from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider

_BAR_FIELDS = {
    "price_bars.close": "close",
    "price_bars.open": "open",
    "price_bars.high": "high",
    "price_bars.low": "low",
}
_VIETNAM = ZoneInfo("Asia/Ho_Chi_Minh")


class FixtureMarketTaskService:
    async def execute(self, task, *, user_id, as_of=None, snapshot_id=None) -> dict:
        field = _BAR_FIELDS.get(task.metrics[0]) if len(task.metrics) == 1 else None
        window = task.time_scope
        result = {
            "status": "source_limited",
            "answer": (
                "Kho mô phỏng chỉ hỗ trợ tra giá ngày cho một mã. "
                "Lượt này chưa có số liệu phù hợp với yêu cầu."
            ),
            "dataset_snapshot_id": "fixture-core-v0",
            "source_update": {"mode": "fixture", "attempted": False},
        }
        if (
            task.operation != "quote" or not field or len(task.entities) != 1
            or not task.entities[0].ticker or task.parameters.adjustment == "adjusted"
            or task.quote_kind in {"matched_trade", "minute_close"}
            or window.kind not in {"date", "latest_available"}
            or snapshot_id not in {None, "fixture-core-v0"}
        ):
            return result
        ticker = task.entities[0].ticker
        provider = FixtureMarketDataProvider()
        try:
            bars = provider.history(ticker)
        except KeyError:
            return result
        eligible = [
            bar for bar in bars if (as_of is None or bar.available_at <= as_of)
            and (window.date is None or bar.timestamp.astimezone(_VIETNAM).date() == window.date)
        ]
        if not eligible:
            return result
        bar = max(eligible, key=lambda item: item.timestamp)
        value = getattr(bar, field)
        source = provider.source_name(ticker)
        return {
            **result,
            "status": "complete", "answer": "",
            "source_update": {"mode": "fixture" if source == "fixture" else "cache"},
            "market": {"entities": {ticker: {
                "status": "ANSWERABLE", "value": value, "sample_count": 1,
                "inputs": [{"date": bar.timestamp.astimezone(_VIETNAM).date().isoformat(),
                            "value": value}],
            }}},
        }

    async def close(self) -> None:
        pass
