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
from app.contexts.query.application.financial_accounting_intent import (
    INTEREST_COST,
    INTEREST_PAID,
    interest_cost_gap_requested,
)
from app.contexts.query.application.financial_metric_vocabulary import FINANCIAL_METRIC_ALIASES
from app.contexts.query.application.financial_multi_point import (
    breakdown_constraint,
    evaluate_multi_point,
)
from app.contexts.query.application.inventory_collateral_intent import (
    inventory_collateral_intent,
    inventory_operand_kind,
)
from app.contexts.query.application.query_plan import (
    FINANCIAL_MULTI_POINT_FORMULAS,
    FINANCIAL_TWO_PERIOD_FORMULAS,
    QueryTask,
    TaskParameters,
    TimeScope,
)
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiUnavailable,
)
from app.integrations import financial_ai_dialogue
from app.integrations.financial_exact_lookup import indexed_report_end
from app.integrations.financial_expression import (
    FinancialExpressionError,
    evaluate_financial_expression,
)
from app.integrations.financial_growth_windows import evaluate_growth_windows
from app.integrations.financial_inventory_collateral import publish_inventory_operand
from app.integrations.financial_profit_attribution import (
    ATTRIBUTION_INPUTS,
    reconcile_profit_attribution,
)
from app.integrations.financial_publication_validator import (
    balance_column_role,
    citation_matches,
    has_numeric_claim,
    hold_publication,
    is_unstated_note_cell,
    metric_names,
    preferred_candidates,
    printed_metric_names,
    qualified_asset_metric,
    qualified_gross_customer_loans,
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
from app.integrations.financial_report_selection import (
    EDITION_NOT_AVAILABLE,
    catalog_report_scope,
    current_report_documents,
    describe_requested_report_edition,
    filter_requested_report_editions,
    has_requested_scope,
    select_report,
)
from app.integrations.financial_reported_comparison import answer_reported_comparison_bases
from app.integrations.financial_reports import FinancialReports, ReportError, financial_stage, report_wait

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
_RATE_FORMULAS = {"ratio", "percent_change", "percent_of_total", "loss_margin"}
_AMOUNT_CHANGE_REQUEST = re.compile(
    r"\b(?:so tien|bang tien|bao nhieu (?:tien|(?:trieu |ty )?dong)|tuyet doi)\b"
)
_REPORT_SCOPE_LABEL = {"combined": "tổng hợp", "consolidated": "hợp nhất", "separate": "riêng"}
_OVERVIEW_METRICS = (
    ("statement_of_financial_position", "Tổng tài sản"),
    ("statement_of_financial_position", "Nợ phải trả"),
    ("income_statement", "Doanh thu thuần"),
    ("income_statement", "Lợi nhuận sau thuế"),
    ("cash_flow", "Lưu chuyển tiền thuần từ hoạt động kinh doanh"),
)
_VI_NUMBER_SEPARATORS = str.maketrans(",.", ".,")
_SOURCE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)
_EXPLICIT_FACTOR = re.compile(
    r"(?:\bnhân(?:\s+với)?\b|\bgấp\b|[×*])\s*"
    r"(?P<number>[+\-−]?[0-9]{1,18}(?:[.,][0-9]{1,12})?)(?![0-9]|[.,][0-9])"
    r"(?:\s*(?P<percent>%|phần\s+trăm\b))?(?![\w/])",
    re.IGNORECASE,
)
_EXPLICIT_SHARE = re.compile(
    r"(?<![\w.,/])(?P<number>[+\-−]?[0-9]{1,18}(?:[.,][0-9]{1,12})?)"
    r"\s*(?P<percent>%|phần\s+trăm)\s+của\b",
    re.IGNORECASE,
)
_MONETARY_FACTOR_SUFFIX = re.compile(r"\s*(?:(?:nghìn|triệu|tỷ|tỉ)\b|đồng\b|vnd\b)", re.I)
_REPEATED_STATEMENT_HEADING = re.compile(
    r"\b(?P<title>Báo cáo (?:kết quả hoạt động kinh doanh|lưu chuyển tiền tệ|"
    r"tình hình tài chính)(?: riêng| hợp nhất)?)(?: +(?P=title))+", re.IGNORECASE,
)
_STATEMENT_HEADING = re.compile(
    r"\bBáo cáo (?:kết quả hoạt động(?: kinh doanh)?|lưu chuyển tiền tệ|"
    r"tình hình tài chính)(?: riêng| hợp nhất)?(?: giữa niên độ)?", re.IGNORECASE,
)


def _interest_outflow_difference(task, proofs, question, unit):
    """Compare interest expense with magnitude of the same-period payment."""
    if (
        task.parameters.formula != "subtract" or task.parameters.comparison == "equals"
        or len(proofs) != 2 or unit not in _UNIT_SCALE or not interest_cost_gap_requested(question)
        or not all(table_matches("cash_flow", proof) and proof.get("period_start") for proof in proofs)
        or any(proofs[0].get(key) != proofs[1].get(key) for key in (
            "document_id", "document_sha256", "scope", "period_start", "day",
        ))
    ):
        return None
    amounts = {label: next((proof for proof in proofs if metric_names(label) & metric_names(proof["label"])), None)
               for label in (INTEREST_COST, INTEREST_PAID)}
    expense, payment = amounts.values()
    if expense is None or payment is None or expense["source_id"] == payment["source_id"]:
        return None
    with localcontext() as arithmetic:
        arithmetic.prec = 100
        cost = Decimal(expense["value"]) * _UNIT_SCALE[expense["unit"]]
        paid = abs(Decimal(payment["value"])) * _UNIT_SCALE[payment["unit"]]
        if cost < 0:
            return None
        return (cost - paid) / _UNIT_SCALE[unit]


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
    if not re.fullmatch(sign + r"(?:\d{1,3}(?:\.\d{3})+|\d{1,3}(?:,\d{3}){2,}|\d+)", text):
        return None
    try:
        amount = Decimal(text.replace(".", "").replace(",", ""))
        return amount.copy_negate() if negative else amount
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


def _undated_latest_lookup(task: QueryTask) -> bool:
    return (
        task.operation == "lookup" and task.time_scope.kind == "latest_available"
        and task.aggregation == "none" and not task.parameters.formula
        and task.parameters.comparison == "none"
        and not _requested_ranges(task) and not task.constraints.column
    )


def _registered_entry(reports: FinancialReports, document: Mapping) -> Mapping | None:
    exact = getattr(reports, "_exact", None)
    if exact is None or not exact._registered():
        return None
    entry = exact.documents.get(document["document_id"])
    if isinstance(entry, Mapping) and entry.get("sha256") == document.get("sha256"):
        return entry
    return None


def _edition_end(reports, document: Mapping) -> date | None:
    return _day(document.get("period_end")) or _day(indexed_report_end(
        _registered_entry(reports, document), document.get("sha256", ""),
    ))


def _document_supports(task: QueryTask, entry: Mapping, *, for_search: bool = False,
                       document: Mapping | None = None) -> bool:
    rows = _rows(entry)
    combined_without_cells = bool(not rows and document and document.get("report_scope") == "combined")
    scope = task.constraints.scope
    if scope != "unspecified":
        known = {row.get("scope") for row in rows if row.get("scope")}
        if combined_without_cells or (
            task.operation == "narrative" and document and document.get("report_scope") == "combined"
        ):
            known = {"combined"}
        compatible = (not known or scope in known) if for_search else known == {scope}
        if not compatible:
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
    if document is not None and (task.operation == "narrative" or combined_without_cells):
        if end := _day(document.get("period_end")):
            if not combined_without_cells or all(right <= end for _, right in requested):
                periods.append((end, end))
    if not periods:
        return for_search
    latest = max(end for _, end in periods)
    if task.operation in {"compare", "calculate"} and task.time_scope.intervals:
        return all(end <= latest for _, end in requested)
    return any(start <= latest for start, _ in requested)


def _issuer_documents(reports, ticker, *, pinned_id=None) -> list[dict]:
    return current_report_documents([
        doc
        for doc in reports.catalog().get("documents", [])
        if isinstance(doc, dict)
        and doc.get("status") == "ready"
        and doc.get("document_id")
        and doc.get("ticker") == ticker
    ], pinned_id=pinned_id)


def _annual_operand_edition(task: QueryTask, original_question: str | None) -> str | None:
    if task.operation != "lookup" or not original_question:
        return None
    words = _fold(original_question)
    if not re.search(r"\b(?:hai|2|cac) (?:bctc|bao cao tai chinh) nam\b", words):
        return None
    scope = task.time_scope
    if (
        scope.kind not in {"date_range", "calendar_period"} or not scope.start or not scope.end
        or scope.start != date(scope.end.year, 1, 1) or scope.end != date(scope.end.year, 12, 31)
        or not re.search(rf"\b{scope.end.year}\b", words)
    ):
        return None
    label = _REPORT_SCOPE_LABEL.get(task.constraints.scope, "")
    return f"BCTC {label} năm {scope.end.year}".replace("  ", " ")


def _documents_for_task(reports, task, original_question=None) -> tuple[list[dict], str | None]:
    if len(task.entities) != 1 or not (ticker := task.entities[0].ticker):
        return [], "financial_entity_unresolved"
    explicit = task.constraints.document_id
    documents = _issuer_documents(reports, ticker, pinned_id=explicit)
    scope = task.constraints.scope
    if scope != "unspecified" and task.operation == "report_overview":
        documents = [
            doc for doc in documents if catalog_report_scope(
                doc.get("period") or "", doc.get("report_scope"),
            ) == scope
        ]
    elif scope != "unspecified":
        documents = [doc for doc in documents
                     if (doc.get("report_scope") == "combined") == (scope == "combined")]
    edition = filter_requested_report_editions(documents, original_question or "")
    if edition is None and (annual := _annual_operand_edition(task, original_question)):
        edition = filter_requested_report_editions(documents, annual) or []
    if edition is None:
        edition = filter_requested_report_editions(documents, task.interpreted_question)
    if edition is not None:
        if not edition:
            return [], "financial_report_edition_unavailable"
        pinned = [doc for doc in edition if doc["document_id"] == explicit]
        if explicit and not pinned:
            return [], "financial_source_constraints_unavailable"
        return pinned or edition, None
    if task.operation == "lookup" and documents:
        selectable = [doc for doc in documents if doc["document_id"] == explicit] or documents
        scope = _REPORT_SCOPE_LABEL.get(task.constraints.scope)
        if (
            scope and has_requested_scope(
                original_question or task.interpreted_question, scope=task.constraints.scope,
            )
            and all(has_requested_scope(doc.get("period") or "") for doc in selectable)
            and select_report(selectable, f"{ticker} bản {scope}", None)[2] == EDITION_NOT_AVAILABLE
        ):
            return [], "financial_report_edition_unavailable"
        selected, _, reason = select_report(selectable, task.interpreted_question, None)
        if reason == EDITION_NOT_AVAILABLE and all(doc.get("period") for doc in selectable):
            return [], "financial_source_constraints_unavailable"
        if selected and explicit and explicit != selected:
            return [], "financial_source_constraints_unavailable"
        explicit = explicit or selected
    return [doc for doc in documents if not explicit or doc["document_id"] == explicit], None


def _bind_document(
    reports: FinancialReports, task: QueryTask, original_question: str | None = None,
    *, as_of: date | None = None,
) -> tuple[dict | None, str]:
    documents, error = _documents_for_task(reports, task, original_question)
    if error:
        return None, error
    eligible = [
        document for document in documents
        if (entry := _registered_entry(reports, document)) is not None
        and _document_supports(task, entry, document=document)
    ]
    ranges = _requested_ranges(task)
    if task.operation == "report_overview" or (_undated_latest_lookup(task) and len(task.metrics) > 1):
        ends = [(end, doc) for doc in eligible
                if (end := _edition_end(reports, doc)) and end <= (as_of or date.today())]
        if ranges:
            requested_end = max(end for _, end in ranges)
            eligible = [doc for end, doc in ends if end == requested_end]
            if not eligible:
                return None, "financial_report_edition_unavailable"
        elif ends:
            newest = max(end for end, _ in ends)
            eligible = [doc for end, doc in ends if end == newest]
        else:
            eligible = []
    if len(eligible) > 1 and ranges:
        newest_requested_end = max(end for _, end in ranges)
        same_edition = [
            doc for doc in eligible
            if _edition_end(reports, doc) == newest_requested_end
        ]
        if same_edition:
            if task.operation == "lookup" and len(same_edition) == 1 and len(task.metrics) == 1:
                edition = same_edition[0]
                scope = edition.get("catalog_scope") or edition.get("report_scope")
                if scope in {"separate", "consolidated"}:
                    def matching_cells(candidate):
                        entry = _registered_entry(reports, candidate)
                        rows = _candidate_rows(reports, task, candidate, entry)
                        return preferred_candidates(task, rows, printed_names=True)

                    # A later report can print a verified comparative cell that its
                    # original edition did not index. Keep any explicit edition filter.
                    if not matching_cells(edition):
                        alternatives = [
                            candidate for candidate in eligible if candidate is not edition
                            and (candidate_end := _edition_end(reports, candidate))
                            and newest_requested_end < candidate_end <= (as_of or date.today())
                            and len(cells := matching_cells(candidate)) == 1
                            and cells[0].get("scope") == scope
                        ]
                        if len(alternatives) == 1:
                            return alternatives[0], ""
            eligible = same_edition
    if len(eligible) == 1:
        return eligible[0], ""
    if not eligible and (task.operation == "narrative" or task.constraints.section_ref):
        search_only = [
            document for document in documents
            if (entry := _registered_entry(reports, document)) is not None
            and _document_supports(task, entry, for_search=True, document=document)
        ]
        if len(search_only) == 1:
            return search_only[0], ""
    if not eligible and documents and task.time_scope.date:
        requested_day = task.time_scope.date
        known_ends = [_day(doc.get("period_end")) for doc in documents]
        if all(end is not None and end < requested_day for end in known_ends):
            return None, "financial_report_edition_unavailable"
    reason = (
        "financial_report_ambiguous"
        if len(eligible) > 1
        else ("financial_source_constraints_unavailable")
    )
    return None, reason


