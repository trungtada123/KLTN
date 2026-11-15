"""Continue one unambiguous News topic in the current conversation."""

from collections.abc import Mapping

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


def previous_read_plan(question: str, context: Mapping) -> QueryPlan | None:
    """Bind a bare follow-up only to the immediately preceding single News task."""
    history = context.get("history") or []
    if fold_text(question) not in _PREVIOUS_READ_QUESTIONS or not history:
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
