"""Calculate separate quarterly and year-to-date growth from certified PDF cells."""

import re
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

from app.contexts.query.application.query_plan import QueryTask
from app.integrations.financial_publication_validator import fold

_SCALES = {"vnd": Decimal(1), "million_vnd": Decimal(1_000_000)}
_SCOPES = {"separate", "consolidated", "combined"}
_IDENTITY_FIELDS = ("document_id", "document_sha256", "ticker", "scope", "page", "table_id", "row")
_PERCENT_UNITS = {"%", "percent", "percentage", "phan tram"}


def _compatible_cells(task, proofs) -> bool:
    # Each lookup certificate already binds the requested metric and its printed aliases.
    # The calculation additionally requires one common row and distinct period columns.
    if len(proofs) != 4 or len(task.time_scope.intervals) != 4:
        return False
    source_ids = {proof.get("source_id") for proof in proofs}
    if len(source_ids) != 4 or not all(source_ids):
        return False
    identity = tuple(proofs[0].get(field) for field in _IDENTITY_FIELDS)
    if (
        any(value is None or value == "" for value in identity)
        or proofs[0].get("scope") not in _SCOPES
    ):
        return False
    if task.constraints.scope not in {"unspecified", proofs[0]["scope"]}:
        return False
    if task.constraints.unit and not (
        task.constraints.unit.strip() in _PERCENT_UNITS
        or fold(task.constraints.unit) in _PERCENT_UNITS
    ):
        return False
    label = fold(proofs[0].get("label") or "")
    if not label:
        return False
    for proof, span in zip(proofs, task.time_scope.intervals, strict=True):
        if (
            proof.get("unit") not in _SCALES
            or tuple(proof.get(field) for field in _IDENTITY_FIELDS) != identity
            or fold(proof.get("label") or "") != label
            or not span.start
            or not span.end
            or (proof.get("period_start"), proof.get("day"))
            != (span.start.isoformat(), span.end.isoformat())
        ):
            return False
    return True


def _shown(rate: Decimal) -> str:
    magnitude = abs(rate)
    quantized = magnitude.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return "dưới 0,01" if magnitude and not quantized else format(quantized, "f").replace(".", ",")


def _growth_line(label: str, rate: Decimal) -> str:
    if not rate:
        return f"{label}: giữ nguyên so với cùng kỳ năm trước."
    direction = "tăng" if rate > 0 else "giảm"
    return f"{label}: {direction} {_shown(rate)}% so với cùng kỳ năm trước."


def evaluate_growth_windows(
    task: QueryTask, proofs: list[Mapping]
) -> tuple[list[str], dict] | None:
    """Require a single printed row and a nonzero positive prior base for each window."""
    if not _compatible_cells(task, proofs):
        return None
    quarter = task.time_scope.intervals[0].end
    if quarter is None:
        return None
    try:
        with localcontext() as context:
            context.prec = 100
            values = [Decimal(proof["value"]) * _SCALES[proof["unit"]] for proof in proofs]
            if not all(value.is_finite() for value in values) or values[1] <= 0 or values[3] <= 0:
                return None
            quarter_rate = (values[0] - values[1]) * 100 / values[1]
            ytd_rate = (values[2] - values[3]) * 100 / values[3]
            delta = quarter_rate - ytd_rate
            label = re.sub(r"^\s*(?:[IVXLCDM]+|[A-Z]|\d+)\.\s*", "", proofs[0]["label"])
            lines = [
                _growth_line(
                    f"{label} riêng quý {quarter.month // 3}/{quarter.year}", quarter_rate
                ),
                _growth_line(f"Lũy kế {quarter.month} tháng năm {quarter.year}", ytd_rate),
            ]
            if delta:
                direction = "cao hơn" if delta > 0 else "thấp hơn"
                if quarter_rate < 0 and ytd_rate < 0:
                    direction = "sâu hơn" if delta < 0 else "ít hơn"
                    summary = f"Mức giảm riêng quý {direction} mức giảm lũy kế"
                else:
                    summary = f"Tỷ lệ thay đổi riêng quý {direction} tỷ lệ lũy kế"
                lines.append(f"{summary} {_shown(delta)} điểm phần trăm.")
            else:
                lines.append("Hai kỳ có cùng tỷ lệ thay đổi so với cùng kỳ năm trước.")
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None
    return lines, {
        "formula": "compare_growth_windows",
        "unit": "percentage_point",
        "quarter_percent": format(quarter_rate, "f"),
        "ytd_percent": format(ytd_rate, "f"),
        "value": format(delta, "f"),
    }