def _candidate_rows(reports, task, document, entry, cited=()) -> list[Mapping]:
    rows = _rows(entry)
    if not rows and entry and document.get("report_scope") == "combined":
        # Scope and closing date let us locate the PDF. Each projected cell
        # still needs its own verified period, row, unit and registered box.
        return [row for row in registered_source_rows(reports, document)
                if row.get("period_status") == "VERIFIED"]
    identities = {row.get("source_id") for row in rows}
    needs_context = (
        task.constraints.column or task.constraints.section_ref
        or any(qualified_asset_metric(metric) for metric in task.metrics)
        or any(qualified_gross_customer_loans(metric) for metric in task.metrics)
    )
    if not needs_context and all(
        identity in identities for identity in cited
    ):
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
            if canonical.get("section_ref"):
                row.update({key: canonical[key] for key in ("section_ref", "section_source_id")})
            if canonical.get("parent_source_id"):
                row.update({key: canonical[key] for key in ("parent_label", "parent_source_id")})
            if canonical.get("day") == row.get("day") and canonical.get("period_role"):
                row["period_role"] = canonical["period_role"]
            if canonical.get("day") == row.get("day") and canonical.get("loan_balance_basis"):
                row.update({key: canonical[key] for key in (
                    "loan_balance_basis", "loan_balance_source_ids",
                ) if key in canonical})
        enriched.append(row)
    return [*enriched, *(row for row in source_rows if row["source_id"] not in identities)]


def _has_printed_amount(task, row):
    return bool(
        task.constraints.section_ref and task.constraints.section_ref == row.get("section_ref")
        and not task.constraints.unit and is_unstated_note_cell(row)
    )


def _reconcile_printed_metric(task: QueryTask, question: str | None, rows) -> QueryTask:
    """Recover the full printed row if the planner shortened an explicit metric."""
    if not question or len(task.metrics) != 1:
        return task
    section = task.constraints.section_ref
    aliases = FINANCIAL_METRIC_ALIASES.get(task.metrics[0])
    original = _fold(question)
    interpretation = _fold(f"{task.interpreted_question} {task.financial_search_query or ''}")
    if re.search(r"\b(?:ngoai tru|loai tru|khong lay|khong tinh|dung lay|dung tinh)\b", original):
        return task

    def contains(text, label):
        return f" {label} " in f" {text} "

    planned = printed_metric_names(task.metrics[0])
    qualified = {}
    for row in rows:
        label = row.get("label") or ""
        match = re.search(r"\(([A-ZĐ]{2,12})\)", label)
        if not match:
            continue
        acronym = _fold(match[1])
        if (
            not contains(original, acronym) or not contains(interpretation, acronym)
            or not any(contains(_fold(label), name) for name in planned)
        ):
            continue
        bound = task.model_copy(update={"metrics": [label]})
        if _row_matches(bound, row, printed_names=True):
            qualified[row["source_id"]] = bound
    if len(qualified) == 1:
        return next(iter(qualified.values()))
    if not aliases and any(contains(original, name) for name in planned):
        return task
    concept_prefixes = tuple(f"{_fold(alias)} " for alias in aliases or ())
    refinement = None
    if not section and not aliases:
        terms = _fold(task.metrics[0]).split()
        if len(terms) < 3:
            return task
        refinement = re.compile(r"(?: \w+){0,3} ".join(map(re.escape, terms)))
    candidates = {}
    for row in rows:
        label = row.get("label")
        if not label or (section and row.get("section_ref") != section):
            continue
        names = printed_metric_names(label)
        if concept_prefixes:
            names = {name for name in names if name.startswith(concept_prefixes)}
        elif refinement:
            names = {name for name in names if name not in planned and refinement.fullmatch(name)}
        if not any(len(name.split()) >= 2 and contains(original, name) and contains(interpretation, name)
                   for name in names):
            continue
        candidate = task.model_copy(update={"metrics": [label]})
        if _row_matches(candidate, row, printed_names=True):
            candidates[row["source_id"]] = candidate
    return next(iter(candidates.values())) if len(candidates) == 1 else task


def _lookup_evidence_rows(task, passages, rows) -> list[Mapping]:
    tables = {}
    for passage in passages:
        if table_id := passage.get("table_id"):
            address = (table_id, passage.get("page"))
            indices = passage.get("row_indices")
            if indices is None:
                tables[address] = None
            elif address not in tables:
                tables[address] = set(indices)
            elif tables[address] is not None:
                tables[address].update(indices)
    preferred = _fold(task.metrics[0]).split()
    candidates = {}
    for row in rows:
        address = (row.get("table_id"), row.get("page"))
        if address not in tables:
            address = (row.get("table_id"), None)
        if address not in tables:
            continue
        if tables[address] is not None and row.get("row") not in tables[address]:
            continue
        if (
            not row.get("source_id") or not (_unit(row.get("unit")) or _has_printed_amount(task, row))
            or _source_amount(row.get("quote")) is None
            or row.get("period_status", "VERIFIED") != "VERIFIED"
        ):
            continue
        candidates[row["source_id"]] = row

    def rank(row):
        terms = set(_fold(row.get("label", "")).split())
        end = task.time_scope.date or task.time_scope.end
        return (
            _row_matches(task, row, printed_names=True),
            sum(word in terms for word in preferred),
            end is not None and row.get("day") == end.isoformat(),
        )

    return sorted(candidates.values(), key=rank, reverse=True)[:24]


def _lookup_cell_option(row: Mapping) -> dict:
    return {
        key: row.get(key) for key in (
            "source_id", "label", "heading", "table_id", "page", "row", "col", "code",
            "column_label", "column_labels", "day", "period_start", "duration_months",
            "scope", "unit", "quote", "section_ref",
        ) if row.get(key) is not None
    }


def _lookup_selection(selection):
    if selection is None or isinstance(selection, str):
        return selection, ()
    return selection.source_id, selection.related_source_ids


def _lookup_period_mismatch(task, row):
    actual = _day(row.get("day"))
    requested = task.time_scope.date
    if not actual or not requested or actual == requested:
        return None
    contract = task.model_copy(update={"time_scope": TimeScope(kind="date", date=actual)})
    return actual if _row_matches(contract, row, printed_names=True) else None


def _unverified_lookup_text(task, document, wrong_period):
    metric = task.metrics[0]
    period = _requested_ranges(task)
    time_text = ""
    if len(period) == 1:
        start, end = period[0]
        time_text = (
            f" tại {end:%d/%m/%Y}" if start == end
            else f" trong kỳ {start:%d/%m/%Y}–{end:%d/%m/%Y}"
        )
    report = document.get("title") or document["ticker"]
    answer = f"Đã đọc {report}. Chưa xác minh được ô cho {metric}{time_text}."
    if wrong_period:
        answer += f" Ô được đề xuất thuộc cột {wrong_period:%d/%m/%Y}."
    return answer


def _lookup_reference_passages(task, passages, rows):
    """Keep a table preview only when its visible range includes the requested row and period."""
    checked = [row for row in rows if _row_matches(task, row, printed_names=True)]
    for passage in passages:
        if not passage.get("source_id") or not passage.get("page") or not passage.get("quote"):
            continue
        if not (table_id := passage.get("table_id")):
            yield passage
            continue
        indices = passage.get("row_indices")
        matching = [
            row for row in checked
            if (row.get("table_id"), row.get("page")) == (table_id, passage["page"])
            and (indices is None or row.get("row") in indices)
        ]
        if len(matching) != 1:
            continue
        row = matching[0]
        label = _display_metric(row["label"])
        period = _day(row["day"]).strftime("%d/%m/%Y")
        if start := _day(row.get("period_start") or (
            task.time_scope.start.isoformat() if task.time_scope.start else None
        )):
            period = f"{start:%d/%m/%Y}–{period}"
        unit = _unit(row.get("unit"))
        yield {
            **passage,
            "reference_quote": f"{label} · {period}"
            + (f" · {_UNIT_LABEL[unit]}" if unit else " · Đơn vị chưa xác minh"),
        }


def _anchor_search_passages(reports, document, task, question, passages, rows):
    """Include a pinned row's table when ranking returned only related passages."""
    context = getattr(reports, "_registered_passages", None)
    if not callable(context):
        return passages
    anchors = {
        (row.get("table_id"), row.get("page"), row.get("row")): row
        for row in rows if _row_matches(task, row, printed_names=True)
    }
    if len(anchors) != 1:
        return passages
    (table_id, page, _), row = next(iter(anchors.items()))
    anchored = next(
        (
            passage for passage in context(document, row, question)
            if (passage.get("table_id"), passage.get("page")) == (table_id, page)
        ),
        None,
    )
    if not anchored:
        return passages
    return [
        anchored,
        *(passage for passage in passages
          if (passage.get("table_id"), passage.get("page")) != (table_id, page)),
    ][:5]


def _dated_lookup(task, row, boundary: date) -> QueryTask | None:
    day = _day(row.get("day"))
    if (
        day is None or day > boundary or row.get("period_role") == "opening"
        or not _unit(row.get("unit")) or not row.get("source_id")
        or _source_amount(row.get("quote")) is None
        or row.get("period_status", "VERIFIED") != "VERIFIED"
    ):
        return None
    start = _day(row.get("period_start"))
    months = row.get("duration_months")
    if not start and isinstance(months, int) and day.month == months:
        start = date(day.year, 1, 1)
    if start is not None and start <= day:
        scope = TimeScope(kind="date_range", start=start, end=day)
    elif months or row.get("period_kind") == "duration":
        return None
    else:
        scope = TimeScope(kind="date", date=day)
    return task.model_copy(update={"time_scope": scope})


def _latest_targets(
    reports, task, document, boundary: date, *, printed_names: bool = False,
) -> list[tuple[QueryTask, Mapping]]:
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
            resolved = _dated_lookup(task, row, boundary)
            if resolved and _row_matches(resolved, row, printed_names=printed_names):
                matches.append((resolved, row))
        if matches:
            break
    return matches


def _certified_numeric(
    reports, task: QueryTask, document: dict, public: dict, *, printed_names: bool = False,
) -> dict | None:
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
        if _row_matches(task, row, printed_names=printed_names)
        and row.get("source_id") in cited
        and citation_matches(cited[row["source_id"]], row)
    ]
    candidates = list({row["source_id"]: row for row in candidates}.values())
    if len(candidates) != 1:
        return None
    row = candidates[0]
    amount, unit = _source_amount(row.get("quote")), _unit(row.get("unit"))
    if amount is None or (unit is None and not _has_printed_amount(task, row)):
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
            "merged_value_source_id", "period_source_ids", "section_ref", "section_source_id",
            "comparison_scale", "note_period_header_id", "unit_reason",
            "parent_label", "parent_source_id", "loan_balance_basis", "loan_balance_source_ids",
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


def _display_metric(label: str) -> str:
    label = re.sub(r"<br\s*/?>", " ", label, flags=re.IGNORECASE)
    label = re.sub(r"^(?:[A-Z]|\d+)\.\s+", "", label)
    label = re.sub(r"\s*\([^)]*=.*\)$", "", label)
    label = " ".join(label.split())
    return label.capitalize() if label.isupper() else label


def _proof_metric(proof: Mapping) -> str:
    label = _display_metric(proof["label"] or "Chỉ tiêu")
    if proof.get("loan_balance_basis") == "gross" and not qualified_gross_customer_loans(label):
        return f"{label} trước dự phòng"
    if parent := proof.get("parent_label"):
        return f"{label} của {_display_metric(parent)}"
    return label


def _lookup_answer(proof: Mapping, value: Decimal, unit: str | None) -> tuple[str, str]:
    """Describe the amount and its location using only the certified source."""
    label = _proof_metric(proof)
    issuer = f" của {proof['ticker']}" if proof["ticker"] else ""
    end = date.fromisoformat(proof["day"]).strftime("%d/%m/%Y")
    period = f"tại ngày {end}"
    if start := proof["period_start"]:
        period = f"từ {date.fromisoformat(start):%d/%m/%Y} đến {end}"
    number = format(value, ",f").translate(_VI_NUMBER_SEPARATORS)
    if unit is None:
        claim = f"{label}{issuer} {period} ghi {number} trong bảng (chưa xác minh đơn vị)."
    else:
        claim = f"{label}{issuer} {period} là {number} {_UNIT_LABEL[unit]}."

    heading = " ".join((proof["heading"] or "").split()).strip("*# ")
    heading = _REPEATED_STATEMENT_HEADING.sub(r"\g<title>", heading)
    if statement := _STATEMENT_HEADING.search(heading):
        heading = statement[0].capitalize()
    elif heading.isupper():
        heading = heading.capitalize()
    source = [f"Đối chiếu trong {heading or proof['report_title'] or 'báo cáo đã xác minh'}"]
    if (section := proof.get("section_ref")) and not heading.startswith(section):
        source.append(f"mục {section}")
    if code := proof["row_code"]:
        source.append(f"mã dòng {code}")
    if column := proof["column_label"] or proof["col"]:
        if isinstance(column, str):
            column = " ".join(re.sub(r"<br\s*/?>", " ", column, flags=re.IGNORECASE).split())
        source.append(f"cột {column}")
    if page := proof["page"]:
        source.append(f"trang PDF {page}")
    if (unit_page := proof.get("unit_page")) and unit_page != proof["page"]:
        source.append(f"đơn vị của bảng ghi ở trang PDF {unit_page}")
    return claim, claim + "\n" + ", ".join(source) + "."


def _lookup_amount(task: QueryTask, proof: Mapping) -> tuple[Decimal, str | None]:
    unit = _unit(task.constraints.unit) or proof["unit"]
    if unit is None:
        return Decimal(proof["value"]), None
    with localcontext() as arithmetic:
        arithmetic.prec = 100
        value = Decimal(proof["value"]) * _UNIT_SCALE[proof["unit"]] / _UNIT_SCALE[unit]
    return value, unit


def lookup_composition_facts(task: QueryTask, proof: Mapping) -> dict:
    """Give a writer the already verified cell without asking it to do arithmetic."""
    value, unit = _lookup_amount(task, proof)
    end = date.fromisoformat(proof["day"]).strftime("%d/%m/%Y")
    period = end
    if start := proof.get("period_start"):
        period = f"{date.fromisoformat(start):%d/%m/%Y}–{end}"
    statement = " ".join((proof.get("heading") or "").strip("*# ").split())
    if statement.isupper():
        statement = statement.capitalize()
    return {
        "company": proof["ticker"], "metric": _proof_metric(proof),
        "date": period, "amount": format(value, ",f").translate(_VI_NUMBER_SEPARATORS),
        "unit": _UNIT_LABEL[unit], "statement": statement or None,
        "scope": {"consolidated": "hợp nhất", "separate": "riêng"}.get(proof.get("scope")),
    }


