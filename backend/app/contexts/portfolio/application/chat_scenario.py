"""One-position what-if calculations. The full question stays on the server."""

import re
from dataclasses import dataclass
from decimal import Decimal

from app.contexts.market.application.price_request import fold_price_text
from app.contexts.portfolio.application.analysis import (
    _decimal,
    _format,
    analyze_portfolio,
    price_scenario,
)
from app.contexts.portfolio.application.question_interpreter import question_is_private


@dataclass(frozen=True)
class Scenario:
    ticker: str
    percent: Decimal | None = None
    target: Decimal | None = None


_MOVEMENT = re.compile(
    r"\b(?P<ticker>[a-z][a-z0-9]{2,3})\s+(?:(?:ma|se|gia|co gia|gia co phieu)\s+)?"
    r"(?P<verb>tang(?: gia)?(?: len| them| toi| den)?|giam(?: gia)?(?: xuong| ve| con| them)?|"
    r"rot(?: xuong| ve| con)?|dat(?: muc)?|len|xuong|ve|con|o muc|la)"
    r"\s+(?:(?:muc|gia|con|toi|den)\s+)*(?P<number>\d+(?:[.,]\d+)*)"
    r"\s*(?P<unit>%|phan tram|nghin|ngan|k|dong|vnd|d)?(?!\w)"
)
_PROMPT = ("Bạn muốn mô phỏng mã nào? Hãy nêu một mã và một mức thay đổi, "
           "ví dụ “Nếu HPG tăng 5%” hoặc “Nếu HPG lên 25.000 đồng”.")


def parse_scenario(question: str) -> Scenario | None:
    q = fold_price_text(question)
    hypothetical = re.search(r"\b(?:neu|gia su|gia dinh|mo phong|kich ban)\b", q)
    if not hypothetical and not re.search(r"\bthi\b.*\b(?:danh muc|tai khoan|lai|lo|loi)\b", q):
        return None
    if re.search(r"\b(?:tai can bang|ty trong|phan bo|mua them|ban bot|dat lenh)\b", q):
        return None
    q = q.replace("kich ban", "mo phong")
    matches = list(_MOVEMENT.finditer(q))
    if not matches:
        return None
    m = matches[0]
    if len(matches) != 1 or re.search(r"\b(?:tin tuc|bao cao tai chinh|bctc|mua|ban)\b", q):
        raise ValueError(_PROMPT)
    ticker = m["ticker"].upper()
    rest = q[:m.start()] + " " + q[m.end():]
    if ticker in {"NEU", "GIA", "KHI", "LEN", "MA", "MUC", "VON", "LOI", "LAI", "TIEN", "PHIEU"}:
        raise ValueError(_PROMPT)
    if re.search(r"\b[a-z][a-z0-9]{2,3}\s+(?:va|hoac)\s*$", q[:m.start()]):
        raise ValueError(_PROMPT)
    if question_is_private(rest) or re.search(r"\d|%|\b(?:trieu|ty dong|usd|ngay mai mua)\b", rest):
        raise ValueError(_PROMPT)
    verb, number, unit = m["verb"], m["number"], m["unit"]
    if unit in {"%", "phan tram"}:
        if not re.fullmatch(r"\d{1,5}(?:[.,]\d{1,2})?", number):
            raise ValueError(_PROMPT)
        value = Decimal(number.replace(",", "."))
        if verb.startswith(("giam", "rot", "xuong")):
            value = -value
        elif not verb.startswith(("tang", "len")):
            raise ValueError(_PROMPT)
        if value < -100:
            raise ValueError("Giá cổ phiếu không thể giảm quá 100%.")
        return Scenario(ticker, percent=value)
    if verb in {"tang", "giam", "rot", "tang gia", "giam gia"} or "them" in verb:
        raise ValueError(_PROMPT)
    if unit in {"k", "nghin", "ngan"} and re.fullmatch(r"\d{1,4}(?:[.,]\d{1,2})?", number):
        target = Decimal(number.replace(",", ".")) * 1000
    elif re.fullmatch(r"\d{1,7}|\d{1,3}(?:\.\d{3}){1,2}|\d{1,3}(?:,\d{3}){1,2}", number):
        target = Decimal(number.replace(".", "").replace(",", ""))
    else:
        raise ValueError(_PROMPT)
    if target <= 0 or target > 9999999 or (not unit and target < 1000):
        raise ValueError("Bạn cho biết giá mục tiêu theo đồng/cổ phiếu, ví dụ 25.000 đồng.")
    return Scenario(ticker, target=target)


