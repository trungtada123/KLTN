"""Execute confirmed Financial tasks through the existing owner-scoped worker.

Document binding uses registered source metadata, never a second prose router.
Derived numbers require pinned exact cells with proved periods and units; worker
answer prose is never parsed as arithmetic input. Unproved calculations remain
review_required even when the worker can offer a useful draft.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from threading import Event, Lock
from time import monotonic
from weakref import WeakKeyDictionary

from app.contexts.query.application.domain_requests import financial_question_from_task
from app.contexts.query.application.query_plan import QueryTask, TaskParameters, TimeScope
from app.integrations.financial_publication_validator import (
    balance_column_role,
    citation_matches,
    has_numeric_claim,
    hold_publication,
    metric_names,
    preferred_candidates,
    registered_source_rows,
    table_matches,
)
from app.integrations.financial_publication_validator import (
    fold as _fold,
)
from app.integrations.financial_publication_validator import (
    row_matches as _row_matches,
)
from app.integrations.financial_publication_validator import (
    unit_name as _unit,
)
from app.integrations.financial_reports import FinancialReports, ReportError, report_wait

_LOCKS: WeakKeyDictionary = WeakKeyDictionary()
_LOCKS_GUARD = Lock()
_STATUS = {
    "draft": "complete",
    "partial": "partial",
    "clarify": "clarify",
    "insufficient_evidence": "source_limited",
    "review_required": "review_required",
    "temporarily_unavailable": "unavailable",
}
_UNIT_SCALE = {"vnd": Decimal(1), "million_vnd": Decimal(1000000)}
_UNIT_LABEL = {"vnd": "đồng", "million_vnd": "triệu đồng"}
_VI_NUMBER_SEPARATORS = str.maketrans(",.", ".,")
_SOURCE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)
_REPEATED_STATEMENT_HEADING = re.compile(
    r"\b(?P<title>Báo cáo (?:kết quả hoạt động kinh doanh|lưu chuyển tiền tệ|"
    r"tình hình tài chính)(?: riêng| hợp nhất)?)(?: +(?P=title))+", re.IGNORECASE,
)
_STATEMENT_HEADING = re.compile(
    r"\bBáo cáo (?:kết quả hoạt động(?: kinh doanh)?|lưu chuyển tiền tệ|"
    r"tình hình tài chính)(?: riêng| hợp nhất)?(?: giữa niên độ)?", re.IGNORECASE,
)


def _day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _source_amount(quote: object) -> Decimal | None:
    """Only the integer monetary lexemes admitted by the pinned exact index."""
    if not isinstance(quote, str) or len(quote) > 160:
        return None
    text = quote.strip().replace("−", "-")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    sign = "" if negative else "[+-]?"
    if not re.fullmatch(sign + r"(?:\d{1,3}(?:\.\d{3})+|\d+)", text):
        return None
    try:
        amount = Decimal(text.replace(".", ""))
        return -amount if negative else amount
    except InvalidOperation:
        return None


def _rows(entry: Mapping) -> list[Mapping]:
    return [
        row
        for key in ("rows", "duration_rows")
        for row in entry.get(key, [])
        if isinstance(row, Mapping)
    ]


def _requested_ranges(task: QueryTask) -> list[tuple[date, date]]:
    scope = task.time_scope
    if scope.date:
        return [(scope.date, scope.date)]
    if scope.start and scope.end:
        return [(scope.start, scope.end)]
    return [(item.date or item.start, item.date or item.end) for item in scope.intervals]


def _registered_entry(reports: FinancialReports, document: Mapping) -> Mapping | None:
    exact = getattr(reports, "_exact", None)
    if exact is None or not exact._registered():
        return None
    entry = exact.documents.get(document["document_id"])
    if isinstance(entry, Mapping) and entry.get("sha256") == document.get("sha256"):
        return entry
    return None


def _document_supports(task: QueryTask, entry: Mapping) -> bool:
    rows = _rows(entry)
    scope = task.constraints.scope
    if scope != "unspecified":
        known = {row.get("scope") for row in rows if row.get("scope")}
        if known != {scope}:
            return False
    requested = _requested_ranges(task)
    if not requested:
        return True
    periods = []
    cover = (entry.get("report_period") or {}).get("value") or {}
    if end := _day(cover.get("end")):
        periods.append((_day(cover.get("start")) or end, end))
    for row in rows:
        if end := _day(row.get("day")):
            months = row.get("duration_months")
            start = date(end.year, 1, 1) if isinstance(months, int) and end.month == months else end
            periods.append((start, end))
    # A report cover is not the full set of comparative table periods. Earlier
    # periods may be present in notes even when the compact exact index omits
    # them. Bind a possible report for source search; never certify a cell from
    # cover overlap. A requested future numeric date beyond every report period
    # cannot be replaced with current figures.
    return bool(periods) and any(a <= max(end for _, end in periods) for a, _ in requested)


def _bind_document(reports: FinancialReports, task: QueryTask) -> tuple[dict | None, str]:
    tickers = {entity.ticker for entity in task.entities if entity.ticker}
    if len(tickers) != 1 or len(task.entities) != 1:
        return None, "financial_entity_unresolved"
    documents = [
        doc
        for doc in reports.catalog().get("documents", [])
        if isinstance(doc, dict)
        and doc.get("status") == "ready"
        and doc.get("document_id")
        and doc.get("ticker") in tickers
    ]
    explicit = task.constraints.document_id
    if explicit:
        documents = [doc for doc in documents if doc["document_id"] == explicit]
    eligible = []
    for document in documents:
        entry = _registered_entry(reports, document)
        if entry is not None and _document_supports(task, entry):
            eligible.append(document)
    if len(eligible) == 1:
        return eligible[0], ""
    reason = (
        "financial_report_ambiguous"
        if len(eligible) > 1
        else ("financial_source_constraints_unavailable")
    )
    return None, reason


def _candidate_rows(reports, task, document, entry, cited=()) -> list[Mapping]:
    rows = _rows(entry)
    identities = {row.get("source_id") for row in rows}
    if not task.constraints.column and all(identity in identities for identity in cited):
        return rows
    source_rows = registered_source_rows(reports, document)
    by_id = {row["source_id"]: row for row in source_rows}
    enriched = []
    for row in rows:
        canonical = by_id.get(row.get("source_id"), {})
        if (
            canonical and citation_matches(row, canonical)
            and row.get("unit") == canonical.get("unit")
            and row.get("scope") == canonical.get("scope")
        ):
            # The compact exact index does not repeat printed header labels.
            # Enrich the SAME pinned address from canonical metadata; never
            # assume that the current date implies a requested column label.
            row = {**row, "column_labels": canonical.get("column_labels", [])}
            if canonical.get("day") == row.get("day") and canonical.get("period_role"):
                row["period_role"] = canonical["period_role"]
        enriched.append(row)
    return [*enriched, *(row for row in source_rows if row["source_id"] not in identities)]


def _latest_targets(reports, task, document, boundary: date) -> list[tuple[QueryTask, Mapping]]:
    """Resolve a scalar from source columns, without using the report cover as a cell date."""
    entry = _registered_entry(reports, document) or {}
    matches = []
    for rows in (
        _rows(entry),
        # Read the larger catalog only for indicators absent from the compact index.
        None,
    ):
        if rows is None:
            rows = [
                row for row in registered_source_rows(reports, document)
                if row.get("period_status") == "VERIFIED"
            ]
        for row in rows:
            day = _day(row.get("day"))
            if (
                day is None or day > boundary or row.get("period_role") == "opening"
                or not _unit(row.get("unit")) or not row.get("source_id")
                or _source_amount(row.get("quote")) is None
                or row.get("period_status", "VERIFIED") != "VERIFIED"
            ):
                continue
            start = _day(row.get("period_start"))
            months = row.get("duration_months")
            if not start and isinstance(months, int) and day.month == months:
                start = date(day.year, 1, 1)
            if start is not None and start <= day:
                scope = TimeScope(kind="date_range", start=start, end=day)
            elif months or row.get("period_kind") == "duration":
                continue
            else:
                scope = TimeScope(kind="date", date=day)
            resolved = task.model_copy(update={"time_scope": scope})
            if _row_matches(resolved, row):
                matches.append((resolved, row))
        if matches:
            break
    return matches


def _certified_numeric(reports, task: QueryTask, document: dict, public: dict) -> dict | None:
    if task.constraints.document_id not in {None, document["document_id"]}:
        return None
    entry = _registered_entry(reports, document)
    if entry is None:
        return None
    cited = {
        item.get("source_id"): item
        for item in public.get("citations", [])
        if isinstance(item, dict)
    }
    rows = _candidate_rows(reports, task, document, entry, cited)
    candidates = [
        row
        for row in rows
        if _row_matches(task, row)
        and row.get("source_id") in cited
        and citation_matches(cited[row["source_id"]], row)
    ]
    candidates = list({row["source_id"]: row for row in candidates}.values())
    if len(candidates) != 1:
        return None
    row = candidates[0]
    amount, unit = _source_amount(row.get("quote")), _unit(row.get("unit"))
    if amount is None or unit is None:
        return None
    # Revalidate both the source registration and actual PDF bytes before arithmetic.
    exact = reports._exact
    exact.pdf(exact.registered_pdf(document))
    return {
        "kind": row.get("source_kind", "pinned_exact_cell"),
        "value": str(amount),
        "unit": unit,
        **({"unit_source_id": row["unit_source_id"]} if row.get("unit_source_id") else {}),
        **{key: row[key] for key in (
            "row_source_id", "code_source_id", "unit_page", "unit_quote", "unit_box", "period_role",
            "merged_value_source_id", "period_source_ids",
        ) if key in row},
        "source_id": row["source_id"],
        "quote": row["quote"],
        "document_id": document["document_id"],
        "document_sha256": document["sha256"],
        "page": row.get("page"),
        "table_id": row.get("table_id"),
        "row": row.get("row"),
        "col": row.get("col"),
        "label": row.get("label"),
        "row_code": row.get("code"),
        "scope": row.get("scope"),
        "heading": row.get("heading"),
        "column_label": row.get("column_label") or row.get("column") or (
            row["column_labels"][0] if len(row.get("column_labels") or ()) == 1 else None
        ),
        "ticker": document.get("ticker"),
        "report_title": document.get("title"),
        "period_start": row.get("period_start") or (
            task.time_scope.start.isoformat() if task.time_scope.start else None
        ),
        "day": row.get("day"),
    }


def _lookup_answer(proof: Mapping, value: Decimal, unit: str) -> tuple[str, str]:
    """Describe the amount and its location using only the certified source."""
    label = re.sub(r"^(?:[A-Z]|\d+)\.\s+", "", proof["label"] or "Chỉ tiêu")
    label = re.sub(r"\s*\([^)]*=.*\)$", "", label)
    if label.isupper():
        label = label.capitalize()
    issuer = f" của {proof['ticker']}" if proof["ticker"] else ""
    end = date.fromisoformat(proof["day"]).strftime("%d/%m/%Y")
    period = f"tại ngày {end}"
    if start := proof["period_start"]:
        period = f"từ {date.fromisoformat(start):%d/%m/%Y} đến {end}"
    number = format(value, ",f").translate(_VI_NUMBER_SEPARATORS)
    claim = f"{label}{issuer} {period} là {number} {_UNIT_LABEL[unit]}."

    heading = " ".join((proof["heading"] or "").split()).strip("*# ")
    heading = _REPEATED_STATEMENT_HEADING.sub(r"\g<title>", heading)
    if statement := _STATEMENT_HEADING.search(heading):
        heading = statement[0].capitalize()
    elif heading.isupper():
        heading = heading.capitalize()
    source = [f"Đối chiếu trong {heading or proof['report_title'] or 'báo cáo đã xác minh'}"]
    if code := proof["row_code"]:
        source.append(f"mã dòng {code}")
    if column := proof["column_label"] or proof["col"]:
        source.append(f"cột {column}")
    if page := proof["page"]:
        source.append(f"trang PDF {page}")
    if (unit_page := proof.get("unit_page")) and unit_page != proof["page"]:
        source.append(f"đơn vị của bảng ghi ở trang PDF {unit_page}")
    return claim, claim + "\n" + ", ".join(source) + "."


def _lookup_amount(task: QueryTask, proof: Mapping) -> tuple[Decimal, str]:
    unit = _unit(task.constraints.unit) or proof["unit"]
    with localcontext() as arithmetic:
        arithmetic.prec = 100
        value = Decimal(proof["value"]) * _UNIT_SCALE[proof["unit"]] / _UNIT_SCALE[unit]
    return value, unit


def _publish_verified(task: QueryTask, public: dict, proof: Mapping, *, detail=False) -> None:
    """Render a proved cell instead of promoting model prose to numeric truth."""
    value, unit = _lookup_amount(task, proof)
    if detail:
        claim, answer = _lookup_answer(proof, value, unit)
    else:
        number = format(value, "f")
        period = (
            f"từ {proof['period_start']} đến {proof['day']}"
            if proof.get("period_start") else f"tại {proof['day']}"
        )
        claim = answer = f"{proof['label']} {period}: {number} {unit}."
    selected = [c for c in public.get("citations", []) if c.get("source_id") == proof["source_id"]]
    public.update(
        answer=answer, status="draft",
        citations=[{**citation, "claim_text": claim} for citation in selected],
        publication_validation={"valid": True, "source_id": proof["source_id"]},
    )


def _numeric_targets(task: QueryTask) -> list[QueryTask]:
    """Expand the confirmed contract without inferring a period from a report."""
    if (
        task.operation in {"calculate", "aggregate", "return", "indicator"}
        or task.aggregation != "none" or task.parameters.formula
    ):
        return []
    scope = task.time_scope
    if scope.intervals:
        periods = [item.model_dump(mode="json", exclude_none=True) for item in scope.intervals]
    elif scope.date:
        periods = [{"date": scope.date.isoformat()}]
    elif scope.start and scope.end:
        periods = [{"start": scope.start.isoformat(), "end": scope.end.isoformat()}]
    else:
        return []
    targets = []
    for period in periods:
        if period.get("date"):
            window = {"kind": "date", "date": period["date"]}
        elif period.get("start") and period.get("end"):
            window = {"kind": "date_range", "start": period["start"], "end": period["end"]}
        else:
            return []
        for metric in task.metrics or [None]:
            value = task.model_dump(mode="json")
            value.update(operation="lookup", metrics=[metric] if metric else [], time_scope=window)
            targets.append(QueryTask.model_validate(value))
    return targets


def _calculation_targets(task: QueryTask) -> list[QueryTask]:
    """Bind explicitly ordered labels or period ends to single-cell lookups."""
    scope = task.time_scope
    metrics, order = task.metrics, task.parameters.operands
    equals = task.parameters.comparison == "equals"
    expected = 3 if equals else 2
    if len(order) != expected or not task.parameters.formula:
        return []
    if equals and task.parameters.formula != "subtract":
        return []

    if scope.kind in {"date", "date_range"} and not scope.intervals:
        by_label = {_fold(metric): metric for metric in metrics}
        labels = [_fold(item) for item in order]
        if len(metrics) != expected or len(set(labels)) != expected or set(labels) != set(by_label):
            return []
        requested = [(by_label[label], scope) for label in labels]
    elif not equals and scope.kind == "comparison" and len(scope.intervals) == len(order) == 2:
        if len(metrics) != 1 or scope.date or scope.start or scope.end:
            return []
        intervals = {
            (period.date or period.end).isoformat(): TimeScope(
                kind="date" if period.date else "date_range",
                date=period.date, start=period.start, end=period.end,
            )
            for period in scope.intervals
        }
        if len(intervals) != 2 or set(order) != set(intervals):
            return []
        requested = [(metrics[0], intervals[item]) for item in order]
    else:
        return []

    return [
        task.model_copy(update={
            "operation": "lookup", "interpreted_question": f"Tra số liệu chỉ tiêu {metric}",
            "metrics": [metric], "time_scope": period, "parameters": TaskParameters(),
        })
        for metric, period in requested
    ]


def _publish_verified_set(task, public, targets, proofs, arithmetic):
    """Publish every requested cell and only contract-defined arithmetic."""
    preserved = []
    if task.operation in {"narrative", "explain", "general"}:
        preserved = [
            text for text in re.split(r"(?<=[.!?])\s+|\n+", str(public.get("answer", "")))
            if text.strip() and not has_numeric_claim(public, text)
        ]
    answers, citations = [], []
    detail = (task.operation == "lookup" and len(proofs) == 1
              or task.operation == "compare" and task.parameters.comparison == "side_by_side")
    for target, proof in zip(targets, proofs, strict=True):
        part = {"citations": public.get("citations", [])}
        _publish_verified(target, part, proof, detail=detail)
        answers.append(part["answer"])
        citations.extend(part["citations"])
    comparison = task.parameters.comparison
    if task.operation == "compare" and comparison in {"difference", "percent_change", "ratio"}:
        if len(proofs) != 2:
            return False
        value = task.model_dump(mode="json")
        value.update(operation="calculate", parameters={
            **value["parameters"],
            "formula": "subtract" if comparison == "difference" else comparison,
        })
        calculated = arithmetic(QueryTask.model_validate(value), proofs)
        if calculated is None:
            return False
        number, unit = calculated
        answers.append(f"Kết quả so sánh theo thứ tự đã yêu cầu: {number} {unit}.")
    public.update(
        answer="\n".join([*preserved, *answers]), status="draft", citations=citations,
        publication_validation={
            "valid": True, "source_ids": [proof["source_id"] for proof in proofs],
        },
    )
    public.pop("coverage", None)
    public.pop("answer_coverage", None)
    public.pop("claims", None)
    return True


def _result(task: QueryTask, status: str, answer: str, **extra) -> dict:
    return {
        "task_id": task.task_id,
        "service": "financial",
        "status": status,
        "answer": answer,
        "claims": [],
        "warnings": [],
        "task": task.model_dump(mode="json"),
        **extra,
    }


def _report_failure(task: QueryTask, error: ReportError) -> dict:
    code = error.code
    if error.status == 504:
        return _result(
            task, "unavailable", "Đã hết thời gian chờ xử lý báo cáo. Bạn có thể thử lại.",
            warnings=[code, "financial_worker_timeout"],
        )
    if error.status == 429:
        answer = (
            "Bộ xử lý báo cáo đang khởi động. Bạn có thể thử lại sau."
            if code == "FINANCIAL_REPORT_WORKER_WARMING"
            else "Bộ xử lý báo cáo đang bận. Bạn có thể thử lại sau."
        )
        return _result(task, "unavailable", answer, warnings=[code])
    if code in {
        "FINANCIAL_REPORT_NOT_FOUND", "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH",
        "FINANCIAL_REPORT_PLAN_SOURCE_CONTEXT_UNRESOLVED",
    }:
        return _result(
            task, "source_limited", "Chưa xác minh được nguồn đúng báo cáo, kỳ và phạm vi yêu cầu.",
            warnings=[code],
        )
    if error.status == 422:
        answer = {
            "FINANCIAL_REPORT_PLAN_NUMERIC_PERIOD_UNRESOLVED": (
                "Chưa xác định được kỳ cần tra số liệu."
            ),
            "FINANCIAL_REPORT_PLAN_OPERANDS_UNRESOLVED": (
                "Chưa xác định được đủ toán hạng và kỳ để tính."
            ),
        }.get(code, "Chưa xác nhận được cách tra cứu theo yêu cầu này.")
        return _result(task, "review_required", answer, warnings=[code])
    return _result(
        task, "unavailable", "Bộ xử lý báo cáo tạm thời chưa sẵn sàng. Bạn có thể thử lại sau.",
        warnings=[code],
    )


def _partial_numeric(task, inputs, explanation, warning):
    verified = [item for item in inputs if item.get("verified_numeric")]
    interrupted = next((item for item in inputs if item.get("status") == "unavailable"), None)
    details = interrupted["answer"] if interrupted else None
    warnings = list(dict.fromkeys(
        [item for result in inputs for item in result.get("warnings", [])] + [warning]
    ))
    if verified:
        sources = [item["financial"] for item in verified]
        sources.extend(
            item["financial"] for item in inputs
            if not item.get("verified_numeric")
            and item.get("financial", {}).get("candidate_sources")
        )
        paragraphs = [*(item["answer"] for item in verified), explanation]
        if details:
            paragraphs.append(details)
        return _result(
            task, "partial", "\n\n".join(paragraphs), warnings=warnings,
            financial=sources[0], source_turns=sources,
            verified_numerics=[item["verified_numeric"] for item in verified],
        )
    if interrupted:
        result = _result(task, "unavailable", details, warnings=warnings)
        if public := interrupted.get("financial"):
            result["financial"] = public
        return result
    status = (
        "source_limited" if any(item.get("status") == "source_limited" for item in inputs)
        else "review_required"
    )
    return _result(task, status, explanation, warnings=warnings)


class FinancialTaskExecutor:
    def __init__(
        self, reports: FinancialReports, owner: str, deadline: float, *, as_of: date | None = None,
    ):
        if not owner or not isinstance(deadline, (int, float)):
            raise ValueError("Financial tasks require an authorized owner and monotonic deadline")
        self.reports, self.owner, self.deadline = reports, owner, deadline
        self.as_of = as_of or date.today()
        with _LOCKS_GUARD:
            self._lock = _LOCKS.setdefault(reports, Lock())

    async def __call__(self, task: QueryTask, dependencies: Mapping) -> dict:
        if task.service != "financial" or task.missing_fields:
            raise ValueError("Financial executor needs a confirmed Financial task")
        timeout = min(
            self.deadline - monotonic(), self.reports.settings.financial_reports_answer_wait_seconds
        )
        if timeout <= 0:
            return _result(
                task,
                "unavailable",
                "Đã hết thời gian xử lý báo cáo.",
                warnings=["financial_deadline_exhausted"],
            )
        stopped = Event()
        inputs: list[dict] = []
        limit = monotonic() + timeout
        token = report_wait.set((limit, stopped))
        try:
            async with asyncio.timeout(timeout):
                return await asyncio.to_thread(
                    self._execute, task, dependencies, limit, stopped, inputs,
                )
        except TimeoutError:
            stopped.set()
            if task.time_scope.kind == "latest_available" and inputs:
                return inputs[0]
            timeout_result = _report_failure(
                task, ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT"),
            )
            if not inputs:
                return timeout_result
            return _partial_numeric(
                task, [*inputs, timeout_result], "Chưa xác minh được đủ ô nguồn cho yêu cầu.",
                "financial_numeric_source_constraints_unverified",
            )
        except ReportError as error:
            return _report_failure(task, error)
        except _SOURCE_ERRORS:
            return _result(
                task,
                "unavailable",
                "Chưa kiểm chứng được nguồn báo cáo.",
                warnings=["financial_source_or_worker_unavailable"],
            )
        finally:
            stopped.set()
            report_wait.reset(token)

    def _execute(self, task, dependencies, limit, stopped, inputs):
        if not self._lock.acquire(timeout=max(0, limit - monotonic())):
            raise ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT")
        try:
            if stopped.is_set() or monotonic() >= limit:
                raise ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT")
            if task.operation == "calculate" and task.depends_on:
                return self._calculate(task, dependencies)
            if task.operation == "calculate":
                return self._calculate_bound(task, limit, stopped, inputs)
            if (
                task.operation == "lookup" and task.time_scope.kind == "latest_available"
                and task.aggregation == "none" and not task.parameters.formula
                and task.parameters.comparison == "none"
                and not _requested_ranges(task) and not task.constraints.column
                and (len(task.metrics) == 1 or not task.metrics and task.constraints.row_code)
            ):
                return self._lookup_latest(task, limit, stopped, inputs)
            document, reason = _bind_document(self.reports, task)
            if document is None:
                return _result(
                    task,
                    "clarify" if reason == "financial_report_ambiguous" else "source_limited",
                    "Chưa xác định được báo cáo đúng doanh nghiệp, kỳ và phạm vi.",
                    warnings=[reason],
                )
            if task.operation == "compare" and (targets := _numeric_targets(task)):
                self._lookup_operands(targets, document, limit, stopped, inputs)
                return self._compare(task, targets, inputs)
            if (
                task.operation == "lookup" and task.time_scope.kind == "unspecified"
                and task.constraints.table == "statement_of_financial_position"
                and (role := balance_column_role(task.constraints.column))
            ):
                return self._lookup_balance_column(task, document, role)
            if task.operation == "lookup":
                return self._lookup(task, document)
            return self._ask(task, document, financial_question_from_task(task))
        finally:
            self._lock.release()

    def _lookup_latest(self, task, limit, stopped, inputs):
        ticker = task.entities[0].ticker if len(task.entities) == 1 else None
        documents = [
            doc for doc in self.reports.catalog().get("documents", [])
            if ticker and doc.get("ticker") == ticker and doc.get("status") == "ready"
            and (not task.constraints.document_id
                 or doc["document_id"] == task.constraints.document_id)
        ]
        if not ticker:
            code = task.entities[0].mention if len(task.entities) == 1 else ""
            return _result(
                task, "source_limited",
                f"Kho báo cáo tài chính hiện chưa có báo cáo đăng ký cho mã {code}."
                if re.fullmatch(r"[A-Z][A-Z0-9]{2,5}", code) else
                "Chưa xác định được doanh nghiệp để tra báo cáo.",
                warnings=["financial_entity_unresolved"],
            )
        candidates = []
        for document in documents:
            entry = _registered_entry(self.reports, document)
            if entry and _document_supports(task, entry):
                candidates.extend(
                    (document, resolved, row) for resolved, row in
                    _latest_targets(self.reports, task, document, self.as_of)
                )
        if not candidates:
            return _result(
                task, "source_limited",
                f"Chưa tìm được ô số đã xác minh cho chỉ tiêu được hỏi trong báo cáo {ticker}.",
                warnings=["financial_latest_source_unavailable"],
            )
        latest = max(resolved.time_scope.date or resolved.time_scope.end
                     for _, resolved, _ in candidates)
        top = {
            (doc["document_id"], row["source_id"]): (doc, resolved, row)
            for doc, resolved, row in candidates if
            (resolved.time_scope.date or resolved.time_scope.end) == latest
        }
        if len(top) != 1 or len({row.get("scope") for _, _, row in candidates}) > 1:
            return _result(
                task, "source_limited",
                "Có nhiều ô hoặc phạm vi báo cáo phù hợp với chỉ tiêu này. "
                "Mình chưa chọn được một số duy nhất để trả lời.",
                warnings=["financial_latest_source_ambiguous"],
            )
        document, resolved, row = next(iter(top.values()))
        source_id = row["source_id"]
        # Keep the verified publication available even when the model or worker
        # runs out of its smaller drafting budget.
        verified = self._publish_lookup(resolved, document, source_id, catalog=True)
        if verified is None:
            return _result(
                task, "source_limited",
                "Đã tìm được kỳ gần nhất nhưng chưa kiểm chứng được ô nguồn trong PDF.",
                warnings=["financial_latest_source_unavailable"],
            )
        notice = "Mình dùng kỳ gần nhất có số liệu đã xác minh trong kho báo cáo."
        if (scope := verified["verified_numeric"].get("scope")) in {"separate", "consolidated"}:
            notice += " Nguồn là báo cáo riêng." if scope == "separate" else (
                " Nguồn là báo cáo hợp nhất."
            )
        verified["answer"] += "\n" + notice
        verified["financial"]["answer"] = verified["answer"]
        verified["financial"]["request_context"] = {
            "period_selection": "latest_verified_cell",
            "resolved_date": latest.isoformat(),
            "period_notice": notice,
            "answer_path": "verified_cell_fallback",
        }
        inputs.append(verified)
        retrieval_limit = min(limit - 0.5, monotonic() + 5)
        if retrieval_limit > monotonic() + 0.5 and callable(
            search := getattr(self.reports, "lookup_passages", None)
        ):
            token = report_wait.set((retrieval_limit, stopped))
            try:
                heading = " ".join(str(row.get("heading") or "").split()).strip("*# ")
                question = f"{heading} {row['label']} {ticker} {latest:%d/%m/%Y}"
                passages = search(document["document_id"], question.strip())
                if passages:
                    value, unit = _lookup_amount(resolved, verified["verified_numeric"])
                    return {**verified, "_financial_lookup_context": {
                        "passages": passages[:5], "value": str(value), "unit": unit,
                    }}
            except (ReportError, *_SOURCE_ERRORS):
                pass
            finally:
                report_wait.reset(token)
        return verified

    def _lookup(self, task, document):
        if task.time_scope.date or task.time_scope.start:
            entry = _registered_entry(self.reports, document)
            candidates = preferred_candidates(
                task, _candidate_rows(self.reports, task, document, entry or {}),
            )
            if len(candidates) == 1 and (result := self._publish_lookup(
                task, document, candidates[0]["source_id"],
                catalog=bool(
                    candidates[0].get("period_role")
                    and candidates[0].get("source_kind") == "registered_source_cell"
                ),
            )):
                return result
            if result := self._verified_split_lookup(task, document):
                return result
            if (
                (task.time_scope.start or self.reports.settings.financial_reports_targeted_retry)
                and (verified := self._retry_registered_lookup(task, document))
                and verified.get("verified_numeric")
            ):
                return verified
        return self._ask(task, document, financial_question_from_task(task))

    def _lookup_balance_column(self, task, document, role):
        entry = _registered_entry(self.reports, document) or {}
        candidates = []
        for row in _candidate_rows(self.reports, task, document, entry):
            if row.get("period_role") != role or not (day := _day(row.get("day"))):
                continue
            resolved = task.model_copy(update={"time_scope": TimeScope(kind="date", date=day)})
            if _row_matches(resolved, row):
                candidates.append((resolved, row["source_id"]))
        if len(candidates) == 1:
            resolved, source_id = candidates[0]
            if result := self._publish_lookup(resolved, document, source_id, catalog=True):
                return result
        return _result(
            task, "source_limited",
            f"Chưa xác minh được duy nhất ô nguồn và ngày tương ứng với cột "
            f"{task.constraints.column} trong báo cáo.",
            warnings=["financial_balance_column_period_unverified"],
        )

    def _publish_lookup(self, task, document, source_id, *, catalog=False):
        publish = getattr(self.reports, "answer_registered_cell", None)
        if not callable(publish):
            return None
        options = {"include_source_catalog": True} if catalog else {}
        public = publish(self.owner, document["document_id"], source_id, **options)
        if public is not None and (proof := _certified_numeric(
            self.reports, task, document, public,
        )):
            _publish_verified(task, public, proof, detail=True)
            return _result(
                task, "complete", public["answer"], financial=public, verified_numeric=proof,
            )
        return None

    def _verified_split_lookup(self, task, document):
        if not (
            task.time_scope.start and task.time_scope.end and task.constraints.table
            and table_matches(task.constraints.table, {"statement": "cash_flow"})
        ):
            return None
        entry = _registered_entry(self.reports, document) or {}
        rows = {row["source_id"]: row for row in registered_source_rows(self.reports, document)}
        rows.update((row["source_id"], row) for row in _rows(entry))
        candidates = preferred_candidates(task, rows.values())
        if len(candidates) != 1 or candidates[0].get("source_kind") != "registered_split_cell":
            return None
        return self._publish_lookup(task, document, candidates[0]["source_id"], catalog=True)

    def _lookup_operands(self, targets, document, limit, stopped, inputs):
        for target in targets:
            if stopped.is_set() or monotonic() >= limit:
                if not stopped.is_set():
                    inputs.append(_report_failure(
                        target, ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT"),
                    ))
                break
            try:
                result = self._lookup(target, document)
            except ReportError as error:
                result = _report_failure(target, error)
            except _SOURCE_ERRORS:
                result = _result(
                    target, "source_limited", "Chưa kiểm chứng được ô trong báo cáo đã chọn.",
                    warnings=["financial_source_verification_failed"],
                )
            inputs.append(result)

    def _compare(self, task, targets, inputs):
        sources = [item["financial"] for item in inputs if item.get("financial")]
        proofs = [item.get("verified_numeric") for item in inputs]
        aggregate = {"citations": [c for source in sources for c in source.get("citations", [])]}
        if len(proofs) == len(targets) and all(proofs) and _publish_verified_set(
            task, aggregate, targets, proofs, self._arithmetic,
        ):
            return _result(
                task, "complete", aggregate["answer"], financial=sources[0], source_turns=sources,
                verified_numerics=proofs,
                publication_validation=aggregate["publication_validation"],
            )
        explanation = "Chưa xác minh được đầy đủ các ô nguồn để đối chiếu."
        warning = "financial_numeric_source_constraints_unverified"
        if len(sources) < len(targets) or any(
            item.get("status") == "unavailable" for item in inputs
        ):
            return _partial_numeric(task, inputs, explanation, warning)
        return _result(
            task, "review_required", "Chưa xác minh được đầy đủ các ô nguồn để đối chiếu.",
            financial=sources[0], source_turns=sources,
            warnings=[warning],
        )

    def _ask(self, task, document, question, *, calculation_unverified=False, operands=()):
        if task.operation in {"narrative", "lookup", "calculate"}:
            planned = getattr(self.reports, "ask_planned", None)
            if not callable(planned):
                raise ReportError(503, "FINANCIAL_REPORT_PLANNED_PROTOCOL_UNAVAILABLE")
            public = planned(self.owner, document["document_id"], task, tuple(operands))
        else:
            public = self.reports.ask(self.owner, document["document_id"], question, None)
        if not isinstance(public, dict) or public.get("document_id") != document["document_id"]:
            raise ValueError("Financial worker returned a different report")
        status = _STATUS.get(public.get("status"), "review_required")
        numeric = has_numeric_claim(public)
        if status == "unavailable" and not numeric:
            return _result(
                task, status, str(public.get("answer", "")), financial=public,
                warnings=["FINANCIAL_REPORT_WORKER_UNAVAILABLE"],
            )
        proofs, reason = [], None
        must_verify = status in {"complete", "partial"} and task.operation not in {
            "narrative", "explain", "general", "evolution", "impact",
        }
        if calculation_unverified or task.operation == "calculate":
            if numeric or status in {"complete", "partial", "review_required"}:
                reason = "financial_calculation_operands_or_units_unverified"
        elif must_verify or numeric:
            targets = _numeric_targets(task)
            if status in {"complete", "partial"} and targets:
                proofs = [
                    _certified_numeric(self.reports, target, document, public)
                    for target in targets
                ]
            if proofs and all(proofs) and _publish_verified_set(
                task, public, targets, proofs, self._arithmetic,
            ):
                status = "complete"
            else:
                proofs = []
                reason = (
                    "financial_lookup_source_constraints_unverified" if task.operation == "lookup"
                    else "financial_numeric_source_constraints_unverified"
                )
        recovery = None
        if (
            self.reports.settings.financial_reports_targeted_retry
            and task.operation == "lookup"
            and (reason or status in {"source_limited", "review_required"})
            and (public.get("candidate_sources") or public.get("citations"))
        ):
            recovery = self._retry_registered_lookup(task, document)
            if recovery and recovery.get("verified_numeric"):
                return recovery
        if reason:
            hold_publication(public, reason)
            status = "review_required"
        result = _result(task, status, str(public.get("answer", "")), financial=public)
        if recovery:
            result["source_recovery"] = recovery["source_recovery"]
        if proofs:
            if len(proofs) == 1:
                result["verified_numeric"] = proofs[0]
            else:
                result["verified_numerics"] = proofs
        if reason:
            result["warnings"].append(reason)
        return result

    def _retry_registered_lookup(self, task, document):
        """Search the registered table cells once using the confirmed task."""
        if (
            task.time_scope.intervals
            or not (task.time_scope.date or task.time_scope.start and task.time_scope.end)
            or len(task.metrics) > 1
            or not (task.metrics or task.constraints.row_code)
        ):
            return None
        rows = registered_source_rows(self.reports, document)
        rows = [row for row in rows if row.get("period_status") == "VERIFIED"]
        target = task
        if (
            self.reports.settings.financial_reports_targeted_retry
            and len(task.metrics) == 1 and task.constraints.table
            and table_matches(task.constraints.table, {"statement": "currency_risk"})
        ):
            # This phrase describes the population of the currency-risk table.
            # Column, report, period and the exact remaining row name still bind.
            metric = _fold(task.metrics[0]).removesuffix(" bang ngoai te")
            if metric != _fold(task.metrics[0]):
                if metric in {"tien gui khach hang", "tong tien gui khach hang"}:
                    metric = "Tiền gửi của khách hàng"
                target = task.model_copy(update={"metrics": [metric]})
        candidates = preferred_candidates(target, rows)
        if len(candidates) == 1 and (result := self._publish_lookup(
            target, document, candidates[0]["source_id"], catalog=True,
        )):
            proof = result["verified_numeric"]
            result["task"] = task.model_dump(mode="json")
            result["source_recovery"] = {"status": "recovered", "source_id": proof["source_id"]}
            return result
        return {"source_recovery": {"status": "no_verified_cell"}}

    def _calculate_bound(self, task, limit, stopped, inputs):
        targets = _calculation_targets(task)
        if not targets:
            return _result(
                task, "review_required",
                "Chưa có các toán hạng nguồn đã xác minh cho phép tính.",
                warnings=["financial_calculation_operands_or_units_unverified"],
            )
        document, reason = _bind_document(self.reports, task)
        if document is None:
            return _result(
                task, "clarify" if reason == "financial_report_ambiguous" else "source_limited",
                "Chưa xác định được báo cáo đúng doanh nghiệp, kỳ và phạm vi.", warnings=[reason],
            )
        if task.parameters.comparison == "equals":
            self._bind_balance_equity(targets, document)
        self._lookup_operands(targets, document, limit, stopped, inputs)
        proofs = [item.get("verified_numeric") for item in inputs]
        if len(proofs) == len(targets) and all(proofs):
            if result := self._calculation_result(task, inputs, proofs, task.parameters.operands):
                return result

        missing = [
            target.metrics[0] for index, target in enumerate(targets)
            if index >= len(proofs) or not proofs[index]
        ]
        explanation = (
            "Chưa xác minh được ô nguồn cho: " + "; ".join(dict.fromkeys(missing)) + "."
            if missing else "Các ô nguồn chưa đủ điều kiện để tính và đối chiếu cùng kỳ."
        )
        return _partial_numeric(
            task, inputs, explanation, "financial_calculation_operands_or_units_unverified",
        )

    def _bind_balance_equity(self, targets, document):
        """Select verified total equity for the balance-sheet identity."""
        names = [metric_names(item.metrics[0]) for item in targets]
        equity = {"von chu so huu", "nguon von chu so huu", "tong von chu so huu"}
        debt = {"no phai tra", "tong no phai tra"}
        balance = {"statement": "statement_of_financial_position"}
        if (
            not all(item.constraints.table and table_matches(item.constraints.table, balance)
                    for item in targets)
            or "total_assets" not in names[0]
            or not ((names[1] & debt and names[2] & equity)
                    or (names[1] & equity and names[2] & debt))
        ):
            return
        index = 1 if names[1] & equity else 2
        reference = targets[index]
        if reference.constraints.row_code:
            return
        constraints = reference.constraints.model_copy(update={"row_code": "400"})
        aggregate = reference.model_copy(update={"constraints": constraints, "metrics": []})
        entry = _registered_entry(self.reports, document) or {}
        rows = _candidate_rows(self.reports, aggregate, document, entry)
        candidates = [
            row for row in preferred_candidates(aggregate, rows)
            if metric_names(row.get("label", "")) & equity
        ]
        if len(candidates) == 1:
            targets[index] = aggregate.model_copy(update={"metrics": [candidates[0]["label"]]})
        else:
            targets[index] = reference.model_copy(update={"constraints": constraints})

    def _calculate(self, task, dependencies):
        order = task.parameters.operands or task.depends_on
        equals = task.parameters.comparison == "equals"
        count = 3 if equals else 2
        if (
            len(order) != count or len(set(order)) != count
            or set(order) != set(task.depends_on)
            or equals and task.parameters.formula != "subtract"
        ):
            return _result(
                task,
                "review_required",
                "Chưa xác minh được thứ tự các toán hạng.",
                warnings=["financial_calculation_dependency_contract_invalid"],
            )
        inputs = [dependencies.get(identity) for identity in order]
        operand_tasks = []
        proofs = []
        for identity, result in zip(order, inputs, strict=True):
            if not isinstance(result, Mapping) or not isinstance(result.get("task"), Mapping):
                return _result(
                    task,
                    "review_required",
                    "Thiếu yêu cầu nguồn của một toán hạng.",
                    warnings=["financial_calculation_dependency_missing"],
                )
            operand = QueryTask.model_validate(result["task"])
            if operand.task_id != identity or operand.service != "financial":
                return _result(
                    task,
                    "review_required",
                    "Nguồn toán hạng không khớp yêu cầu.",
                    warnings=["financial_calculation_dependency_contract_invalid"],
                )
            operand_tasks.append(operand)
            document, _ = _bind_document(self.reports, operand)
            proof = None
            if (
                document
                and result.get("status") == "complete"
                and isinstance(result.get("financial"), dict)
            ):
                proof = _certified_numeric(self.reports, operand, document, result["financial"])
            proofs.append(proof)
        if equals and all(proofs):
            reference = operand_tasks[-1]
            document, _ = _bind_document(self.reports, reference)
            target = self._balance_equity_target(operand_tasks, document)
            if target is not reference:
                proofs[-1] = _certified_numeric(
                    self.reports, target, document, inputs[-1]["financial"],
                )
        identities = [{entity.ticker for entity in operand.entities} for operand in operand_tasks]
        requested = {entity.ticker for entity in task.entities}
        if any(identities[0] != identity for identity in identities[1:]) or (
            requested and requested != identities[0]
        ):
            return _result(
                task,
                "review_required",
                "Doanh nghiệp của các toán hạng không khớp.",
                warnings=["financial_calculation_entity_mismatch"],
            )
        if any(
            (
                task.constraints.scope != "unspecified"
                and operand.constraints.scope != task.constraints.scope
            )
            or (
                task.constraints.document_id
                and operand.constraints.document_id
                and operand.constraints.document_id != task.constraints.document_id
            )
            or (
                task.constraints.row_code
                and operand.constraints.row_code != task.constraints.row_code
            )
            or (
                task.constraints.table
                and _fold(operand.constraints.table) != _fold(task.constraints.table)
            )
            for operand in operand_tasks
        ):
            return _result(
                task,
                "review_required",
                "Phạm vi nguồn của các toán hạng chưa khớp.",
                warnings=["financial_calculation_source_constraint_mismatch"],
            )
        if all(proofs):
            requested_ranges = _requested_ranges(task)
            operand_ranges = [
                period for operand in operand_tasks for period in _requested_ranges(operand)
            ]
            if requested_ranges and set(requested_ranges) != set(operand_ranges):
                return _result(
                    task, "review_required", "Kỳ nguồn của các toán hạng chưa khớp yêu cầu.",
                    warnings=["financial_calculation_source_constraint_mismatch"],
                )
            # Dependency proof does not erase constraints on the final request.
            # Reprove the SAME source address with its requested headers and
            # exclusions; output units remain convertible in Decimal arithmetic.
            covered = set()
            for index, (operand, result, proof) in enumerate(zip(
                operand_tasks, inputs, proofs, strict=True,
            )):
                document, _ = _bind_document(self.reports, operand)
                contract = operand.model_dump(mode="json")
                for key in ("table", "column", "row_code", "unit", "document_id"):
                    if (value := getattr(task.constraints, key)) is not None:
                        contract["constraints"][key] = value
                if task.constraints.scope != "unspecified":
                    contract["constraints"]["scope"] = task.constraints.scope
                contract["constraints"]["exclude"] = [
                    *operand.constraints.exclude, *task.constraints.exclude,
                ]
                matched = None
                for metric in task.metrics or operand.metrics or [None]:
                    contract["metrics"] = [metric] if metric else []
                    candidate = _certified_numeric(
                        self.reports, QueryTask.model_validate(contract), document,
                        result["financial"],
                    )
                    if candidate and candidate["source_id"] == proof["source_id"]:
                        matched = candidate
                        covered.add(metric)
                if matched is None:
                    return _result(
                        task, "review_required",
                        "Ràng buộc nguồn của phép tính chưa được xác minh.",
                        warnings=["financial_calculation_source_constraint_mismatch"],
                    )
                proofs[index] = matched
            if task.metrics and not set(task.metrics) <= covered:
                return _result(
                    task, "review_required", "Chưa xác minh được đủ chỉ tiêu của phép tính.",
                    warnings=["financial_calculation_source_constraint_mismatch"],
                )
            if result := self._calculation_result(task, inputs, proofs, order):
                return result
        if equals:
            return _result(
                task, "review_required",
                "Chưa xác minh được đủ ba ô cùng báo cáo và cùng kỳ để đối chiếu.",
                warnings=["financial_calculation_operands_or_units_unverified"],
            )
        # Ask the existing worker about the COMPLETE calculation once. Never
        # parse a draft's prose or promote an unproved unit into Decimal math.
        ranges = [period for operand in operand_tasks for period in _requested_ranges(operand)]
        binding = task.model_copy(deep=True)
        if ranges:
            binding.time_scope = {
                "kind": "comparison",
                "intervals": [{"start": start, "end": end} for start, end in ranges],
            }
        document, reason = _bind_document(self.reports, binding)
        if document is None:
            return _result(
                task,
                "source_limited",
                "Chưa có nguồn đủ cho phép tính đã yêu cầu.",
                warnings=[reason],
            )
        question = financial_question_from_task(task)
        question += "\nGiữ nguyên thứ tự toán hạng, giữ dấu âm và dẫn cả hai ô nguồn."
        question += f"\nPhép tính: {task.parameters.formula or task.parameters.comparison}."
        for index, operand in enumerate(operand_tasks, 1):
            question += f"\nToán hạng {index}: {financial_question_from_task(operand)}"
        return self._ask(
            task, document, question, calculation_unverified=True, operands=operand_tasks
        )

    def _calculation_result(self, task, inputs, proofs, order):
        value = self._arithmetic(task, proofs[:2])
        if value is None:
            return None
        number, unit = value
        calculation = {
            "value": number, "unit": unit, "formula": task.parameters.formula,
            "operand_proofs": proofs, "operand_order": order,
        }
        if task.parameters.comparison == "equals":
            reference = proofs[2]
            identity_fields = (
                "ticker", "document_id", "document_sha256", "scope", "period_start", "day",
            )
            if (
                unit not in _UNIT_SCALE or reference["unit"] not in _UNIT_SCALE
                or len({item["source_id"] for item in proofs}) != 3
                or any(
                    proof[field] != reference[field]
                    for proof in proofs[:2] for field in identity_fields
                )
            ):
                return None
            with localcontext() as arithmetic:
                arithmetic.prec = 100
                reference_value = (
                    Decimal(reference["value"]) * _UNIT_SCALE[reference["unit"]] / _UNIT_SCALE[unit]
                )
            matches = Decimal(number) == reference_value
            calculation["comparison"] = {
                "kind": "equals", "matches": matches,
                "reference_value": format(reference_value, "f"),
                "reference_metric": reference["label"],
            }
            shown = format(Decimal(number), ",f").translate(_VI_NUMBER_SEPARATORS)
            shown_reference = format(reference_value, ",f").translate(_VI_NUMBER_SEPARATORS)
            relation = "bằng" if matches else "khác"
            answer = (
                f"Kết quả phép trừ là {shown} {_UNIT_LABEL[unit]}, {relation} với "
                f"{reference['label']} ({shown_reference} {_UNIT_LABEL[unit]})."
            )
        else:
            shown = format(Decimal(number), ",f").translate(_VI_NUMBER_SEPARATORS)
            if Decimal(number) > 0 and re.search(r"\bcó dấu\b", task.interpreted_question, re.I):
                shown = "+" + shown
            label = {**_UNIT_LABEL, "percent": "%", "ratio": "lần"}[unit]
            operation = ("Chênh lệch" if task.parameters.comparison == "difference"
                         else "Kết quả phép tính theo thứ tự đã yêu cầu")
            answer = f"{operation} là {shown} {label}."
        sources = [dict(item["financial"]) for item in inputs]
        if not task.depends_on or task.parameters.comparison == "equals":
            answer = "\n\n".join([*(item["answer"] for item in inputs), answer])
        return _result(
            task, "complete", answer, financial=sources[0], source_turns=sources,
            calculation=calculation,
        )

    @staticmethod
    def _arithmetic(task, proofs):
        units = [proof["unit"] for proof in proofs]
        if any(unit not in _UNIT_SCALE for unit in units):
            return None
        with localcontext() as arithmetic:
            arithmetic.prec = 100
            a, b = [Decimal(proof["value"]) * _UNIT_SCALE[proof["unit"]] for proof in proofs]
            formula = task.parameters.formula
            if formula in {"subtract", "add"}:
                unit = _unit(task.constraints.unit) if task.constraints.unit else units[0]
                if unit is None:
                    return None
                value = (a - b if formula == "subtract" else a + b) / _UNIT_SCALE[unit]
            elif formula in {"ratio", "percent_change", "percent_of_total"} and b:
                value = a / b
                if formula == "percent_change":
                    value = (value - 1) * 100
                elif formula == "percent_of_total":
                    value *= 100
                unit = "ratio" if formula == "ratio" else "percent"
            else:
                return None
        return format(value, "f"), unit
