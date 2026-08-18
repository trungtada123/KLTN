from datetime import datetime
from typing import NewType

DatasetSnapshotId = NewType("DatasetSnapshotId", str)
TraceId = NewType("TraceId", str)
Ticker = NewType("Ticker", str)


def require_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must include a timezone")
    return value
