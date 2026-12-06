"""Explain an existing portfolio valuation without fetching or changing its facts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any


def _decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def _snapshot(value: Mapping[str, object]) -> Mapping[str, object]:
    snapshot = value.get("snapshot")
    return snapshot if isinstance(snapshot, Mapping) else value


def analyze_portfolio(value: Mapping[str, object]) -> dict[str, Any]:
    """Summarize values produced by the shared SSI valuation or saved snapshot."""
    snapshot = _snapshot(value)
    is_derivative = str(value.get("account_type", snapshot.get("account_type", ""))).upper()
    if is_derivative == "DERIVATIVE" or snapshot.get("derivative") is not None:
        return {
            "status": "unsupported",
            "notes": ["Phân tích cổ phiếu áp dụng cho tiểu khoản Cash hoặc Margin."],
            "holdings": [],
        }
    raw_holdings = snapshot.get("holdings")
    holdings: list[dict[str, Any]] = []
    if isinstance(raw_holdings, list):
        holdings = [dict(row) for row in raw_holdings if isinstance(row, Mapping)]
    for row in holdings:
        quantity = _decimal(row.get("quantity"))
        position_value = _decimal(row.get("market_value"))
        if (quantity is not None and quantity < 0) or (
            position_value is not None and position_value < 0
        ):
            return {
                "status": "unsupported",
                "notes": ["Vị thế có giá trị hoặc số lượng âm cần đối soát trước khi mô phỏng."],
                "holdings": holdings,
            }
    valuation_complete = snapshot.get("valuation_complete") is True
    pnl_complete = snapshot.get("pnl_complete") is True
    units = str(snapshot.get("valuation_units_status") or "unverified")
    market_value = _decimal(snapshot.get("market_value")) if valuation_complete else None
    total_pnl = _decimal(snapshot.get("unrealized_pnl")) if pnl_complete else None
    hhi = _decimal(snapshot.get("hhi")) if valuation_complete else None
    weights = [row for row in holdings if _decimal(row.get("weight")) is not None]
    known_pnl = [row for row in holdings if _decimal(row.get("unrealized_pnl")) is not None]
    gains = [row for row in known_pnl if (_decimal(row["unrealized_pnl"]) or Decimal(0)) > 0]
    losses = [row for row in known_pnl if (_decimal(row["unrealized_pnl"]) or Decimal(0)) < 0]
    missing_prices = []
    missing_costs = []
    missing_quantities = []
    for row in holdings:
        ticker = str(row.get("ticker", ""))
        quantity = _decimal(row.get("quantity"))
        if quantity is None:
            missing_quantities.append(ticker)
        if quantity != 0 and _decimal(row.get("market_price")) is None:
            missing_prices.append(ticker)
        if quantity != 0 and _decimal(row.get("average_cost")) is None:
            missing_costs.append(ticker)
    notes = []
    if units != "verified":
        notes.append("Giá trị đang được ước tính theo đơn vị nguồn chưa được đối soát đầy đủ.")
    if not valuation_complete:
        notes.append("Một số vị thế chưa đủ giá hoặc số lượng để tính toàn bộ phần cổ phiếu.")
    if not pnl_complete:
        notes.append("Lãi/lỗ toàn bộ phần cổ phiếu còn thiếu đầu vào.")
    if not holdings:
        notes.append("Tiểu khoản hiện chưa có vị thế cổ phiếu để phân tích.")
    return {
        "status": "complete"
        if valuation_complete and pnl_complete and units == "verified"
        else "estimated"
        if valuation_complete and pnl_complete
        else "partial",
        "valuation_units_status": units,
        "valuation_complete": valuation_complete,
        "pnl_complete": pnl_complete,
        "weight_basis": snapshot.get("weight_basis"),
        "market_value": market_value,
        "priced_market_value": _decimal(snapshot.get("priced_market_value")),
        "unrealized_pnl": total_pnl,
        "hhi": hhi,
        "hhi_points": hhi * 10000 if hhi is not None else None,
        "top_holding": max(weights, key=lambda row: _decimal(row["weight"]) or Decimal(0))
        if valuation_complete and weights
        else None,
        "top_gain": max(gains, key=lambda row: _decimal(row["unrealized_pnl"]) or Decimal(0))
        if pnl_complete and gains
        else None,
        "top_loss": min(losses, key=lambda row: _decimal(row["unrealized_pnl"]) or Decimal(0))
        if pnl_complete and losses
        else None,
        "known_pnl_contributions": known_pnl,
        "missing_prices": missing_prices,
        "missing_costs": missing_costs,
        "missing_quantities": missing_quantities,
        "holdings": holdings,
        "notes": notes,
    }


def rebalance_portfolio(
    analysis: Mapping[str, Any],
    *,
    ticker: str | None,
    target_percent: Decimal | None,
) -> tuple[str, str]:
    """Simulate an explicit target against the current stock sleeve in percentage points."""
    rows = [
        (str(row["ticker"]), weight)
        for row in analysis.get("holdings", [])
        if row.get("ticker") and (weight := _decimal(row.get("weight"))) is not None and weight > 0
    ]
    if not analysis.get("valuation_complete") or not rows:
        return "source_limited", "Chưa đủ giá và số lượng để tính tỷ trọng trước khi tái cân bằng."
    rows.sort(key=lambda row: (-row[1], row[0]))
    chosen = next((row for row in rows if row[0] == ticker), None) if ticker else rows[0]
    if chosen is None:
        return (
            "clarify",
            f"{ticker} chưa có trong phần cổ phiếu đang nắm. Bạn muốn mô phỏng mã nào?",
        )
    symbol, current = chosen
    current *= 100
    concentration = (
        f"{symbol} hiện chiếm {_format(current)}% giá trị phần cổ phiếu. "
        f"Các mã còn lại chiếm {_format(100 - current)}%."
    )
    if target_percent is None:
        return "clarify", (
            f"{concentration}\n\nBạn muốn đưa {symbol} về bao nhiêu phần trăm? "
            "Mình có thể tính mức thay đổi tỷ trọng và mô phỏng phân bổ lại giữa các mã đang giữ."
        )
    delta = target_percent - current
    if abs(delta) < Decimal("0.005"):
        return "complete", f"{concentration} Tỷ trọng hiện tại đã ở mức mục tiêu sau khi làm tròn."
    other_weights = [(name, weight) for name, weight in rows if name != symbol]
    other_total = sum((weight for _, weight in other_weights), Decimal(0))
    if not other_total and target_percent < 100:
        return "clarify", (
            f"{concentration}\n\nBạn muốn phần phân bổ còn lại giữ bằng tiền "
            "hay mô phỏng thêm một mã khác?"
        )
    direction = "tăng" if delta > 0 else "giảm"
    lines = [
        concentration,
        f"Mô phỏng {symbol} về {_format(target_percent)}% tương ứng {direction} "
        f"{_format(abs(delta))} điểm phần trăm.",
    ]
    if other_total:
        lines.append(
            "Giả định tổng giá trị phần cổ phiếu giữ nguyên và các mã còn lại giữ tỷ lệ với nhau."
        )
        targets = [
            f"{name}: {_format(weight * 100)}% → "
            f"{_format(weight / other_total * (100 - target_percent))}%."
            for name, weight in other_weights
        ]
        lines.append("\n".join(targets))
    lines.append("Tỷ trọng mô phỏng chưa tính phí, thuế và lô giao dịch.")
    return "complete", "\n\n".join(lines)


def price_scenario(
    value: Mapping[str, object],
    ticker: str,
    change_percent: Decimal,
) -> dict[str, Any]:
    """Apply a user-selected percentage to one already-valued equity position."""
    change = _decimal(change_percent)
    if change is None or change < -100 or abs(change) > Decimal("1000000"):
        raise ValueError("Mức thay đổi phải hữu hạn và từ -100% trở lên.")
    analysis = analyze_portfolio(value)
    if analysis["status"] == "unsupported":
        return {"status": "unsupported", "notes": analysis["notes"]}
    symbol = ticker.strip().upper()
    row = next((row for row in analysis["holdings"] if row.get("ticker") == symbol), None)
    if row is None:
        return {
            "status": "ticker_not_held",
            "ticker": symbol,
            "notes": ["Tiểu khoản đang chọn chưa có vị thế của mã được hỏi."],
        }
    position_value = _decimal(row.get("market_value"))
    if position_value is None:
        return {
            "status": "source_missing",
            "ticker": symbol,
            "notes": ["Vị thế được hỏi chưa đủ giá hoặc số lượng để mô phỏng."],
        }
    change_value = position_value * change / 100
    total = _decimal(analysis["market_value"])
    complete_total = total if total is not None and total > 0 else None
    return {
        "status": "complete" if complete_total is not None else "partial",
        "ticker": symbol,
        "change_percent": change,
        "position_value": position_value,
        "change_value": change_value,
        "portfolio_change_percent": change_value / complete_total * 100
        if complete_total is not None
        else None,
        "new_market_value": total + change_value if total is not None else None,
        "valuation_units_status": analysis["valuation_units_status"],
        "source": dict(row),
        "assumptions": ["Giá các mã khác giữ nguyên; số lượng cổ phiếu giữ nguyên."],
        "notes": analysis["notes"],
    }


def _format(value: object, *, signed: bool = False) -> str:
    number = _decimal(value)
    if number is None:
        return "chưa xác định"
    text = f"{number:,.2f}".rstrip("0").rstrip(".")
    text = text.replace(",", "_").replace(".", ",").replace("_", ".")
    return f"+{text}" if signed and number > 0 else text


def render_portfolio_answer(
    analysis: Mapping[str, Any],
    intents: Sequence[str],
    scenario: Mapping[str, Any] | None = None,
) -> str:
    """Render computed facts locally so model availability cannot erase results."""
    if analysis.get("status") == "unsupported":
        return "\n".join(str(note) for note in analysis.get("notes", []))
    money_unit = (
        " đồng" if analysis.get("valuation_units_status") == "verified" else " theo đơn vị nguồn"
    )
    paragraphs = []
    if "overview" in intents or "allocation" in intents:
        top = analysis.get("top_holding")
        if isinstance(top, Mapping):
            weight = _decimal(top.get("weight"))
            paragraphs.append(
                f"{top.get('ticker')} chiếm tỷ trọng lớn nhất với "
                f"{_format(weight * 100 if weight is not None else None)}% phần cổ phiếu. "
                f"Tổng giá trị phần cổ phiếu {_format(analysis.get('market_value'))}{money_unit}."
            )
        elif analysis.get("holdings"):
            paragraphs.append("Chưa đủ dữ liệu để xác định tỷ trọng toàn bộ phần cổ phiếu.")
        else:
            paragraphs.append("Tiểu khoản hiện chưa có vị thế cổ phiếu để phân tích.")
    if "overview" in intents or "unrealized_pnl" in intents:
        if analysis.get("pnl_complete"):
            paragraphs.append(
                f"Lãi/lỗ chưa thực hiện của phần cổ phiếu "
                f"{_format(analysis.get('unrealized_pnl'), signed=True)}{money_unit}."
            )
            for key, label in (("top_gain", "lãi"), ("top_loss", "lỗ")):
                row = analysis.get(key)
                if isinstance(row, Mapping):
                    paragraphs.append(
                        f"{row.get('ticker')} đóng góp {label} lớn nhất với "
                        f"{_format(row.get('unrealized_pnl'), signed=True)}{money_unit}."
                    )
            if (
                "unrealized_pnl" in intents
                and analysis.get("top_gain") is None
                and any(
                    (_decimal(row.get("quantity")) or Decimal(0)) > 0
                    for row in analysis.get("holdings", [])
                )
            ):
                paragraphs.append("Trong các mã đang nắm, hiện chưa có mã nào lãi theo giá vốn.")
        else:
            paragraphs.append("Chưa đủ giá hoặc giá vốn để tính lãi/lỗ toàn bộ phần cổ phiếu.")
    if scenario is not None:
        if scenario.get("change_value") is not None:
            sentence = (
                f"Nếu {scenario.get('ticker')} thay đổi "
                f"{_format(scenario.get('change_percent'), signed=True)}%, "
                f"phần cổ phiếu thay đổi {_format(scenario['change_value'], signed=True)}"
                f"{money_unit}."
            )
            if scenario.get("portfolio_change_percent") is not None:
                sentence += (
                    f" Tương đương {_format(scenario['portfolio_change_percent'], signed=True)}%, "
                    f"giá trị mới {_format(scenario.get('new_market_value'))}{money_unit}."
                )
            else:
                sentence += " Tỷ lệ trên toàn bộ phần cổ phiếu còn thiếu dữ liệu."
            paragraphs.append(sentence + " Giá các mã khác và số lượng cổ phiếu giữ nguyên.")
        else:
            paragraphs.extend(str(note) for note in scenario.get("notes", []))
    if analysis.get("valuation_units_status") != "verified":
        paragraphs.append("Các giá trị là ước tính theo đơn vị nguồn chưa được đối soát đầy đủ.")
    return "\n\n".join(paragraphs)
