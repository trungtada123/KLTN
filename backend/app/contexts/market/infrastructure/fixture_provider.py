from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.contexts.market.domain.models import FundamentalSnapshot, Instrument, PriceBar, QuoteEvent
from app.contexts.market.domain.popular_symbols import POPULAR_SYMBOLS

_LEGACY_UNIVERSE: tuple[tuple[str, str, str, str], ...] = (
    ("FPT", "HOSE", "FPT Corporation", "Technology"),
    ("VCB", "HOSE", "Vietcombank", "Banking"),
    ("VIC", "HOSE", "Vingroup", "Real estate"),
    ("VHM", "HOSE", "Vinhomes", "Real estate"),
    ("HPG", "HOSE", "Hoa Phat Group", "Materials"),
    ("SSI", "HOSE", "SSI Securities", "Financial services"),
    ("VND", "HOSE", "VNDirect Securities", "Financial services"),
    ("VCI", "HOSE", "Vietcap Securities", "Financial services"),
    ("HCM", "HOSE", "HCMC Securities", "Financial services"),
    ("MBB", "HOSE", "MB Bank", "Banking"),
    ("ACB", "HOSE", "Asia Commercial Bank", "Banking"),
    ("TCB", "HOSE", "Techcombank", "Banking"),
    ("VPB", "HOSE", "VPBank", "Banking"),
    ("CTG", "HOSE", "VietinBank", "Banking"),
    ("BID", "HOSE", "BIDV", "Banking"),
    ("STB", "HOSE", "Sacombank", "Banking"),
    ("VRE", "HOSE", "Vincom Retail", "Real estate"),
    ("MSN", "HOSE", "Masan Group", "Consumer"),
    ("MWG", "HOSE", "Mobile World", "Retail"),
    ("PNJ", "HOSE", "Phu Nhuan Jewelry", "Retail"),
    ("SAB", "HOSE", "Sabeco", "Consumer"),
    ("GAS", "HOSE", "PV Gas", "Energy"),
    ("PLX", "HOSE", "Petrolimex", "Energy"),
    ("POW", "HOSE", "PV Power", "Utilities"),
    ("VNM", "HOSE", "Vinamilk", "Consumer"),
    ("GMD", "HOSE", "Gemadept", "Industrials"),
    ("REE", "HOSE", "REE Corporation", "Industrials"),
    ("KDH", "HOSE", "Khang Dien House", "Real estate"),
    ("NVL", "HOSE", "Novaland", "Real estate"),
    ("PDR", "HOSE", "Phat Dat", "Real estate"),
    ("DIG", "HOSE", "DIC Corp", "Real estate"),
    ("CEO", "HNX", "CEO Group", "Real estate"),
    ("DXG", "HOSE", "Dat Xanh Group", "Real estate"),
    ("KBC", "HOSE", "Kinh Bac City", "Real estate"),
    ("BCM", "HOSE", "Becamex IDC", "Real estate"),
    ("DGC", "HOSE", "Duc Giang Chemicals", "Materials"),
    ("DPM", "HOSE", "PetroVietnam Fertilizer", "Materials"),
    ("DCM", "HOSE", "Ca Mau Fertilizer", "Materials"),
    ("VIX", "HOSE", "VIX Securities", "Financial services"),
    ("SHB", "HOSE", "SHB", "Banking"),
    ("EIB", "HOSE", "Eximbank", "Banking"),
    ("OCB", "HOSE", "OCB", "Banking"),
    ("TPB", "HOSE", "TPBank", "Banking"),
    ("VIB", "HOSE", "VIB", "Banking"),
    ("HDB", "HOSE", "HDBank", "Banking"),
    ("LPB", "HOSE", "LPBank", "Banking"),
    ("VCG", "HOSE", "Vinaconex", "Industrials"),
    ("VHC", "HOSE", "Vinh Hoan", "Consumer"),
    ("BVH", "HOSE", "Bao Viet Holdings", "Insurance"),
    ("VJC", "HOSE", "Vietjet Air", "Industrials"),
)

_EXTRA_METADATA = {
    "NLG": ("HOSE", "Nam Long Investment", "Real estate"),
    "TCH": ("HOSE", "Hoang Huy Investment", "Industrials"),
    "HSG": ("HOSE", "Hoa Sen Group", "Materials"),
    "NKG": ("HOSE", "Nam Kim Steel", "Materials"),
    "BMP": ("HOSE", "Binh Minh Plastics", "Materials"),
    "FRT": ("HOSE", "FPT Digital Retail", "Retail"),
    "DGW": ("HOSE", "Digiworld", "Technology"),
    "HAG": ("HOSE", "Hoang Anh Gia Lai", "Agriculture"),
}
_metadata = {row[0]: row[1:] for row in _LEGACY_UNIVERSE}
_metadata.update(_EXTRA_METADATA)
INSTRUMENT_CATALOG = tuple((ticker, *metadata) for ticker, metadata in _metadata.items())
UNIVERSE: tuple[tuple[str, str, str, str], ...] = tuple(
    (ticker, *_metadata[ticker]) for ticker in POPULAR_SYMBOLS if ticker in _metadata
)

_REAL_CACHE_PATH = (
    Path(__file__).resolve().parents[5] / "data" / "fixtures" / "market" / "real_chat_symbols.json"
)


