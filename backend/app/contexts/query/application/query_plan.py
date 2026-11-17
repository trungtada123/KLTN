"""Versioned intent contract shared by routing and domain query executors.

This is a request description, not a financial fact or a source of permission.
The original utterance and confirmed context remain authoritative.
"""

from __future__ import annotations

import re
from copy import deepcopy
from datetime import date as CalendarDate
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PLAN_VERSION = "finagent-query-plan-v1"
Service = Literal["market", "news", "financial", "general"]
Provenance = Literal["explicit_user", "confirmed_turn", "verified_catalog", "proposal"]


class PlanModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class EntityReference(PlanModel):
    mention: str = Field(min_length=1, max_length=200)
    entity_id: str | None = Field(default=None, max_length=200)
    ticker: str | None = Field(default=None, max_length=20)
    provenance: Provenance = "explicit_user"


class FieldProvenance(PlanModel):
    field: str = Field(min_length=1, max_length=120)
    source: Provenance
    evidence: str | None = Field(default=None, max_length=400)


class TimeInterval(PlanModel):
    label: str | None = Field(default=None, max_length=120)
    date: CalendarDate | None = None
    start: CalendarDate | None = None
    end: CalendarDate | None = None

    @model_validator(mode="after")
    def consistent_interval(self):
        if self.date is not None and (self.start is not None or self.end is not None):
            raise ValueError("Use an exact date or a date interval, not both")
        if (self.start is None) != (self.end is None):
            raise ValueError("A comparison interval needs both start and end")
        if self.start is not None and self.start > self.end:
            raise ValueError("Interval start is after end")
        if self.date is None and self.start is None:
            raise ValueError("A comparison interval requires dates")
        return self


class TimeScope(PlanModel):
    kind: Literal[
        "unspecified",
        "latest_available",
        "date",
        "date_range",
        "rolling",
        "relative",
        "calendar_period",
        "comparison",
        "since_previous_read",
    ] = "unspecified"
    date: CalendarDate | None = None
    start: CalendarDate | None = None
    end: CalendarDate | None = None
    count: int | None = Field(default=None, ge=1, le=10000)
    unit: (
        Literal["calendar_days", "hours", "trading_sessions", "weeks", "months", "quarters", "years"] | None
    ) = None
    expression: str | None = Field(default=None, max_length=180)
    clock_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    intervals: list[TimeInterval] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def consistent_time(self):
        if self.kind == "date" and self.date is None:
            raise ValueError("Exact-date time scope needs date")
        if self.kind == "date_range" and (self.start is None or self.end is None):
            raise ValueError("Date range needs both boundaries")
        if self.kind == "rolling":
            # A counted window may have an explicit ending date without an
            # invented calendar start. A paired interval remains a retrieval
            # envelope; the executor still selects the requested count.
            if self.start is not None and self.end is None:
                raise ValueError("Rolling time cannot contain a start without an end")
            if self.date is not None and (
                self.start is not None or self.end not in {None, self.date}
            ):
                raise ValueError("Rolling date conflicts with its interval boundaries")
        elif (self.start is None) != (self.end is None):
            raise ValueError("Time interval needs both boundaries")
        if self.start is not None and self.start > self.end:
            raise ValueError("Time start is after end")
        if self.kind == "rolling" and (self.count is None or self.unit is None):
            raise ValueError("Rolling time scope needs count and unit")
        if self.kind in {"relative", "calendar_period"} and not self.expression:
            raise ValueError("Relative/calendar scope needs its requested expression")
        if self.kind == "comparison" and len(self.intervals) < 2:
            raise ValueError("Comparison scope needs at least two intervals")
        if self.kind == "unspecified" and any(
            value is not None for value in (self.date, self.start, self.count, self.expression)
        ):
            raise ValueError("Unspecified time cannot contain an inferred period")
        return self


FINANCIAL_FACTOR_PATTERN = r"^[+-]?[0-9]{1,18}(?:\.[0-9]{1,12})?$"


