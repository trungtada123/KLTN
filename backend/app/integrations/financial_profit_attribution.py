"""Reconcile owner attribution only from separately certified income statement cells."""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

ATTRIBUTION_INPUTS = (
    ("consolidated", "60", "aftertax_profit"),
    ("consolidated", "61", "profit_attributable_to_parent_shareholders"),
    ("consolidated", "62", "profit_attributable_to_noncontrolling_interests"),
    ("separate", "60", "aftertax_profit"),
)
_SCALES = {"vnd": Decimal(1), "million_vnd": Decimal(1000000)}
_LABELS = {"vnd": "đồng", "million_vnd": "triệu đồng"}


def _display(amount: Decimal, unit: str) -> str:
    text = format(amount, ",f").translate(str.maketrans(",.", ".,"))
    if "," in text:
        text = text.rstrip("0").rstrip(",")
    return f"{text} {_LABELS[unit]}"


def reconcile_profit_attribution(proofs: list[Mapping]) -> tuple[str, dict] | None:
    if len(proofs) not in {3, 4}:
        return None
    total, parent, noncontrolling = proofs[:3]
    columns = ("document_id", "document_sha256", "table_id", "page", "col")
    periods = ("ticker", "period_start", "day")
    if (
        not all(total.get(key) is not None for key in (*columns, *periods))
        or len({(item.get("document_id"), item.get("source_id")) for item in proofs}) != len(proofs)
        or any(not item.get("source_id") for item in proofs)
        or any((item.get("scope"), item.get("row_code")) != expected[:2]
               for item, expected in zip(proofs, ATTRIBUTION_INPUTS, strict=False))
        or any(item.get(key) != total[key] for item in (parent, noncontrolling) for key in columns)
        or any(item.get(key) != total[key] for item in proofs for key in periods)
        or len(proofs) == 4 and proofs[3].get("document_id") == total["document_id"]
        or any(item.get("unit") not in _SCALES for item in proofs)
    ):
        return None
    unit = total["unit"]
    try:
        amounts = [
            Decimal(item["value"]) * _SCALES[item["unit"]] / _SCALES[unit] for item in proofs
        ]
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None
    if not all(value.is_finite() for value in amounts) or amounts[1] + amounts[2] != amounts[0]:
        return None
    result = {
        "formula": "expression", "value": str(amounts[0]), "unit": unit,
        "operand_proofs": proofs, "result": "consolidated_profit",
        "steps": [{"id": "consolidated_profit", "op": "add", "args": ["parent", "noncontrolling"],
                   "value": str(amounts[0]), "unit": unit,
                   "period_start": total["period_start"], "day": total["day"]}],
        "profit_attribution": {
            "total": str(amounts[0]), "parent": str(amounts[1]), "noncontrolling": str(amounts[2]),
            "standalone": str(amounts[3]) if len(amounts) == 4 else None,
        },
    }
    if amounts[2] < 0:
        attribution = (
            "Lãi sau thuế thuộc về cổ đông công ty mẹ cao hơn tổng lãi hợp nhất vì "
            f"phần của cổ đông không kiểm soát là khoản lỗ {_display(-amounts[2], unit)}."
        )
    elif amounts[2] > 0:
        attribution = (
            "Tổng lãi hợp nhất cao hơn phần của cổ đông công ty mẹ vì cổ đông không kiểm soát "
            f"được phân bổ {_display(amounts[2], unit)}."
        )
    else:
        attribution = (
            "Phần lãi thuộc về cổ đông công ty mẹ bằng tổng lãi hợp nhất, "
            "vì phần phân bổ cho cổ đông không kiểm soát bằng 0."
        )
    answer = (
        f"{attribution} Cộng {_display(amounts[1], unit)} với ({_display(amounts[2], unit)}) "
        f"ra {_display(amounts[0], unit)} theo báo cáo hợp nhất."
    )
    if len(amounts) == 4:
        answer += (
            f"\n\nBáo cáo riêng của công ty mẹ ghi lãi sau thuế {_display(amounts[3], unit)}. "
            + (
                "Hai số bằng nhau về giá trị nhưng thuộc hai phạm vi báo cáo."
                if amounts[3] == amounts[1]
                else "Đây là chỉ tiêu khác với phần lãi thuộc về cổ đông công ty mẹ."
            )
        )
    return answer, result
