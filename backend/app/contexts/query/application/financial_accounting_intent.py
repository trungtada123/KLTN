"""Bind explicit source-backed accounting questions before generic planning."""

import re
from datetime import datetime

from app.contexts.query.application.financial_disclosure_aspects import inventory_policy_scenario
from app.contexts.query.application.query_plan import QueryPlan, QueryTask
from app.integrations.financial_report_selection import fold, has_requested_scope, requested_edition_dates, select_report

INTEREST_COST = "Chi phí lãi vay"
INTEREST_PAID = "Tiền lãi vay đã trả"
_EXTRA_REQUIREMENT = re.compile(
    r"\b(?:ngoai ra|ben canh do|tien the|them nua|dong thoi|kem theo|"
    r"tinh them|hoi them|kiem tra them|so sanh them|so sanh rieng .* nua|"
    r"khong can|khong muon|dung tinh|dung dung|lay .* lam moc)\b"
)
_SUM_REQUEST = re.compile(
    r"(?:theo|dùng|trong) bảng cân đối kế toán (?:riêng|hợp nhất) (?:của )?[a-z][a-z0-9]{1,9}"
    r",? tại (?:ngày )?(?P<day>\d{1,2}/\d{1,2}/20\d{2}),? "
    r"(?:cộng|tính tổng) (?P<items>.+?)(?: (?:là|được) bao nhiêu(?: đồng)?)?[?.]?"
    r"(?: (?:cho tôi xem hai số dùng để tính|ghi hai toán hạng và kết quả bằng đồng)[?.]?)?",
    re.IGNORECASE,
)
_SUM_OPERAND = (
    r"(?:(?:dòng|mã) (?P<code{n}>\d{{3}}) \((?P<after{n}>[^()?,.]{{2,180}})\)"
    r"|(?P<before{n}>[^()?,.]{{2,180}}) \((?:mã|dòng) (?P<tail{n}>\d{{3}})\))"
)
_SUM_OPERANDS = re.compile(
    _SUM_OPERAND.format(n=1) + r" (?:và|với) " + _SUM_OPERAND.format(n=2), re.IGNORECASE,
)


def _balance_sum(question: str):
    """Bind two literal labels and row codes on one explicitly dated balance sheet."""
    request = _SUM_REQUEST.fullmatch(" ".join(question.split()))
    if not request or not re.search(r"\b(?:bao nhiêu đồng|kết quả bằng đồng)\b", request[0], re.IGNORECASE):
        return None
    operands = _SUM_OPERANDS.fullmatch(request["items"])
    if operands is None:
        return None
    try:
        day = datetime.strptime(request["day"], "%d/%m/%Y").date()
    except ValueError:
        return None
    rows = [
        (operands[f"code{n}"] or operands[f"tail{n}"],
         (operands[f"before{n}"] or operands[f"after{n}"]).strip())
        for n in (1, 2)
    ]
    if rows[0][0] == rows[1][0] or any(
        len(fold(label).split()) < 2 or re.search(r"[\d+;:/]", label) for _, label in rows
    ):
        return None
    return day, rows


def has_extra_financial_requirement(question: str) -> bool:
    """Defer built-in calculations when the question adds or changes a requirement."""
    return bool(_EXTRA_REQUIREMENT.search(" ".join(fold(question).split())))


def interest_cost_gap_requested(question: str) -> bool:
    text = " ".join(fold(question).split())
    return bool(
        "chi phi lai vay" in text and "lai vay da tra" in text
        and re.search(r"\b(?:chenh(?: lech| nhau)? bao nhieu|chenh lech (?:la|giua))\b", text)
        and not re.search(r"\b(?:co dau|giu dau|so in|tru|cong|phan tram|ty le)\b", text)
    )


def bind_explicit_accounting_question(question: str, context: dict) -> QueryPlan | None:
    """Use the requested edition for explicitly bound accounting questions."""
    text = " ".join(fold(question).split())
    if has_extra_financial_requirement(question) or not has_requested_scope(question) or re.search(
        r"\b(?:tin tuc|tin moi|kho tin|tren web|gia co phieu|thi truong|khong dung|dung dung)\b", text,
    ):
        return None
    interest_gap = interest_cost_gap_requested(question) and "luu chuyen tien te" in text
    inventory_policy = "thuyet minh" in text and inventory_policy_scenario(question)
    balance_sum = _balance_sum(question)
    if not (interest_gap or inventory_policy or balance_sum):
        return None
    documents = [
        {**doc, "document_id": doc["id"], "period": doc.get("title"), "status": "ready",
         "period_end": doc.get("edition_end") or (doc.get("report_period") or {}).get("end")}
        for doc in context.get("documents", ()) if doc.get("id") and doc.get("ticker")
    ]
    identity, _, _ = select_report(
        documents, question, None, report_end=balance_sum[0] if balance_sum else None,
    )
    if not identity:
        return None
    selected = (context.get("selected_report") or {}).get("document_id")
    if selected and selected != identity:
        return None
    report = next(doc for doc in documents if doc["document_id"] == identity)
    scope = report.get("scope")
    if not scope or not has_requested_scope(question, scope=scope):
        return None
    ticker = report["ticker"]
    entities = [{"mention": ticker, "ticker": ticker, "entity_id": ticker, "provenance": "explicit_user"}]
    constraints = {"document_id": identity, "scope": scope}
    if balance_sum:
        day, rows = balance_sum
        period = {"kind": "date", "date": day}
        constraints["table"] = "statement_of_financial_position"
        inputs = [
            {"id": name, "metric": label, "row_code": code, "time_scope": period}
            for name, (code, label) in zip(("left", "right"), rows, strict=True)
        ]
        expression = {
            "inputs": inputs, "steps": [{"id": "total", "op": "add", "args": ["left", "right"]}],
            "result": "total", "result_unit": "vnd",
        }
        task = QueryTask(task_id="accounting", service="financial", operation="calculate",
                         interpreted_question=question, entities=entities, time_scope=period,
                         constraints=constraints, expression=expression)
        return QueryPlan(original_question=question, action="execute", tasks=[task])
    dates = requested_edition_dates(report, question)
    if not dates:
        return None
    start, end = dates
    period = {"kind": "date_range", "start": start, "end": end}
    fields = {"operation": "narrative", "financial_search_query": "Chính sách hàng tồn kho: giá xuất kho xăng dầu, xe bồn và dự phòng giảm giá"}
    if interest_gap:
        if (report.get("report_period") or {}).get("start") != start.isoformat():
            return None
        constraints["table"] = "cash_flow"
        fields = {"operation": "calculate", "metrics": [INTEREST_COST, INTEREST_PAID],
                  "parameters": {"formula": "subtract", "operands": [INTEREST_COST, INTEREST_PAID]}}
    task = QueryTask(task_id="accounting", service="financial", interpreted_question=question, entities=entities,
                     time_scope=period, constraints=constraints, **fields)
    return QueryPlan(original_question=question, action="execute", tasks=[task])
