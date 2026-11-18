"""Bind a requested profit reconciliation across report scopes."""

import re
from collections.abc import Mapping

from app.contexts.query.application.query_plan import QueryPlan, QueryTask
from app.contexts.query.application.query_recovery import _entity, _literal_row_periods
from app.integrations.financial_report_selection import fold


def bind_reported_profit_attribution(question: str, context: Mapping) -> QueryPlan | None:
    wording = " ".join(fold(question).split())
    if (
        not re.search(r"\b(?:lai|loi nhuan)(?: hoac lo)? sau thue\b", wording)
        or not re.search(r"\bco dong (?:cua )?cong ty me\b", wording)
        or not re.search(r"\b(?:hop nhat|ca nhom|toan tap doan|co dong khong kiem soat)\b", wording)
        or not re.search(r"\b(?:vi sao|tai sao|sao|giai thich|cong lai|doi chieu)\b", wording)
        or re.search(
            r"\b(?:thi truong|tin tuc|dong cua|doanh thu|chi phi|chi nhanh|gia su)\b", wording,
        )
        or len(set(re.findall(r"\b20\d{2}\b", wording))) != 1
    ):
        return None
    entities = _entity(wording, context, "financial")
    periods, _ = _literal_row_periods(wording)
    if not entities or len(entities) != 1 or len(periods) != 1 or "start" not in periods[0]:
        return None
    separate = bool(re.search(
        r"\b(?:ban|bao cao(?: tai chinh)?|bctc) rieng(?: cua)? cong ty me\b", wording,
    ))
    selected = context.get("selected_report") or {}
    cover = selected.get("report_period") or {}
    scopes = {"consolidated", "separate"} if separate else {"consolidated"}
    if selected and (
        selected.get("metadata_status") != "verified"
        or selected.get("ticker") != entities[0]["ticker"]
        or selected.get("scope") not in scopes
        or cover.get("end") not in {None, periods[0]["end"].isoformat()}
    ):
        return None
    task = QueryTask(
        task_id="reported_profit_attribution", service="financial",
        operation="reported_attribution",
        interpreted_question=question[:2000], entities=entities, metrics=["aftertax_profit"],
        time_scope={"kind": "date_range", **periods[0]},
        constraints={
            "scope": "consolidated", "table": "income_statement",
            "document_id": (
                selected.get("document_id") if selected.get("scope") == "consolidated" else None
            ),
        },
        parameters={"comparison": "side_by_side" if separate else "none"},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])
