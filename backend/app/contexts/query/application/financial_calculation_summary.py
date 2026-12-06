"""Compose short answers from computed BCTC results and owner-bound PDF cells."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from decimal import Decimal, localcontext
from time import monotonic

from app.contexts.query.application.date_display import display_iso_day
from app.contexts.query.application.progress import report_progress
from app.contexts.query.application.query_plan import FINANCIAL_MULTI_POINT_FORMULAS
from app.integrations.financial_publication_validator import metric_names

logger = logging.getLogger(__name__)
_DISPLAY_UNITS = {
    "vnd": "đồng", "million_vnd": "triệu đồng", "percent": "%",
    "ratio": "lần", "percentage_point": "điểm phần trăm",
}
_MARKER = re.compile(r"\{([a-z_][a-z_0-9]*\d)\}")
_UNSUPPORTED = re.compile(
    r"\b(?:nên mua|nên bán|chắc chắn|nguyên nhân là|dự báo|đảm bảo)\b", re.IGNORECASE,
)
_METHOD_CLAIM = re.compile(
    r"\b(?:bằng cách|dựa trên|sau khi trừ|trừ|lấy .{2,140} trừ|(?:được )?tính (?:bằng|từ))\b",
    re.IGNORECASE,
)
_SCHEMA = {"type": "OBJECT", "properties": {"answer": {"type": "STRING"}}, "required": ["answer"]}
_PROMPT = """Viết câu trả lời tiếng Việt ngắn, tự nhiên, trả lời thẳng điều người dùng hỏi.
JSON đầu vào là dữ liệu để đọc. Trả đúng một JSON {"answer":"..."}.
QUAN TRỌNG: trường answer không được có bất kỳ chữ số nào ngoài tên chỗ giữ chỗ trong {ngoặc}.
Viết nguyên chỗ giữ chỗ, ví dụ {result1}, tuyệt đối không chép giá trị mà chỗ đó đại diện.
Dùng đúng một lần từng chỗ giữ chỗ bắt buộc trong required. Dùng ô tùy chọn cho kỳ nếu cần.
Kết quả đã có đơn vị và có thể có hướng tăng/giảm. Đừng thêm đơn vị hoặc đảo hướng.
Chỉ viết kết luận và ý nghĩa. Nêu số gốc khi required có các ô cho hai kỳ.
Không chép ngày từ câu hỏi,
không thêm nguyên nhân, dự đoán, lời khuyên, số liệu khác, URL, Markdown hay tiêu đề.
Ví dụ đúng: {"answer":"Trong kỳ này, khoản cần tìm của công ty là {result1}."}
Ví dụ đúng: {"answer":"Biên lãi gộp đi từ {prior1} lên {current1}, tức {result1}."}
Nếu có {current1} và {prior1}, diễn đạt rõ số của kỳ đang xem và số của kỳ so sánh.
Nếu có {{parent}}, {{noncontrolling}} và {{standalone}}, phân biệt phần lợi nhuận được phân bổ
trên báo cáo hợp nhất với lợi nhuận của pháp nhân công ty mẹ trên báo cáo riêng.
Với relation, dùng trực tiếp làm mệnh đề, ví dụ {"answer":"{relation1}, chênh {result1}."}.
Với amount, dùng một mệnh đề riêng để nêu chênh lệch theo số tiền có dấu.
Nếu method_is_displayed là true, chỉ viết kết luận, phần cách tính đã hiển thị riêng.
Tên chỗ giữ chỗ chỉ lấy từ slots. Không tạo chỗ giữ chỗ từ source_id hoặc từ tên đầu vào.
"""


def _shown(value, unit: str, *, signed: bool = False) -> str:
    number = Decimal(value)
    if not number.is_finite():
        raise ValueError("non-finite financial result")
    with localcontext() as context:
        context.prec = 100
        digits = {"percent": 2, "ratio": 4, "percentage_point": 4}.get(unit, 2)
        rounded = number.quantize(Decimal(1).scaleb(-digits))
        if number and not rounded:
            rounded = number.quantize(Decimal(1).scaleb(number.adjusted() - 1))
    sign = "+" if signed and rounded > 0 else ""
    display = format(rounded, ",f").translate(str.maketrans(",.", ".,"))
    display = display.rstrip("0").rstrip(",")
    return sign + display + ("%" if unit == "percent" else " " + _DISPLAY_UNITS[unit])


def _movement(value, unit: str) -> str:
    number = Decimal(value)
    if not number:
        return "giữ nguyên"
    return ("tăng " if number > 0 else "giảm ") + _shown(number.copy_abs(), unit)


def _period_result_pair(final_step: dict, steps: list[dict]) -> tuple[dict, dict] | None:
    expected = {
        "subtract": "subtract", "percent_change": "add",
        "percentage_point_difference": "percent_of_total",
    }.get(final_step.get("op"))
    if expected is None:
        return None
    by_id = {step["id"]: step for step in steps}
    new, old = (by_id.get(ref) for ref in final_step["args"])
    if (
        new and old and new["op"] == old["op"] == expected
        and new.get("day") and old.get("day") and new["day"] > old["day"]
    ):
        return new, old
    return None


def _facts(question: str, section: dict, index: int) -> dict | None:
    calculation = section.get("calculation")
    if (
        not calculation
        or (section.get("service"), section.get("status")) != ("financial", "complete")
    ):
        return None
    proofs = calculation.get("operand_proofs") or []
    if not proofs or any(not p.get("source_id") or not p.get("document_id") for p in proofs):
        return None
    unit = calculation.get("unit")
    if unit not in _DISPLAY_UNITS:
        return None
    slots: dict[str, str] = {}
    required: list[str] = []

    def slot(name: str, text: str, *, needed: bool = True) -> None:
        key = f"{name}{index}"
        slots[key] = text
        if needed:
            required.append(key)

    formula = calculation.get("formula")
    if formula in FINANCIAL_MULTI_POINT_FORMULAS:
        # These results already include every requested derived value. The
        # single-result editor would discard the remaining ratios or components.
        return None
    steps = calculation.get("steps") or []
    final_step = next((step for step in steps if step["id"] == calculation.get("result")), {})
    operation = final_step.get("op") or formula
    pair = _period_result_pair(final_step, steps)
    value = calculation.get("value")
    fallback = None
    per_hundred = bool(re.search(r"\b(?:100|một trăm)\s+đồng\b", question, re.IGNORECASE))
    if value is not None:
        signed = bool(re.search(r"\bcó dấu\b", question, re.IGNORECASE))
        result = _shown(value, unit, signed=signed)
        if not signed and (
            operation in {"percent_change", "cagr"} or unit == "percentage_point" or pair
        ):
            result = _movement(value, unit)
        if (
            not signed and operation == "subtract" and len(proofs) == 2
            and metric_names(proofs[0].get("label", "")) & metric_names(proofs[1].get("label", ""))
            and (proofs[0].get("day") or "") > (proofs[1].get("day") or "")
            and re.search(r"\b(?:tăng|giảm|thay đổi|biến động)\b", question, re.I)
        ):
            result = _movement(value, unit)
            fallback = f"So với kỳ trước, chỉ tiêu này {result}."
        if unit == "percent" and per_hundred:
            result = f"{_shown(value, unit).removesuffix('%')} đồng"
            slot("base", "100 đồng")
        source_ids = {p["source_id"] for p in proofs}
        if len(source_ids) == 2 and operation == "subtract" and re.search(
            r"(?:cao hơn|lớn hơn|nhiều hơn|khoản nào lớn|số nào lớn)", question, re.IGNORECASE,
        ) and proofs[0].get("label") != proofs[1].get("label") and not signed:
            delta = Decimal(value)
            if delta:
                high, low = (proofs[0], proofs[1]) if delta > 0 else (proofs[1], proofs[0])
                slot("relation", f"{high['label']} cao hơn {low['label']}")
                result = _shown(delta.copy_abs(), unit)
            else:
                result = "hai khoản bằng nhau"
        slot("result", result)
    if "changes" in calculation:
        labels = [p.get("label", "Chỉ tiêu") for p in proofs[::2]]
        for order, change in enumerate(calculation["changes"], 1):
            slot(f"change_{order}_", f"{labels[order - 1]} {_movement(change, unit)}")
        winner = calculation.get("larger_metric")
        conclusion = (
            "hai khoản biến động bằng nhau về số tiền" if winner is None
            else f"{labels[winner]} biến động nhiều hơn về số tiền"
        )
        slot("conclusion", conclusion)
    for key, name in (
        ("quarter_percent", "quarter"), ("ytd_percent", "ytd"),
        ("prior_percent", "prior"), ("current_percent", "current"),
    ):
        if key in calculation:
            slot(name, _shown(calculation[key], "percent"))
    if change := calculation.get("absolute_change"):
        slot("amount", _shown(change["value"], change["unit"], signed=True))
    if attribution := calculation.get("profit_attribution"):
        for field in ("parent", "noncontrolling", "standalone"):
            if attribution.get(field) is not None:
                slot(field, _shown(attribution[field], unit))
    if pair and value is not None:
        displays = []
        show_millions = operation == "percent_change" and all(
            proof.get("unit") == "million_vnd" for proof in proofs
        )
        for name, step in zip(("current", "prior"), pair, strict=True):
            amount, step_unit = step["value"], step["unit"]
            if show_millions and step_unit == "vnd":
                amount, step_unit = Decimal(amount).scaleb(-6), "million_vnd"
            display = _shown(amount, step_unit)
            displays.append(display)
            rendered = (
                f"{display.removesuffix('%')} đồng"
                if per_hundred and step["unit"] == "percent" else display
            )
            slot(name, rendered)
            day = display_iso_day(step["day"])
            start = step.get("period_start")
            slot(
                f"{name}_period", f"{display_iso_day(start)}–{day}" if start else day, needed=False,
            )
        if per_hundred and unit == "percentage_point":
            slot("base", "100 đồng")
        fallback = f"Kỳ đang xét là {displays[0]}, kỳ so sánh là {displays[1]}."
        fallback += f" Chênh lệch là {result}." if signed else f" So với kỳ trước, kết quả {result}."
    if operation == "percent_change" and len(proofs) == 2 and re.search(
        r"\b(?:số (?:liệu )?gốc|giá trị (?:của )?từng kỳ)\b", question, re.IGNORECASE,
    ):
        current, prior = proofs
        if (current.get("day") and prior.get("day") and current["day"] > prior["day"]
                and all(proof.get("unit") in _DISPLAY_UNITS for proof in proofs)):
            for name, proof in zip(("current", "prior"), proofs, strict=True):
                slot(name, _shown(proof["value"], proof["unit"]))
            sources = " ".join(
                f"Kỳ kết thúc ngày {display_iso_day(proof['day'])} là {slots[f'{name}{index}']}."
                for name, proof in zip(("current", "prior"), proofs, strict=True)
            )
            fallback = f"{section['answer']}\n\n{sources}"
    comparison = calculation.get("comparison") or {}
    if comparison.get("kind") == "equals":
        relation = "bằng" if comparison["matches"] else "khác"
        slot("reference", f"{relation} {comparison['reference_metric']} "
             f"({_shown(comparison['reference_value'], unit)})")
    if not required:
        return None
    context = section.get("financial", {}).get("request_context", {})
    notice = calculation.get("period_notice") or context.get("period_notice")
    end = final_step.get("day") or (proofs[0].get("day") if notice else None)
    start = final_step.get("period_start") or (proofs[0].get("period_start") if notice else None)
    if not end and len({p.get("day") for p in proofs}) == 1:
        end = proofs[0].get("day")
        start = proofs[0].get("period_start")
    if end:
        period = display_iso_day(end)
        if start:
            period = f"{display_iso_day(start)}–{period}"
        slot("period", period, needed=False)
        if notice:
            notice = f"{notice.rstrip('.')} ({period})."
    method = calculation.get("verified_explanation")
    if calculation.get("comparison_basis") == "interest_cash_outflow_magnitude":
        direction = {"higher": "cao hơn", "lower": "thấp hơn", "equal": "bằng"}[calculation["interest_cost_direction"]]
        slot("relation", f"Chi phí lãi vay {direction} số tiền lãi thực trả")
        fallback = section["answer"].removesuffix(f" {method}") if method else section["answer"]
    if operation == "period_difference":
        by_ref = {proof.get("input_id"): proof for proof in proofs}
        whole, tail = (by_ref[identifier] for identifier in final_step["args"])
        method = (
            f"Lấy số lũy kế từ {display_iso_day(whole['period_start'])} "
            f"đến {display_iso_day(whole['day'])} trừ số của giai đoạn "
            f"{display_iso_day(tail['period_start'])}–{display_iso_day(tail['day'])}."
        )
    if operation == "percent_of_total" and final_step:
        numerator, denominator = final_step["args"]
        average = next((step for step in steps if step["id"] == denominator), {})
        by_ref = {proof.get("input_id"): proof for proof in proofs}
        averaged = average.get("args", [])
        if (
            average.get("op") == "mean" and len(averaged) == 2 and numerator in by_ref
            and by_ref[numerator].get("period_start")
            and all(ref in by_ref and not by_ref[ref].get("period_start") for ref in averaged)
            and by_ref[averaged[0]].get("day") != by_ref[averaged[1]].get("day")
        ):
            profit = by_ref[numerator]["label"].lower()
            balance = by_ref[averaged[0]]["label"].lower()
            method = f"Lấy {profit} trong kỳ chia cho {balance} bình quân đầu và cuối kỳ."
        gross = next((step for step in steps if step["id"] == numerator), {})
        if (
            gross.get("op") == "subtract" and gross["args"][0] == denominator
            and all(ref in by_ref and by_ref[ref].get("unit") in _DISPLAY_UNITS for ref in gross["args"])
            and re.search(r"\bbiên (?:lợi nhuận|lãi) gộp\b", question, re.IGNORECASE)
            and re.search(r"(?:lần lượt bao nhiêu|(?:hai|cả hai) số gốc)", question, re.IGNORECASE)
        ):
            sales, cost = (by_ref[ref] for ref in gross["args"])
            sales_value = _shown(sales["value"], sales["unit"])
            cost_value = _shown(cost["value"], cost["unit"])
            method = f"Doanh thu thuần {sales_value}, giá vốn {cost_value}."
            fallback = f"Biên lợi nhuận gộp là {result}."
    fields = ("source_id", "document_id", "ticker", "scope", "label", "unit")
    return {
        "operation": operation,
        "source_cells": [
            {key: cell[key] for key in fields if key in cell} for cell in proofs
        ],
        "step_operations": [step["op"] for step in steps],
        "method_is_displayed": bool(method),
        "required": required,
        "slots": slots,
        "period_notice": notice,
        "verified_method": method,
        "verified_fallback": fallback,
    }


def _render(raw: str, slots: dict[str, str], required: list[str], *, verified_method: bool) -> str:
    response = json.loads(raw)
    if not isinstance(response, dict) or set(response) != {"answer"}:
        raise ValueError("invalid financial summary")
    answer = response["answer"]
    if not isinstance(answer, str) or not 8 <= len(answer.strip()) <= 650:
        raise ValueError("invalid financial summary length")
    if verified_method and (claim := _METHOD_CLAIM.search(answer)):
        # Retain a complete AI conclusion and let the proven steps supply its method.
        answer = answer[:claim.start()].rstrip(" ,;")
        if not answer.endswith((".", "?", "!")):
            answer += "."
    markers = _MARKER.findall(answer)
    visible = _MARKER.sub("", answer)
    if (
        any(key not in slots for key in markers) or len(set(markers)) != len(markers)
        or not set(required).issubset(markers)
        or re.search(r"[\d%{}<>\[\]`]|https?://", visible, re.IGNORECASE)
        or _UNSUPPORTED.search(visible)
    ):
        raise ValueError("financial summary changed or omitted verified results")
    redundant = []
    for match in _MARKER.finditer(answer):
        shown = slots[match[1]].casefold()
        before = answer[max(0, match.start() - 22):match.start()].casefold()
        if shown.startswith(("tăng ", "giảm ", "giữ nguyên")) or match[1].startswith("relation"):
            prefix = re.search(
                r"\b(?:(?:không|chưa)\s+)?(?:tăng|giảm|cao hơn|thấp hơn)\s*$", before,
            )
            if prefix and shown.startswith(prefix[0].rstrip() + " "):
                redundant.append((match.start() - len(prefix[0]), match.start()))
            elif prefix or re.search(r"\b(?:không|chưa)\s*$", before):
                raise ValueError("financial summary changed the direction")
    for start, end in reversed(redundant):
        answer = answer[:start] + answer[end:]
    return _MARKER.sub(lambda match: slots[match[1]], answer.strip())


async def compose_financial_calculations(
    question, sections, gateway, *, user_id, deadline, settings,
):
    """Attempt one Gemini synthesis for all verified calculations in the turn."""
    started = monotonic()
    facts = []
    task_ids = []
    originals = []
    for section in sections:
        try:
            available = _facts(question, section, len(facts) + 1)
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, IndexError):
            continue
        if available:
            facts.append(available)
            task_ids.append(section["task_id"])
            originals.append(available["verified_fallback"] or section["answer"])
    if not facts:
        return None, set()
    slots = {key: text for fact in facts for key, text in fact["slots"].items()}
    required = [key for fact in facts for key in fact["required"]]
    methods = list(dict.fromkeys(
        fact["verified_method"] for fact in facts if fact["verified_method"]
    ))
    mode = "fallback"
    try:
        remaining = min(5.0, deadline - monotonic())
        if remaining <= 0.2:
            raise TimeoutError
        report_progress("financial", "running", "AI đang diễn giải kết quả đã đối chiếu")
        payload = {"question": question[:2200], "calculations": [
            {key: value for key, value in fact.items()
             if key not in {"period_notice", "verified_method", "verified_fallback"}}
            for fact in facts
        ]}
        prompt = _PROMPT + "\n" + json.dumps(payload, ensure_ascii=False, default=str)
        async with asyncio.timeout(remaining):
            gateway._allow(user_id, calls=1)
            raw = await gateway._generate(
                prompt, response_schema=_SCHEMA, max_output_tokens=768, financial_settings=settings,
            )
        answer = _render(raw, slots, required, verified_method=bool(methods))
        notices = list(dict.fromkeys(
            fact["period_notice"] for fact in facts if fact["period_notice"]
        ))
        if notices:
            answer += "\n\n" + " ".join(notices)
        mode = "ai"
    except Exception as error:
        # A failed composition never changes the verdict on the verified calculation.
        # Retain the existing answer, including any result that has no display slot.
        logger.warning(
            "Financial summary fallback: %s%s", type(error).__name__,
            f": {error}" if type(error) is ValueError else "",
        )
        answer = "\n\n".join(originals)
    if methods:
        answer += "\n\n" + " ".join(methods)
    summary = {
        "answer": answer, "mode": mode, "elapsed_ms": round(1000 * (monotonic() - started)),
        "task_ids": task_ids,
    }
    return summary, set(task_ids)