class TaskParameters(PlanModel):
    period: int | None = Field(default=None, ge=1, le=10000)
    top_n: int | None = Field(default=None, ge=1, le=100)
    formula: Literal[
        "subtract", "add", "multiply", "mean", "ratio", "percent_change", "percent_of_total",
        "loss_margin",
    ] | None = None
    factor: str | None = Field(default=None, max_length=32, pattern=FINANCIAL_FACTOR_PATTERN)
    adjustment: Literal["unadjusted", "adjusted", "unspecified"] = "unspecified"
    comparison: Literal[
        "none", "difference", "percent_change", "ratio", "side_by_side", "equals",
    ] = "none"
    baseline: Literal[
        "unspecified",
        "previous_trading_session",
        "interval_start",
        "comparison_interval",
    ] = "unspecified"
    operands: list[str] = Field(default_factory=list, max_length=4)


class SourceConstraints(PlanModel):
    source_mode: Literal["auto", "live", "saved", "snapshot"] = "auto"
    refresh: bool = False
    table: str | None = Field(default=None, max_length=200)
    scope: Literal["separate", "consolidated", "combined", "unspecified"] = "unspecified"
    column: str | None = Field(default=None, max_length=200)
    row_code: str | None = Field(default=None, max_length=40)
    section_ref: str | None = Field(
        default=None, pattern=r"^(?:[IVXLCDM]{1,6}\.)?\d{1,3}(?:\.\d{1,3}){0,3}$",
    )
    unit: str | None = Field(default=None, max_length=80)
    document_id: str | None = Field(default=None, max_length=200)
    event: str | None = Field(default=None, max_length=400)
    topics: list[str] = Field(default_factory=list, max_length=12)
    compare_previous: bool = False
    exclude: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("section_ref", mode="before")
    @classmethod
    def canonical_section_reference(cls, value):
        if isinstance(value, str):
            return re.sub(r"\s*\.\s*", ".", value.strip()).upper()
        return value


