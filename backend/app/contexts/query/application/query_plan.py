"""Versioned intent contract shared by routing and domain query executors.

This is a request description, not a financial fact or a source of permission.
The original utterance and confirmed context remain authoritative.
"""

from __future__ import annotations

import re
from calendar import monthrange
from copy import deepcopy
from datetime import date as CalendarDate
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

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
FINANCIAL_TWO_PERIOD_FORMULAS = {
    "compare_absolute_changes", "percent_of_total_change", "magnitude_share_change",
}
FINANCIAL_MULTI_POINT_FORMULAS = {
    "combined_asset_share": 3,
    "growth_and_margin": 2,
    "deposit_loan_ratio": 2,
    "liquidity_and_working_capital": 2,
    "reconcile_component_changes": 3,
    "change_contribution": 2,
}


def _ordered_growth_windows(intervals: list[TimeInterval]) -> bool:
    """Require separate quarter and YTD spans with their exact prior-year periods."""
    if len(intervals) != 4 or any(span.start is None or span.end is None for span in intervals):
        return False
    quarter, previous_quarter, accumulated, previous_accumulated = intervals
    start, end = quarter.start, quarter.end
    if start is None or end is None or end.year < 2 or end.month not in {6, 9, 12}:
        return False
    if (
        start != CalendarDate(end.year, end.month - 2, 1)
        or end.day != monthrange(end.year, end.month)[1]
    ):
        return False
    prior_start = start.replace(year=end.year - 1)
    prior_end = end.replace(year=end.year - 1)
    return (
        (previous_quarter.start, previous_quarter.end) == (prior_start, prior_end)
        and (accumulated.start, accumulated.end) == (CalendarDate(end.year, 1, 1), end)
        and (previous_accumulated.start, previous_accumulated.end)
        == (CalendarDate(end.year - 1, 1, 1), prior_end)
    )


class TaskParameters(PlanModel):
    period: int | None = Field(default=None, ge=1, le=10000)
    top_n: int | None = Field(default=None, ge=1, le=100)
    formula: Literal[
        "subtract", "add", "sum_minus", "multiply", "mean", "ratio", "percent_change",
        "percent_of_total", "loss_margin", "compare_absolute_changes", "percent_of_total_change",
        "magnitude_share_change", "compare_growth_windows",
        "combined_asset_share", "growth_and_margin", "deposit_loan_ratio", "liquidity_and_working_capital",
        "reconcile_component_changes", "change_contribution",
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
    news_scope: Literal["publication", "prior_effective"] | None = None

    @field_validator("section_ref", mode="before")
    @classmethod
    def canonical_section_reference(cls, value):
        if isinstance(value, str):
            return re.sub(r"\s*\.\s*", ".", value.strip()).upper()
        return value


ExpressionReference = str
FinancialExpressionOperation = Literal[
    "add", "subtract", "mean", "ratio", "percent_of_total", "percent_change",
    "cagr", "period_difference", "percentage_point_difference",
]
FinancialExpressionUnit = Literal["vnd", "million_vnd", "percent", "ratio", "percentage_point"]
_EXPRESSION_REFERENCE_PATTERN = r"^[A-Za-z][A-Za-z0-9_]{0,23}$"


class FinancialExpressionInput(PlanModel):
    id: ExpressionReference = Field(pattern=_EXPRESSION_REFERENCE_PATTERN)
    metric: str = Field(min_length=1, max_length=200)
    time_scope: TimeScope
    table: str | None = Field(default=None, min_length=1, max_length=200)
    row_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9.-]{1,24}$")
    source_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:-]{1,200}$")

    @model_validator(mode="after")
    def exact_cell(self):
        scope = self.time_scope
        if (
            not self.metric.strip() or scope.kind not in {"date", "date_range"}
            or (scope.kind == "date" and scope.start is not None)
            or (scope.kind == "date_range" and scope.date is not None)
            or scope.intervals or scope.count or scope.unit or scope.expression or scope.clock_time
        ):
            raise ValueError("Financial expression input needs one metric and one exact date or range")
        return self


class FinancialExpressionStep(PlanModel):
    id: ExpressionReference = Field(pattern=_EXPRESSION_REFERENCE_PATTERN)
    op: FinancialExpressionOperation
    args: list[ExpressionReference] = Field(min_length=2, max_length=4)

    @model_validator(mode="after")
    def valid_arguments(self):
        if self.op not in {"add", "mean"} and len(self.args) != 2:
            raise ValueError("Financial expression operation needs exactly two inputs")
        if len(set(self.args)) != len(self.args):
            raise ValueError("Financial expression operation needs distinct inputs")
        return self