def _load_real_cache() -> tuple[dict[str, list[dict[str, object]]], datetime | None]:
    try:
        payload = json.loads(_REAL_CACHE_PATH.read_text(encoding="utf-8"))
        symbols = payload.get("symbols", {})
        raw_as_of = payload.get("as_of")
        as_of = datetime.fromisoformat(str(raw_as_of)) if raw_as_of else None
        return (symbols if isinstance(symbols, dict) else {}), as_of
    except (OSError, ValueError):
        return {}, None


_REAL_CHAT_CACHE, _REAL_CHAT_CACHE_AS_OF = _load_real_cache()


class FixtureMarketDataProvider:
    provider_name = "fixture"

    def __init__(self, as_of: datetime | None = None) -> None:
        self.as_of = as_of or datetime(2026, 9, 9, 8, tzinfo=UTC)

    def source_name(self, ticker: str) -> str:
        return "ssi-fcdata-cache" if ticker.upper() in _REAL_CHAT_CACHE else self.provider_name

    def list_instruments(self) -> list[Instrument]:
        return [Instrument(*row) for row in UNIVERSE]

    def history(
        self, ticker: str, start: datetime | None = None, end: datetime | None = None
    ) -> list[PriceBar]:
        ticker = ticker.upper()
        if ticker not in {row[0] for row in UNIVERSE}:
            raise KeyError(ticker)
        end_at = (end or self.as_of).replace(hour=8, minute=0, second=0, microsecond=0)
        requested_start = (start or end_at - timedelta(days=420)).replace(
            hour=8, minute=0, second=0, microsecond=0
        )
        cached = _REAL_CHAT_CACHE.get(ticker)
        if cached:
            if end is None and _REAL_CHAT_CACHE_AS_OF is not None:
                end_at = _REAL_CHAT_CACHE_AS_OF.replace(hour=23, minute=59, second=59, microsecond=0)
            # For the real pilot cache, an omitted start means full available
            # coverage so Chat can answer "từ đầu tới hiện tại" questions.
            if start is None:
                requested_start = datetime.min.replace(tzinfo=UTC)
            bars: list[PriceBar] = []
            for row in cached:
                try:
                    timestamp = datetime.strptime(str(row["trading_date"]), "%Y/%m/%d").replace(tzinfo=UTC)
                    if not (requested_start <= timestamp <= end_at):
                        continue
                    bars.append(
                        PriceBar(
                            ticker=ticker,
                            timestamp=timestamp,
                            open=Decimal(str(row.get("open", 0))),
                            high=Decimal(str(row.get("high", 0))),
                            low=Decimal(str(row.get("low", 0))),
                            close=Decimal(str(row.get("close", 0))),
                            volume=int(Decimal(str(row.get("volume", 0)))),
                            available_at=_REAL_CHAT_CACHE_AS_OF or self.as_of,
                        )
                    )
                except (KeyError, TypeError, ValueError):
                    continue
            if bars:
                return bars
        generation_start = datetime(2025, 1, 2, 8, tzinfo=UTC)
        seed = int(hashlib.sha256(ticker.encode("ascii")).hexdigest()[:12], 16)
        rng = random.Random(seed)
        base = Decimal(18_000 + seed % 110_000)
        bars: list[PriceBar] = []
        cursor = generation_start
        index = 0
        previous = base
        while cursor <= end_at:
            if cursor.weekday() < 5:
                cycle = Decimal(str(math.sin(index / 9) * 0.009))
                shock = Decimal(str(rng.uniform(-0.018, 0.018)))
                close = (previous * (Decimal("1") + cycle + shock)).quantize(Decimal("1"))
                open_shock = Decimal(str(rng.uniform(-0.006, 0.006)))
                opened = (previous * (Decimal("1") + open_shock)).quantize(Decimal("1"))
                high = max(opened, close) * Decimal(str(1 + rng.uniform(0.001, 0.014)))
                low = min(opened, close) * Decimal(str(1 - rng.uniform(0.001, 0.014)))
                volume = 500_000 + rng.randrange(0, 8_000_000)
                if cursor >= requested_start:
                    bars.append(
                        PriceBar(
                            ticker=ticker,
                            timestamp=cursor,
                            open=opened,
                            high=high.quantize(Decimal("1")),
                            low=low.quantize(Decimal("1")),
                            close=close,
                            volume=volume,
                            available_at=cursor + timedelta(hours=7, minutes=5),
                        )
                    )
                previous = close
                index += 1
            cursor += timedelta(days=1)
        return bars

    def fundamentals(self, ticker: str) -> FundamentalSnapshot:
        ticker = ticker.upper()
        if ticker not in {row[0] for row in UNIVERSE}:
            raise KeyError(ticker)
        seed = int(hashlib.sha256((ticker + ":fundamental").encode("ascii")).hexdigest()[:12], 16)
        return FundamentalSnapshot(
            ticker=ticker,
            as_of=self.as_of,
            market_cap=Decimal(8_000_000_000_000 + seed % 420_000_000_000_000),
            pe=Decimal(str(6 + seed % 2400 / 100)).quantize(Decimal("0.01")),
            pb=Decimal(str(0.7 + seed % 500 / 100)).quantize(Decimal("0.01")),
            eps=Decimal(900 + seed % 11_000),
            roe=Decimal(str(5 + seed % 2500 / 100)).quantize(Decimal("0.01")),
            dividend_yield=Decimal(str(seed % 700 / 100)).quantize(Decimal("0.01")),
        )

    def latest(self, ticker: str) -> QuoteEvent:
        bar = self.history(ticker)[-1]
        return QuoteEvent(ticker.upper(), bar.timestamp, bar.close, bar.volume, self.as_of)