class QueryTask(PlanModel):
    task_id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    service: Service
    operation: Literal[
        "quote",
        "lookup",
        "history",
        "return",
        "aggregate",
        "compare",
        "indicator",
        "fundamental",
        "latest",
        "compare_previous_read",
        "verify",
        "evolution",
        "impact",
        "calculate",
        "narrative",
        "explain",
        "general",
    ]
    interpreted_question: str = Field(min_length=1, max_length=2000)
    financial_search_query: str | None = Field(default=None, min_length=1, max_length=300)
    entities: list[EntityReference] = Field(default_factory=list, max_length=8)
    metrics: list[str] = Field(default_factory=list, max_length=12)
    aggregation: Literal["none", "mean", "sum", "min", "max", "count"] = "none"
    parameters: TaskParameters = Field(default_factory=TaskParameters)
    time_scope: TimeScope = Field(default_factory=TimeScope)
    quote_kind: Literal[
        "unspecified",
        "latest_available",
        "daily_close",
        "minute_close",
        "matched_trade",
    ] = "unspecified"
    constraints: SourceConstraints = Field(default_factory=SourceConstraints)
    unverified_hints: list[str] = Field(default_factory=list, max_length=8)
    missing_fields: list[str] = Field(default_factory=list, max_length=8)
    field_provenance: list[FieldProvenance] = Field(default_factory=list, max_length=24)
    depends_on: list[str] = Field(default_factory=list, max_length=4)

    @model_validator(mode="before")
    @classmethod
    def canonical_request_vocabulary(cls, value):
        """Normalize equivalent typed requests without interpreting user prose.

        Aggregating historical rows is one aggregate request, and a field
        explicitly bound to the daily-bar table identifies a daily quote. These
        derivations use model slots plus the public data contract; they cannot
        supply an omitted date, company, operation parameter or source fact.
        """
        if not isinstance(value, dict):
            return value
        data = deepcopy(value)
        service = data.get("service")
        search_query = data.get("financial_search_query")
        if service == "financial" and isinstance(search_query, str):
            search_query = " ".join(search_query.split())
        else:
            search_query = ""
        data["financial_search_query"] = search_query if 0 < len(search_query) <= 300 else None
        metrics = data.get("metrics") or []
        constraints = data.setdefault("constraints", {})
        if not isinstance(constraints, dict):
            return data
        if service == "market":
            if data.get("operation") == "indicator" and len(metrics) == 1:
                family = re.fullmatch(
                    r"(sma|rsi)([1-9][0-9]{0,3})", metrics[0].rsplit(".", 1)[-1].casefold()
                )
                if family:
                    parameters = data.setdefault("parameters", {})
                    period = int(family.group(2))
                    if parameters.get("period") not in {None, period}:
                        raise ValueError("Indicator label and explicit period disagree")
                    parameters["period"] = period
                    data["metrics"] = [family.group(1)]
                    # A parameterized metric name is not a physical DB column.
                    # The executor must obtain its required input bars.
                    if constraints.get("column") == metrics[0].rsplit(".", 1)[-1]:
                        constraints["column"] = None
                    if constraints.get("table") == "market_features":
                        constraints["table"] = None
            scope = data.get("time_scope") or {}
            parameters = data.get("parameters") or {}
            # A source-defined baseline does not need a guessed calendar date.
            # Providers may spell it as one undated interval alongside the
            # target. Normalize only that redundant typed representation;
            # retain real two-period comparisons and reject conflicting dates.
            intervals = scope.get("intervals") or []
            if (
                isinstance(scope, dict)
                and scope.get("kind") == "comparison"
                and parameters.get("baseline") == "previous_trading_session"
                and 1 <= len(intervals) <= 2
                and all(isinstance(interval, dict) for interval in intervals)
            ):
                targets = [
                    interval
                    for interval in intervals
                    if interval.get("date")
                    and interval.get("start") is None
                    and interval.get("end") is None
                ]
                placeholders = [
                    interval
                    for interval in intervals
                    if all(interval.get(field) is None for field in ("date", "start", "end"))
                ]
                if len(targets) == 1 and len(targets) + len(placeholders) == len(intervals):
                    target_date = targets[0]["date"]
                    if (
                        scope.get("date") not in (None, target_date)
                        or scope.get("start") is not None
                        or scope.get("end") is not None
                    ):
                        raise ValueError("Previous-session target contradicts top-level dates")
                    data["time_scope"] = {
                        **scope,
                        "kind": "date",
                        "date": target_date,
                        "intervals": [],
                    }
            if (
                data.get("operation") == "compare"
                and data.get("aggregation", "none") == "none"
                and scope.get("kind") in {"date_range", "calendar_period"}
                and len(metrics) == 1
            ):
                metric = metrics[0].rsplit(".", 1)[-1]
                if metric in {"high", "low"}:
                    data["aggregation"] = "max" if metric == "high" else "min"
            if (
                data.get("operation") in {"history", "quote"}
                and data.get("aggregation", "none") != "none"
            ):
                data["operation"] = "aggregate"
            bound_daily_close = metrics == ["price_bars.close"] or (
                metrics == ["close"] and constraints.get("table") == "price_bars"
            )
            if bound_daily_close and data.get("quote_kind", "unspecified") in {
                "unspecified",
                "latest_available",
            }:
                data["quote_kind"] = "daily_close"
        elif service == "financial":
            aliases = {"fundamental": "lookup", "verify": "narrative"}
            data["operation"] = aliases.get(data.get("operation"), data.get("operation"))
        elif service == "news":
            # Topics in a news task are article-search requirements, not SQL
            # measures. Retain every label rather than dropping it for grading.
            if metrics:
                constraints["topics"] = list(
                    dict.fromkeys([*constraints.get("topics", []), *metrics])
                )
                data["metrics"] = []
            scope = data.setdefault("time_scope", {})
            if (
                data.get("operation") == "latest"
                and isinstance(scope, dict)
                and scope.get("kind", "unspecified") == "unspecified"
            ):
                scope["kind"] = "latest_available"
            if (
                constraints.get("compare_previous")
                or data.get("operation") == "compare_previous_read"
            ):
                constraints["compare_previous"] = True
                data["operation"] = "compare_previous_read"
                scope = data.setdefault("time_scope", {})
                if isinstance(scope, dict) and scope.get("kind", "unspecified") in {
                    "unspecified",
                    "latest_available",
                }:
                    scope["kind"] = "since_previous_read"
        return data

    @model_validator(mode="after")
    def valid_task(self):
        if any(not metric.strip() or len(metric) > 200 for metric in self.metrics):
            raise ValueError("Metrics must be bounded requested labels")
        fields = [item.field for item in self.field_provenance]
        if len(fields) != len(set(fields)):
            raise ValueError("A field cannot have contradictory duplicate provenance")
        if self.service == "general" and self.operation not in {"general", "explain"}:
            raise ValueError("General conversation cannot execute a data operation")
        if self.service != "market" and self.quote_kind != "unspecified":
            raise ValueError("Only a Market task may request a quote kind")
        if self.service == "market" and len(self.metrics) > 1:
            raise ValueError("A Market task requires one metric and aggregation per result")
        if self.aggregation != "none" and self.operation not in {"aggregate", "compare"}:
            raise ValueError("An aggregation must remain aggregate or compare")
        if self.task_id in self.depends_on:
            raise ValueError("Task cannot depend on itself")
        if self.parameters.factor is not None and (
            self.service != "financial" or self.operation != "calculate"
            or self.parameters.formula != "multiply"
        ):
            raise ValueError("A scalar factor requires a financial multiplication")
        if self.parameters.comparison == "equals" and (
            self.service != "financial" or self.operation != "calculate"
            or self.parameters.formula != "subtract" or len(self.parameters.operands) != 3
        ):
            raise ValueError("Financial equality requires three ordered subtraction inputs")
        return self