class FinancialExpression(PlanModel):
    inputs: list[FinancialExpressionInput] = Field(min_length=2, max_length=8)
    steps: list[FinancialExpressionStep] = Field(min_length=1, max_length=8)
    result: ExpressionReference = Field(pattern=_EXPRESSION_REFERENCE_PATTERN)
    result_unit: FinancialExpressionUnit

    @model_validator(mode="after")
    def connected_expression(self):
        input_ids = {item.id for item in self.inputs}
        if len(input_ids) != len(self.inputs):
            raise ValueError("Financial expression IDs must be unique")
        known = input_ids.copy()
        for step in self.steps:
            if step.id in known or any(arg not in known for arg in step.args):
                raise ValueError("Financial expression steps require new IDs and earlier inputs")
            known.add(step.id)
        if self.result not in known - input_ids:
            raise ValueError("Financial expression result must select a step")
        used = {self.result}
        for step in reversed(self.steps):
            if step.id in used:
                used.update(step.args)
        if used != known:
            raise ValueError("Financial expression must use every input and step in the result")
        return self


class MarketReturnWinnerDependency(PlanModel):
    kind: Literal["market_close_return_winner"] = "market_close_return_winner"
    source_task_id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    candidates: list[str] = Field(min_length=2, max_length=2)
    start_date: CalendarDate
    end_date: CalendarDate

    @model_validator(mode="after")
    def exact_comparison(self):
        if len(set(self.candidates)) != 2 or any(
            not re.fullmatch(r"[A-Z][A-Z0-9.-]{1,15}", ticker) for ticker in self.candidates
        ):
            raise ValueError("Market output dependency needs two distinct candidate ticker symbols")
        if self.start_date >= self.end_date:
            raise ValueError("Market output dependency needs two ordered trading dates")
        return self


