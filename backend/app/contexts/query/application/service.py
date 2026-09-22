import re
from uuid import uuid4

from app.contexts.market.application.service import MarketService
from app.contexts.market.infrastructure.fixture_provider import (
    UNIVERSE,
    FixtureMarketDataProvider,
)

_TICKER_RE = re.compile(r"\b[A-Z]{2,5}\b")
_KNOWN_TICKERS = {row[0] for row in UNIVERSE}


class QueryService:
    """Deterministic rule router for structured market questions in P0."""

    def __init__(self, market_service: MarketService | None = None) -> None:
        self.market = market_service or MarketService(FixtureMarketDataProvider())
        self._traces: dict[str, dict[str, object]] = {}

    @staticmethod
    def _ticker(question: str, requested: str | None) -> str | None:
        if requested:
            candidate = requested.upper()
            return candidate if candidate in _KNOWN_TICKERS else None
        return next(
            (
                candidate
                for candidate in _TICKER_RE.findall(question.upper())
                if candidate in _KNOWN_TICKERS
            ),
            None,
        )

    def ticker_for(self, question: str, requested: str | None = None) -> str | None:
        """Resolve a supported ticker without exposing the router internals."""
        return self._ticker(question, requested)

    @staticmethod
    def live_unavailable(question: str, ticker: str | None, snapshot_id: str = "ssi-fcdata-live") -> dict[str, object]:
        trace_id = f"tr_{uuid4().hex[:12]}"
        target = f" cho mã {ticker}" if ticker else ""
        return {
            "trace_id": trace_id,
            "status": "insufficient_evidence",
            "answer": (
                f"Hiện chưa đọc được dữ liệu SSI trực tiếp{target}. "
                "Bạn thử lại sau ít phút hoặc kiểm tra phiên SSI FCData đã xác thực."
            ),
            "claims": [],
            "warnings": ["live_data_unavailable"],
            "dataset_snapshot_id": snapshot_id,
        }

    @staticmethod
    def answer_from_live_rows(request: object, rows: list[dict[str, object]], ticker: str) -> dict[str, object]:
        """Build a user-facing market answer from normalized SSI rows."""
        trace_id = f"tr_{uuid4().hex[:12]}"
        question = request.question.strip()  # type: ignore[attr-defined]
        lowered = question.lower()
        parsed: list[dict[str, object]] = []
        from datetime import datetime

        for row in rows:
            raw_date = str(row.get("trading_date") or "")
            try:
                date = datetime.strptime(raw_date.replace("-", "/"), "%Y/%m/%d").date()
                close = float(row.get("close") or 0)
                high = float(row.get("high") or 0)
                low = float(row.get("low") or 0)
                volume = float(row.get("volume") or 0)
            except (TypeError, ValueError):
                continue
            if close > 0:
                parsed.append({"date": date, "close": close, "high": high, "low": low, "volume": volume})
        parsed.sort(key=lambda item: item["date"])
        if not parsed:
            return QueryService.live_unavailable(question, ticker)
        first_all, latest = parsed[0], parsed[-1]
        period_terms = ("từ đầu tháng", "đầu tháng đến nay", "trong tháng", "month to date")
        one_month_terms = ("1 tháng", "một tháng", "30 ngày", "1 month")
        one_week_terms = (
            "1 tuần", "một tuần", "7 ngày", "1 week", "tuần vừa qua", "tuần qua",
        )
        selected = parsed
        metric = "close"
        if any(term in lowered for term in period_terms):
            selected = [item for item in parsed if item["date"].year == latest["date"].year and item["date"].month == latest["date"].month]
            metric = "month_to_date"
        elif any(term in lowered for term in one_month_terms):
            selected = parsed[-23:] if len(parsed) >= 23 else parsed
            metric = "month"
        elif any(term in lowered for term in one_week_terms):
            # A Vietnamese trading week normally contains five sessions. Keep
            # the last five available SSI sessions rather than inventing
            # weekend prices or treating the request as a single quote.
            selected = parsed[-5:] if len(parsed) >= 5 else parsed
            metric = "week"
        elif any(term in lowered for term in ("lịch sử", "lich su", "history")):
            metric = "history"
        elif "khối lượng" in lowered or "volume" in lowered:
            metric = "volume"
        elif "cao nhất" in lowered or "high" in lowered:
            metric = "high"
        elif "thấp nhất" in lowered or "low" in lowered:
            metric = "low"
        selected = selected or parsed
        start, end = selected[0], selected[-1]
        change_pct = (end["close"] / start["close"] - 1) * 100 if start["close"] else 0
        direction = "tăng" if change_pct > 0 else "giảm" if change_pct < 0 else "đi ngang"
        def vn_date(value: object) -> str:
            return value.strftime("%d/%m/%Y")
        def vn_money(value: object) -> str:
            return f"{float(value):,.0f}".replace(",", ".")
        if metric in {"month_to_date", "month", "week"} and len(selected) >= 2:
            value = {
                "from": vn_date(start["date"]), "to": vn_date(end["date"]),
                "start_close": start["close"], "latest_close": end["close"],
                "change_pct": change_pct, "high": max(item["high"] for item in selected),
                "low": min(item["low"] for item in selected if item["low"] > 0), "bars": len(selected),
            }
            answer = (
                f"### Biến động {ticker}\n\n"
                f"Trong khoảng **{vn_date(start['date'])} – {vn_date(end['date'])}**, giá đóng cửa "
                f"đi từ **{vn_money(start['close'])} VND** lên **{vn_money(end['close'])} VND**. "
                f"Cổ phiếu **{direction} {abs(change_pct):.2f}%**.\n\n"
                f"- **Cao nhất:** {vn_money(value['high'])} VND\n"
                f"- **Thấp nhất:** {vn_money(value['low'])} VND\n"
                f"- **Số phiên:** {len(selected)}"
            )
        elif metric == "history":
            value = {"from": vn_date(first_all["date"]), "to": vn_date(latest["date"]), "bars": len(parsed)}
            answer = f"SSI có dữ liệu **{len(parsed)} phiên** của {ticker}, từ **{vn_date(first_all['date'])}** đến **{vn_date(latest['date'])}**."
        else:
            item = latest
            value_key = metric if metric in {"high", "low", "volume"} else "close"
            value_number = item[value_key]
            label = {"close": "Giá đóng cửa gần nhất", "high": "Giá cao nhất gần nhất", "low": "Giá thấp nhất gần nhất", "volume": "Khối lượng gần nhất"}[value_key]
            value = {value_key: value_number, "date": vn_date(item["date"])}
            suffix = " cổ phiếu" if value_key == "volume" else " VND"
            answer = f"**{label} của {ticker}:** {vn_money(value_number)}{suffix} (phiên **{vn_date(item['date'])}**)."
        return {
            "trace_id": trace_id, "status": "success", "answer": answer,
            "claims": [{"id": f"cl_{trace_id}", "ticker": ticker, "metric": metric, "value": value, "source": "SSI FCData"}],
            "warnings": [], "dataset_snapshot_id": "ssi-fcdata-live",
        }

    def _answer(self, request: object) -> dict[str, object]:
        trace_id = f"tr_{uuid4().hex[:12]}"
        question = request.question.strip()  # type: ignore[attr-defined]
        context = request.context  # type: ignore[attr-defined]
        active_snapshot = getattr(self.market.provider, "snapshot_id", None) or "fixture-core-v0"
        requested_snapshot = request.dataset_snapshot_id  # type: ignore[attr-defined]
        if requested_snapshot is not None and requested_snapshot != active_snapshot:
            return {
                "trace_id": trace_id,
                "status": "insufficient_evidence",
                "answer": (
                    "Snapshot được yêu cầu không trùng với snapshot đang được provider phục vụ."
                ),
                "claims": [],
                "warnings": ["snapshot_scope_mismatch", "rule_router"],
                "dataset_snapshot_id": active_snapshot,
            }
        snapshot_id = active_snapshot
        ticker = self._ticker(question, context.ticker)
        if ticker is None:
            return {
                "trace_id": trace_id,
                "status": "insufficient_evidence",
                "answer": "Chưa xác định được mã cổ phiếu thuộc universe hiện tại.",
                "claims": [],
                "warnings": ["rule_router", "ticker_required", "fixture_mode"],
                "dataset_snapshot_id": snapshot_id,
            }
        try:
            detail = self.market.detail(ticker, as_of=context.as_of)
        except (KeyError, LookupError, IndexError):
            return {
                "trace_id": trace_id,
                "status": "insufficient_evidence",
                "answer": f"Chưa có dữ liệu đủ để trả lời cho mã {ticker}.",
                "claims": [],
                "warnings": ["rule_router", "market_data_missing"],
                "dataset_snapshot_id": snapshot_id,
            }
        lowered = question.lower()
        latest = detail["latest"]
        bars = self.market.provider.history(ticker, end=context.as_of)
        technicals = detail["technicals"]
        fundamentals = detail["fundamentals"]
        if (
            "p/e" in lowered or "pe" in lowered or "p/b" in lowered or "pb" in lowered
        ) and fundamentals is None:
            return {
                "trace_id": trace_id,
                "status": "insufficient_evidence",
                "answer": (
                    f"Chưa có snapshot fundamentals hợp lệ tại thời điểm yêu cầu cho {ticker}."
                ),
                "claims": [],
                "warnings": ["rule_router", "fundamentals_not_available_at_as_of"],
                "dataset_snapshot_id": snapshot_id,
            }
        period_terms = ("từ đầu tháng", "đầu tháng đến nay", "trong tháng", "this month", "month to date")
        if any(term in lowered for term in period_terms):
            month_bars = [bar for bar in bars if bar.timestamp.year == latest.timestamp.year and bar.timestamp.month == latest.timestamp.month]
            if len(month_bars) >= 2:
                first, last = month_bars[0], month_bars[-1]
                change_pct = (last.close / first.close - 1) * 100
                high = max(bar.high for bar in month_bars)
                low = min(bar.low for bar in month_bars if bar.low > 0)
                direction = "tăng" if change_pct > 0 else "giảm" if change_pct < 0 else "đi ngang"
                metric, value, answer = (
                    "month_to_date",
                    {"from": first.timestamp.date().isoformat(), "to": last.timestamp.date().isoformat(), "start_close": first.close, "latest_close": last.close, "change_pct": change_pct, "high": high, "low": low, "bars": len(month_bars)},
                    f"{ticker} từ {first.timestamp.date().isoformat()} đến {last.timestamp.date().isoformat()}: giá đóng cửa từ {first.close:,.0f} lên {last.close:,.0f} VND, {direction} {abs(change_pct):.2f}%. Biên độ trong kỳ {low:,.0f}–{high:,.0f} VND qua {len(month_bars)} phiên.",
                )
            else:
                metric, value, answer = "month_to_date", {}, f"Chưa đủ dữ liệu trong tháng hiện tại để tính biến động của {ticker}."
        elif any(term in lowered for term in ("lịch sử", "lich su", "history")):
            first, last = bars[0], bars[-1]
            metric, value, answer = (
                "history",
                {"from": first.timestamp.date().isoformat(), "to": last.timestamp.date().isoformat(), "bars": len(bars)},
                f"{ticker} có {len(bars)} phiên dữ liệu, từ {first.timestamp.date().isoformat()} đến {last.timestamp.date().isoformat()}.",
            )
        elif any(term in lowered for term in ("mở cửa", "open")):
            metric, value, answer = "open", latest.open, f"Giá mở cửa gần nhất của {ticker} là {latest.open} VND."
        elif any(term in lowered for term in ("cao nhất", "high")):
            metric, value, answer = "high", latest.high, f"Giá cao nhất gần nhất của {ticker} là {latest.high} VND."
        elif any(term in lowered for term in ("thấp nhất", "low")):
            metric, value, answer = "low", latest.low, f"Giá thấp nhất gần nhất của {ticker} là {latest.low} VND."
        elif "rsi" in lowered:
            metric, value, answer = (
                "RSI14",
                technicals.rsi14,
                f"RSI14 của {ticker} là {technicals.rsi14}.",
            )
        elif "macd" in lowered:
            metric, value, answer = (
                "MACD",
                technicals.macd,
                f"MACD của {ticker} là {technicals.macd}.",
            )
        elif "sma20" in lowered or "ma20" in lowered:
            metric, value, answer = (
                "SMA20",
                technicals.sma20,
                f"SMA20 của {ticker} là {technicals.sma20}.",
            )
        elif "p/b" in lowered or "pb" in lowered:
            metric, value, answer = (
                "P/B",
                fundamentals.pb,
                f"{ticker} có P/B là {fundamentals.pb} lần.",
            )
        elif "p/e" in lowered or "pe" in lowered:
            metric, value, answer = (
                "P/E",
                fundamentals.pe,
                f"{ticker} có P/E là {fundamentals.pe} lần.",
            )
        elif "khối lượng" in lowered or "volume" in lowered:
            metric, value, answer = (
                "volume",
                latest.volume,
                f"Khối lượng gần nhất của {ticker} là {latest.volume} cổ phiếu.",
            )
        else:
            metric, value, answer = (
                "close",
                latest.close,
                f"Giá đóng cửa gần nhất của {ticker} là {latest.close} VND.",
            )
        return {
            "trace_id": trace_id,
            "status": "success",
            "answer": answer,
            "claims": [
                {
                    "id": f"cl_{trace_id}",
                    "ticker": ticker,
                    "metric": metric,
                    "value": value,
                    "available_at": latest.available_at.isoformat(),
                    "dataset_snapshot_id": snapshot_id,
                    "source": (self.market.provider.source_name(ticker) if hasattr(self.market.provider, "source_name") else self.market.provider.provider_name),
                }
            ],
            "warnings": (
                ["rule_router", ("cache_mode" if hasattr(self.market.provider, "source_name") and self.market.provider.source_name(ticker) == "ssi-fcdata-cache" else "fixture_mode"), "no_provider_called"]
                if context.as_of is None
                else [
                    "rule_router",
                    "fixture_mode",
                    "no_provider_called",
                    "fundamentals_as_of_limited",
                ]
            ),
            "dataset_snapshot_id": snapshot_id,
        }

    def answer(self, request: object) -> dict[str, object]:
        result = self._answer(request)
        # Fixture mode keeps a bounded in-process trace index. Production can
        # replace this with the SQL trace repository without changing the API.
        self._traces[str(result["trace_id"])] = result
        if len(self._traces) > 1000:
            oldest = next(iter(self._traces))
            del self._traces[oldest]
        return result

    def trace(self, trace_id: str) -> dict[str, object] | None:
        return self._traces.get(trace_id)
