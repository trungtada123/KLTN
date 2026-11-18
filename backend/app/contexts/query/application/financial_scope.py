"""Require a user choice when two scopes share the requested reporting date."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date

from app.contexts.query.application.query_plan import Clarification, QueryPlan, QueryTask
from app.integrations.financial_report_selection import (
    FOLLOWUP,
    filter_requested_report_editions,
    fold,
    has_requested_scope,
)

_SCOPES = {"separate": "Báo cáo riêng", "consolidated": "Báo cáo hợp nhất"}
_GROUP_SCOPE = re.compile(
    r"\b(?:tinh|gop|gom|bao gom|cong) (?:luon )?(?:ca )?"
    r"(?:(?:cong ty me va )?(?:cac )?(?:cong ty|don vi) con|ca nhom|toan tap doan)\b"
)
_EXCLUDE_SUBSIDIARIES = re.compile(
    r"\b(?:khong (?:tinh|gop|gom|bao gom|cong)|loai tru|tru) (?:ca )?"
    r"(?:cac )?(?:cong ty|don vi) con\b"
)
_COMPONENT = (
    r"(?:cac\s+)?(?:chi nhanh|van phong(?: cong ty)?|hoi so(?: chinh)?|tru so(?: chinh)?|"
    r"don vi(?: thanh vien| truc thuoc| phu thuoc)|trung tam(?: dao tao)?|"
    r"phong giao dich|cua hang|nha may)"
)
_COMPONENT_LABELS = {
    "van phong": "Văn phòng Công ty",
    "tru so": "trụ sở",
    "hoi so": "hội sở",
    "chi nhanh": "chi nhánh",
    "trung tam": "trung tâm",
}
_ONLY_COMPONENT = re.compile(
    rf"\b(?:chi(?: rieng)? |rieng )(?:"
    r"(?:muon )?(?:(?:xem|lay|tinh|doc|tra|giu|kiem)\s+)?"
    r"(?:(?:phan |phan so lieu |so |so lieu |du lieu |ket qua )"
    r"(?:(?:cua|tai|o|tu) )?|(?:cua|tai|o|tu) )?"
    rf")(?P<component>{_COMPONENT})\b"
)
_EXCLUDE_COMPONENT = re.compile(
    r"\b(?:khong (?:tinh|gop|gom|bao gom|cong)|bo(?: qua)?|loai tru|loai|tru)"
    r"\s+(?:(?:het|ca|toan bo|phan|so lieu|ket qua|cua)\s+){0,3}"
    rf"{_COMPONENT}\b"
)


def unproven_financial_component_scope(task: QueryTask, question: str, context: Mapping) -> str | None:
    """Protect a numeric request for subunit figures from a whole-report substitution."""
    if task.service != "financial" or task.operation not in {
        "lookup", "calculate", "compare", "reported_comparison", "aggregate", "return", "indicator",
    }:
        return None
    wording = " ".join(fold(question).split())
    only = _ONLY_COMPONENT.search(wording)
    if not (only or _EXCLUDE_COMPONENT.search(wording)):
        return None
    component = only["component"] if only else ""
    label = next((label for phrase, label in _COMPONENT_LABELS.items() if component.startswith(phrase)), None)
    subject = f"riêng {label}" if label else "riêng phần bạn yêu cầu"
    identity = task.constraints.document_id or (context.get("selected_report") or {}).get("document_id")
    edition = next((doc for doc in context.get("documents", ()) if doc.get("id") == identity), {})
    if edition.get("scope") == "combined" or task.constraints.scope == "combined":
        return (
            f"Chưa xác minh được số liệu cho {subject}. Bản tổng hợp gộp số của nhiều đơn vị. "
            "Cần bảng số liệu tách theo đơn vị để tính phần này."
        )
    return (
        f"Chưa xác minh được số liệu cho {subject}. "
        "Cần bảng số liệu tách theo đơn vị để tính phần này."
    )


def bind_component_scope_followup(question: str, context: Mapping) -> QueryPlan | None:
    """Keep an explicit subunit-only follow-up tied to its last verified report."""
    words = fold(question)
    if not (_ONLY_COMPONENT.search(words) or _EXCLUDE_COMPONENT.search(words)):
        return None
    if not (
        re.match(r"^(?:con|vay|the)\b", words)
        or re.search(r"\b(?:muc|khoan|so|ty le|ket qua) (?:\w+ ){0,2}(?:do|ay)\b", words)
    ):
        return None
    history = context.get("history") or []
    if not history or not isinstance(history[-1], Mapping):
        return None
    cited = history[-1].get("financial_report_id")
    document = next((doc for doc in context.get("documents", []) if doc.get("id") == cited), None)
    if not document or document.get("scope") != "combined" or not (ticker := document.get("ticker")):
        return None
    for issuer in context.get("entities", []):
        if issuer.get("ticker") == ticker:
            continue
        aliases = [issuer.get("ticker"), issuer.get("name")]
        if any(alias and re.search(rf"\b{re.escape(fold(alias))}\b", words) for alias in aliases):
            return None
    task = QueryTask(
        task_id="financial_component_scope", service="financial", operation="lookup",
        interpreted_question=question,
        entities=[{"mention": ticker, "ticker": ticker, "entity_id": ticker, "provenance": "confirmed_turn"}],
        constraints={"document_id": cited, "scope": "combined"},
    )
    return QueryPlan(action="execute", original_question=question, tasks=[task])


def _requested_scope(question: str) -> str | None:
    words = fold(question)
    if _EXCLUDE_SUBSIDIARIES.search(words):
        return "separate"
    if _GROUP_SCOPE.search(words):
        return "consolidated"
    return next(
        (scope for scope in (*_SCOPES, "combined") if has_requested_scope(question, scope=scope)),
        None,
    )


def bind_missing_annual_report_operands(question: str, context: Mapping) -> QueryPlan | None:
    """Answer explicit requests for absent annual filings from the verified catalog."""
    words = fold(question)
    years = sorted(set(re.findall(r"\b20\d{2}\b", words)))
    scope = _requested_scope(question)
    if (
        len(years) != 2 or scope not in _SCOPES
        or not re.search(r"\b(?:cong|tong)\b.*\bca nam\b", words)
        or not re.search(r"\b(?:hai|2) (?:bctc|bao cao tai chinh) nam\b", words)
        or re.search(r"\b(?:dong cua|thi truong|tin tuc|bieu do)\b", words)
    ):
        return None
    entities = [
        entity for entity in context.get("entities", [])
        if entity.get("ticker") and "financial" in entity.get("services", [])
        and any(re.search(rf"\b{re.escape(fold(name))}\b", words) for name in (
            entity["ticker"], *entity.get("aliases", []),
        ) if isinstance(name, str) and name)
    ]
    if len(entities) != 1:
        return None
    issuer = entities[0]
    ticker = issuer["ticker"]
    catalog = [
        {**doc, "period": doc.get("title")}
        for doc in context.get("documents", []) if doc.get("ticker") == ticker
    ]
    editions = [f"{_SCOPES[scope]} năm {year}" for year in years]
    if not catalog or any(filter_requested_report_editions(catalog, edition) != [] for edition in editions):
        return None
    tasks = [QueryTask(
        task_id=f"require_annual_{year}", service="financial", operation="lookup",
        interpreted_question=edition,
        entities=[{"mention": ticker, "ticker": ticker, "entity_id": str(issuer.get("id", ticker)),
                   "provenance": "explicit_user"}],
        time_scope={"kind": "date_range", "start": f"{year}-01-01", "end": f"{year}-12-31"},
        constraints={"scope": scope},
    ) for year, edition in zip(years, editions, strict=True)]
    return QueryPlan(original_question=question, action="execute", tasks=tasks)


def _prior_scope(question, context, ticker) -> str | None:
    words = fold(question).strip()
    history = context.get("history") or []
    if not history or not (
        FOLLOWUP.fullmatch(words) or re.match(r"^(?:con|vay|the)\b", words)
    ):
        return None
    previous = history[-1]
    if not isinstance(previous, Mapping):
        return None
    cited = previous.get("financial_report_id")
    docs = {doc["id"]: doc for doc in context.get("documents", []) if doc.get("id")}
    if not cited or docs.get(cited, {}).get("ticker") != ticker:
        return None
    selected = previous.get("selected_financial_report_id")
    if selected == cited:
        return docs[cited].get("scope")
    return _requested_scope(previous.get("question") or "")


def _edition_end(document: Mapping) -> str | None:
    return (document.get("report_period") or {}).get("end") or document.get("edition_end")


def require_financial_scope_choice(plan: QueryPlan, context: dict) -> QueryPlan:
    """Review one scalar financial lookup before its proposed edition is read."""
    if plan.action != "execute" or context.get("selected_report") or len(plan.tasks) != 1:
        return plan
    task = plan.tasks[0]
    if (
        task.service != "financial" or task.operation != "lookup"
        or len(task.metrics) != 1 or len(task.entities) != 1 or not task.entities[0].ticker
        or task.aggregation != "none" or task.parameters.formula or task.depends_on
        or task.time_scope.intervals
    ):
        return plan
    ticker = task.entities[0].ticker
    documents = [doc for doc in context.get("documents", []) if doc.get("ticker") == ticker]
    target = task.time_scope.date or task.time_scope.end
    end = target.isoformat() if target else None
    if end is None and task.time_scope.kind == "latest_available":
        boundary = (context.get("as_of") or context.get("calendar_anchor") or "")[:10]
        end = max((day for doc in documents if (day := _edition_end(doc))
                   and (not boundary or day <= boundary)), default=None)
    if not end:
        return plan
    alternatives = [doc for doc in documents if _edition_end(doc) == end]
    if not _SCOPES.keys() <= {doc.get("scope") for doc in alternatives}:
        return plan

    question = plan.original_question
    scope = _requested_scope(question) or _prior_scope(question, context, ticker)
    if scope and scope not in _SCOPES:
        return plan
    matching = [doc for doc in alternatives if scope and doc["scope"] == scope]
    if scope and task.constraints.scope == scope and (
        not task.constraints.document_id or task.constraints.document_id in {doc["id"] for doc in matching}
    ):
        return plan

    provenance = [entry for entry in task.field_provenance
                  if entry.field not in {"constraints", "constraints.scope", "constraints.document_id"}]
    bound = task.model_copy(update={
        "interpreted_question": question[:2000],
        "financial_search_query": None,
        "constraints": task.constraints.model_copy(update={
            "scope": scope or "unspecified",
            "document_id": matching[0]["id"] if len(matching) == 1 else None,
        }),
        "missing_fields": [] if scope else ["scope"],
        "field_provenance": provenance,
    })
    if scope:
        return plan.model_copy(update={"tasks": [bound]})
    prompt = f"Có hai loại báo cáo {ticker} kết thúc ngày {date.fromisoformat(end):%d/%m/%Y}. Bạn muốn xem bản nào?"
    clarification = Clarification(
        fields=["scope"], question=prompt, task_ids=[task.task_id],
        options=[{"label": label, "value": value} for value, label in _SCOPES.items()],
    )
    return plan.model_copy(update={"action": "clarify", "tasks": [bound], "clarification": clarification})