class ClarificationOption(PlanModel):
    label: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=200)


class Clarification(PlanModel):
    fields: list[str] = Field(min_length=1, max_length=8)
    question: str = Field(min_length=1, max_length=1000)
    options: list[ClarificationOption] = Field(default_factory=list, max_length=3)
    task_ids: list[str] = Field(default_factory=list, max_length=4)


class PlanNormalization(PlanModel):
    kind: Literal["catalog_metric_ambiguity"]
    task_id: str = Field(min_length=1, max_length=40)
    field: str = Field(min_length=1, max_length=120)
    catalog_group_id: str = Field(min_length=1, max_length=200)
    effect: Literal["require_clarification", "bind_explicit_metric"] = "require_clarification"


class QueryPlan(PlanModel):
    version: Literal["finagent-query-plan-v1"] = PLAN_VERSION
    original_question: str = Field(min_length=1, max_length=4000)
    request_relation: Literal["new_request", "clarification_reply"] | None = None
    action: Literal["execute", "clarify", "general"]
    tasks: list[QueryTask] = Field(default_factory=list, max_length=4)
    clarification: Clarification | None = None
    normalizations: list[PlanNormalization] = Field(default_factory=list, max_length=12)

    @property
    def services(self) -> list[str]:
        return list(dict.fromkeys(task.service for task in self.tasks))

    @model_validator(mode="after")
    def executable_plan(self):
        identifiers = [task.task_id for task in self.tasks]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Task IDs must be unique")
        if self.action == "clarify" and self.clarification is None:
            raise ValueError("Clarify action needs a question and missing fields")
        if self.action != "clarify" and self.clarification is not None:
            raise ValueError("Only clarify action may contain a clarification")
        if self.action in {"execute", "general"} and not self.tasks:
            raise ValueError("Executable/general plan needs a task")
        if self.action == "general" and any(task.service != "general" for task in self.tasks):
            raise ValueError("General action cannot silently dispatch data services")
        if self.action == "execute" and any(task.missing_fields for task in self.tasks):
            raise ValueError("Missing fields must be clarified before execution")
        known = set(identifiers)
        dependencies = {task.task_id: set(task.depends_on) for task in self.tasks}
        if any(deps - known for deps in dependencies.values()):
            raise ValueError("Unknown task dependency")
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(task_id: str):
            if task_id in visiting:
                raise ValueError("Task dependency cycle")
            if task_id not in visited:
                visiting.add(task_id)
                for dependency in dependencies[task_id]:
                    visit(dependency)
                visiting.remove(task_id)
                visited.add(task_id)

        for task_id in identifiers:
            visit(task_id)
        if self.clarification and set(self.clarification.task_ids) - known:
            raise ValueError("Clarification references an unknown task")
        return self
