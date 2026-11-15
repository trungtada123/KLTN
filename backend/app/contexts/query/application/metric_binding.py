"""Bind explicit metric vocabulary without supplying a missing user choice.

Only server-provided catalog aliases are vocabulary. A candidate must be
requested in both the original utterance and this task's interpretation;
catalog availability alone never selects a metric, issuer, document or period.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from app.contexts.query.application.query_plan import QueryPlan, QueryTask


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold().replace("đ", "d"))
    return " ".join(
        re.findall(r"\w+", "".join(char for char in decomposed if not unicodedata.combining(char)))
    )


def _contains(text: str, alias: str) -> bool:
    needle = _fold(alias)
    return bool(needle and re.search(r"(?<!\w)" + re.escape(needle) + r"(?!\w)", _fold(text)))


def _strings(value: Any) -> list[str]:
    return (
        [item for item in value if isinstance(item, str) and item.strip()]
        if isinstance(value, (list, tuple, set, frozenset))
        else []
    )


def _has_exclusion(text: str) -> bool:
    # Decline repair for an exclusion anywhere in either request phrase. This
    # deliberately favors preserving a clarification over reversing a negation.
    if re.search(r"(?<!\w)đừng(?!\w)", unicodedata.normalize("NFC", text.casefold())):
        return True
    return any(
        _contains(text, phrase)
        for phrase in (
            "khong",
            "chang",
            "chua",
            "ngoai tru",
            "loai tru",
            "tru",
            "bo qua",
            "dung lay",
            "dung chon",
            "dung tra",
            "not",
            "no",
            "never",
            "except",
            "exclude",
            "excluding",
            "without",
            "omit",
            "ignore",
        )
    )


def _group_matches(task: QueryTask, group: Mapping[str, Any]) -> bool:
    if group.get("service") != task.service:
        return False
    if group.get("operations") is not None and task.operation not in _strings(group["operations"]):
        return False
    entity_ids = set(_strings(group.get("entity_ids")))
    if isinstance(group.get("entity_id"), str) and group["entity_id"]:
        entity_ids.add(group["entity_id"])
    if entity_ids and (
        not task.entities
        or any(
            not ({entity.entity_id, entity.ticker} - {None}) & entity_ids
            for entity in task.entities
        )
    ):
        return False
    document_ids = set(_strings(group.get("document_ids")))
    if isinstance(group.get("document_id"), str) and group["document_id"]:
        document_ids.add(group["document_id"])
    selected_document = task.constraints.document_id
    return not document_ids or bool(
        (selected_document and selected_document in document_ids)
        or (not selected_document and entity_ids)
    )


def _candidates(task: QueryTask, original: str, group: Mapping[str, Any]) -> dict[str, str]:
    generic = {_fold(alias) for alias in _strings(group.get("aliases"))}
    if task.metrics and not {_fold(metric) for metric in task.metrics} <= generic:
        return {}
    choices: dict[str, str] = {}
    for candidate in group.get("candidates", []):
        if not isinstance(candidate, Mapping):
            continue
        value = candidate.get("value")
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            continue
        aliases = [value, *_strings(candidate.get("aliases"))]
        if isinstance(candidate.get("label"), str):
            aliases.append(candidate["label"])
        for alias in aliases:
            if _contains(original, alias) and _contains(task.interpreted_question, alias):
                choices[value] = alias
                break
    return choices


def _remaining_question(fields: list[str], context: Mapping[str, Any]) -> str:
    defaults = {
        "period": "Bạn muốn xem kỳ hoặc khoảng thời gian nào?",
        "time_scope": "Bạn muốn xem kỳ hoặc khoảng thời gian nào?",
        "entity": "Bạn muốn xem dữ liệu của công ty hoặc mã cổ phiếu nào?",
        "scope": "Bạn muốn xem báo cáo riêng hay hợp nhất?",
        "unit": "Bạn muốn dùng đơn vị nào?",
        "metric": "Bạn muốn xem chỉ tiêu nào?",
        "metrics": "Bạn muốn xem chỉ tiêu nào?",
        "profit_type": "Bạn muốn xem loại lợi nhuận nào?",
        "source": "Bạn muốn sử dụng nguồn dữ liệu nào?",
        "document_id": "Bạn muốn xem báo cáo nào?",
    }
    configured = context.get("field_questions", {})
    questions = []
    for field in fields:
        question = configured.get(field) if isinstance(configured, Mapping) else None
        if not isinstance(question, str) or not question.strip():
            question = defaults.get(field, "Bạn vui lòng làm rõ thông tin còn thiếu cho yêu cầu.")
        questions.append(question.strip())
    return "\n".join(dict.fromkeys(questions))[:1000]


def bind_explicit_catalog_metrics(plan: QueryPlan, context: Mapping[str, Any]) -> QueryPlan:
    """Repair only an omitted/generic metric already explicit in both texts.

    Return an independently validated plan when binding succeeds; otherwise
    return the input unchanged. Trace effects describe vocabulary binding, not
    source availability or confirmation of a model/catalog suggestion.
    """
    if _has_exclusion(plan.original_question):
        return plan
    groups = context.get("metric_ambiguities", [])
    if not isinstance(groups, (list, tuple)):
        return plan
    data = plan.model_dump(mode="json")
    resolved: dict[str, set[str]] = {}
    resolved_option_values: dict[str, set[str]] = {}
    for source_task, target_task in zip(plan.tasks, data["tasks"], strict=True):
        if (
            source_task.operation in {"narrative", "explain", "general"}
            or source_task.constraints.exclude
            or _has_exclusion(source_task.interpreted_question)
        ):
            continue
        proposals = []
        for group in groups:
            if not isinstance(group, Mapping) or not _group_matches(source_task, group):
                continue
            group_id = group.get("group_id")
            field = group.get("field") or "metric"
            if (
                not isinstance(group_id, str)
                or not 1 <= len(group_id) <= 200
                or not isinstance(field, str)
                or not 1 <= len(field) <= 120
            ):
                continue
            for candidate in _candidates(source_task, plan.original_question, group).items():
                proposals.append((group_id, field, candidate, group))
        if not proposals or len({candidate[0] for _, _, candidate, _ in proposals}) != 1:
            continue
        traces = [
            {
                "kind": "catalog_metric_ambiguity",
                "task_id": source_task.task_id,
                "field": field,
                "catalog_group_id": group_id,
                "effect": "bind_explicit_metric",
            }
            for group_id, field, _, _ in proposals
        ]
        new_traces = []
        for trace in traces:
            if trace not in data["normalizations"] and trace not in new_traces:
                new_traces.append(trace)
        if len(data["normalizations"]) + len(new_traces) > 12:
            continue
        candidate_value, alias = proposals[0][2]
        fields = {field for _, field, _, _ in proposals}
        target_task["metrics"] = [candidate_value]
        target_task["missing_fields"] = [
            field for field in target_task["missing_fields"] if field not in fields
        ]
        resolved[source_task.task_id] = fields
        for _, field, _, group in proposals:
            resolved_option_values.setdefault(field, set()).update(
                candidate["value"]
                for candidate in group.get("candidates", [])
                if isinstance(candidate, Mapping) and isinstance(candidate.get("value"), str)
            )
        evidence = f"Explicit alias {alias!r}; catalog group {proposals[0][0]}"[:400]
        provenance = {"field": "metrics", "source": "explicit_user", "evidence": evidence}
        existing = target_task["field_provenance"]
        if any(item["field"] == "metrics" for item in existing):
            target_task["field_provenance"] = [
                provenance if item["field"] == "metrics" else item for item in existing
            ]
        elif len(existing) < 24:
            existing.append(provenance)
        data["normalizations"].extend(new_traces)
    if not resolved:
        return plan
    clarification = data.get("clarification")
    if clarification:
        outstanding = {field for task in data["tasks"] for field in task["missing_fields"]}
        repaired_fields = set().union(*resolved.values()) - outstanding
        previous_ids = set(clarification["task_ids"]) or {task.task_id for task in plan.tasks}
        # A field-only clarification has no per-field ownership structure.
        # Clear it only if every possible owner was repaired, rather than
        # borrowing the choice supplied for a different task.
        repaired_fields = {
            field
            for field in repaired_fields
            if all(
                field in resolved.get(task.task_id, set())
                or (task.missing_fields and field not in task.missing_fields)
                for task in plan.tasks
                if task.task_id in previous_ids
            )
        }
        fields = [field for field in clarification["fields"] if field not in repaired_fields]
        fields.extend(sorted(outstanding - set(fields)))
        if not fields:
            data["clarification"] = None
            data["action"] = "execute"
        else:
            if fields != clarification["fields"]:
                clarification["question"] = _remaining_question(fields, context)
            clarification["fields"] = fields
            clarification["task_ids"] = [
                task["task_id"]
                for task in data["tasks"]
                if task["task_id"] in previous_ids
                and (task["missing_fields"] or task["task_id"] not in resolved)
            ]
            obsolete_options = set().union(
                *(
                    values
                    for field, values in resolved_option_values.items()
                    if field in repaired_fields
                )
            )
            clarification["options"] = [
                option
                for option in clarification["options"]
                if option["value"] not in obsolete_options
            ]
    return QueryPlan.model_validate(data)
