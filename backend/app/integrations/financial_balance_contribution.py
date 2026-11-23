"""Bind and evaluate contribution questions over two balance-sheet dates."""

import re
from calendar import monthrange
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal, DecimalException, localcontext

from app.integrations.financial_publication_validator import fold, metric_names, table_matches

_DEBT_COMPONENTS = ("Nợ ngắn hạn", "Nợ dài hạn", "Tổng nợ phải trả")
_SECURITIES_COMPONENTS = ("Tài sản tài chính FVTPL", "Các khoản cho vay")
_QUARTER = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_CURRENCY_SCALE = {"vnd": 1, "million_vnd": 1_000_000}
_CURRENT = re.compile(
    r"\b(?:cuoi|het) (?:quy (?P<quarter>iv|iii|ii|i|[1-4])|thang (?P<month>1[0-2]|0?[1-9]))"
    r" (?:nam )?(?P<year>20\d{2})\b"
)
_LOANS = re.compile(r"\b(?:cac )?khoan cho vay\b(?! (?:khach hang|ngan han|dai han|qua han))")


def balance_contribution_intent(question: str) -> tuple[str, tuple[str, ...], date] | None:
    """Recognize explicit decompositions without company or result constants."""
    words = fold(question)
    endings = list(_CURRENT.finditer(words))
    if (
        len(endings) != 1 or "dau nam" not in words
        or re.search(r"\b(?:cung ky|nam truoc|quy truoc|binh quan|khong tinh|loai tru)\b", words)
        or re.search(r"\b(?:tin tuc|kho tin|tim bai|thi truong|gia dong cua)\b", words)
    ):
        return None
    end = endings[0]
    year = int(end["year"])
    if set(re.findall(r"\b20\d{2}\b", words)) != {str(year)}:
        return None
    month = int(end["month"]) if end["month"] else 3 * _QUARTER[end["quarter"]]
    current = date(year, month, monthrange(year, month)[1])
    if (
        re.search(r"\bno (?:phai tra )?ngan han\b", words)
        and re.search(r"\b(?:no (?:phai tra )?)?dai han\b", words)
        and re.search(r"\btong no(?: phai tra)?\b", words)
        and re.search(r"\b(?:cong lai|tong (?:hai|2) khoan)\b", words)
        and re.search(r"\b(?:doi chieu|kiem|co ra|co bang|co khop)\b", words)
        and re.search(r"\b(?:thay doi|bien dong|chenh lech|tang|giam)\b", words)
    ):
        return "reconcile_component_changes", _DEBT_COMPONENTS, current
    if (
        re.search(r"\bfvtpl\b", words) and _LOANS.search(words)
        and re.search(r"\b(?:cong|gop|tong)\b", words)
        and re.search(r"\b(?:dong gop|chiem bao nhieu)\b", words)
        and re.search(r"\b(?:phan tram|ty trong|ty le)\b", words)
        and re.search(r"\b(?:muc tang|muc giam|muc thay doi|muc bien dong)\b", words)
    ):
        return "change_contribution", _SECURITIES_COMPONENTS, current
    return None


def _money(number: Decimal, unit: str) -> str:
    shown = format(number, ",f").translate(str.maketrans(",.", ".,"))
    if "," in shown:
        shown = shown.rstrip("0").rstrip(",")
    return f"{shown} {'triệu đồng' if unit == 'million_vnd' else 'đồng'}"


def _movement(number: Decimal, unit: str) -> str:
    if not number:
        return "giữ nguyên"
    return f"{'tăng' if number > 0 else 'giảm'} {_money(abs(number), unit)}"