def _publish_verified(task: QueryTask, public: dict, proof: Mapping, *, detail=False) -> None:
    """Render a proved cell instead of promoting model prose to numeric truth."""
    value, unit = _lookup_amount(task, proof)
    if detail or unit is None:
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
    if task.operation == "compare" and task.parameters.comparison in {
        "difference", "percent_change", "ratio",
    }:
        comparison = task.parameters.comparison
        formula = "subtract" if comparison == "difference" else comparison
        if task.aggregation != "none" or task.parameters.formula not in {None, formula}:
            return []
        if task.parameters.operands:
            parameters = task.parameters.model_copy(update={"formula": formula})
            return _calculation_targets(task.model_copy(update={"parameters": parameters}))
        if len(task.time_scope.intervals) != 2 or len(task.metrics) != 1:
            return []
    elif (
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
            if task.operation == "compare":
                value["parameters"] = {}
                if task.parameters.comparison in {"percent_change", "ratio"}:
                    value["constraints"]["unit"] = None
            targets.append(QueryTask.model_validate(value))
    return targets


def has_comparison_targets(task: QueryTask) -> bool:
    return task.operation == "compare" and bool(_numeric_targets(task))


def _valid_calculation_arity(task: QueryTask, count: int) -> bool:
    formula = task.parameters.formula
    if task.parameters.comparison == "equals":
        return formula == "subtract" and count == 3
    if formula == "sum_minus":
        return count == 3
    if formula in {"add", "mean"}:
        return 2 <= count <= 4
    return bool(formula) and count == (1 if formula == "multiply" else 2)


def _explicit_factor(task: QueryTask, question: str) -> Decimal | None:
    if task.parameters.factor is None:
        return None
    factors = set()
    for pattern in (_EXPLICIT_FACTOR, _EXPLICIT_SHARE):
        for match in pattern.finditer(question):
            if _MONETARY_FACTOR_SUFFIX.match(question, match.end()):
                continue
            literal = match["number"].replace("−", "-")
            if re.fullmatch(r"[+-]?[1-9][0-9]{0,2}\.[0-9]{3}", literal):
                literal = literal.replace(".", "")
            factor = Decimal(literal.replace(",", "."))
            factors.add(factor / 100 if match["percent"] else factor)
    proposed = Decimal(task.parameters.factor)
    return proposed if factors == {proposed} else None


def _calculation_targets(task: QueryTask) -> list[QueryTask]:
    """Bind explicitly ordered labels or periods to single-cell lookups."""
    scope = task.time_scope
    metrics, order = task.metrics, task.parameters.operands
    equals = task.parameters.comparison == "equals"
    expected = len(order)
    if not _valid_calculation_arity(task, expected):
        return []

    if scope.kind == "calendar_period" and scope.start and scope.end and not scope.intervals:
        scope = TimeScope(kind="date_range", start=scope.start, end=scope.end)
    if scope.kind in {"date", "date_range"} and not scope.intervals:
        by_label = {_fold(metric): metric for metric in metrics}
        labels = [_fold(item) for item in order]
        if len(metrics) != expected or len(set(labels)) != expected or len(by_label) != expected:
            return []
        matched_metrics = []
        for operand, label in zip(order, labels, strict=True):
            exact = by_label.get(label)
            matches = [exact] if exact else [metric for metric in metrics if metric_names(operand) & metric_names(metric)]
            if len(matches) != 1:
                return []
            matched_metrics.append(matches[0])
        if len(set(matched_metrics)) != expected:
            return []
        requested = [(metric, scope) for metric in matched_metrics]
    elif not equals and scope.kind == "comparison" and len(scope.intervals) == expected:
        if len(metrics) != 1 or scope.date or scope.start or scope.end:
            return []
        by_operand = {}
        for index, period in enumerate(scope.intervals):
            end = (period.date or period.end).isoformat()
            by_operand.setdefault(end, []).append(index)
            if period.start:
                interval = f"{period.start.isoformat()}..{end}"
                by_operand.setdefault(interval, []).append(index)
        matches = [by_operand.get(item, []) for item in order]
        if any(len(indices) != 1 for indices in matches):
            return []
        indexes = [indices[0] for indices in matches]
        if len(set(indexes)) != expected:
            return []
        requested = []
        for index in indexes:
            period = scope.intervals[index]
            requested.append((metrics[0], TimeScope(
                kind="date" if period.date else "date_range",
                date=period.date, start=period.start, end=period.end,
            )))
    else:
        return []

    return [
        task.model_copy(update={
            "operation": "lookup", "interpreted_question": f"Tra số liệu chỉ tiêu {metric}",
            "metrics": [metric], "time_scope": period, "parameters": TaskParameters(),
            "constraints": task.constraints.model_copy(update={"unit": None})
            if task.parameters.formula in _RATE_FORMULAS else task.constraints,
            **({"financial_search_query": task.financial_search_query or task.interpreted_question}
               if task.constraints.section_ref else {}),
        })
        for metric, period in requested
    ]


def _grouped_targets(task: QueryTask) -> list[QueryTask]:
    """Generate the four leaves of a two-metric, two-period calculation."""
    unit = task.constraints.unit if task.parameters.formula == "compare_absolute_changes" else None
    constraints = task.constraints.model_copy(update={"unit": unit})
    return [
        task.model_copy(update={
            "operation": "lookup", "metrics": [metric], "parameters": TaskParameters(),
            "interpreted_question": f"Tra số liệu chỉ tiêu {metric}",
            "financial_search_query": metric, "constraints": constraints,
            "time_scope": TimeScope(kind="date" if span.date else "date_range",
                                    date=span.date, start=span.start, end=span.end),
        })
        for metric in task.metrics for span in task.time_scope.intervals
    ]


def _grouped_calculation(task: QueryTask, proofs: list[Mapping]) -> tuple[list[str], dict] | None:
    cell_ids = {proof["source_id"] for proof in proofs}
    if len(cell_ids) != 4 or any(proof["unit"] not in _UNIT_SCALE for proof in proofs):
        return None
    for current, prior in ((proofs[0], proofs[1]), (proofs[2], proofs[3])):
        if _fold(current["label"]) != _fold(prior["label"]):
            return None
    formula = task.parameters.formula
    with localcontext() as decimal_context:
        decimal_context.prec = 100
        a, a_prior, b, b_prior = [Decimal(p["value"]) * _UNIT_SCALE[p["unit"]] for p in proofs]
        if formula == "compare_absolute_changes":
            unit = _unit(task.constraints.unit) if task.constraints.unit else proofs[0]["unit"]
            if not unit:
                return None
            amounts = [(a - a_prior) / _UNIT_SCALE[unit], (b - b_prior) / _UNIT_SCALE[unit]]
            left, right = (_proof_metric(proofs[index]) for index in (0, 2))
            lines = []
            for metric, value in zip((left, right), amounts, strict=True):
                direction = "tăng" if value > 0 else "giảm" if value < 0 else "giữ nguyên"
                number = format(abs(value), ",f").translate(_VI_NUMBER_SEPARATORS)
                change = f"{direction} {number} {_UNIT_LABEL[unit]}" if value else direction
                lines.append(f"{metric} {change}.")
            magnitudes = list(map(abs, amounts))
            winner = None if magnitudes[0] == magnitudes[1] else magnitudes.index(max(magnitudes))
            lines.append("Hai khoản biến động bằng nhau về độ lớn." if winner is None else
                         f"{(left, right)[winner]} biến động nhiều hơn về số tiền.")
            return lines, {"formula": formula, "unit": unit,
                           "changes": [str(value) for value in amounts], "larger_metric": winner}
        if b <= 0 or b_prior <= 0:
            return None
        if formula == "magnitude_share_change":
            a, a_prior = abs(a), abs(a_prior)
        current, prior = a * 100 / b, a_prior * 100 / b_prior
        change = current - prior
        shown = [format(value, ".4f").replace(".", ",") for value in (current, prior, abs(change))]
        current_day, prior_day = (date.fromisoformat(proofs[index]["day"]) for index in (0, 1))
        lines = [f"Tỷ lệ kỳ kết thúc {current_day:%d/%m/%Y}: {shown[0]}%.",
                 f"Tỷ lệ kỳ kết thúc {prior_day:%d/%m/%Y}: {shown[1]}%."]
        direction = "Tăng" if change > 0 else "Giảm"
        lines.append(f"{direction} {shown[2]} điểm phần trăm." if change else "Tỷ lệ giữ nguyên.")
        return lines, {"formula": formula, "unit": "percentage_point",
                       "current_percent": str(current), "prior_percent": str(prior),
                       "value": str(change)}


def _publish_verified_set(task, public, targets, proofs, arithmetic, *, include_amount_change=False):
    """Publish every requested cell and only contract-defined arithmetic."""
    preserved = []
    if task.operation in {"narrative", "explain", "general"}:
        preserved = [
            text for text in re.split(r"(?<=[.!?])\s+|\n+", str(public.get("answer", "")))
            if text.strip() and not has_numeric_claim(public, text)
        ]
    answers, citations = [], []
    show_change = (
        task.operation == "compare" and task.parameters.comparison == "percent_change"
        and (task.parameters.baseline == "comparison_interval" or include_amount_change)
    )
    detail = (task.operation == "lookup" and len(proofs) == 1
              or task.operation == "compare" and task.parameters.comparison == "side_by_side"
              or show_change)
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
        formula = value["parameters"]["formula"]
        calculated = arithmetic(QueryTask.model_validate(value), proofs)
        if show_change:
            value["parameters"]["formula"] = "subtract"
            if _unit(value["constraints"]["unit"]) not in _UNIT_SCALE:
                value["constraints"]["unit"] = None
            change = arithmetic(QueryTask.model_validate(value), proofs)
            if change is None or change[1] is None:
                return False
            delta, unit = Decimal(change[0]), _UNIT_LABEL[change[1]]
            shown = format(abs(delta), ",f").translate(_VI_NUMBER_SEPARATORS)
            direction = "Tăng" if delta > 0 else "Giảm" if delta < 0 else "Không thay đổi"
            conclusion = f"{direction} {shown} {unit}" if delta else direction
            if calculated:
                rate = format(Decimal(calculated[0]), "+.2f").replace(".", ",")
                answers.insert(0, f"{conclusion} so với cùng kỳ. Tỷ lệ thay đổi: {rate}%.")
            elif Decimal(proofs[1]["value"]) == 0:
                answers.insert(0, f"{conclusion} so với cùng kỳ. Số gốc bằng 0 nên chưa tính được tỷ lệ.")
            else:
                return False
        elif calculated is None:
            return False
        else:
            number, unit = calculated
            if unit is None:
                answers.append(f"Chênh lệch theo số in trong bảng là {number}. Chưa xác minh đơn vị của bảng.")
            else:
                answers.append(f"Kết quả so sánh theo thứ tự đã yêu cầu: {number} {unit}.")
        if calculated and calculated[1] is not None:
            calculation = {
                "value": calculated[0], "unit": calculated[1], "formula": formula,
                "operand_proofs": proofs, "operand_order": [proof["source_id"] for proof in proofs],
            }
            if show_change:
                calculation["absolute_change"] = {"value": change[0], "unit": change[1]}
            public["calculation"] = calculation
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
            financial_stop="pdf_unavailable",
            warnings=[code, "financial_worker_timeout"],
        )
    if error.status == 429:
        answer = (
            "Bộ xử lý báo cáo đang khởi động. Bạn có thể thử lại sau."
            if code == "FINANCIAL_REPORT_WORKER_WARMING"
            else "Bộ xử lý báo cáo đang bận. Bạn có thể thử lại sau."
        )
        return _result(
            task, "unavailable", answer, financial_stop="pdf_unavailable", warnings=[code],
        )
    if code == "FINANCIAL_REPORT_NOT_FOUND":
        return _result(
            task, "source_limited", "Kho chưa có báo cáo đã chọn.",
            financial_stop="report_missing",
            warnings=[code],
        )
    if code in {"FINANCIAL_REPORT_PLANNED_PROTOCOL_UNAVAILABLE", "FINANCIAL_REPORT_PLANNED_PROTOCOL_INVALID"}:
        return _result(
            task, "unavailable", "Bộ phân tích báo cáo chưa hoàn tất đường xử lý câu hỏi này.",
            financial_stop="analysis_unavailable", warnings=[code],
        )
    if code in {"FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH",
                "FINANCIAL_REPORT_PLAN_SOURCE_CONTEXT_UNRESOLVED"}:
        return _result(
            task, "source_limited", "Chưa xác nhận được kỳ hoặc phạm vi của báo cáo để đọc PDF.",
            financial_stop="report_unresolved",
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
        return _result(
            task, "review_required", answer, financial_stop="report_unresolved", warnings=[code],
        )
    return _result(
        task, "unavailable", "Chưa đọc được nguồn PDF. Bạn có thể thử lại sau.",
        financial_stop="pdf_unavailable",
        warnings=[code],
    )


def _partial_numeric(task, inputs, explanation, warning):
    verified = [item for item in inputs if item.get("verified_numeric")]
    interrupted = next((item for item in inputs if item.get("status") == "unavailable"), None)
    details = interrupted["answer"] if interrupted else None
    warnings = list(dict.fromkeys(
        [item for result in inputs for item in result.get("warnings", [])] + [warning]
    ))
    sources = [item["financial"] for item in verified]
    sources.extend(
        item["financial"] for item in inputs
        if not item.get("verified_numeric") and item.get("financial", {}).get("candidate_sources")
    )
    financial = {"financial": sources[0], "source_turns": sources} if sources else {}
    stop = (interrupted or {}).get("financial_stop") or "insufficient_evidence"
    if verified:
        paragraphs = [*(item["answer"] for item in verified), explanation]
        if details:
            paragraphs.append(details)
        return _result(
            task, "partial", "\n\n".join(paragraphs), warnings=warnings,
            financial_stop=stop,
            **financial,
            verified_numerics=[item["verified_numeric"] for item in verified],
        )
    if interrupted:
        if not financial and (public := interrupted.get("financial")):
            financial["financial"] = public
        return _result(
            task, "unavailable", details, warnings=warnings, financial_stop=stop, **financial,
        )
    status = (
        "source_limited" if any(item.get("status") == "source_limited" for item in inputs)
        else "review_required"
    )
    return _result(task, status, explanation, warnings=warnings, financial_stop=stop, **financial)


def _balance_equity_total(task, candidates, question):
    """Disambiguate a balance-sheet total and its identically labelled subtotal."""
    constraints = task.constraints
    names = {"von chu so huu", "tong von chu so huu", "nguon von chu so huu"}
    if (
        len(candidates) != 2 or len(task.metrics) != 1
        or constraints.row_code or constraints.section_ref or constraints.exclude
        or not metric_names(task.metrics[0]) & names
        or re.search(r"\b(?:400|410)\b", question or task.interpreted_question)
    ):
        return candidates
    by_code = {row.get("code"): row for row in candidates}
    if set(by_code) != {"400", "410"}:
        return candidates
    total, subtotal = by_code["400"], by_code["410"]
    shared = ("heading", "day", "scope", "unit", "page", "table_id", "col")
    if (
        all(total.get(key) not in (None, "") and total[key] == subtotal.get(key) for key in shared)
        and "bang can doi ke toan" in _fold(total["heading"])
        and all(metric_names(row.get("label", "")) & names for row in candidates)
        and all(isinstance(row.get("row"), int) and row.get("source_id") for row in candidates)
        and total["row"] < subtotal["row"] and total["source_id"] != subtotal["source_id"]
        and _source_amount(total.get("quote")) is not None
        and _source_amount(total["quote"]) == _source_amount(subtotal.get("quote"))
    ):
        return [total]
    return candidates


class FinancialTaskExecutor:
    def __init__(
        self, reports: FinancialReports, owner: str, deadline: float, *, as_of: date | None = None,
        defer_scalar_composition: bool = False, original_question: str | None = None,
    ):
        if not owner or not isinstance(deadline, (int, float)):
            raise ValueError("Financial tasks require an authorized owner and monotonic deadline")
        self.reports, self.owner, self.deadline = reports, owner, deadline
        self.as_of = as_of or date.today()
        self.defer_scalar_composition = defer_scalar_composition
        self.original_question = original_question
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
                financial_stop="pdf_unavailable",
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
                "Chưa đọc hoặc kiểm chứng được nguồn PDF.",
                financial_stop="pdf_unavailable",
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
            if task.parameters.formula == "multiply" and _explicit_factor(
                task, self.original_question or "",
            ) is None:
                return _result(
                    task, "review_required", "Cần một hệ số nhân ghi rõ trong câu hỏi.",
                    warnings=["financial_calculation_factor_unverified"],
                )
            if task.operation == "calculate" and task.expression is not None:
                return self._calculate_expression(task, limit, stopped, inputs)
            if task.operation == "calculate" and task.depends_on:
                return self._calculate(task, dependencies)
            if task.operation == "calculate":
                if task.parameters.formula in FINANCIAL_MULTI_POINT_FORMULAS:
                    return self._calculate_multi_point(task, limit, stopped, inputs)
                if task.parameters.formula in FINANCIAL_TWO_PERIOD_FORMULAS | {"compare_growth_windows"}:
                    return self._calculate_grouped(task, limit, stopped, inputs)
                return self._calculate_bound(task, limit, stopped, inputs)
            if task.operation == "reported_attribution":
                return self._reported_profit_attribution(task, limit, stopped, inputs)
            latest_lookup = _undated_latest_lookup(task)
            if latest_lookup and (len(task.metrics) == 1 or not task.metrics and task.constraints.row_code):
                return self._lookup_latest(task, limit, stopped, inputs)
            with financial_stage("bind_document"):
                document, reason = _bind_document(
                    self.reports, task, self.original_question, as_of=self.as_of,
                )
            if document is None:
                if (
                    reason in {
                        "financial_source_constraints_unavailable", "financial_report_ambiguous",
                    }
                    and task.operation == "lookup" and len(task.metrics) == 1
                    and (task.time_scope.date or task.time_scope.start)
                    and callable(getattr(self.reports, "lookup_evidence", None))
                    and (recovered := self._recover_unbound_lookup(task))
                ):
                    return recovered
                return self._binding_failure(task, reason)
            if task.operation == "report_overview":
                return self._overview(task, document, limit, stopped)
            if task.operation == "reported_comparison":
                public = answer_reported_comparison_bases(
                    self.reports, self.owner, document, task,
                )
                if public is None:
                    return _result(
                        task, "source_limited",
                        "Chưa đối chiếu được đầy đủ các bảng và phần giải thích cho hai cơ sở so sánh.",
                        warnings=["financial_comparison_bases_unverified"],
                    )
                return _result(
                    task, "complete", public["answer"], financial=public,
                    comparison_proof=public["comparison_proof"],
                    dataset_snapshot_id="financial_report",
                )
            if task.operation == "compare" and (targets := _numeric_targets(task)):
                self._lookup_comparison_operands(task, targets, document, limit, stopped, inputs)
                return self._compare(task, targets, inputs)
            if (
                task.operation == "lookup" and task.time_scope.kind == "unspecified"
                and task.constraints.table == "statement_of_financial_position"
                and (role := balance_column_role(task.constraints.column))
            ):
                return self._lookup_balance_column(task, document, role)
            if task.operation == "lookup":
                if latest_lookup and len(task.metrics) > 1:
                    return self._lookup_latest_group(task, document, limit, stopped, inputs)
                if (targets := _numeric_targets(task)) and len(targets) > 1:
                    return self._lookup_group(task, targets, document, limit, stopped, inputs)
                return self._lookup(task, document)
            return self._ask(task, document, financial_question_from_task(task))
        finally:
            self._lock.release()

    def _overview(self, task, document, limit, stopped):
        closing = _edition_end(self.reports, document)
        entry = _registered_entry(self.reports, document)
        rows = _rows(entry)
        report_period = (entry.get("report_period") or {}).get("value") or {}
        opening = _day(report_period.get("start"))
        results, missing = [], []
        for table, metric in _OVERVIEW_METRICS:
            if stopped.is_set() or monotonic() >= limit:
                missing.append(metric)
                continue
            target = task.model_copy(update={
                "operation": "lookup", "metrics": [metric],
                "constraints": task.constraints.model_copy(update={"table": table}),
            })
            candidates = [
                (resolved, row["source_id"]) for row in rows
                if row.get("day") == closing.isoformat()
                and (resolved := _dated_lookup(target, row, closing))
                and (table == "statement_of_financial_position" and resolved.time_scope.date
                     or table != "statement_of_financial_position" and resolved.time_scope.start)
                and _row_matches(resolved, row, printed_names=True)
            ]
            if table != "statement_of_financial_position" and candidates:
                requested_start = task.time_scope.start or opening
                if not requested_start or not any(
                    resolved.time_scope.start == requested_start for resolved, _ in candidates
                ):
                    requested_start = min(resolved.time_scope.start for resolved, _ in candidates)
                candidates = [(resolved, source_id) for resolved, source_id in candidates
                              if resolved.time_scope.start == requested_start]
            if len(candidates) == 1:
                resolved, source_id = candidates[0]
                if item := self._publish_lookup(
                    resolved, document, source_id, printed_names=True,
                ):
                    results.append(item)
                    continue
            missing.append(metric)
        if not results:
            return _result(
                task, "source_limited",
                "Đã tìm được báo cáo nhưng chưa xác minh được các chỉ tiêu chính trong PDF.",
                warnings=["financial_overview_cells_unavailable"],
            )
        proofs = [item["verified_numeric"] for item in results]
        sources = [item["financial"] for item in results]
        title = document.get("title") or document["ticker"]
        paragraphs = [f"Tổng quan {title}, kỳ kết thúc ngày {closing:%d/%m/%Y}."]
        paragraphs.extend(
            "- " + _lookup_answer(proof, Decimal(proof["value"]), proof["unit"])[0]
            for proof in proofs
        )
        if missing:
            paragraphs.append(
                "Chưa xác minh được " + ", ".join(missing).lower() + " trong báo cáo này.",
            )
        return _result(
            task, "partial" if missing else "complete", "\n".join(paragraphs),
            financial=sources[0], source_turns=sources, verified_numerics=proofs,
            publication_validation={"valid": True, "source_ids": [proof["source_id"] for proof in proofs]},
            dataset_snapshot_id="financial_report",
        )

    def _reported_profit_attribution(self, task, limit, stopped, inputs):
        ticker = task.entities[0].ticker
        requested = (ATTRIBUTION_INPUTS if task.parameters.comparison == "side_by_side"
                     else ATTRIBUTION_INPUTS[:3])
        documents = _issuer_documents(self.reports, ticker, pinned_id=task.constraints.document_id)
        selected = {}
        for scope in dict.fromkeys(scope for scope, _, _ in requested):
            matches = [doc for doc in documents
                       if doc.get("catalog_scope", doc.get("report_scope")) == scope
                       and _edition_end(self.reports, doc) == task.time_scope.end
                       and (scope != "consolidated" or task.constraints.document_id in {None, doc["document_id"]})]
            if len(matches) != 1:
                message = f"Chưa xác định được đúng một BCTC {_REPORT_SCOPE_LABEL[scope]} cùng kỳ của {ticker}."
                inputs.append(_result(task, "source_limited", message,
                                      warnings=["financial_attribution_edition_unavailable"]))
                continue
            doc = matches[0]
            selected[scope] = doc, registered_source_rows(self.reports, doc)
        proofs, turns = [], []
        for scope, code, metric in requested:
            if scope not in selected:
                continue
            if stopped.is_set() or monotonic() >= limit:
                raise ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT")
            document, rows = selected[scope]
            target = task.model_copy(update={
                "operation": "lookup", "metrics": [metric], "parameters": TaskParameters(),
                "constraints": task.constraints.model_copy(update={
                    "scope": scope, "row_code": code, "document_id": document["document_id"],
                }),
            })
            candidates = preferred_candidates(target, rows, printed_names=True)
            if len(candidates) != 1:
                continue
            result = self._publish_lookup(
                target, document, candidates[0]["source_id"], catalog=True, printed_names=True,
            )
            if result and result.get("verified_numeric"):
                inputs.append(result)
                proofs.append(result["verified_numeric"])
                turns.append(result["financial"])
        if len(proofs) != len(requested) or not (reconciled := reconcile_profit_attribution(proofs)):
            reasons = " ".join(item["answer"] for item in inputs if item["status"] == "source_limited")
            explanation = (
                reasons or "Chưa đối chiếu được đầy đủ phần lãi sau thuế phân bổ trong đúng kỳ báo cáo."
            )
            return _partial_numeric(task, inputs, explanation, "financial_attribution_unverified")
        answer, calculation = reconciled
        return _result(
            task, "complete", answer, financial=turns[0], source_turns=turns,
            verified_numerics=proofs, calculation=calculation,
            publication_validation={"valid": True, "source_ids": [proof["source_id"] for proof in proofs]},
            dataset_snapshot_id="financial_report",
        )

    def _binding_failure(self, task, reason):
        if reason == "financial_report_ambiguous":
            return _result(
                task, "clarify", "Bạn muốn dùng báo cáo nào cho chỉ tiêu và kỳ đã nêu?",
                warnings=[reason],
            )
        if reason != "financial_report_edition_unavailable":
            return _result(
                task, "source_limited",
                "Chưa xác định được báo cáo phù hợp với kỳ hoặc phạm vi đã yêu cầu.",
                financial_stop="report_unresolved", warnings=[reason],
            )
        ticker = task.entities[0].ticker
        documents = _issuer_documents(self.reports, ticker)
        edition = next((
            description for question in (self.original_question, task.interpreted_question)
            if question and (description := describe_requested_report_edition(documents, question))
        ), None)
        if edition is None and (annual := _annual_operand_edition(task, self.original_question)):
            edition = annual.rsplit("năm ", 1)[-1]
            edition = f"năm {edition}"
        scope = _REPORT_SCOPE_LABEL.get(task.constraints.scope)
        name = next((doc["company_name"] for doc in documents if doc.get("company_name")), None)
        issuer = f"{name} ({ticker})" if name and name != ticker else ticker
        description = " ".join(part for part in ("BCTC", scope, edition) if part)
        answer = f"Kho hiện chưa có {description} của {issuer}"
        if edition is None and task.time_scope.date:
            answer += f" cho ngày {task.time_scope.date:%d/%m/%Y}"
        answer += "."
        result = _result(
            task, "source_limited", answer,
            financial_stop="report_missing", warnings=[reason],
        )
        if alternative := self._available_alternative(task, documents):
            result["financial_alternative"] = alternative
        return result

    def _available_alternative(self, task, documents):
        scope = task.constraints.scope
        if (
            task.operation != "lookup" or len(task.metrics) != 1
            or task.time_scope.date is None or scope not in {"separate", "consolidated"}
        ):
            return None
        possible = []
        for doc in documents:
            period = doc.get("period")
            end = _day(doc.get("period_end"))
            if not period or not end or end > self.as_of or end >= task.time_scope.date:
                continue
            target = task.model_copy(update={"time_scope": TimeScope(kind="date", date=end)})
            entry = _registered_entry(self.reports, doc)
            if entry and any(_row_matches(target, row, printed_names=True) for row in _rows(entry)):
                possible.append((end, doc))
        if not possible:
            return None
        latest = max(end for end, _doc in possible)
        latest_docs = [doc for end, doc in possible if end == latest]
        if len(latest_docs) != 1:
            return None
        doc = latest_docs[0]
        question = (
            f"Theo {doc['period']} của {doc['ticker']}, {task.metrics[0]} "
            f"tại ngày {latest:%d/%m/%Y} là bao nhiêu?"
        )
        editions = filter_requested_report_editions(documents, question)
        if not editions or [item["document_id"] for item in editions] != [doc["document_id"]]:
            return None
        return {
            "document_id": doc["document_id"], "title": doc["title"],
            "period_end": latest.isoformat(), "question": question,
        }

    def _recover_unbound_lookup(self, task):
        candidates, _ = _documents_for_task(self.reports, task, self.original_question)
        documents = [
            document for document in candidates
            if (entry := _registered_entry(self.reports, document)) is not None
            and _document_supports(task, entry, for_search=True)
        ]
        # A broad search can silently select the wrong edition. Require a
        # tighter report request when too many eligible PDFs remain.
        if len(documents) > 3:
            return _result(
                task, "clarify", "Có nhiều báo cáo phù hợp. Bạn muốn xem loại báo cáo nào?",
                warnings=["financial_report_ambiguous"],
            )
        found = []
        for document in documents:
            waiting = report_wait.get()
            if waiting and (waiting[1].is_set() or waiting[0] - monotonic() < 1):
                found.append(_report_failure(
                    task, ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT"),
                ))
                break
            try:
                result = self._recover_lookup(task, document)
            except ReportError as error:
                result = _report_failure(task, error)
            if result is not None:
                found.append(result)
            if sum(bool(item.get("verified_numeric")) for item in found) >= 2:
                break
        verified = [item for item in found if item.get("verified_numeric")]
        if len(verified) > 1 or (
            verified and any(item["status"] == "unavailable" for item in found)
        ):
            return _result(
                task, "clarify", "Bạn muốn dùng báo cáo nào cho chỉ tiêu và kỳ đã nêu?",
                warnings=["financial_report_ambiguous"],
            )
        return (verified or found or [None])[0]

    def _lookup_latest(self, task, limit, stopped, inputs):
        ticker = task.entities[0].ticker if len(task.entities) == 1 else None
        if not ticker:
            code = task.entities[0].mention if len(task.entities) == 1 else ""
            return _result(
                task, "source_limited",
                f"Kho báo cáo tài chính hiện chưa có báo cáo đăng ký cho mã {code}."
                if re.fullmatch(r"[A-Z][A-Z0-9]{2,5}", code) else
                "Chưa xác định được doanh nghiệp để tra báo cáo.",
                warnings=["financial_entity_unresolved"],
            )
        documents, error = _documents_for_task(self.reports, task, self.original_question)
        if error == "financial_report_edition_unavailable":
            return self._binding_failure(task, error)
        candidates = []
        for document in documents:
            entry = _registered_entry(self.reports, document)
            if not entry:
                continue
            direct = _document_supports(task, entry)
            if direct or _document_supports(task, entry, for_search=True):
                candidates.extend(
                    (document, resolved, row, direct and _row_matches(resolved, row))
                    for resolved, row in _latest_targets(
                        self.reports, task, document, self.as_of, printed_names=True,
                    )
                )
        if not candidates:
            return _result(
                task, "source_limited",
                f"Chưa tìm được ô số đã xác minh cho chỉ tiêu được hỏi trong báo cáo {ticker}.",
                warnings=["financial_latest_source_unavailable"],
            )
        latest = max(resolved.time_scope.date or resolved.time_scope.end
                     for _, resolved, _, _ in candidates)
        top = {
            (doc["document_id"], row["source_id"]): (doc, resolved, row, direct)
            for doc, resolved, row, direct in candidates if
            (resolved.time_scope.date or resolved.time_scope.end) == latest
        }
        if len(top) != 1:
            periods = {resolved.time_scope.start for _, resolved, _, _ in top.values()}
            same_report = len({doc_id for doc_id, _ in top}) == 1
            if (
                same_report and len(periods) == 2 and None not in periods
                and date(latest.year, 1, 1) in periods
            ):
                start = max(period for period in periods if period is not None)
                return _result(
                    task, "source_limited",
                    f"Bạn muốn số riêng kỳ {start:%d/%m/%Y}–{latest:%d/%m/%Y} "
                    f"hay số lũy kế từ đầu năm đến {latest:%d/%m/%Y}?",
                    warnings=["financial_latest_period_ambiguous"],
                )
            return _result(
                task, "source_limited",
                "Có nhiều ô hoặc phạm vi báo cáo phù hợp với chỉ tiêu này. "
                "Mình chưa chọn được một số duy nhất để trả lời.",
                warnings=["financial_latest_source_ambiguous"],
            )
        document, resolved, row, direct = next(iter(top.values()))
        source_id = row["source_id"]
        # Keep the verified publication available even when the model or worker
        # runs out of its smaller drafting budget.
        verified = (
            self._recover_lookup(resolved, document) if not direct
            else self._publish_lookup(resolved, document, source_id, catalog=True)
        )
        if verified and not verified.get("verified_numeric"):
            return verified
        if not verified:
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
        verified["financial"].setdefault("request_context", {}).update({
            "period_selection": "latest_verified_cell",
            "resolved_date": latest.isoformat(),
            "period_notice": notice,
            "answer_path": "verified_cell_fallback",
        })
        if self.defer_scalar_composition:
            return verified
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

    def _lookup(self, task, document, *, exact_operand=False):
        original = self.original_question or task.interpreted_question
        if (
            task.time_scope.kind == "date" and task.time_scope.date and len(task.metrics) == 1
            and inventory_collateral_intent(original)
            and (kind := inventory_operand_kind(task.metrics[0]))
        ):
            words = _fold(original)
            if evidence := publish_inventory_operand(
                self.reports, self.owner, document, kind=kind, day=task.time_scope.date,
                scope=task.constraints.scope, section_ref=task.constraints.section_ref,
                allow_opening_label=(
                    bool(re.search(r"\bdau nam\b", words))
                    and not re.search(r"\b(?:cuoi nam|31 0?12)\b", words)
                ),
            ):
                public, proof = evidence
                return _result(
                    task, "complete", public["answer"], financial=public, verified_numeric=proof,
                )
            return _result(
                task, "source_limited",
                "Chưa xác minh được giá trị tại đúng kỳ trong thuyết minh hàng tồn kho.",
                financial_stop="insufficient_evidence", warnings=["inventory_collateral_source_unverified"],
            )
        if task.time_scope.date or task.time_scope.start:
            with financial_stage("select_cells"):
                entry = _registered_entry(self.reports, document)
                rows = _candidate_rows(self.reports, task, document, entry or {})
                resolved = task if exact_operand else _reconcile_printed_metric(
                    task, self.original_question, rows,
                )
                use_printed_names = exact_operand or resolved is not task or bool(
                    resolved.constraints.section_ref,
                )
                task = resolved
                candidates = preferred_candidates(task, rows, printed_names=use_printed_names)
                if not exact_operand:
                    candidates = _balance_equity_total(task, candidates, self.original_question)
            if (
                not exact_operand and not candidates and len(task.metrics) == 1
                and "vay ngan han" in metric_names(task.metrics[0])
                and not (task.constraints.section_ref or task.constraints.row_code or task.constraints.exclude)
                and not re.search(r"\b(?:chi tinh|ngoai tru|khong gom|khong tinh|loai tru)\b",
                                  _fold(self.original_question or task.interpreted_question))
            ):
                aggregate = task.model_copy(update={"metrics": ["Vay và nợ thuê tài chính ngắn hạn"]})
                registered = preferred_candidates(aggregate, rows, printed_names=True)
                if len(registered) == 1 and registered[0].get("code") in {"311", "320", "321"}:
                    task, candidates, use_printed_names = aggregate, registered, True
            if len(candidates) == 1 and (result := self._publish_lookup(
                task, document, candidates[0]["source_id"],
                catalog=bool(task.constraints.section_ref or candidates[0].get("source_kind")),
                printed_names=use_printed_names,
            )):
                return result
            if task.constraints.section_ref and task.constraints.unit:
                printed = task.model_copy(update={
                    "constraints": task.constraints.model_copy(update={"unit": None}),
                })
                matches = [
                    row for row in rows if _has_printed_amount(printed, row)
                    and _row_matches(printed, row, printed_names=True)
                ]
                if len(matches) == 1 and (result := self._publish_lookup(
                    printed, document, matches[0]["source_id"], catalog=True, printed_names=True,
                )):
                    result["task"] = task.model_dump(mode="json")
                    result["status"] = result["financial"]["status"] = "partial"
                    return result
            if result := self._verified_split_lookup(task, document):
                return result
            if (
                (task.time_scope.start or self.reports.settings.financial_reports_targeted_retry)
                and (verified := self._retry_registered_lookup(task, document))
                and verified.get("verified_numeric")
            ):
                return verified
            if len(task.metrics) == 1 and (recovered := self._recover_lookup(task, document)):
                return recovered
        return self._ask(task, document, financial_question_from_task(task))

    def _recover_lookup(self, task, document):
        search = getattr(self.reports, "lookup_evidence", None)
        waiting = report_wait.get()
        if not callable(search) or waiting is None:
            return None
        limit, stopped = waiting
        question = task.interpreted_question
        searches = dict.fromkeys([task.financial_search_query or question, question])
        entry = _registered_entry(self.reports, document)
        if entry is None:
            return None
        compact_rows = _rows(entry)
        projected = None
        rejection = None
        wrong_period = None
        repaired = False
        searched = False
        references = {}
        selected_refs = []
        for search_query in searches:
            if stopped.is_set() or limit - monotonic() < 1:
                break
            try:
                passages = search(document["document_id"], search_query)
            except ReportError as error:
                return self._retain_lookup_references(
                    task, document, references.values(), selected_refs,
                    _report_failure(task, error),
                )
            searched = True
            rows = _lookup_evidence_rows(task, passages, compact_rows)
            if not any(_row_matches(task, row, printed_names=True) for row in rows):
                source_rows = compact_rows
                if not any(_row_matches(task, row, printed_names=True) for row in source_rows):
                    if projected is None:
                        projected = {
                            row["source_id"]: row
                            for row in registered_source_rows(self.reports, document)
                            if row.get("period_status") == "VERIFIED"
                        }
                        for row in compact_rows:
                            projected.setdefault(row["source_id"], row)
                    source_rows = projected.values()
                passages = _anchor_search_passages(
                    self.reports, document, task, search_query, passages, source_rows,
                )
                rows = _lookup_evidence_rows(task, passages, source_rows)
            for passage in _lookup_reference_passages(task, passages, rows):
                references.setdefault(passage["source_id"], passage)
            if not rows and not references:
                continue
            reason = rejection
            if reason:
                rows = [row for row in rows if row["source_id"] != reason["source_id"]]
                if not rows:
                    continue
            by_id = {row["source_id"]: row for row in rows}
            options = [_lookup_cell_option(row) for row in rows]
            checked_ids = [
                row["source_id"] for row in rows if _row_matches(task, row, printed_names=True)
            ]
            if stopped.is_set() or (remaining := limit - monotonic()) < 1:
                break
            source_recovery = "structured_pdf_search"
            try:
                context = task.model_dump(
                    mode="json", include={"entities", "metrics", "time_scope", "constraints"},
                )
                context["question_for_this_cell"] = question
                if reason:
                    context["previous_rejection"] = reason
                selection = financial_ai_dialogue.select_lookup_cell(
                    self.reports.settings, self.original_question or question, context,
                    options, passages, timeout=min(8.0, remaining - 0.3),
                )
                source_id, related = _lookup_selection(selection)
                selected_refs.extend(related)
                if (
                    not repaired and source_id in by_id
                    and not _row_matches(task, by_id[source_id], printed_names=True)
                    and checked_ids
                    and not stopped.is_set() and (remaining := limit - monotonic()) >= 1
                ):
                    repaired = True
                    rejection = {
                        "source_id": source_id, "reason": "cell_does_not_match_request",
                    }
                    wrong_period = _lookup_period_mismatch(task, by_id[source_id]) or wrong_period
                    context["previous_rejection"] = rejection
                    by_id.pop(source_id)
                    options = [item for item in options if item["source_id"] != source_id]
                    selection = financial_ai_dialogue.select_lookup_cell(
                        self.reports.settings, self.original_question or question, context,
                        options, passages, timeout=min(7.0, remaining - 0.3),
                    )
                    source_id, related = _lookup_selection(selection)
                    selected_refs.extend(related)
            except (GeminiRateLimitError, GeminiUnavailable, TimeoutError):
                if len(checked_ids) != 1 or stopped.is_set() or monotonic() >= limit:
                    result = _result(
                        task, "unavailable",
                        "Đã đọc các đoạn trong PDF. Bước phân tích chưa hoàn tất.",
                        financial_stop="analysis_unavailable",
                        warnings=["financial_lookup_evidence_ai_unavailable"],
                    )
                    return self._retain_lookup_references(
                        task, document, references.values(), [], result,
                    )
                source_id = checked_ids[0]
                source_recovery = "structured_pdf_search_verified_cell_during_ai_outage"
            except ValueError:
                source_id = None
            if source_id not in checked_ids:
                bad_cell = source_id in by_id
                if bad_cell:
                    wrong_period = _lookup_period_mismatch(task, by_id[source_id]) or wrong_period
                if bad_cell or rejection is None:
                    rejection = {
                        "source_id": source_id,
                        "reason": (
                            "cell_does_not_match_request" if bad_cell else "no_selected_cell"
                        ),
                    }
                if len(checked_ids) == 1 and not stopped.is_set() and monotonic() < limit:
                    source_id = checked_ids[0]
                    source_recovery = "structured_pdf_search_verified_cell_after_model_selection"
            if source_id in checked_ids:
                if published := self._publish_lookup(
                    task, document, source_id, catalog=True, printed_names=True,
                ):
                    published["financial"]["request_context"] = {
                        "source_recovery": source_recovery, "search_query": search_query,
                        "selected_source_id": source_id,
                    }
                    if rejection:
                        published["financial"]["request_context"]["rejected_cell"] = rejection
                    return published
                if rejection is None:
                    rejection = {"source_id": source_id, "reason": "source_could_not_be_published"}
        if not searched:
            return None
        result = _result(
            task, "review_required", _unverified_lookup_text(task, document, wrong_period),
            financial_stop="insufficient_evidence",
            warnings=["financial_lookup_evidence_unverified"],
        )
        if rejection:
            result["source_recovery"] = {"status": "rejected", **rejection}
        return self._retain_lookup_references(
            task, document, references.values(), selected_refs, result,
        )

    def _retain_lookup_references(self, task, document, references, selected_ids, result):
        save = getattr(self.reports, "save_related_evidence", None)
        if not callable(save) or not (passages := list(references)):
            return result
        try:
            public = save(
                self.owner, document["document_id"], task, passages, result["answer"],
                status="temporarily_unavailable"
                if result["status"] == "unavailable" else "insufficient_evidence",
                selected_ids=selected_ids or None,
                financial_stop=result["financial_stop"],
            )
        except (ReportError, *_SOURCE_ERRORS):
            return result
        if public.get("candidate_sources"):
            result["financial"] = public
        return result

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

    def _publish_lookup(self, task, document, source_id, *, catalog=False, printed_names=False):
        publish = getattr(self.reports, "answer_registered_cell", None)
        if not callable(publish):
            return None
        options = {"include_source_catalog": True} if catalog else {}
        if task.constraints.section_ref and not task.constraints.unit:
            options["allow_unstated_unit"] = True
        public = publish(self.owner, document["document_id"], source_id, **options)
        if public is not None and (proof := _certified_numeric(
            self.reports, task, document, public, printed_names=printed_names,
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

    def _lookup_operands(self, targets, document, limit, stopped, inputs, *, exact_operand=False):
        for target in targets:
            if stopped.is_set() or monotonic() >= limit:
                if not stopped.is_set():
                    inputs.append(_report_failure(
                        target, ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT"),
                    ))
                break
            try:
                result = self._lookup(target, document, exact_operand=exact_operand)
            except ReportError as error:
                result = _report_failure(target, error)
            except _SOURCE_ERRORS:
                result = _result(
                    target, "source_limited", "Chưa kiểm chứng được ô trong báo cáo đã chọn.",
                    warnings=["financial_source_verification_failed"],
                )
            inputs.append(result)

    def _lookup_group(self, task, targets, document, limit, stopped, inputs):
        self._lookup_operands(targets, document, limit, stopped, inputs)
        return self._group_lookup_result(task, inputs, len(targets))

    def _lookup_comparison_operands(self, task, targets, document, limit, stopped, inputs):
        """Keep verified comparative columns; look up a missing period in its own edition."""
        if (
            task.constraints.document_id or len(targets) != 2 or len(task.metrics) != 1
            or targets[0].time_scope.kind != targets[1].time_scope.kind
        ):
            self._lookup_operands(targets, document, limit, stopped, inputs)
            return
        periods = [target.time_scope.date or target.time_scope.end for target in targets]
        if not all(periods) or periods[0] == periods[1]:
            self._lookup_operands(targets, document, limit, stopped, inputs)
            return

        shared_entry = _registered_entry(self.reports, document) or {}
        shared_scope = task.constraints.scope
        if shared_scope == "unspecified":
            shared_scope = document.get("catalog_scope") or document.get("report_scope")
        if not shared_scope:
            scopes = {row["scope"] for row in _rows(shared_entry) if row.get("scope")}
            shared_scope = next(iter(scopes)) if len(scopes) == 1 else None
        if not shared_scope:
            self._lookup_operands(targets, document, limit, stopped, inputs)
            return
        documents, _ = _documents_for_task(self.reports, task, self.original_question)
        for target, closing in zip(targets, periods, strict=True):
            if stopped.is_set() or monotonic() >= limit:
                self._lookup_operands([target], document, limit, stopped, inputs)
                break
            chosen = document
            candidates = preferred_candidates(
                target, _candidate_rows(self.reports, target, document, shared_entry),
                printed_names=True,
            )
            if not candidates and closing <= self.as_of:
                # Only another edition closing on this date may supply the missing operand.
                # Passing the same target preserves the metric, exact interval, and source constraints.
                choices = []
                for candidate in documents:
                    if candidate["document_id"] == document["document_id"]:
                        continue
                    if _edition_end(self.reports, candidate) != closing:
                        continue
                    if shared_scope in {"consolidated", "separate", "combined"} and (
                        candidate.get("catalog_scope") or candidate.get("report_scope")
                    ) not in {None, shared_scope}:
                        continue
                    entry = _registered_entry(self.reports, candidate)
                    if entry is None:
                        continue
                    rows = preferred_candidates(
                        target, _candidate_rows(self.reports, target, candidate, entry),
                        printed_names=True,
                    )
                    if len(rows) == 1 and rows[0].get("scope") == shared_scope:
                        choices.append(candidate)
                if len(choices) == 1:
                    chosen = choices[0]
                elif choices:
                    inputs.append(self._binding_failure(target, "financial_report_ambiguous"))
                    continue
            self._lookup_operands(
                [target], chosen, limit, stopped, inputs, exact_operand=chosen is not document,
            )

    def _lookup_latest_group(self, task, document, limit, stopped, inputs):
        closing = _edition_end(self.reports, document)
        if closing is None:
            return self._binding_failure(task, "financial_source_constraints_unavailable")
        for metric in task.metrics:
            if stopped.is_set() or monotonic() >= limit:
                break
            target = task.model_copy(update={"metrics": [metric]})
            matches = [
                (resolved, row) for resolved, row in _latest_targets(
                    self.reports, target, document, closing, printed_names=True,
                ) if row.get("day") == closing.isoformat()
            ]
            if len(matches) == 1:
                resolved, row = matches[0]
                if result := self._publish_lookup(
                    resolved, document, row["source_id"], catalog=True, printed_names=True,
                ):
                    inputs.append(result)
                    continue
            message = (
                "Có nhiều cột theo kỳ. Hãy cho biết bạn muốn kỳ nào."
                if len(matches) > 1 else "Chưa xác minh được ô số ở kỳ đã chọn."
            )
            inputs.append(_result(target, "source_limited", f"{metric}. {message}"))
        return self._group_lookup_result(task, inputs, len(task.metrics))

    def _group_lookup_result(self, task, inputs, expected_count):
        proofs = [item["verified_numeric"] for item in inputs if item.get("verified_numeric")]
        if len(proofs) != expected_count:
            missing = [item["answer"] for item in inputs
                       if item.get("status") == "source_limited" and not item.get("verified_numeric")]
            return _partial_numeric(
                task, inputs, " ".join([
                    "Chưa xác minh được đầy đủ các chỉ tiêu trong báo cáo đã chọn.", *missing,
                ]),
                "financial_grouped_lookup_incomplete",
            )
        sources = [item["financial"] for item in inputs]
        return _result(
            task, "complete", "\n".join("- " + item["answer"] for item in inputs),
            financial=sources[0], source_turns=sources, verified_numerics=proofs,
            publication_validation={"valid": True, "source_ids": [proof["source_id"] for proof in proofs]},
            dataset_snapshot_id="financial_report",
        )

    def _compare(self, task, targets, inputs):
        sources = [item["financial"] for item in inputs if item.get("financial")]
        proofs = [item.get("verified_numeric") for item in inputs]
        aggregate = {"citations": [c for source in sources for c in source.get("citations", [])]}
        if len(proofs) == len(targets) and all(proofs) and _publish_verified_set(
            task, aggregate, targets, proofs, self._arithmetic,
            include_amount_change=bool(_AMOUNT_CHANGE_REQUEST.search(
                _fold(self.original_question or task.interpreted_question),
            )),
        ):
            if any(item.field == "time_scope" and item.source == "verified_catalog" and item.evidence
                   for item in task.field_provenance):
                notice = "Theo kỳ phù hợp gần nhất có trong kho."
                aggregate["answer"] = notice + " " + aggregate["answer"]
                if aggregate.get("calculation"):
                    aggregate["calculation"]["period_notice"] = notice
            calculation = aggregate.get("calculation")
            return _result(
                task, "complete", aggregate["answer"], financial=sources[0], source_turns=sources,
                verified_numerics=proofs,
                publication_validation=aggregate["publication_validation"],
                **({"calculation": calculation} if calculation else {}),
            )
        explanation = "Chưa xác minh được đầy đủ các ô nguồn để đối chiếu."
        warning = "financial_numeric_source_constraints_unverified"
        return _partial_numeric(task, inputs, explanation, warning)

    def _ask(self, task, document, question, *, calculation_unverified=False, operands=()):
        if task.operation in {"narrative", "lookup", "calculate"}:
            planned = getattr(self.reports, "ask_planned", None)
            if not callable(planned):
                raise ReportError(503, "FINANCIAL_REPORT_PLANNED_PROTOCOL_UNAVAILABLE")
            options = {}
            if task.operation == "narrative" and self.original_question:
                options["original_question"] = self.original_question
            bound = task
            if task.operation == "narrative" and task.constraints.document_id is None:
                bound = task.model_copy(update={"constraints": task.constraints.model_copy(
                    update={"document_id": document["document_id"]},
                )})
            public = planned(self.owner, document["document_id"], bound, tuple(operands), **options)
        else:
            public = self.reports.ask(self.owner, document["document_id"], question, None)
        if not isinstance(public, dict) or public.get("document_id") != document["document_id"]:
            raise ValueError("Financial worker returned a different report")
        status = _STATUS.get(public.get("status"), "review_required")
        numeric = has_numeric_claim(public)
        verify_narrative = getattr(self.reports, "has_verified_narrative", None)
        if (
            task.operation == "narrative" and status in {"complete", "partial"}
            and callable(verify_narrative)
            and verify_narrative(self.owner, document["document_id"], public)
        ):
            return _result(
                task, status, str(public.get("answer", "")), financial=public,
                **({"financial_stop": public["financial_stop"]} if public.get("financial_stop") else {}),
            )
        if status == "unavailable" and not numeric:
            return _result(
                task, status, str(public.get("answer", "")), financial=public,
                financial_stop=public.get("financial_stop") or "analysis_unavailable",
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
        if stop := public.get("financial_stop"):
            result["financial_stop"] = stop
        elif status in {"source_limited", "review_required"}:
            result["financial_stop"] = "insufficient_evidence"
        if recovery:
            result["source_recovery"] = recovery["source_recovery"]
        if proofs:
            if len(proofs) == 1:
                result["verified_numeric"] = proofs[0]
            else:
                result["verified_numerics"] = proofs
                result["publication_validation"] = public["publication_validation"]
                if calculation := public.get("calculation"):
                    result["calculation"] = calculation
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
        candidates = preferred_candidates(target, rows, printed_names=True)
        if len(candidates) == 1 and (result := self._publish_lookup(
            target, document, candidates[0]["source_id"], catalog=True, printed_names=True,
        )):
            proof = result["verified_numeric"]
            result["task"] = task.model_dump(mode="json")
            result["source_recovery"] = {"status": "recovered", "source_id": proof["source_id"]}
            return result
        return {"source_recovery": {"status": "no_verified_cell"}}

    def _calculate_grouped(self, task, limit, stopped, inputs):
        document, reason = _bind_document(self.reports, task, self.original_question)
        if document is None:
            return self._binding_failure(task, reason)
        targets = _grouped_targets(task)
        rate_windows = task.parameters.formula == "compare_growth_windows"
        self._lookup_operands(targets, document, limit, stopped, inputs)
        proofs = [item.get("verified_numeric") for item in inputs]
        if len(proofs) != 4 or not all(proofs):
            return _partial_numeric(
                task, inputs,
                "Chưa xác minh được đủ bốn ô nguồn cho riêng quý và lũy kế của hai năm."
                if rate_windows else "Chưa xác minh được đủ bốn ô nguồn cho hai chỉ tiêu ở hai kỳ.",
                "financial_grouped_inputs_unverified",
            )
        calculation = evaluate_growth_windows(task, proofs) if rate_windows else _grouped_calculation(task, proofs)
        if calculation:
            lines, payload = calculation
            sources = [item["financial"] for item in inputs]
            return _result(
                task, "complete", "\n\n".join([*lines, *(item["answer"] for item in inputs)]),
                financial=sources[0], source_turns=sources, verified_numerics=proofs,
                calculation={**payload, "operand_proofs": proofs},
                publication_validation={"valid": True, "source_ids": [p["source_id"] for p in proofs]},
                dataset_snapshot_id="financial_report",
            )
        return _partial_numeric(
            task, inputs, "Đã đối chiếu các ô nguồn, nhưng chưa tính được với các số gốc này.",
            "financial_grouped_operands_incompatible",
        )

    def _calculate_multi_point(self, task, limit, stopped, inputs):
        formula = task.parameters.formula
        [entity] = task.entities
        documents = _issuer_documents(self.reports, entity.ticker, pinned_id=task.constraints.document_id)
        periods = task.time_scope.intervals
        current = periods[0].date or periods[0].end
        sources_by_period = {}
        for period in periods:
            end = period.date or period.end
            edition = end if formula == "combined_asset_share" else current
            matches = [doc for doc in documents if _edition_end(self.reports, doc) == edition
                       and (task.constraints.document_id is None or doc["document_id"] == task.constraints.document_id)
                       and (task.constraints.scope == "unspecified" or task.constraints.scope == (
                           doc.get("catalog_scope") or doc.get("report_scope")
                           or catalog_report_scope(doc.get("title") or doc.get("period") or "")
                       ))]
            if len(matches) != 1:
                return self._binding_failure(task, "financial_report_edition_unavailable" if not matches
                                             else "financial_report_ambiguous")
            sources_by_period[end] = matches[0]
        missing = []
        proofs = []
        for metric in task.metrics:
            table, row_code = breakdown_constraint(formula, metric)
            for period in periods:
                end = period.date or period.end
                document = sources_by_period[end]
                constraints = task.constraints.model_copy(update={
                    "document_id": document["document_id"], "table": table, "row_code": row_code, "unit": None,
                })
                scope = (TimeScope(kind="date", date=end) if period.date else
                         TimeScope(kind="date_range", start=period.start, end=end))
                target = task.model_copy(update={
                    "operation": "lookup", "metrics": [metric], "time_scope": scope, "constraints": constraints,
                    "parameters": TaskParameters(), "interpreted_question": f"{metric} tại kỳ kết thúc {end:%d/%m/%Y}",
                })
                previous_count = len(inputs)
                self._lookup_operands([target], document, limit, stopped, inputs)
                if len(inputs) == previous_count:
                    return _partial_numeric(task, inputs, "Chưa xác minh được đủ các ô nguồn cho phép tính.",
                                            "financial_breakdown_inputs_unverified")
                if proof := inputs[-1].get("verified_numeric"):
                    proofs.append(proof)
                else:
                    missing.append(f"{metric} ({end:%d/%m/%Y})")
        calculation = evaluate_multi_point(formula, proofs) if not missing else None
        if not calculation:
            message = ("Chưa xác minh được ô nguồn cho " + "; ".join(missing) + "." if missing else
                       "Các ô đã đọc chưa đủ điều kiện để tính các chỉ tiêu này.")
            return _partial_numeric(task, inputs, message, "financial_breakdown_inputs_unverified")
        lines, payload = calculation
        sources = [item["financial"] for item in inputs]
        return _result(
            task, "complete", "\n\n".join(lines), financial=sources[0], source_turns=sources,
            verified_numerics=proofs, calculation={**payload, "operand_proofs": proofs},
            publication_validation={"valid": True, "source_ids": [proof["source_id"] for proof in proofs]},
            dataset_snapshot_id="financial_report",
        )

    def _calculate_expression(self, task, limit, stopped, inputs):
        expression = task.expression
        targets = []
        for leaf in expression.inputs:
            end = leaf.time_scope.date or leaf.time_scope.end
            start = leaf.time_scope.start
            period = f"ngày {end:%d/%m/%Y}"
            if start:
                period = f"từ {start:%d/%m/%Y} đến {end:%d/%m/%Y}"
            question = f"{leaf.metric} của {task.entities[0].ticker} {period}"
            targets.append(task.model_copy(update={
                "operation": "lookup", "expression": None, "metrics": [leaf.metric],
                "interpreted_question": question, "financial_search_query": question,
                "time_scope": leaf.time_scope, "parameters": TaskParameters(),
                "constraints": task.constraints.model_copy(update={
                    "table": leaf.table or task.constraints.table,
                    "row_code": leaf.row_code,
                    "column": None, "unit": None,
                }),
            }))
        documents, reason = _documents_for_task(self.reports, task, self.original_question)
        if reason:
            return self._binding_failure(task, reason)
        newest_end = max(_requested_ranges(target)[0][1] for target in targets)
        candidates = [
            document for document in documents
            if (entry := _registered_entry(self.reports, document)) is not None
            and all(_document_supports(target, entry, document=document) for target in targets)
            and (end := _edition_end(self.reports, document)) is not None and end >= newest_end
        ]
        if len(candidates) > 1:
            matching = [doc for doc in candidates if _edition_end(self.reports, doc) == newest_end]
            candidates = matching or candidates
        if len(candidates) != 1:
            ends = [_edition_end(self.reports, doc) for doc in documents]
            reason = "financial_source_constraints_unavailable"
            if candidates:
                reason = "financial_report_ambiguous"
            elif not ends or all(end is not None and end < newest_end for end in ends):
                reason = "financial_report_edition_unavailable"
            return self._binding_failure(task, reason)
        document = candidates[0]
        proofs = {}
        for leaf, target in zip(expression.inputs, targets, strict=True):
            if stopped.is_set() or monotonic() >= limit:
                inputs.append(_report_failure(
                    target, ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT"),
                ))
                break
            try:
                if leaf.source_id:
                    result = self._publish_lookup(
                        target, document, leaf.source_id, catalog=True, printed_names=True,
                    )
                    if result is None or result["verified_numeric"]["source_id"] != leaf.source_id:
                        result = _result(
                            target, "source_limited", "Chưa kiểm chứng được ô được chỉ định.",
                        )
                else:
                    result = self._lookup(target, document, exact_operand=True)
            except ReportError as error:
                result = _report_failure(target, error)
            except _SOURCE_ERRORS:
                result = _result(
                    target, "source_limited", "Chưa kiểm chứng được ô trong báo cáo đã chọn.",
                )
            inputs.append(result)
            if proof := result.get("verified_numeric"):
                proofs[leaf.id] = {**proof, "input_id": leaf.id}
        if len(proofs) != len(targets):
            missing = [
                target.interpreted_question
                for leaf, target in zip(expression.inputs, targets, strict=True)
                if leaf.id not in proofs
            ]
            return _partial_numeric(
                task, inputs, "Chưa xác minh được ô nguồn cho: " + "; ".join(missing) + ".",
                "financial_expression_inputs_unverified",
            )
        try:
            number, steps = evaluate_financial_expression(expression, proofs)
        except FinancialExpressionError as error:
            explanation = (
                "Mẫu số bằng 0 nên tỷ lệ không xác định."
                if str(error) == "zero_denominator"
                else "Chưa tính được vì các ô nguồn chưa phù hợp với kỳ hoặc đơn vị của phép tính."
            )
            return _partial_numeric(task, inputs, explanation, f"financial_expression_{error}")
        unit = expression.result_unit
        labels = {
            **_UNIT_LABEL, "ratio": "lần", "percent": "%", "percentage_point": "điểm phần trăm",
        }
        value = Decimal(number)
        if unit in {"percent", "ratio", "percentage_point"}:
            with localcontext() as arithmetic:
                arithmetic.prec = 100
                scale = Decimal("0.0001" if unit == "ratio" else "0.01")
                rounded = value.quantize(scale)
                value = rounded if rounded or not value else value.quantize(
                    Decimal(1).scaleb(value.adjusted() - 1),
                )
        shown = format(value, ",f").translate(_VI_NUMBER_SEPARATORS)
        if "," in shown:
            shown = shown.rstrip("0").rstrip(",")
        answer = f"Kết quả {'xấp xỉ' if value != Decimal(number) else 'là'} {shown} {labels[unit]}."
        sources = [item["financial"] for item in inputs]
        operand_proofs = list(proofs.values())
        return _result(
            task, "complete", answer, financial=sources[0], source_turns=sources,
            verified_numerics=operand_proofs,
            calculation={
                "formula": "expression", "value": number, "unit": unit,
                "operand_proofs": operand_proofs, "operand_order": list(proofs),
                "steps": steps, "result": expression.result,
            },
            publication_validation={
                "valid": True, "source_ids": [proof["source_id"] for proof in operand_proofs],
            },
            dataset_snapshot_id="financial_report",
        )

    def _calculate_bound(self, task, limit, stopped, inputs):
        targets = _calculation_targets(task)
        if not targets:
            return _result(
                task, "review_required",
                "Bước lập phép tính chưa xác định được các toán hạng theo đúng thứ tự. "
                "Lượt này chưa tìm trong báo cáo.",
                warnings=["financial_calculation_plan_incomplete"],
            )
        question = self.original_question or task.interpreted_question
        separate_editions = (
            len(targets) == 2 and len(task.metrics) == 1 and task.constraints.document_id is None
            and task.constraints.scope != "unspecified"
            and task.parameters.formula in {"subtract", "percent_change"}
            and all(target.time_scope.kind == "date" for target in targets)
            and re.search(r"\b(?:doi chieu|dung|tu) (?:ca )?(?:hai|2) (?:bctc|bao cao)\b", _fold(question))
        )
        if separate_editions:
            for target in targets:
                document, reason = _bind_document(self.reports, target, question)
                if document is None or _edition_end(self.reports, document) != target.time_scope.date:
                    reason = reason or "financial_report_edition_unavailable"
                    inputs.append(self._binding_failure(target, reason))
                    continue
                self._lookup_operands([target], document, limit, stopped, inputs)
                if stopped.is_set() or monotonic() >= limit:
                    break
        else:
            document, reason = _bind_document(self.reports, task, self.original_question)
            if document is None:
                return self._binding_failure(task, reason)
            if task.parameters.comparison == "equals":
                self._bind_balance_equity(targets, document)
            self._lookup_comparison_operands(task, targets, document, limit, stopped, inputs)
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

    def _grouped_addend_inputs(self, task, identity, group):
        """Project two explicitly named, published cells for normal dependency recertification."""
        if (
            task.parameters.comparison not in {"none", "difference"}
            or task.aggregation != "none"
            or task.time_scope.kind not in {"date", "date_range"}
            or task.time_scope.intervals
            or not isinstance(group, Mapping)
            or group.get("status") != "complete"
            or not isinstance(group.get("task"), Mapping)
        ):
            return []
        try:
            lookup = QueryTask.model_validate(group["task"])
        except ValueError:
            return []
        if (
            lookup.task_id != identity or lookup.service != "financial"
            or lookup.operation != "lookup"
            or len(lookup.metrics) != 2 or lookup.time_scope.kind != task.time_scope.kind
            or lookup.time_scope.intervals or _requested_ranges(lookup) != _requested_ranges(task)
        ):
            return []
        names = [_fold(metric) for metric in lookup.metrics]
        if not all(names) or names[0] == names[1] or (
            task.metrics and (
                len(task.metrics) != 2 or {_fold(metric) for metric in task.metrics} != set(names)
            )
        ):
            return []

        proofs, sources = group.get("verified_numerics"), group.get("source_turns")
        publication = group.get("publication_validation")
        if not (
            isinstance(proofs, list) and isinstance(sources, list)
            and len(proofs) == len(sources) == 2
            and all(isinstance(item, dict) for item in (*proofs, *sources))
            and isinstance(publication, Mapping) and publication.get("valid") is True
        ):
            return []
        source_ids = [proof.get("source_id") for proof in proofs]
        address_fields = ("page", "table_id", "row", "col")
        addresses = [tuple(proof.get(field) for field in address_fields) for proof in proofs]
        shared_fields = (
            "ticker", "document_id", "document_sha256", "scope", "period_start", "day", "unit",
        )
        if (
            not all(isinstance(source_id, str) and source_id for source_id in source_ids)
            or source_ids[0] == source_ids[1] or publication.get("source_ids") != source_ids
            or addresses[0] == addresses[1] or any(None in address for address in addresses)
            or any(proofs[0].get(field) != proofs[1].get(field) for field in shared_fields)
            or proofs[0].get("unit") not in _UNIT_SCALE
            or not self._explicit_two_cell_sum(task, names, proofs)
        ):
            return []
        inputs = []
        targets = _numeric_targets(lookup)
        if len(targets) != 2:
            return []
        for target, proof, source in zip(targets, proofs, sources, strict=True):
            citations = source.get("citations")
            if (
                source.get("status") != "draft"
                or source.get("document_id") != proof.get("document_id")
                or not isinstance(citations, list) or len(citations) != 1
                or not isinstance(citations[0], Mapping)
                or citations[0].get("source_id") != proof["source_id"]
            ):
                return []
            inputs.append({
                "task": target.model_dump(mode="json"), "status": "complete", "financial": source,
                "answer": source.get("answer", ""), "verified_numeric": proof,
            })
        return inputs

    def _explicit_two_cell_sum(self, task, names, proofs):
        question = self.original_question or task.interpreted_question
        sentences = re.split(r"[?!]|\.(?=\s|$)", question, maxsplit=1)
        first_sentence = sentences[0]
        followup = sentences[1] if len(sentences) == 2 else ""
        if _fold(followup) not in {
            "", "cho toi xem hai so dung de tinh", "neu tung so roi cong",
            "ghi hai toan hang va ket qua bang dong",
        }:
            return False
        if task.time_scope.date and any(
            f"{year}-{int(month):02d}-{int(day):02d}" != task.time_scope.date.isoformat()
            for day, month, year in re.findall(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", first_sentence)
        ):
            return False
        first_sentence = _fold(first_sentence)
        operands = []
        for name, proof in zip(names, proofs, strict=True):
            code = _fold(proof.get("row_code") or "")
            alias = re.escape(name)
            if not code:
                operands.append(alias)
                continue
            numbered = rf"(?:dong|ma(?: dong| so)?) {re.escape(code)}"
            # The explicit current-asset row number can disambiguate a printed
            # balance-sheet label shared between short- and long-term items.
            named = alias
            if re.fullmatch(r"1\d{2}", code) and table_matches(
                "statement_of_financial_position", proof,
            ):
                named += r"(?: ngan han)?"
            operands.append(rf"(?:{alias}|{numbered} {named}|{named} {numbered})")
        ticker = re.escape(_fold(proofs[0].get("ticker") or ""))
        scope = re.escape(_fold(_REPORT_SCOPE_LABEL.get(proofs[0].get("scope"), "")))
        report = (
            r"(?:bctc|bao cao tai chinh|bang can doi ke toan)"
            rf"(?: {scope})?(?: (?:ban nien|giua nien do|nam|quy [1-4]))?"
            rf"(?: \d{{4}})?(?: cua)? {ticker}"
        )
        day = r"tai (?:ngay )?\d{1,2} \d{1,2} \d{4}"
        opening = rf"(?:(?:theo|trong|dung) {report} )?(?:{day} )?"
        closing = (
            rf"(?: {day})?(?: (?:tren|trong|theo) {report})?"
            r"(?: (?:thi )?(?:duoc|bang|la) bao nhieu(?: dong| vnd)?)?"
        )
        return any(
            re.fullmatch(
                rf"{opening}(?:cong|(?:tinh )?tong(?: cua)?(?: hai khoan)?) "
                rf"{left} (?:va|voi) {right}{closing}",
                first_sentence,
            )
            for left, right in (operands, operands[::-1])
        )

    def _calculate(self, task, dependencies):
        order = task.parameters.operands or task.depends_on
        equals = task.parameters.comparison == "equals"
        grouped = (
            self._grouped_addend_inputs(task, order[0], dependencies.get(order[0]))
            if task.parameters.formula == "add" and len(order) in {1, 2}
            and task.depends_on == [order[0]] and all(identity == order[0] for identity in order)
            else []
        )
        if not grouped and (
            not _valid_calculation_arity(task, len(order)) or len(set(order)) != len(order)
            or set(order) != set(task.depends_on)
        ):
            return _result(
                task,
                "review_required",
                "Chưa xác minh được thứ tự các toán hạng.",
                warnings=["financial_calculation_dependency_contract_invalid"],
            )
        if grouped:
            # Both source addresses were published by the same task. Synthesis
            # deduplicates by task ID and source key, so both citations stay distinct.
            order = [order[0]] * len(grouped)
        inputs = grouped or [dependencies.get(identity) for identity in order]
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
            document, _ = _bind_document(self.reports, operand, self.original_question)
            proof = None
            if (
                document
                and result.get("status") in {"complete", "partial"}
                and isinstance(result.get("financial"), dict)
            ):
                proof = _certified_numeric(
                    self.reports, operand, document, result["financial"], printed_names=True,
                )
            if grouped and proof != result["verified_numeric"]:
                return _result(
                    task, "review_required", "Chưa kiểm chứng được ô nguồn của một toán hạng.",
                    warnings=["financial_calculation_operands_or_units_unverified"],
                )
            proofs.append(proof)
        if equals and all(proofs):
            reference = operand_tasks[-1]
            document, _ = _bind_document(self.reports, reference, self.original_question)
            target = self._balance_equity_target(operand_tasks, document)
            if target is not reference:
                proofs[-1] = _certified_numeric(
                    self.reports, target, document, inputs[-1]["financial"], printed_names=True,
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
                task.constraints.section_ref
                and operand.constraints.section_ref
                and operand.constraints.section_ref != task.constraints.section_ref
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
            requested_metrics = task.metrics
            if (
                not grouped and task.parameters.formula == "add" and task.time_scope.date
                and len(proofs) == 2 and len(requested_metrics) == 1
                and all(len(operand.metrics) == 1 for operand in operand_tasks)
                and proofs[0]["document_sha256"] == proofs[1]["document_sha256"]
                and proofs[0]["source_id"] != proofs[1]["source_id"]
            ):
                names = [_fold(operand.metrics[0]) for operand in operand_tasks]
                caption = _fold(requested_metrics[0]).removeprefix("tong ").removeprefix("cua ")
                if (
                    names[0] != names[1] and caption in {" va ".join(names), " va ".join(reversed(names))}
                    and self._explicit_two_cell_sum(task, names, proofs)
                ):
                    # The planner named the sum, while the two requested
                    # inputs still need to be recertified as individual cells.
                    requested_metrics = []
            covered = set()
            for index, (operand, result, proof) in enumerate(zip(
                operand_tasks, inputs, proofs, strict=True,
            )):
                document, _ = _bind_document(self.reports, operand, self.original_question)
                contract = operand.model_dump(mode="json")
                for key in ("table", "column", "row_code", "section_ref", "document_id"):
                    if (value := getattr(task.constraints, key)) is not None:
                        contract["constraints"][key] = value
                if task.constraints.unit and task.parameters.formula not in _RATE_FORMULAS:
                    contract["constraints"]["unit"] = task.constraints.unit
                if task.constraints.scope != "unspecified":
                    contract["constraints"]["scope"] = task.constraints.scope
                contract["constraints"]["exclude"] = [
                    *operand.constraints.exclude, *task.constraints.exclude,
                ]
                matched = None
                metrics = requested_metrics or operand.metrics
                if task.parameters.formula in {"ratio", "percent_of_total", "loss_margin"}:
                    metrics = list(dict.fromkeys([*metrics, *operand.metrics]))
                for metric in metrics or [None]:
                    contract["metrics"] = [metric] if metric else []
                    target = QueryTask.model_validate(contract)
                    if not equals and (
                        metric in FINANCIAL_METRIC_ALIASES
                        or target.constraints.section_ref and len(requested_metrics) == 1
                    ):
                        entry = _registered_entry(self.reports, document) or {}
                        rows = _candidate_rows(self.reports, target, document, entry)
                        target = _reconcile_printed_metric(target, self.original_question, rows)
                    candidate = _certified_numeric(
                        self.reports, target, document,
                        result["financial"], printed_names=True,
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
            if requested_metrics and not set(requested_metrics) <= covered:
                return _result(
                    task, "review_required", "Chưa xác minh được đủ chỉ tiêu của phép tính.",
                    warnings=["financial_calculation_source_constraint_mismatch"],
                )
            if result := self._calculation_result(task, inputs, proofs, order):
                return result
        if grouped or equals:
            return _result(
                task, "review_required",
                "Chưa xác minh được đủ ba ô cùng báo cáo và cùng kỳ để đối chiếu." if equals
                else "Chưa xác minh được đủ số gốc và đơn vị để thực hiện phép tính.",
                warnings=["financial_calculation_operands_or_units_unverified"],
            )
        if len(operand_tasks) != 2 or task.parameters.formula in {"mean", "loss_margin"}:
            return _partial_numeric(
                task, [item for item in inputs if isinstance(item, Mapping)],
                "Chưa xác minh được đủ số gốc và đơn vị để thực hiện phép tính.",
                "financial_calculation_operands_or_units_unverified",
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
        document, reason = _bind_document(self.reports, binding, self.original_question)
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
        formula = task.parameters.formula
        question = self.original_question or task.interpreted_question
        amount_change = None
        if (
            formula == "percent_change" and len(proofs) == 2
            and _AMOUNT_CHANGE_REQUEST.search(_fold(question))
        ):
            output_unit = task.constraints.unit if _unit(task.constraints.unit) in _UNIT_SCALE else None
            subtraction = task.model_copy(update={
                "parameters": task.parameters.model_copy(update={"formula": "subtract"}),
                "constraints": task.constraints.model_copy(update={"unit": output_unit}),
            })
            amount_change = self._arithmetic(subtraction, proofs)
            if amount_change is not None and amount_change[1] is None:
                amount_change = None
        if formula in _RATE_FORMULAS and (
            proofs[1]["unit"] in _UNIT_SCALE and Decimal(proofs[1]["value"]) == 0
        ):
            sources = [item["financial"] for item in inputs]
            answer = "Số gốc dùng làm mẫu số bằng 0, nên tỷ lệ không xác định."
            if amount_change:
                delta, currency = amount_change
                shown = format(Decimal(delta), ",f").translate(_VI_NUMBER_SEPARATORS)
                answer = f"Chênh lệch là {shown} {_UNIT_LABEL[currency]}. " + answer
            return _result(
                task, "complete", answer,
                financial=sources[0], source_turns=sources, verified_numerics=proofs,
            )
        if formula == "loss_margin" and (
            Decimal(proofs[0]["value"]) >= 0 or Decimal(proofs[1]["value"]) < 0
        ):
            return _partial_numeric(
                task, inputs, "Tỷ lệ lỗ cần một khoản lỗ và một số gốc dương để đối chiếu.",
                "financial_calculation_loss_basis_unverified",
            )
        operands = proofs[:2] if task.parameters.comparison == "equals" else proofs
        value = self._arithmetic(task, operands)
        if value is None:
            return None
        number, unit = value
        calculation = {
            "value": number, "unit": unit, "formula": task.parameters.formula,
            "operand_proofs": proofs, "operand_order": order,
        }
        interest_gap = _interest_outflow_difference(task, proofs, question, unit)
        if interest_gap is not None:
            calculation["value"] = format(abs(interest_gap), "f")
            calculation["comparison_basis"] = "interest_cash_outflow_magnitude"
            calculation["interest_cost_direction"] = "higher" if interest_gap > 0 else "lower" if interest_gap < 0 else "equal"
            if re.search(r"\b(?:vi sao|tai sao|ly do)\b", _fold(question)):
                calculation["verified_explanation"] = (
                    "Chi phí lãi vay ở phần điều chỉnh là chi phí ghi nhận trong kỳ. "
                    "Tiền lãi vay đã trả là dòng tiền thực chi. "
                    "Hai số có thể khác nhau vì thời điểm ghi nhận chi phí và thời điểm thanh toán khác nhau."
                )
        if formula == "multiply":
            calculation["factor"] = task.parameters.factor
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
        elif interest_gap is not None:
            displayed_gap = format(abs(interest_gap), ",f").translate(_VI_NUMBER_SEPARATORS)
            if interest_gap:
                direction = "cao hơn" if interest_gap > 0 else "thấp hơn"
                answer = f"Chi phí lãi vay {direction} số tiền lãi thực trả {displayed_gap} {_UNIT_LABEL[unit]}."
            else:
                answer = "Chi phí lãi vay bằng số tiền lãi thực trả."
            if explanation := calculation.get("verified_explanation"):
                answer += f" {explanation}"
        else:
            displayed = Decimal(number)
            rounded = displayed
            if unit in {"percent", "ratio"} or formula == "mean":
                with localcontext() as arithmetic:
                    arithmetic.prec = 100
                    step = Decimal("0.0001") if unit == "ratio" else Decimal("0.01")
                    rounded = displayed.quantize(step)
                    if displayed and not rounded:
                        rounded = displayed.quantize(Decimal(1).scaleb(displayed.adjusted() - 1))
            shown = format(rounded, ",f").translate(_VI_NUMBER_SEPARATORS)
            if "," in shown:
                shown = shown.rstrip("0").rstrip(",")
            if displayed > 0 and re.search(r"\bcó dấu\b", question, re.I):
                shown = "+" + shown
            operation = {
                "subtract": "Chênh lệch", "add": "Tổng", "mean": "Trung bình cộng",
                "sum_minus": "Kết quả sau khi cộng rồi trừ",
                "multiply": "Kết quả nhân", "ratio": "Tỷ số", "percent_change": "Tỷ lệ thay đổi",
                "percent_of_total": "Tỷ trọng", "loss_margin": "Tỷ lệ lỗ",
            }[formula]
            if unit is None:
                answer = f"{operation} theo số in trong bảng là {shown}. Chưa xác minh đơn vị của bảng."
            else:
                label = {**_UNIT_LABEL, "percent": "%", "ratio": "lần"}[unit]
                verb = "xấp xỉ" if rounded != displayed else "là"
                answer = f"{operation} {verb} {shown} {label}."
                if amount_change:
                    delta, currency = amount_change
                    calculation["absolute_change"] = {"value": delta, "unit": currency}
                    shown_delta = format(Decimal(delta), ",f").translate(_VI_NUMBER_SEPARATORS)
                    answer = (
                        f"Chênh lệch là {shown_delta} {_UNIT_LABEL[currency]}, "
                        f"tỷ lệ thay đổi {verb} {shown}%."
                    )
                if formula == "sum_minus":
                    with localcontext() as arithmetic:
                        arithmetic.prec = 100
                        subtotal = sum(
                            Decimal(proof["value"]) * _UNIT_SCALE[proof["unit"]] for proof in proofs[:2]
                        ) / _UNIT_SCALE[unit]
                    shown_subtotal = format(subtotal, ",f").translate(_VI_NUMBER_SEPARATORS)
                    magnitude = format(abs(displayed), ",f").translate(_VI_NUMBER_SEPARATORS)
                    remainder = (
                        f"còn dư {magnitude} {label}" if displayed > 0
                        else f"còn thiếu {magnitude} {label}" if displayed < 0 else "vừa đủ"
                    )
                    condition = "Theo giả định đã nêu, " if re.search(r"\b(?:gia su|neu)\b", _fold(question)) else ""
                    answer = f"{condition}tổng hai khoản đầu là {shown_subtotal} {label}.".capitalize()
                    answer += f" Sau khi trừ khoản thứ ba, {remainder}."
                if formula == "multiply":
                    factor = task.parameters.factor.replace(".", ",")
                    answer += f" Hệ số nhân theo câu hỏi là {factor}."
                if formula == "subtract" and unit in _UNIT_SCALE:
                    question_words = _fold(question)
                    operands = [metric_names(proof["label"]) for proof in proofs]
                    if (
                        len(proofs) == 2 and proofs[0]["day"] == proofs[1]["day"]
                        and proofs[0]["document_id"] == proofs[1]["document_id"]
                        and not any(proof["period_start"] for proof in proofs)
                        and "du khong" in question_words and "thieu" in question_words
                        and "tra" in question_words
                        and (cash_first := "tien va tuong duong tien" in operands[0])
                        != ("tien va tuong duong tien" in operands[1])
                        and "no ngan han" in operands[1 if cash_first else 0]
                    ):
                        cash_gap = displayed if cash_first else -displayed
                        magnitude = format(abs(cash_gap), ",f").translate(_VI_NUMBER_SEPARATORS)
                        if cash_gap < 0:
                            answer = f"Chưa đủ để trả hết nợ ngắn hạn. Còn thiếu {magnitude} {label}."
                        elif cash_gap > 0:
                            answer = f"Đủ để trả hết nợ ngắn hạn và còn {magnitude} {label}."
                        else:
                            answer = "Số tiền vừa đủ để trả hết nợ ngắn hạn."
                    elif (
                        len(proofs) == 2 and "dung khong" in question_words
                        and proofs[0]["day"] > proofs[1]["day"]
                        and proofs[0]["document_id"] == proofs[1]["document_id"]
                        and proofs[0]["row"] == proofs[1]["row"]
                        and proofs[0]["table_id"] == proofs[1]["table_id"]
                    ):
                        subject = _proof_metric(proofs[0])
                        direction = "tăng" if displayed > 0 else "giảm"
                        magnitude = format(abs(displayed), ",f").translate(_VI_NUMBER_SEPARATORS)
                        movement = f"{direction} {magnitude} {label}" if displayed else "giữ nguyên"
                        answer = f"{subject} {movement} so với mốc đối chiếu. {answer}"
        sources = [dict(item["financial"]) for item in inputs]
        if interest_gap is None and (not task.depends_on or task.parameters.comparison == "equals"):
            answer = "\n\n".join([*(item["answer"] for item in inputs), answer])
        return _result(
            task, "complete", answer, financial=sources[0], source_turns=sources,
            calculation=calculation,
        )

    @staticmethod
    def _arithmetic(task, proofs):
        units = [proof["unit"] for proof in proofs]
        if units == [None, None]:
            left, right = proofs
            identity = (
                "document_id", "document_sha256", "table_id", "page", "row", "scope", "section_ref",
            )
            if (
                task.parameters.formula == "subtract" and task.parameters.comparison == "difference"
                and not task.constraints.unit and left.get("comparison_scale")
                and left["comparison_scale"] == right.get("comparison_scale")
                and all(left.get(key) is not None and left[key] == right.get(key) for key in identity)
                and all(left.get(key) and right.get(key) and left[key] != right[key]
                        for key in ("note_period_header_id", "day", "source_id"))
                and left.get("col") is not None and right.get("col") is not None
                and left["col"] != right["col"]
            ):
                return str(int(left["value"]) - int(right["value"])), None
            return None
        if any(unit not in _UNIT_SCALE for unit in units):
            return None
        formula = task.parameters.formula
        if formula == "sum_minus":
            identity = ("ticker", "document_id", "document_sha256", "scope", "period_start", "day")
            if (
                len(proofs) != 3 or len({proof["source_id"] for proof in proofs}) != 3
                or not proofs[0]["day"]
                or any(proof[field] != proofs[0][field] for proof in proofs[1:] for field in identity)
            ):
                return None
        with localcontext() as arithmetic:
            arithmetic.prec = 100
            amounts = [Decimal(proof["value"]) * _UNIT_SCALE[proof["unit"]] for proof in proofs]
            if formula in {"subtract", "add", "sum_minus", "mean", "multiply"}:
                unit = _unit(task.constraints.unit) if task.constraints.unit else units[0]
                if unit is None:
                    return None
                if formula == "subtract":
                    value = amounts[0] - amounts[1]
                elif formula == "sum_minus":
                    value = amounts[0] + amounts[1] - amounts[2]
                elif formula == "multiply" and task.parameters.factor is not None:
                    value = amounts[0] * Decimal(task.parameters.factor)
                elif formula == "multiply":
                    return None
                else:
                    value = sum(amounts)
                    if formula == "mean":
                        value /= len(amounts)
                value /= _UNIT_SCALE[unit]
            elif formula in _RATE_FORMULAS and amounts[1]:
                a, b = amounts
                value = a / b
                if formula == "percent_change":
                    value = (value - 1) * 100
                elif formula == "percent_of_total":
                    value *= 100
                elif formula == "loss_margin":
                    if a >= 0 or b < 0:
                        return None
                    value = -value * 100
                unit = "ratio" if formula == "ratio" else "percent"
            else:
                return None
            if unit in {"percent", "ratio"} or formula == "mean":
                if value.as_tuple().exponent < -18:
                    step = Decimal("1e-18")
                    if value and abs(value) < step:
                        step = Decimal(1).scaleb(value.adjusted() - 17)
                    value = value.quantize(step)
        return format(value, "f"), unit
