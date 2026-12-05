"""Recover observed minute closes after a gap in the realtime stream."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.contexts.market.domain.models import QuoteEvent
from app.contexts.market.infrastructure.ssi_normalizers import normalize_ohlc

VN = ZoneInfo("Asia/Ho_Chi_Minh")
MINUTE_CHANNEL = "ssi_v3_minute_close"


def recovery_window(now: datetime) -> tuple[datetime, datetime] | None:
    local = now.astimezone(VN)
    if local.weekday() >= 5 or not time(9, 1) <= local.time() < time(15, 15):
        return None
    start = datetime.combine(local.date(), time(9), VN)
    return start, local.replace(second=0, microsecond=0)


def recovered_quotes(
    ticker: str, payload: dict, start: datetime, end: datetime, observed: datetime,
) -> list[QuoteEvent]:
    rows = payload["data"]
    if not rows:
        return []
    # SSI can return the whole session for an intraday time range. Keep only
    # completed minutes inside the window before persisting the observations.
    by_timestamp = {}
    for bar in normalize_ohlc(payload, ticker=ticker, available_at=observed):
        if not start <= bar.timestamp < end:
            continue
        previous = by_timestamp.setdefault(bar.timestamp, bar)
        if previous != bar:
            raise ValueError("SSI returned conflicting minute candles")
    return [
        QuoteEvent(
            ticker, stamp + timedelta(minutes=1), bar.close, bar.volume, observed, MINUTE_CHANNEL,
        )
        for stamp, bar in sorted(by_timestamp.items())
        if bar.volume > 0
    ]