def _proof_amounts(
    proofs: Sequence[Mapping], metrics: tuple[str, ...], unit: str,
) -> list[Decimal] | None:
    if len(proofs) != 2 * len(metrics) or any(not isinstance(proof, Mapping) for proof in proofs):
        return None
    ident = tuple(proofs[0].get(key) for key in ("ticker", "document_id", "document_sha256", "scope"))
    if not all(ident[:3]) or any(tuple(proof.get(key) for key in (
        "ticker", "document_id", "document_sha256", "scope",
    )) != ident for proof in proofs):
        return None
    source_ids = {proof.get("source_id") for proof in proofs}
    if None in source_ids or "" in source_ids or len(source_ids) != len(proofs):
        return None
    current, prior = (date.fromisoformat(proof["day"]) for proof in proofs[:2])
    first_of_year = date(current.year, 1, 1)
    if current <= prior or prior not in {first_of_year, first_of_year - timedelta(days=1)}:
        return None
    amounts = []
    for index, metric in enumerate(metrics):
        for proof, day in zip(proofs[2 * index:2 * index + 2], (current, prior), strict=True):
            if (
                proof.get("day") != day.isoformat() or proof.get("period_start")
                or not metric_names(proof.get("label")) & metric_names(metric)
                or not table_matches("statement_of_financial_position", proof)
            ):
                return None
            amount = Decimal(proof["value"]) * _CURRENCY_SCALE[proof["unit"]] / _CURRENCY_SCALE[unit]
            if not amount.is_finite():
                return None
            amounts.append(amount)
    return amounts


def evaluate_balance_contribution(
    formula: str, proofs: Sequence[Mapping], *, unit: str | None = None,
) -> tuple[list[str], dict] | None:
    """Return deterministic conclusions and retain both component and total calculations."""
    if formula not in {"reconcile_component_changes", "change_contribution"} or not proofs:
        return None
    reconciles = formula == "reconcile_component_changes"
    metrics = _DEBT_COMPONENTS if reconciles else _SECURITIES_COMPONENTS
    unit = unit or proofs[0].get("unit")
    if unit not in _CURRENCY_SCALE:
        return None
    with localcontext() as context:
        context.prec = 100
        try:
            amounts = _proof_amounts(proofs, metrics, unit)
        except (DecimalException, KeyError, TypeError, ValueError):
            return None
        if amounts is None:
            return None
        components = [amounts[0] - amounts[1], amounts[2] - amounts[3]]
        total = sum(components)
        details = {
            "formula": formula, "unit": unit, "value": str(total),
            "component_changes": {metric: str(value) for metric, value in zip(metrics[:2], components, strict=True)},
        }
        prefix = [
            f"{metric} {_movement(value, unit)}."
            for metric, value in zip(metrics[:2], components, strict=True)
        ]
        dominant = None if components[0] == components[1] or not total else (
            max(range(2), key=components.__getitem__) if total > 0
            else min(range(2), key=components.__getitem__)
        )
        if reconciles:
            reported_change = amounts[4] - amounts[5]
            details.update(reported_change=str(reported_change), reconciled=total == reported_change)
            answer = f"Tổng nợ phải trả theo báo cáo {_movement(reported_change, unit)}."
            if total == reported_change:
                answer += " Mức thay đổi khớp với tổng chênh lệch của hai khoản nợ."
                if dominant is not None:
                    answer += f" {metrics[dominant]} đóng góp chính vào mức {'tăng' if total > 0 else 'giảm'}."
            else:
                answer += f" Cộng hai khoản, tổng {_movement(total, unit)}."
                answer += f" Hai phép tính lệch nhau {_money(abs(total - reported_change), unit)}."
            return [answer, *prefix], details
        answer = f"Tổng hai khoản {_movement(total, unit)}."
        if dominant is None:
            conclusion = ("Hai khoản đóng góp bằng nhau." if total else "Tổng mức thay đổi bằng 0 nên tỷ trọng đóng góp không xác định.")
        else:
            ratio = components[dominant] / total * 100
            shown = f"{ratio:.2f}".replace(".", ",")
            movement = "tăng" if total > 0 else "giảm"
            conclusion = f"{metrics[dominant]} đóng góp nhiều hơn, chiếm {shown}% mức {movement} ròng."
            details.update(larger_component=metrics[dominant], contribution_percent=str(ratio))
        return [answer, *prefix, conclusion], details
