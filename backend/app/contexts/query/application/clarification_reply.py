"""Apply an AI-classified reply to unresolved slots of an owned stored plan.

No user-prose classification, source fact, permission or answer is inferred.
Confirmed slots cannot disappear because the reply proposal omitted them.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy

from app.contexts.query.application.query_plan import QueryPlan
from pydantic import ValidationError


def pending_clarification(context: Mapping) -> QueryPlan | None:
    history = context.get("history") or []
    for turn in reversed(history):
        if not isinstance(turn, Mapping):
            break
        stored = turn.get("plan")
        if stored is None and turn.get("planner_failed") is True:
            continue
        try:
            plan = stored if isinstance(stored, QueryPlan) else QueryPlan.model_validate(stored)
        except (ValidationError, TypeError):
            break
        return plan if plan.action == "clarify" and plan.clarification else None
    return None


def _replacement(field: str, old: dict, proposed: dict) -> tuple[str, object] | None:
    if field in {"entity", "company", "ticker", "entities"}:
        values = proposed.get("entities")
        return ("entities", values) if values else None
    if field in {"metric", "metrics", "indicator", "profit_type", "report_metric"}:
        values = proposed.get("metrics")
        return ("metrics", values) if values and values != ["profit_unspecified"] else None
    if field == "indicator_period" or (
        field == "period"
        and old["service"] == "market"
        and old["operation"] == "indicator"
        and old["parameters"]["period"] is None
    ):
        value = proposed["parameters"].get("period")
        return ("parameters.period", value) if value is not None else None
    if field in {"date", "period", "time_scope", "time_window", "window"}:
        value = proposed.get("time_scope") or {}
        return (
            ("time_scope", value)
            if value.get("kind") not in {None, "unspecified", "relative"}
            else None
        )
    if field in {"scope", "table", "column", "row_code", "unit", "document_id"}:
        value = proposed["constraints"].get(field)
        return ("constraints." + field, value) if value not in {None, "", "unspecified"} else None
    if field in {"operation", "aggregation", "quote_kind"}:
        value = proposed.get(field)
        return (field, value) if value not in {None, "unspecified"} else None
    return None


def merge_clarification_reply(
    pending: QueryPlan, proposal: QueryPlan | Mapping, question: str
) -> QueryPlan:
    if pending.action != "clarify" or not pending.clarification:
        raise ValueError("A clarification reply requires a stored pending plan")
    data = deepcopy(pending.model_dump(mode="json"))
    raw = proposal.model_dump(mode="json") if isinstance(proposal, QueryPlan) else proposal
    supplied = raw.get("tasks", [])
    if not isinstance(supplied, list) or len(supplied) > 4:
        raise ValueError("Clarification updates need a bounded task list")
    if any(
        not isinstance(task, Mapping) or not task.get("task_id") or not task.get("service")
        for task in supplied
    ):
        raise ValueError("Clarification update identity is missing")
    proposed = {task["task_id"]: task for task in supplied}
    if len(proposed) != len(supplied):
        raise ValueError("Clarification update has duplicate task IDs")
    ids = {task.task_id for task in pending.tasks}
    if set(proposed) - ids:
        raise ValueError("A clarification reply cannot create unrelated tasks")
    targets = set(pending.clarification.task_ids) or {
        task.task_id for task in pending.tasks if task.missing_fields
    }
    for task in data["tasks"]:
        if task["task_id"] not in targets or task["task_id"] not in proposed:
            continue
        # Validate the merged result; discarded fields cannot erase a confirmed
        # request or reject an otherwise valid missing-slot update.
        update = {**deepcopy(task), **deepcopy(proposed[task["task_id"]])}
        update["missing_fields"] = proposed[task["task_id"]].get("missing_fields", [])
        for part in ("constraints", "parameters"):
            if not isinstance(update.get(part), Mapping):
                raise ValueError("Clarification update has malformed nested slots")
            update[part] = {**task[part], **update[part]}
        if update["service"] != task["service"]:
            raise ValueError("A clarification reply cannot silently switch service")
        if task["service"] == "market" and task["operation"] == "query":
            # Preserve the actual request and actual reply. Query SQL does not
            # require an entity/metric/time DSL slot to accept a clarification.
            # A proposed rewrite must not replace previously confirmed prose.
            clarified = task["interpreted_question"] + "\nNgười dùng bổ sung: " + question
            if len(clarified) > 8000:
                raise ValueError("Clarified Market question exceeds its size budget")
            task["interpreted_question"] = clarified
            task["missing_fields"] = update["missing_fields"]
            continue
        unresolved, changed = [], []
        for field in task["missing_fields"]:
            replacement = _replacement(field, task, update)
            if replacement is None or field in update["missing_fields"]:
                unresolved.append(field)
                continue
            name, value = replacement
            if "." in name:
                parent, key = name.split(".", 1)
                task[parent][key] = deepcopy(value)
            else:
                task[name] = deepcopy(value)
            changed.append(name)
        # The user may supply more than the field we asked for. An unknown
        # slot may then be filled, with literal current-reply provenance;
        # a nonempty confirmed slot still cannot be overwritten by the AI.
        explicit = {
            item["field"]
            for item in update["field_provenance"]
            if item["source"] == "explicit_user"
            and item.get("evidence")
            and item["evidence"].strip().casefold() in question.casefold()
        }
        # A grouped attribution may describe one semantic selector. It must
        # not grant authority to every empty field in the proposed object.
        # Document identity and row codes always need exact leaf provenance;
        # an authorized document may be bound from the catalog later.
        grouped_candidates = [
            key
            for key in ("scope", "table", "column", "unit")
            if task["constraints"].get(key) in {None, "", "unspecified"}
            and update["constraints"].get(key) not in {None, "", "unspecified"}
        ]
        grouped_leaf = (
            "constraints." + grouped_candidates[0]
            if "constraints" in explicit and len(grouped_candidates) == 1
            else None
        )
        unknown_time = task["time_scope"]["kind"] == "unspecified" or (
            task["service"] == "financial" and task["time_scope"]["kind"] == "latest_available"
        )
        extra = {}
        if unknown_time and "time_scope" in explicit:
            value = update["time_scope"]
            if value["kind"] not in {"unspecified", "relative", "latest_available"}:
                extra["time_scope"] = value
        for key in ("scope", "table", "column", "row_code", "unit", "document_id"):
            name = "constraints." + key
            old, value = task["constraints"].get(key), update["constraints"].get(key)
            if (
                (name in explicit or name == grouped_leaf)
                and old in {None, "", "unspecified"}
                and value not in {None, "", "unspecified"}
            ):
                extra[name] = value
        if "parameters.period" in explicit and task["parameters"]["period"] is None:
            value = update["parameters"]["period"]
            if value is not None:
                extra["parameters.period"] = value
        for name, value in extra.items():
            if name in changed:
                continue
            if "." in name:
                parent, key = name.split(".", 1)
                task[parent][key] = deepcopy(value)
            else:
                task[name] = deepcopy(value)
            changed.append(name)
        task["missing_fields"] = unresolved
        if changed:
            if task["service"] == "financial" and update.get("financial_search_query"):
                task["financial_search_query"] = update.get("financial_search_query")
            task["interpreted_question"] = (
                task["interpreted_question"] + "\nNgười dùng bổ sung: " + question
            )[:2000]
            task["field_provenance"] = [
                item for item in task["field_provenance"] if item["field"] not in changed
            ]
            task["field_provenance"].extend(
                {"field": name, "source": "confirmed_turn", "evidence": question[:400]}
                for name in changed
            )
    outstanding = list(
        dict.fromkeys(field for task in data["tasks"] for field in task["missing_fields"])
    )
    data["original_question"] = question
    data["request_relation"] = "clarification_reply"
    if not outstanding:
        data["action"], data["clarification"] = "execute", None
    else:
        wanted = raw.get("clarification")
        same = isinstance(wanted, Mapping) and set(wanted.get("fields", [])) == set(outstanding)
        data["action"] = "clarify"
        data["clarification"] = {
            "fields": outstanding,
            "task_ids": [task["task_id"] for task in data["tasks"] if task["missing_fields"]],
            "question": wanted["question"]
            if same
            else "Bạn vui lòng làm rõ: " + ", ".join(outstanding),
            "options": wanted.get("options", []) if same else [],
        }
    return QueryPlan.model_validate(data)