def simulate(source: dict, case: Scenario) -> tuple[str, str]:
    summary = analyze_portfolio(source)
    if summary["status"] == "unsupported":
        return "unsupported", " ".join(summary["notes"])
    symbol = case.ticker
    rows = [r for r in summary["holdings"] if r.get("ticker") == symbol]
    if not rows:
        return "partial", f"Tiểu khoản đã chọn không có vị thế {symbol}. Bạn kiểm tra lại mã nhé."
    if len(rows) != 1:
        return "partial", f"Cần đối soát các vị thế trùng mã {symbol} trước khi tính."
    row = rows[0]
    qty, price, value = (_decimal(row.get(k)) for k in ("quantity", "market_price", "market_value"))
    verified = summary["valuation_units_status"] == "verified"
    if qty is None or qty <= 0:
        return "partial", f"Chưa có số lượng {symbol} đang nắm giữ hợp lệ."
    if price is None or price <= 0 or value is None or value != price * qty:
        return "partial", f"Chưa xác minh được giá và giá trị hiện tại của {symbol}."
    if case.target is not None:
        # Never infer a multiplier from a short quote or silently rescale a saved price.
        if not verified and (row.get("price_source") not in {"ssi-v3-trade", "ssi-securities-summary"}
                             or price < 1000 <= case.target):
            return "partial", ("Chưa xác minh được đơn vị giá để so với giá mục tiêu. "
                               "Bạn có thể mô phỏng bằng mức tăng hoặc giảm theo %.")
        delta = (case.target - price) * qty
        label = f"giá đạt {_format(case.target)} đồng/cổ phiếu"
    else:
        result = price_scenario(source, symbol, case.percent)
        if result.get("change_value") is None:
            return "partial", " ".join(result["notes"])
        delta = result["change_value"]
        label = f"giá thay đổi {_format(case.percent, signed=True)}%"
    unit = " đồng" if verified else " theo đơn vị nguồn"
    trading_day = row.get("price_trading_date")
    when = f" ngày {trading_day}" if trading_day else ""
    lines = [f"{symbol} · Giả định {label}. Giá đang dùng{when}: {_format(price)}."]
    if not verified:
        lines.append("Ước tính, SSI chưa xác nhận đơn vị. " + (
            "Giả định giá nguồn và giá vốn tính bằng đồng/cổ phiếu, số lượng tính bằng cổ phiếu."
            if case.target is not None else "Giả định giá và giá vốn cùng đơn vị."))
    lines.append(f"Thay đổi giá trị phần cổ phiếu: {_format(delta, signed=True)}{unit}.")
    total = summary["market_value"]
    if total is not None and total > 0:
        lines.append(f"Giá trị phần cổ phiếu sau mô phỏng: {_format(total + delta)}{unit} "
                     f"({_format(delta * 100 / total, signed=True)}%).")
    pnl = _decimal(row.get("unrealized_pnl"))
    if pnl is not None:
        lines.append(f"Lãi/lỗ {symbol} so với giá vốn sau mô phỏng: {_format(pnl + delta, signed=True)}{unit}.")
    else:
        lines.append(f"Thiếu giá vốn hoặc lãi/lỗ hiện tại của {symbol}.")
    portfolio_pnl = summary["unrealized_pnl"]
    if portfolio_pnl is not None and pnl is not None:
        lines.append(f"Tổng lãi/lỗ chưa thực hiện của phần cổ phiếu: "
                     f"{_format(portfolio_pnl + delta, signed=True)}{unit}.")
    else:
        lines.append("Chưa đủ dữ liệu tính tổng lãi/lỗ cả danh mục.")
    lines.append("Giữ nguyên số lượng và giá các mã khác. Chưa tính phí, thuế hay lãi vay.")
    complete = verified and pnl is not None and portfolio_pnl is not None and total is not None
    return ("complete" if complete else "partial"), "\n\n".join(lines)
