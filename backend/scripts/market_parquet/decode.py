import io
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pyarrow.parquet as pq

VN = timezone(timedelta(hours=7))
FIELDS = ["open_price", "highest_matched_price", "lowest_matched_price", "close_price"]
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def decode(buf, symbol, rejected=None):
    fields = FIELDS + [f + "_adjusted" for f in FIELDS]
    table = pq.ParquetFile(io.BytesIO(buf)).read(
        columns=["symbol", "trading_date", "pidkey", *fields], use_threads=False
    )
    if not table.num_rows or str(table["trading_date"].type) != "timestamp[ns]":
        raise ValueError("unexpected trading_date or empty file")
    from collections import Counter

    timestamps = table["trading_date"].cast("int64").to_pylist()
    counts = Counter(
        datetime.fromtimestamp(s // 10**9, VN).date() for s in timestamps if s is not None
    )
    for row, stamp in zip(table.to_pylist(), timestamps, strict=True):
        if row["symbol"] != symbol:
            raise ValueError("symbol")
        if stamp is None and rejected is not None:
            rejected.append((None, "timestamp"))
            continue
        day = datetime.fromtimestamp(stamp // 10**9, VN).date()
        pid = f"{symbol}{day:%d}-{MONTHS[day.month - 1]}-{day:%y}"
        identifiers = (
            pid,
            pid.replace(symbol + "0", symbol, 1),
            f"{symbol}{day:%d-%m-%y}",
            f"{symbol}{day.day}-{day:%m-%y}",
            f"{symbol}{day.day}-{day.month}-{day:%y}",
            f"{symbol}{day:%d}-{day.month}-{day:%y}",
        )
        if counts[day] > 1:
            if rejected is None:
                raise ValueError((symbol, day, "duplicate"))
            rejected.append((day, "duplicate"))
            continue
        if row["pidkey"] not in identifiers:
            if rejected is None:
                raise ValueError((symbol, day, row["pidkey"]))
            rejected.append((day, "pidkey"))
            continue
        prices = [row[k] for k in fields]
        for o, h, low, c in (prices[:4], prices[4:]):
            if not all(
                isinstance(x, Decimal) and x > 0 and x.as_tuple().exponent == -4
                for x in (o, h, low, c)
            ) or not (low <= min(o, c) <= max(o, c) <= h):
                if rejected is None:
                    raise ValueError((symbol, day, o, h, low, c))
                rejected.append((day, "ohlc"))
                break
        else:
            yield "\t".join([symbol, day.isoformat(), *(format(x, "f") for x in prices)])


if __name__ == "__main__":
    import json

    rejected = []
    try:
        rows = list(decode(sys.stdin.buffer.read(), sys.argv[1], rejected))
        print(json.dumps({"rows": rows, "excluded": rejected}, default=str))
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}))