class QueryTask(PlanModel):
    task_id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    service: Service
    operation: Literal[
        "query",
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
        "reported_comparison",
        "reported_attribution",
        "report_overview",
        "narrative",
        "explain",
        "general",
    ]
    interpreted_question: str = Field(min_length=1, max_length=8000)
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
    entity_dependency: MarketReturnWinnerDependency | None = None
    expression: FinancialExpression | None = None

    @model_validator(mode="before")
    @classmethod
    def canonical_request_vocabulary(cls, value, info: ValidationInfo):
        """Normalize equivalent typed requests without interpreting user prose.

        Aggregating historical rows is one aggregate request, and a field
        explicitly bound to the daily-bar table identifies a daily quote. These
        derivations use model slots plus the public data contract; they cannot
        supply an omitted date, company, operation parameter or source fact.
        """
        if not isinstance(value, dict) or info.field_name in cls.model_fields:
            # Assignment validates only its target field; dumping other nested
            # models here would replace them with unvalidated dictionaries.
            return value
        data = deepcopy(value)
        service = data.get("service")
        search_query = data.get("financial_search_query")
        if service == "financial" and isinstance(search_query, str):
            search_query = " ".join(search_query.split())
        else:
            search_query = ""
        data["financial_search_query"] = search_query if 0 < len(search_query) <= 300 else None
        if service == "market" and data.get("operation") == "query":
            # These legacy slots are not the query contract. The assigned
            # natural question is authoritative; stale/partial classifier hints
            # must not prevent SQL from expressing filters or computed measures.
            # Identity/data eligibility is enforced by public SQL projections,
            # not by a preselected ticker or one-metric DSL.
            data.update(entities=[], metrics=[], aggregation="none", parameters={},
                        time_scope={}, quote_kind="unspecified", constraints={},
                        field_provenance=[], unverified_hints=[])
            return data
        # Normalization runs before Pydantic has checked these slots. Leave
        # malformed shapes untouched so the declared fields report validation
        # errors instead of normalizer attribute/type errors (or dropping them).
        for field, model in (
            ("constraints", SourceConstraints),
            ("parameters", TaskParameters),
            ("time_scope", TimeScope),
        ):
            if isinstance(data.get(field), model):
                data[field] = data[field].model_dump()
        metrics = data.get("metrics", [])
        if isinstance(metrics, tuple):
            metrics = data["metrics"] = list(metrics)
        constraints = data.get("constraints", {})
        parameters = data.get("parameters", {})
        scope = data.get("time_scope", {})
        if (
            not isinstance(metrics, list)
            or any(not isinstance(metric, str) for metric in metrics)
            or not isinstance(constraints, dict)
            or not isinstance(parameters, dict)
            or not isinstance(scope, dict)
        ):
            return data
        intervals = scope.get("intervals", [])
        topics = constraints.get("topics", [])
        if isinstance(intervals, tuple):
            intervals = scope["intervals"] = list(intervals)
        if isinstance(intervals, list):
            intervals = scope["intervals"] = [
                interval.model_dump() if isinstance(interval, TimeInterval) else interval
                for interval in intervals
            ]
        if isinstance(topics, tuple):
            topics = constraints["topics"] = list(topics)
        if (
            not isinstance(intervals, list)
            or any(not isinstance(interval, dict) for interval in intervals)
            or not isinstance(topics, list)
            or any(not isinstance(topic, str) for topic in topics)
        ):
            return data
        constraints = data.setdefault("constraints", {})
        if service == "market":
            if data.get("operation") == "indicator" and len(metrics) == 1:
                family = re.fullmatch(
                    r"(sma|rsi)([1-9][0-9]{0,3})", metrics[0].rsplit(".", 1)[-1].casefold()
                )
                if family:
                    parameters = data.setdefault("parameters", {})
                    period = int(family.group(2))
                    if parameters.get("period") not in (None, period):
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
                and scope.get("kind") in ("date_range", "calendar_period")
                and len(metrics) == 1
            ):
                metric = metrics[0].rsplit(".", 1)[-1]
                if metric in {"high", "low"}:
                    data["aggregation"] = "max" if metric == "high" else "min"
            if (
                data.get("operation") in ("history", "quote")
                and data.get("aggregation", "none") != "none"
            ):
                data["operation"] = "aggregate"
            bound_daily_close = metrics == ["price_bars.close"] or (
                metrics == ["close"] and constraints.get("table") == "price_bars"
            )
            if bound_daily_close and data.get("quote_kind", "unspecified") in (
                "unspecified",
                "latest_available",
            ):
                data["quote_kind"] = "daily_close"
        elif service == "financial":
            aliases = {"fundamental": "lookup", "verify": "narrative"}
            operation = data.get("operation")
            if isinstance(operation, str):
                data["operation"] = aliases.get(operation, operation)
        elif service == "news":
            # These generic planner actions all require grounded article retrieval.
            # Keep verification, history and previous-read operations distinct.
            if data.get("operation") in ("query", "explain", "narrative", "aggregate", "compare"):
                data["operation"] = "latest"
            # Topics in a news task are article-search requirements, not SQL
            # measures. Retain every label rather than dropping it for grading.
            if metrics:
                constraints["topics"] = list(
                    dict.fromkeys([*constraints.get("topics", []), *metrics])
                )
                data["metrics"] = []
            scope = data.setdefault("time_scope", {})
            if data.get("operation") == "latest" and "kind" not in scope:
                # A grounded plan can explicitly leave publication time open,
                # for example when the date in a dividend question is a payment date.
                scope["kind"] = "latest_available"
            if (
                constraints.get("compare_previous")
                or data.get("operation") == "compare_previous_read"
            ):
                constraints["compare_previous"] = True
                data["operation"] = "compare_previous_read"
                scope = data.setdefault("time_scope", {})
                if isinstance(scope, dict) and scope.get("kind", "unspecified") in (
                    "unspecified",
                    "latest_available",
                ):
                    scope["kind"] = "since_previous_read"
        return data

    @model_validator(mode="after")
    def valid_task(self):
        if any(not metric.strip() or len(metric) > 200 for metric in self.metrics):
            raise ValueError("Metrics must be bounded requested labels")
        fields = [item.field for item in self.field_provenance]
        if len(fields) != len(set(fields)):
            raise ValueError("A field cannot have contradictory duplicate provenance")
        if self.operation == "report_overview" and (
            self.service != "financial" or self.metrics or self.depends_on
            or self.constraints.row_code or self.constraints.section_ref
            or self.constraints.table or self.constraints.column
            or self.parameters.formula or self.parameters.comparison != "none"
        ):
            raise ValueError("A report overview cannot specify individual rows or comparisons")
        if self.service == "general" and self.operation not in {"general", "explain"}:
            raise ValueError("General conversation cannot execute a data operation")
        if self.service != "market" and self.quote_kind != "unspecified":
            raise ValueError("Only a Market task may request a quote kind")
        if self.service == "market" and self.operation != "query" and len(self.metrics) > 1:
            raise ValueError("A Market task requires one metric and aggregation per result")
        if self.aggregation != "none" and self.operation not in {"aggregate", "compare"}:
            raise ValueError("An aggregation must remain aggregate or compare")
        if self.task_id in self.depends_on:
            raise ValueError("Task cannot depend on itself")
        if self.entity_dependency is not None and (
            (self.service, self.operation) != ("financial", "lookup") or self.entities
            or self.depends_on != [self.entity_dependency.source_task_id]
            or len(self.metrics) != 1 or self.time_scope.kind != "date"
            or self.constraints.scope not in {"separate", "consolidated"}
            or self.constraints.document_id or self.parameters.formula or self.expression
        ):
            raise ValueError("A Market winner must bind one unresolved, exact Financial lookup")
        if self.expression is not None and (
            self.service != "financial" or self.operation != "calculate"
            or self.depends_on or self.parameters.formula or self.parameters.factor
            or self.parameters.operands or self.parameters.comparison != "none"
            or self.constraints.row_code or self.constraints.column
        ):
            raise ValueError("Financial expression needs a standalone calculation with input-specific row codes")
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
        if self.parameters.formula == "sum_minus":
            operands = self.parameters.operands
            if (
                self.service != "financial" or self.operation != "calculate"
                or self.parameters.comparison not in {"none", "difference"}
                or len(operands) != 3 or len(set(operands)) != 3
            ):
                raise ValueError("Sum minus requires three ordered financial inputs")
            if self.depends_on:
                if set(operands) != set(self.depends_on):
                    raise ValueError("Sum minus must reference all three dependencies")
            elif (
                self.time_scope.kind not in {"date", "date_range"} or self.time_scope.intervals
                or len(self.metrics) != 3 or len(set(map(str.casefold, operands))) != 3
                or set(map(str.casefold, operands)) != set(map(str.casefold, self.metrics))
            ):
                raise ValueError("Sum minus needs three metric labels in the same date or date range")
        if self.parameters.formula in FINANCIAL_TWO_PERIOD_FORMULAS and (
            self.service != "financial" or self.operation != "calculate" or self.depends_on
            or self.aggregation != "none" or self.parameters.comparison != "none"
            or len(self.metrics) != 2 or len(set(map(str.casefold, self.metrics))) != 2
            or self.parameters.operands != self.metrics or self.constraints.row_code
            or self.constraints.column or self.time_scope.kind != "comparison"
            or self.time_scope.date or self.time_scope.start or self.time_scope.end
            or len(self.time_scope.intervals) != 2
        ):
            raise ValueError("Grouped financial comparison needs two ordered metrics and two periods")
        if self.parameters.formula in FINANCIAL_TWO_PERIOD_FORMULAS:
            recent, previous = self.time_scope.intervals
            if (bool(recent.date) != bool(previous.date)
                    or (recent.date or recent.end) <= (previous.date or previous.end)):
                raise ValueError("Grouped financial comparison needs the newer period first")
        if self.parameters.formula == "compare_growth_windows" and (
            self.service != "financial" or self.operation != "calculate" or self.depends_on
            or self.aggregation != "none" or self.parameters.comparison != "none"
            or len(self.metrics) != 1 or self.parameters.operands != self.metrics
            or self.constraints.column or self.time_scope.kind != "comparison"
            or self.time_scope.date or self.time_scope.start or self.time_scope.end
            or not _ordered_growth_windows(self.time_scope.intervals)
        ):
            raise ValueError(
                "Growth comparison needs one metric and four ordered quarter and YTD windows"
            )
        if self.parameters.formula in FINANCIAL_MULTI_POINT_FORMULAS and (
            self.service != "financial" or self.operation != "calculate" or len(self.entities) != 1
            or self.depends_on or len(self.metrics) != FINANCIAL_MULTI_POINT_FORMULAS[self.parameters.formula]
            or len(set(self.metrics)) != len(self.metrics) or self.time_scope.kind != "comparison"
            or len(self.time_scope.intervals) != 2 or self.parameters.operands != self.metrics
            or (self.time_scope.intervals[0].date or self.time_scope.intervals[0].end)
            <= (self.time_scope.intervals[1].date or self.time_scope.intervals[1].end)
        ):
            raise ValueError("Financial breakdown needs its ordered source metrics and two periods")
        if self.operation == "reported_comparison" and (
            self.service != "financial" or len(self.metrics) != 1 or self.depends_on
            or self.parameters.formula or self.parameters.operands or self.aggregation != "none"
            or self.time_scope.kind not in {"date_range", "calendar_period"}
            or not (self.time_scope.start and self.time_scope.end) or self.time_scope.intervals
        ):
            raise ValueError("Reported comparison needs one metric and an explicit reporting period")
        if self.operation == "reported_attribution" and (
            self.service != "financial" or len(self.entities) != 1
            or self.metrics != ["aftertax_profit"] or self.depends_on
            or self.constraints.scope != "consolidated" or self.constraints.table != "income_statement"
            or self.parameters.formula or self.parameters.operands
            or self.parameters.comparison not in {"none", "side_by_side"}
            or self.time_scope.kind != "date_range" or self.time_scope.intervals
        ):
            raise ValueError("Reported profit attribution needs one company and an explicit reporting period")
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
        by_id = {task.task_id: task for task in self.tasks}
        for task in self.tasks:
            if dependency := task.entity_dependency:
                source = by_id[dependency.source_task_id]
                if (source.service, source.operation) != ("market", "query") or source.depends_on:
                    raise ValueError("The Market winner source must be an independent Market query")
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
