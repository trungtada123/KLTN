"""Continue one unambiguous News topic in the current conversation."""

import re
from collections.abc import Mapping

from app.contexts.news.application.event_scope import (
    has_only_dividend_fiscal_year,
    named_news_scope,
)
from app.contexts.news.application.planner import resolve_tickers
from app.contexts.news.application.research_intent import news_research_intent
from app.contexts.news.application.search_focus import fold_text
from app.contexts.query.application.query_plan import QueryPlan, QueryTask

_PREVIOUS_READ_QUESTIONS = {
    "so voi lan xem truoc co gi moi",
    "so voi lan doc truoc co gi moi",
    "so voi lan hoi truoc co gi moi",
    "tu lan xem truoc co gi moi",
    "ke tu lan xem truoc co gi moi",
}
_FOLLOWUP_LEAD = re.compile(r"^(?:vay|the|con)(?: thi)?\s+")
_DIVIDEND_INSTALLMENT = re.compile(r"\b(?:tam ung|dot (?:\d+|dau|cuoi|mot|hai|ba))\b")
_FORM_FOLLOWUP = "{program} trả bằng tiền mặt hay cổ phiếu, tỷ lệ cuối cùng bao nhiêu?"
_DIVIDEND_FOLLOWUPS = (
    (
        re.compile(r"(?:(?:theo )?phuong an cuoi cung |cuoi cung |chot lai )?"
                   r"(?:co dong )?(?:co (?:duoc )?(?:nhan|tra) tien mat"
                   r"(?: cho dot(?: co tuc)? do)? khong|tra bang tien mat hay co phieu)"),
        _FORM_FOLLOWUP,
    ),
    (
        re.compile(r"(?:(?:co )?nguon nao xac nhan )?(?:thuc te )?da "
                   r"(?:tra|thanh toan|chi tra)(?: tien| co tuc)? chua"),
        "Có nguồn xác nhận đã thanh toán {program} chưa?",
    ),
    (
        re.compile(r"chot (?:quyen|danh sach) (?:hom|ngay) nao"),
        "Ngày đăng ký cuối cùng để nhận {program} là ngày nào?",
    ),
    (
        re.compile(r"(?:hen tra|du kien (?:tra|chi tra|thanh toan)|lich (?:tra|thanh toan)) "
                   r"(?:hom nao|ngay nao|khi nao)"),
        "Lịch thanh toán {program} là ngày nào?",
    ),
    (
        re.compile(r"(?:co phieu )?(?:duoc )?giao dich (?:tu )?(?:hom nao|ngay nao|khi nao)"),
        "Ngày giao dịch cổ phiếu trả {program} là ngày nào?",
    ),
)


def _prior_news_plan(context: Mapping) -> QueryPlan | None:
    history = context.get("history") or []
    if not history:
        return None
    last = history[-1]
    try:
        plan = QueryPlan.model_validate(last.get("plan"))
    except (ValueError, AttributeError):
        return None
    if plan.action != "execute" or len(plan.tasks) != 1:
        return None
    [prior] = plan.tasks
    if prior.service != "news" or not prior.entities or prior.depends_on:
        return None
    return plan


def previous_read_plan(question: str, context: Mapping) -> QueryPlan | None:
    """Bind a bare follow-up only to the immediately preceding single News task."""
    if fold_text(question) not in _PREVIOUS_READ_QUESTIONS:
        return None
    plan = _prior_news_plan(context)
    if not plan:
        return None
    [prior] = plan.tasks
    payload = prior.model_dump(mode="json")
    mode = context.get("source_mode")
    if context.get("as_of") or context.get("snapshot_id"):
        mode = "snapshot"
    elif mode not in {"live", "saved", "snapshot"}:
        mode = prior.constraints.source_mode
    payload["constraints"].update(
        compare_previous=True, source_mode=mode if mode != "auto" else "live", refresh=False,
    )
    payload.update(operation="compare_previous_read", time_scope={"kind": "since_previous_read"})
    return QueryPlan(original_question=question, action="execute", tasks=[payload])


def _dividend_followup_template(question: str) -> str | None:
    folded = _FOLLOWUP_LEAD.sub("", fold_text(question))
    return next(
        (answer for pattern, answer in _DIVIDEND_FOLLOWUPS if pattern.fullmatch(folded)), None,
    )


def dividend_followup_plan(question: str, context: Mapping) -> QueryPlan | None:
    """Resolve a short dividend continuation from one explicit prior issuer and fiscal year."""
    template = _dividend_followup_template(question)
    if not template or not (plan := _prior_news_plan(context)):
        return None
    [prior] = plan.tasks
    if (
        len(prior.entities) != 1 or prior.constraints.source_mode not in {"snapshot", "saved"}
        or prior.operation not in {"latest", "verify", "evolution"}
        or prior.unverified_hints or prior.constraints.exclude
    ):
        return None
    [entity] = prior.entities
    if not entity.ticker:
        return None
    # A previous continuation stores the explicit scope in its task text.
    prior_text = (
        prior.interpreted_question if _dividend_followup_template(plan.original_question)
        else plan.original_question
    )
    scope = named_news_scope(prior_text)
    if (
        not scope or not scope.fiscal_year
        or not has_only_dividend_fiscal_year(prior_text, scope.fiscal_year)
        or resolve_tickers(prior_text, user_query=True) != [entity.ticker]
        or _DIVIDEND_INSTALLMENT.search(fold_text(prior_text))
    ):
        return None
    # A choice of form must be able to find a resolution replacing cash with stock.
    label = scope.label if template != _FORM_FOLLOWUP else f"cổ tức năm {scope.fiscal_year}"
    resolved = template.format(program=f"{label} của {entity.ticker}")
    task = QueryTask(
        task_id=prior.task_id, service="news", operation="evolution", interpreted_question=resolved,
        entities=[entity], constraints={"source_mode": prior.constraints.source_mode},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def news_topic(task: QueryTask) -> tuple[frozenset[str], str, frozenset[str], frozenset[str]]:
    """Keep a company-wide reading separate from an event-specific reading."""
    entities = frozenset(
        fold_text(entity.ticker or entity.entity_id or entity.mention) for entity in task.entities
    )
    event = fold_text(task.constraints.event or "")
    topics = frozenset(filter(None, map(fold_text, task.constraints.topics)))
    if not event and not topics and news_research_intent(task.interpreted_question).mode in {
        "evolution", "impact",
    }:
        # Older plans may have dropped the structured focus. Use their actual
        # task text to avoid treating those event reads as company-wide news.
        event = fold_text(task.interpreted_question)
    exclusions = frozenset(filter(None, map(fold_text, task.constraints.exclude)))
    return entities, event, topics, exclusions
