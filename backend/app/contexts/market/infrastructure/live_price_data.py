"""Bounded on-demand price reads, keeping source time separate from fetch time."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.contexts.market.application.price_request import fold_price_text, parse_price_request
from app.contexts.market.infrastructure.ssi_normalizers import (
    SsiPayloadError,
    normalize_daily_summary,
    normalize_ohlc,
)

VN = ZoneInfo("Asia/Ho_Chi_Minh")


class MarketPriceRequestError(ValueError):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def request_window(question: str, now: datetime):
    intent = parse_price_request(question)
    today = now.astimezone(VN).date()
    if intent.invalid_date:
        raise MarketPriceRequestError(
            "Ngày trong câu hỏi không hợp lệ. Bạn kiểm tra lại ngày/tháng/năm nhé.",
            "market_invalid_date",
        )
    if len(intent.date_tokens) == 1:
        prefix = fold_price_text(question.split(intent.date_tokens[0], 1)[0])
        if re.search(
            r"\b(?:before|after|truoc|sau|den|toi|to|until|through)\s+(?:ngay\s*)?$",
            prefix + " ",
        ):
            raise MarketPriceRequestError(
                "Bạn nêu rõ khoảng từ ngày nào đến ngày nào để mình tra đúng giới hạn nhé.",
                "market_open_date_boundary_unsupported",
            )
    dates = [
        datetime.strptime(token, "%d/%m/%Y" if "/" in token else "%Y-%m-%d").date()
        for token in intent.date_tokens
    ]
    if any(day > today for day in dates):
        raise MarketPriceRequestError(
            "Ngày bạn hỏi ở tương lai nên chưa có dữ liệu giao dịch. "
            "Mình không dùng giá hiện tại để trả thay.",
            "market_future_date",
        )
    start = intent.requested_date or (
        dates[0] if dates else today - timedelta(days=1000 if intent.requires_history else 10)
    )
    end = intent.requested_date or (dates[-1] if len(dates) >= 2 else today)
    if start > end:
        raise MarketPriceRequestError(
            "Ngày bắt đầu đang sau ngày kết thúc. Bạn kiểm tra lại khoảng thời gian nhé.",
            "market_invalid_range",
        )
    if (end - start).days > 1100:
        raise MarketPriceRequestError(
            "Bạn chọn khoảng tối đa ba năm cho lượt tra cứu này nhé.", "market_range_too_large"
        )
    return intent, datetime.combine(start, time.min, VN), datetime.combine(end, time.max, VN)


def cache_scope(question: str) -> str:
    intent = parse_price_request(question)
    clock = re.search(r"\b([01]?\d|2[0-3])(?::|h)([0-5]\d)\b", fold_price_text(question))
    minute_scope = (
        ":minute:" + (clock.group() if clock else "latest")
        if intent.wants_intraday and not intent.explicit_close and not intent.requires_history
        else ""
    )
    if intent.date_tokens:
        return "dated:" + ",".join(intent.date_tokens) + minute_scope
    if minute_scope:
        return minute_scope.removeprefix(":")
    return "history" if intent.requires_history else "recent"


async def read_price_rows(client, ticker: str, question: str, *, now: datetime | None = None):
    observed = now or datetime.now(UTC)
    intent, start, end = request_window(question, observed)
    intraday_note = (
        "minute_history_unavailable"
        if intent.wants_intraday and not intent.explicit_close and intent.requires_history
        else None
    )
    if intent.wants_intraday and not intent.explicit_close and not intent.requires_history:
        minute_start = (
            start
            if intent.requested_date
            else datetime.combine(observed.astimezone(VN).date(), time.min, VN)
        )
        minute_end = min(end, observed.astimezone(VN))
        clock = re.search(r"\b([01]?\d|2[0-3])(?::|h)([0-5]\d)\b", fold_price_text(question))
        try:
            payload = await asyncio.wait_for(
                client.ohlc(ticker, minute_start, minute_end, timeframe="1m"), timeout=7
            )
            # Never relabel another symbol as the requested instrument.
            wire = payload.get("data", payload) if isinstance(payload, dict) else payload
            if isinstance(wire, dict):
                wire = next(
                    (
                        wire[key]
                        for key in ("ohlc", "OHLC", "items", "Items", "bars", "Bars")
                        if isinstance(wire.get(key), list)
                    ),
                    None,
                )
            if not isinstance(wire, list):
                raise SsiPayloadError("SSI minute response has no row list")
            if any(
                not isinstance(row, dict)
                or str(row.get("symbol", row.get("Symbol", ""))).strip().upper() != ticker.upper()
                for row in wire
            ):
                raise SsiPayloadError("SSI minute symbol mismatch")
            bars = normalize_ohlc(payload, ticker=ticker, available_at=observed)
            bars = [
                bar for bar in bars if minute_start <= bar.timestamp.astimezone(VN) <= minute_end
            ]
            if any(bar.close <= 0 for bar in bars):
                raise SsiPayloadError("SSI minute close must be positive")
            if clock:
                bars = [
                    bar
                    for bar in bars
                    if (bar.timestamp.astimezone(VN).hour, bar.timestamp.astimezone(VN).minute)
                    == (int(clock[1]), int(clock[2]))
                ]
            if bars:
                bar = max(bars, key=lambda item: item.timestamp)
                received = datetime.now(UTC) if now is None else observed
                return [
                    {
                        "symbol": ticker,
                        "trading_date": bar.timestamp.astimezone(VN).date().isoformat(),
                        "open": str(bar.open),
                        "high": str(bar.high),
                        "low": str(bar.low),
                        "close": str(bar.close),
                        "volume": str(bar.volume),
                        "_market_kind": "minute_candle",
                        "_market_event_at": bar.timestamp.isoformat(),
                        "_market_received_at": received.isoformat(),
                        "_market_cache_hit": False,
                        "_market_intraday_note": (
                            "minute_candle_delayed"
                            if not clock and (received - bar.timestamp).total_seconds() > 300
                            else None
                        ),
                    }
                ]
        except (TimeoutError, SsiPayloadError, ValueError, OSError):
            intraday_note = "minute_source_unavailable"
        except Exception:
            # Provider errors cannot turn daily closes into real-time quotes.
            intraday_note = "minute_source_unavailable"
        if clock:
            raise MarketPriceRequestError(
                "Chưa đọc được nến một phút đúng giờ bạn yêu cầu từ SSI. "
                "Mình không dùng giá đóng cửa ngày khác để trả thay.",
                "market_requested_minute_unavailable",
            )
        intraday_note = intraday_note or "no_minute_in_requested_day"

    combined = []
    signatures = set()
    pages = None
    for page in range(1, 9):
        payload = await client.securities_summary(
            ticker, start, end, page_index=page, page_size=1000
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise SsiPayloadError("SSI summary response has no data list")
        wire = payload["data"]
        count = payload.get("pagesCount")
        if count is not None:
            if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 8:
                raise SsiPayloadError("SSI summary pagination is invalid or exceeds budget")
            if pages is not None and pages != count:
                raise SsiPayloadError("SSI summary pagination changed during collection")
            pages = count
            if count == 0:
                if wire or page != 1:
                    raise SsiPayloadError("SSI summary pagination conflicts with returned rows")
                return []
        if not wire and pages is not None:
            raise SsiPayloadError("SSI summary returned an empty advertised page")
        signature = hashlib.sha256(json.dumps(wire, sort_keys=True).encode()).hexdigest()
        if wire and signature in signatures:
            raise SsiPayloadError("SSI summary repeated a page")
        signatures.add(signature)
        combined.extend(wire)
        if pages is not None and page >= pages:
            break
        if pages is None and len(wire) < 1000:
            break
    else:
        raise SsiPayloadError("SSI summary pagination exceeds budget")
    received = datetime.now(UTC) if now is None else observed
    if not combined:
        return []
    rows = normalize_daily_summary(
        {"data": combined}, ticker=ticker, observed_at=received, start=start, end=end
    )
    return [
        {
            **row,
            "_market_kind": "daily_summary",
            "_market_received_at": received.isoformat(),
            "_market_cache_hit": False,
            "_market_intraday_note": intraday_note,
        }
        for row in rows
    ]


def append_price_freshness(result: dict) -> dict:
    """Render operational timestamps outside the model's paraphrase."""
    sources = {}
    for claim in result.get("claims", []):
        info = claim.get("market_data")
        if isinstance(info, dict):
            sources[(claim.get("ticker"), info.get("trading_date"))] = info
    if not sources:
        return result
    lines = []
    for (ticker, day), info in sources.items():
        received = (
            datetime.fromisoformat(info["fetched_at"]).astimezone(VN).strftime("%d/%m/%Y %H:%M:%S")
        )
        label = "nến một phút" if info["kind"] == "minute_candle" else "bản tổng hợp theo ngày"
        event = f" · Mốc nến {info['event_at']}" if info.get("event_at") else ""
        lines.append(
            f"**Thời điểm dữ liệu {ticker}:** phiên {day}, nguồn SSI {label}{event}. "
            f"Đọc nguồn lúc {received} (giờ Việt Nam). "
            + (
                "Đang dùng cache nội bộ còn hạn 15 giây."
                if info.get("cache_hit")
                else "Lượt này đã đọc lại SSI."
            )
        )
        if info.get("intraday_unavailable"):
            lines.append(
                "Nến gần nhất nhận được đã cách thời điểm tra cứu hơn 5 phút; "
                "chưa xác minh được giá khớp lệnh tức thời."
                if info.get("intraday_unavailable") == "minute_candle_delayed"
                else "Chưa xác minh được giá khớp lệnh tức thời trong lượt này; "
                "số bên trên là dữ liệu tổng hợp của phiên được ghi rõ."
            )
    result["answer"] = str(result.get("answer", "")) + "\n\n" + "\n\n".join(lines)
    if any(info["kind"] == "daily_summary" for info in sources.values()):
        result["answer"] += (
            "\n\nNguồn tổng hợp theo ngày không phải luồng giao dịch tức thời; "
            "SSI cho biết dữ liệu tổng hợp có thể được cache phía nguồn tới một giờ."
        )
    fetched_days = {
        datetime.fromisoformat(info["fetched_at"]).astimezone(VN).date()
        for info in sources.values()
    }
    if len(fetched_days) == 1:
        fetched_day = next(iter(fetched_days))
        if fetched_day.weekday() >= 5:
            weekday = "thứ Bảy" if fetched_day.weekday() == 5 else "Chủ nhật"
            result["answer"] += (
                f"\n\nNgày đọc nguồn {fetched_day:%d/%m/%Y} là {weekday}. "
                "Ngày kiểm tra lại dữ liệu khác với ngày giao dịch ghi trong nguồn."
            )
    return result


def attach_price_metadata(result: dict, rows: list[dict]) -> dict:
    packets = [row for row in rows if row.get("_market_received_at")]
    if not packets:
        return result
    packet = max(packets, key=lambda row: row["trading_date"])
    info = {
        "kind": packet["_market_kind"],
        "trading_date": packet["trading_date"],
        "fetched_at": packet["_market_received_at"],
        "cache_hit": bool(packet.get("_market_cache_hit")),
        "event_at": packet.get("_market_event_at"),
        "intraday_unavailable": packet.get("_market_intraday_note"),
        "local_cache_seconds": 15,
    }
    for claim in result.get("claims", []):
        claim["market_data"] = info
        claim["available_at"] = info["fetched_at"]
    return result
