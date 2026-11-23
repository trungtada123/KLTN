"""Identify a comparison of disclosed pledged inventory shares."""

import re

from app.integrations.financial_report_selection import fold

COLLATERAL_INVENTORY = "Hàng tồn kho cầm cố, thế chấp"
TOTAL_INVENTORY = "Tổng giá gốc hàng tồn kho"
_COLLATERAL = re.compile(r"\b(?:cam co|the chap|tai san bao dam)\b")


def inventory_operand_kind(metric: str) -> str | None:
    words = " ".join(fold(metric).split())
    if "hang ton kho" in words and not re.search(r"\b(?:ty le|ti le|du phong)\b", words):
        if _COLLATERAL.search(words):
            return "pledged"
        if words in {
            "hang ton kho", "tong hang ton kho", "tong gia tri hang ton kho",
            "gia tri hang ton kho", "tong gia goc hang ton kho", "gia goc hang ton kho",
        }:
            return "total"
    return None


def inventory_collateral_intent(question: str) -> bool:
    words = " ".join(fold(question).split())
    return bool(
        "hang ton kho" in words and _COLLATERAL.search(words) and "diem phan tram" in words
        and not re.search(
            r"\b(?:sau du phong|gia tri thuan|tru du phong|loai tru|khong gom|khong tinh)\b", words,
        )
    )


def is_inventory_collateral_difference(expression) -> bool:
    """Each ratio uses the pledged amount and total inventory from the same date."""
    steps = {step.id: step for step in expression.steps}
    inputs = {leaf.id: leaf for leaf in expression.inputs}
    final = steps.get(expression.result)
    if (
        final is None or final.op != "percentage_point_difference"
        or expression.result_unit != "percentage_point" or len(inputs) != 4 or len(steps) != 3
    ):
        return False
    dates = []
    for ref in final.args:
        ratio = steps.get(ref)
        if ratio is None or ratio.op != "percent_of_total":
            return False
        pledged, total = (inputs.get(arg) for arg in ratio.args)
        if (
            pledged is None or total is None or inventory_operand_kind(pledged.metric) != "pledged"
            or inventory_operand_kind(total.metric) != "total"
            or any(leaf.time_scope.kind != "date" for leaf in (pledged, total))
            or pledged.time_scope.date != total.time_scope.date
        ):
            return False
        dates.append(pledged.time_scope.date)
    return dates[0] > dates[1]
