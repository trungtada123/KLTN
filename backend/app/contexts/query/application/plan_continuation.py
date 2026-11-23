"""Bind an owned, stored clarification choice without another AI decision."""

from copy import deepcopy
from datetime import date

from app.contexts.query.application.query_plan import QueryPlan


class InvalidPlanChoice(ValueError):
    pass


def apply_plan_choice(plan: QueryPlan, index: int, context: dict, question: str) -> QueryPlan:
    clarification = plan.clarification
    if clarification is None or len(clarification.fields) != 1:
        raise InvalidPlanChoice("Choice requires one unambiguous stored field")
    if type(index) is not int or not 0 <= index < len(clarification.options):
        raise InvalidPlanChoice("Unknown stored choice")
    field = clarification.fields[0]
    choice = clarification.options[index]
    if question.strip() not in {choice.label, choice.value}:
        raise InvalidPlanChoice("Submitted text does not match the selected stored option")
    data = plan.model_dump(mode="json")
    targets = set(clarification.task_ids) or {
        task.task_id for task in plan.tasks if field in task.missing_fields
    }
    if not targets:
        raise InvalidPlanChoice("Choice has no missing-field owner")
    for task in data["tasks"]:
        if task["task_id"] not in targets:
            continue
        if field not in task["missing_fields"]:
            raise InvalidPlanChoice("Choice does not own this task's missing field")
        if field in {"profit_type", "revenue_type"}:
            ids = {entity["entity_id"] for entity in task["entities"]}
            matches = [
                candidate
                for group in context.get("metric_ambiguities", [])
                if group.get("field") == field
                and group.get("entity_id") in ids
                and (
                    not task["constraints"].get("document_id")
                    or group.get("document_id") == task["constraints"]["document_id"]
                )
                for candidate in group.get("candidates", [])
                if candidate.get("value") == choice.value
            ]
            if not matches:
                raise InvalidPlanChoice("Metric choice no longer exists in verified catalog")
            task["metrics"] = [choice.value]
            changed = "metrics"
        elif field in {"date", "period", "time_scope"}:
            try:
                selected = date.fromisoformat(choice.value)
            except ValueError as exc:
                raise InvalidPlanChoice("Period choice needs a verified ISO instant date") from exc
            ids = {entity["entity_id"] for entity in task["entities"]}
            documents = [
                doc
                for doc in context.get("documents", [])
                if doc.get("ticker") in ids
                and (
                    not task["constraints"].get("document_id")
                    or doc.get("id") == task["constraints"]["document_id"]
                )
            ]
            if not any(choice.value in doc.get("instant_dates", []) for doc in documents):
                raise InvalidPlanChoice("Date choice lacks registered source metadata")
            # Duration questions cannot be converted into an instant by a button.
            if task["time_scope"].get("start") or task["time_scope"].get("end"):
                raise InvalidPlanChoice("A duration choice requires explicit interval metadata")
            task["time_scope"] = {"kind": "date", "date": selected.isoformat()}
            changed = "time_scope"
        elif field == "scope" and choice.value in {"separate", "consolidated"}:
            ids = {entity["entity_id"] for entity in task["entities"]}
            if not any(
                doc.get("ticker") in ids and doc.get("scope") == choice.value
                for doc in context.get("documents", [])
            ):
                raise InvalidPlanChoice("Scope choice lacks verified report metadata")
            task["constraints"]["scope"] = choice.value
            changed = "constraints.scope"
        elif field in {"entity", "company", "ticker"}:
            matches = [
                item
                for item in context.get("entities", [])
                if choice.value in {item.get("id"), item.get("ticker")}
                and task["service"] in item.get("services", [])
            ]
            if len(matches) != 1:
                raise InvalidPlanChoice("Company choice is not a unique supported catalog entity")
            entity = matches[0]
            task["entities"] = [
                {
                    "mention": choice.label,
                    "entity_id": entity["id"],
                    "ticker": entity.get("ticker"),
                    "provenance": "confirmed_turn",
                }
            ]
            changed = "entities"
        else:
            raise InvalidPlanChoice("This field requires a free-text clarification")
        task["missing_fields"] = [item for item in task["missing_fields"] if item != field]
        task["interpreted_question"] += f"\nNgười dùng xác nhận {field}: {choice.label}."
        task["field_provenance"] = [
            item for item in task["field_provenance"] if item["field"] != changed
        ]
        task["field_provenance"].append(
            {"field": changed, "source": "confirmed_turn", "evidence": choice.label}
        )
    outstanding = sorted({item for task in data["tasks"] for item in task["missing_fields"]})
    if field in {"revenue_type", "scope"}:
        data["request_relation"] = "clarification_reply"
    else:
        data["original_question"] = question
    if outstanding:
        data["clarification"] = {
            "fields": outstanding,
            "question": "Bạn vui lòng làm rõ: " + ", ".join(outstanding),
            "options": [],
            "task_ids": [task["task_id"] for task in data["tasks"] if task["missing_fields"]],
        }
    else:
        data["action"], data["clarification"] = "execute", None
    return QueryPlan.model_validate(data)


def supported_choice_indices(plan: QueryPlan, context: dict) -> list[int]:
    if not plan.clarification:
        return []
    indices = []
    for index, option in enumerate(plan.clarification.options):
        try:
            apply_plan_choice(deepcopy(plan), index, context, option.label)
        except (InvalidPlanChoice, ValueError):
            continue
        indices.append(index)
    return indices
