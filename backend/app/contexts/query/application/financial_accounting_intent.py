"""Bind explicit source-backed accounting questions before generic planning."""

import re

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
    """Use the requested report edition for a plain interest gap or inventory policy."""
    text = " ".join(fold(question).split())
    if has_extra_financial_requirement(question) or not has_requested_scope(question) or re.search(
        r"\b(?:tin tuc|tin moi|kho tin|tren web|gia co phieu|thi truong|khong dung|dung dung)\b", text,
    ):
        return None
    interest_gap = interest_cost_gap_requested(question) and "luu chuyen tien te" in text
    inventory_policy = "thuyet minh" in text and inventory_policy_scenario(question)
    if not (interest_gap or inventory_policy):
        return None
    documents = [
        {**doc, "document_id": doc["id"], "period": doc.get("title"), "status": "ready",
         "period_end": doc.get("edition_end") or (doc.get("report_period") or {}).get("end")}
        for doc in context.get("documents", ()) if doc.get("id") and doc.get("ticker")
    ]
    identity, _, _ = select_report(documents, question, None)
    if not identity:
        return None
    selected = (context.get("selected_report") or {}).get("document_id")
    if selected and selected != identity:
        return None
    report = next(doc for doc in documents if doc["document_id"] == identity)
    scope = report.get("scope")
    dates = requested_edition_dates(report, question)
    if not scope or not dates or not has_requested_scope(question, scope=scope):
        return None
    ticker = report["ticker"]
    entities = [{"mention": ticker, "ticker": ticker, "entity_id": ticker, "provenance": "explicit_user"}]
    start, end = dates
    constraints = {"document_id": identity, "scope": scope}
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
