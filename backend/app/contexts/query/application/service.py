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

    def register_result(self, result: dict[str, object]) -> None:
        """Keep news and multi-source envelopes available to the trace endpoint."""
        if len(self._traces) >= 1024:
            self._traces.pop(next(iter(self._traces)))
        self._traces[str(result["trace_id"])] = result

    @staticmethod
    def _ticker(question: str, requested: str | None) -> str | None:
        if requested:
            candidate = re.sub(r"\s+", "", requested).upper()
            return candidate if candidate in _KNOWN_TICKERS else None
        # Users often type a ticker with spaces ("F P T") in Telegram.
        normalized = re.sub(r"(?<=\b[A-Z])\s+(?=[A-Z]\b)", "", question.upper())
        return next(
            (
                candidate
                for candidate in _TICKER_RE.findall(normalized)
                if candidate in _KNOWN_TICKERS
            ),
            None,
        )

    def ticker_for(self, question: str, requested: str | None = None) -> str | None:
        """Resolve a supported ticker without exposing the router internals."""
        return self._ticker(question, requested)

    @staticmethod
    def tickers_for(question: str) -> list[str]:
        """Return all supported tickers explicitly named in a market question."""
        normalized = re.sub(r"(?<=\b[A-Z])\s+(?=[A-Z]\b)", "", question.upper())
        return list(
            dict.fromkeys(
                ticker for ticker in _TICKER_RE.findall(normalized) if ticker in _KNOWN_TICKERS
            )
        )

    @staticmethod
    def live_unavailable(
        question: str, ticker: str | None, snapshot_id: str = "ssi-fcdata-live"
    ) -> dict[str, object]:
        trace_id = f"tr_{uuid4().hex}"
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
    def answer_from_live_rows(
        request: object, rows: list[dict[str, object]], ticker: str
    ) -> dict[str, object]:
        """Build a user-facing market answer from normalized SSI rows."""
        trace_id = f"tr_{uuid4().hex}"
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
                parsed.append(
                    {"date": date, "close": close, "high": high, "low": low, "volume": volume}
                )
        parsed.sort(key=lambda item: item["date"])
        if not parsed:
            return QueryService.live_unavailable(question, ticker)
        technical_requested = any(
            term in lowered
            for term in (
                "phân tích kỹ thuật",
                "phan tich ky thuat",
                "technical",
                "rsi",
                "sma",
                "macd",
                "đường trung bình",
                "trung bình động",
                "xu hướng",
                "xu huong",
                "nên mua",
                "nen mua",
                "đầu tư",
                "dau tu",
            )
        )
        # In a mixed News request, "analyze the impact" is synthesis intent.
        # Only explicit indicators/technical wording should replace a price
        # request with a technical bundle.
        technical_requested = technical_requested or (
            any(term in lowered for term in ("phân tích", "phan tich"))
            and not any(
                term in lowered
                for term in (
                    "tin tức",
                    "tin tuc",
                    "news",
                    "ảnh hưởng",
                    "anh huong",
                    "tác động",
                    "tac dong",
                    "impact",
                )
            )
        )
        fundamental_requested = (
            any(
                term in lowered
                for term in (
                    "fundamental",
                    "cơ bản",
                    "co ban",
                    "p/e",
                    "p/b",
                    "doanh thu",
                    "lợi nhuận",
                    "loi nhuan",
                    "vốn hóa",
                )
            )
            or re.search(r"\b(?:p\s*/?\s*e|p\s*/?\s*b|eps|roe)\b", lowered) is not None
        )
        if fundamental_requested:
            return {
                "trace_id": trace_id,
                "status": "insufficient_evidence",
                "answer": (
                    f"SSI securitiesSummary chỉ cung cấp chuỗi giá/khối lượng, không có "
                    f"fundamentals cần thiết để trả lời câu hỏi này về {ticker}."
                ),
                "claims": [],
                "warnings": ["fundamental_data_not_in_securities_summary"],
                "dataset_snapshot_id": "ssi-fcdata-live",
            }
        if technical_requested:
            closes = [float(item["close"]) for item in parsed]

            def sma(period: int) -> float | None:
                values = closes[-period:]
                return sum(values) / period if len(values) == period else None

            def ema(values: list[float], period: int) -> list[float]:
                if len(values) < period:
                    return []
                alpha = 2 / (period + 1)
                output = [sum(values[:period]) / period]
                for current in values[period:]:
                    output.append(current * alpha + output[-1] * (1 - alpha))
                return output

            changes = [right - left for left, right in zip(closes, closes[1:], strict=False)]
            rsi = None
            if len(changes) >= 14:
                gains = [max(value, 0.0) for value in changes]
                losses = [max(-value, 0.0) for value in changes]
                average_gain = sum(gains[:14]) / 14
                average_loss = sum(losses[:14]) / 14
                for gain, loss in zip(gains[14:], losses[14:], strict=True):
                    average_gain = (average_gain * 13 + gain) / 14
                    average_loss = (average_loss * 13 + loss) / 14
                rsi = 100.0 if average_loss == 0 else 100 - 100 / (1 + average_gain / average_loss)
            ema12, ema26 = ema(closes, 12), ema(closes, 26)
            macd_values = (
                [fast - slow for fast, slow in zip(ema12[-len(ema26) :], ema26, strict=True)]
                if ema12 and ema26
                else []
            )
            signal_values = ema(macd_values, 9)
            technical_values: dict[str, float | None] = {
                "SMA20": sma(20),
                "SMA50": sma(50),
                "SMA200": sma(200),
                "RSI14": rsi,
                "MACD": macd_values[-1] if macd_values else None,
                "MACD_signal": signal_values[-1] if signal_values else None,
            }
            available_values = {
                key: value for key, value in technical_values.items() if value is not None
            }
            if not available_values:
                return {
                    "trace_id": trace_id,
                    "status": "insufficient_evidence",
                    "answer": (
                        f"SSI hiện chỉ trả {len(parsed)} phiên cho {ticker}, chưa đủ "
                        "dữ liệu để tính các chỉ báo kỹ thuật."
                    ),
                    "claims": [],
                    "warnings": ["insufficient_price_history_for_indicators"],
                    "dataset_snapshot_id": "ssi-fcdata-live",
                }
            latest_date = parsed[-1]["date"].isoformat()
            claims = [
                {
                    "id": f"cl_{trace_id}_{key}",
                    "ticker": ticker,
                    "metric": key,
                    "value": value,
                    "available_at": latest_date,
                    "source": "SSI FCData securitiesSummary",
                }
                for key, value in available_values.items()
            ]
            return {
                "trace_id": trace_id,
                "status": "success",
                "answer": "### Chỉ báo kỹ thuật "
                + ticker
                + "\n\n"
                + "\n".join(f"- **{key}:** {value:.2f}" for key, value in available_values.items()),
                "claims": claims,
                "warnings": ["indicators_calculated_from_ssi_daily_closes"],
                "dataset_snapshot_id": "ssi-fcdata-live",
            }
        supported_intent = any(
            term in lowered
            for term in (
                "giá",
                "price",
                "close",
                "đóng cửa",
                "open",
                "mở cửa",
                "cao nhất",
                "thấp nhất",
                "high",
                "low",
                "khối lượng",
                "volume",
                "lịch sử",
                "lich su",
                "history",
                "tuần",
                "tháng",
                "month",
                "week",
                "7 ngày",
                "1 năm",
                "1y",
                "1 year",
                "năm qua",
                "lợi suất",
                "loi suat",
                "return",
            )
        )
        if not supported_intent:
            return {
                "trace_id": trace_id,
                "status": "insufficient_evidence",
                "answer": (
                    f"Mình chưa xác định được chỉ tiêu có thể kiểm chứng cho {ticker}. "
                    "Hiện nguồn SSI này hỗ trợ giá OHLCV, lịch sử và chỉ báo tính từ giá; "
                    "hãy nêu rõ chỉ tiêu cùng khoảng thời gian."
                ),
                "claims": [],
                "warnings": ["query_intent_unrecognized"],
                "dataset_snapshot_id": "ssi-fcdata-live",
            }
        first_all, latest = parsed[0], parsed[-1]
        period_terms = ("từ đầu tháng", "đầu tháng đến nay", "trong tháng", "month to date")
        one_month_terms = ("1 tháng", "một tháng", "30 ngày", "1 month")
        one_week_terms = (
            "1 tuần",
            "một tuần",
            "7 ngày",
            "1 week",
            "tuần vừa qua",
            "tuần qua",
        )
        one_year_terms = ("1 năm", "một năm", "1y", "1 year", "năm qua")
        selected = parsed
        metric = "close"
        if any(term in lowered for term in period_terms):
            selected = [
                item
                for item in parsed
                if item["date"].year == latest["date"].year
                and item["date"].month == latest["date"].month
            ]
            metric = "month_to_date"
        else:
            month_match = re.search(r"\b(\d+)\s*tháng\b", lowered)
            if month_match:
                months = max(1, min(int(month_match.group(1)), 24))
                selected = parsed[-(23 * months) :] if len(parsed) >= 23 * months else parsed
                metric = f"{months}_months"
            elif any(term in lowered for term in one_month_terms):
                selected = parsed[-23:] if len(parsed) >= 23 else parsed
                metric = "month"
            elif any(term in lowered for term in one_week_terms):
                # A Vietnamese trading week normally contains five sessions. Keep
                # the last five available SSI sessions rather than inventing
                # weekend prices or treating the request as a single quote.
                selected = parsed[-5:] if len(parsed) >= 5 else parsed
                metric = "week"
            elif any(term in lowered for term in one_year_terms):
                selected = parsed[-252:] if len(parsed) >= 252 else parsed
                metric = "year"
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

        if (
            metric in {"month_to_date", "month", "week", "year"} or metric.endswith("_months")
        ) and len(selected) >= 2:
            value = {
                "from": vn_date(start["date"]),
                "to": vn_date(end["date"]),
                "start_close": start["close"],
                "latest_close": end["close"],
                "change_pct": change_pct,
                "high": max(item["high"] for item in selected),
                "low": min(item["low"] for item in selected if item["low"] > 0),
                "bars": len(selected),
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
            value = {
                "from": vn_date(first_all["date"]),
                "to": vn_date(latest["date"]),
                "bars": len(parsed),
            }
            answer = (
                f"SSI có dữ liệu **{len(parsed)} phiên** của {ticker}, từ "
                f"**{vn_date(first_all['date'])}** đến **{vn_date(latest['date'])}**."
            )
        else:
            item = latest
            value_key = metric if metric in {"high", "low", "volume"} else "close"
            value_number = item[value_key]
            label = {
                "close": "Giá đóng cửa gần nhất",
                "high": "Giá cao nhất gần nhất",
                "low": "Giá thấp nhất gần nhất",
                "volume": "Khối lượng gần nhất",
            }[value_key]
            value = {value_key: value_number, "date": vn_date(item["date"])}
            suffix = " cổ phiếu" if value_key == "volume" else " VND"
            answer = (
                f"**{label} của {ticker}:** {vn_money(value_number)}{suffix} "
                f"(phiên **{vn_date(item['date'])}**)."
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
                    "available_at": latest["date"].isoformat(),
                    "source": "SSI FCData",
                }
            ],
            "warnings": [],
            "dataset_snapshot_id": "ssi-fcdata-live",
        }

    def _answer(self, request: object) -> dict[str, object]:
        trace_id = f"tr_{uuid4().hex}"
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
        if any(
            term in question.lower()
            for term in (
                "top",
                "biến động",
                "bien dong",
                "tăng mạnh",
                "giảm mạnh",
                "thanh khoản",
                "thanh khoan",
            )
        ):
            try:
                universe = self.market.universe()["items"]
                lowered_market = question.lower()
                if any(term in lowered_market for term in ("tăng", "gainers", "up")):
                    direction = "up"
                elif any(term in lowered_market for term in ("giảm", "losers", "down")):
                    direction = "down"
                else:
                    direction = "all"
                if direction == "up":
                    universe = [item for item in universe if float(item.get("change_pct") or 0) > 0]
                    ordered = sorted(
                        universe,
                        key=lambda item: float(item.get("change_pct") or 0),
                        reverse=True,
                    )[:5]
                elif direction == "down":
                    universe = [item for item in universe if float(item.get("change_pct") or 0) < 0]
                    ordered = sorted(universe, key=lambda item: float(item.get("change_pct") or 0))[
                        :5
                    ]
                else:
                    ordered = sorted(
                        universe,
                        key=lambda item: abs(float(item.get("change_pct") or 0)),
                        reverse=True,
                    )[:5]
            except (KeyError, LookupError, IndexError, TypeError):
                ordered = []
            if ordered:
                claims = [
                    {
                        "id": f"cl_{trace_id}_{item['ticker']}",
                        "ticker": item["ticker"],
                        "metric": "change_pct",
                        "value": item["change_pct"],
                        "source": self.market.provider.provider_name,
                    }
                    for item in ordered
                ]
                lines = [
                    f"- **{item['ticker']}:** {item['change_pct']}% | {item['price']:,.0f} VND"
                    for item in ordered
                ]
                return {
                    "trace_id": trace_id,
                    "status": "success",
                    "answer": "### Biến động nổi bật\n\n" + "\n".join(lines),
                    "claims": claims,
                    "warnings": ["rule_router", "market_summary"],
                    "dataset_snapshot_id": snapshot_id,
                }
        normalized_question = re.sub(r"(?<=\b[A-Z])\s+(?=[A-Z]\b)", "", question.upper())
        tickers = [
            candidate
            for candidate in _TICKER_RE.findall(normalized_question)
            if candidate in _KNOWN_TICKERS
        ]
        if len(set(tickers)) >= 2 and any(
            term in question.lower() for term in ("so sánh", "so sanh", "compare", "đối chiếu")
        ):
            selected = list(dict.fromkeys(tickers))[:4]
            details = []
            claims = []
            for candidate in selected:
                try:
                    latest = self.market.detail(candidate, as_of=context.as_of)["latest"]
                except (KeyError, LookupError, IndexError):
                    continue
                details.append(f"- **{candidate}:** {latest.close:,.0f} VND")
                claims.append(
                    {
                        "id": f"cl_{trace_id}_{candidate}",
                        "ticker": candidate,
                        "metric": "close",
                        "value": latest.close,
                        "available_at": latest.available_at.isoformat(),
                        "dataset_snapshot_id": snapshot_id,
                        "source": self.market.provider.provider_name,
                    }
                )
            if claims:
                return {
                    "trace_id": trace_id,
                    "status": "success",
                    "answer": "### So sánh giá gần nhất\n\n" + "\n".join(details),
                    "claims": claims,
                    "warnings": ["rule_router", "comparison"],
                    "dataset_snapshot_id": snapshot_id,
                }
        ticker = self._ticker(question, context.ticker)
        if ticker is None:
            return {
                "trace_id": trace_id,
                "status": "insufficient_evidence",
                "answer": (
                    "FinAgent có thể tra cứu giá OHLCV theo mã và khoảng thời gian, "
                    "quote/khối lượng, SMA/RSI/MACD, lợi suất/biến động, và "
                    "fundamentals như vốn hóa, P/E, P/B, EPS, ROE, tỷ suất cổ tức "
                    "trên dữ liệu đã được lưu. Hãy nêu mã cổ phiếu (ví dụ FPT), "
                    "chỉ tiêu và khoảng thời gian. Dữ liệu danh mục cá nhân không "
                    "được trả qua luồng chat công khai."
                ),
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
        if any(
            term in lowered for term in ("phân tích kỹ thuật", "phan tich ky thuat", "technical")
        ):
            values = {
                "SMA20": technicals.sma20,
                "SMA50": technicals.sma50,
                "SMA200": technicals.sma200,
                "RSI14": technicals.rsi14,
                "MACD": technicals.macd,
                "Signal": technicals.signal,
                "return_1d": technicals.return_1d,
                "volatility20": technicals.volatility20,
            }
            claims = [
                {
                    "id": f"cl_{trace_id}_{key}",
                    "ticker": ticker,
                    "metric": key,
                    "value": value,
                    "available_at": latest.available_at.isoformat(),
                    "dataset_snapshot_id": snapshot_id,
                    "source": self.market.provider.provider_name,
                }
                for key, value in values.items()
                if value is not None
            ]
            answer = (
                "### Chỉ báo kỹ thuật "
                + ticker
                + "\n\n"
                + "\n".join(
                    f"- {key}: {value}" for key, value in values.items() if value is not None
                )
            )
            return {
                "trace_id": trace_id,
                "status": "success",
                "answer": answer,
                "claims": claims,
                "warnings": ["rule_router", "technical_bundle"],
                "dataset_snapshot_id": snapshot_id,
            }
        if any(
            term in lowered for term in ("fundamental", "cơ bản", "co ban", "định giá", "dinh gia")
        ):
            if fundamentals is None:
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
            values = {
                "market_cap": fundamentals.market_cap,
                "P/E": fundamentals.pe,
                "P/B": fundamentals.pb,
                "EPS": fundamentals.eps,
                "ROE": fundamentals.roe,
                "dividend_yield": fundamentals.dividend_yield,
            }
            claims = [
                {
                    "id": f"cl_{trace_id}_{key}",
                    "ticker": ticker,
                    "metric": key,
                    "value": value,
                    "available_at": fundamentals.as_of.isoformat(),
                    "dataset_snapshot_id": snapshot_id,
                    "source": self.market.provider.provider_name,
                }
                for key, value in values.items()
            ]
            answer = (
                "### Fundamentals "
                + ticker
                + "\n\n"
                + "\n".join(f"- {key}: {value}" for key, value in values.items())
            )
            return {
                "trace_id": trace_id,
                "status": "success",
                "answer": answer,
                "claims": claims,
                "warnings": ["rule_router", "fundamental_bundle"],
                "dataset_snapshot_id": snapshot_id,
            }
        period_terms = (
            "từ đầu tháng",
            "đầu tháng đến nay",
            "trong tháng",
            "this month",
            "month to date",
        )
        if any(term in lowered for term in period_terms):
            month_bars = [
                bar
                for bar in bars
                if bar.timestamp.year == latest.timestamp.year
                and bar.timestamp.month == latest.timestamp.month
            ]
            if len(month_bars) >= 2:
                first, last = month_bars[0], month_bars[-1]
                change_pct = (last.close / first.close - 1) * 100
                high = max(bar.high for bar in month_bars)
                low = min(bar.low for bar in month_bars if bar.low > 0)
                direction = "tăng" if change_pct > 0 else "giảm" if change_pct < 0 else "đi ngang"
                metric, value, answer = (
                    "month_to_date",
                    {
                        "from": first.timestamp.date().isoformat(),
                        "to": last.timestamp.date().isoformat(),
                        "start_close": first.close,
                        "latest_close": last.close,
                        "change_pct": change_pct,
                        "high": high,
                        "low": low,
                        "bars": len(month_bars),
                    },
                    (
                        f"{ticker} từ {first.timestamp.date().isoformat()} đến "
                        f"{last.timestamp.date().isoformat()}: giá đóng cửa từ "
                        f"{first.close:,.0f} lên {last.close:,.0f} VND, {direction} "
                        f"{abs(change_pct):.2f}%. Biên độ trong kỳ {low:,.0f}–"
                        f"{high:,.0f} VND qua {len(month_bars)} phiên."
                    ),
                )
            else:
                metric, value, answer = (
                    "month_to_date",
                    {},
                    f"Chưa đủ dữ liệu trong tháng hiện tại để tính biến động của {ticker}.",
                )
        elif any(term in lowered for term in ("lịch sử", "lich su", "history")):
            first, last = bars[0], bars[-1]
            metric, value, answer = (
                "history",
                {
                    "from": first.timestamp.date().isoformat(),
                    "to": last.timestamp.date().isoformat(),
                    "bars": len(bars),
                },
                (
                    f"{ticker} có {len(bars)} phiên dữ liệu, từ "
                    f"{first.timestamp.date().isoformat()} đến "
                    f"{last.timestamp.date().isoformat()}."
                ),
            )
        elif any(term in lowered for term in ("mở cửa", "open")):
            metric, value, answer = (
                "open",
                latest.open,
                f"Giá mở cửa gần nhất của {ticker} là {latest.open} VND.",
            )
        elif any(term in lowered for term in ("cao nhất", "high")):
            metric, value, answer = (
                "high",
                latest.high,
                f"Giá cao nhất gần nhất của {ticker} là {latest.high} VND.",
            )
        elif any(term in lowered for term in ("thấp nhất", "low")):
            metric, value, answer = (
                "low",
                latest.low,
                f"Giá thấp nhất gần nhất của {ticker} là {latest.low} VND.",
            )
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
                    "source": (
                        self.market.provider.source_name(ticker)
                        if hasattr(self.market.provider, "source_name")
                        else self.market.provider.provider_name
                    ),
                }
            ],
            "warnings": (
                [
                    "rule_router",
                    (
                        "cache_mode"
                        if hasattr(self.market.provider, "source_name")
                        and self.market.provider.source_name(ticker) == "ssi-fcdata-cache"
                        else "fixture_mode"
                    ),
                    "no_provider_called",
                ]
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
