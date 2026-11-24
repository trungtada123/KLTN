"""Bind an exact Financial lookup only after verifying its Market inputs."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import localcontext
from fractions import Fraction

from app.contexts.market.application.price_request import fold_price_text, parse_price_request
from app.contexts.query.application.answer_synthesis import _display_amount
from app.contexts.query.application.market_sql_results import VN, decimal_number
from app.contexts.query.application.query_plan import (
    MarketReturnWinnerDependency,
    QueryPlan,
    QueryTask,
)

_NUMERIC_DAY = r"\d{1,2}/\d{1,2}(?:/\d{4})?"
_ISO_DAY = r"\d{4}-\d{1,2}-\d{1,2}"
_DAY = rf"(?:{_ISO_DAY}|{_NUMERIC_DAY})"
_COMPARISON = re.compile(
    rf"(?:hay )?(?:giua|so sanh) (?P<left>.+?) (?:va|voi) (?P<right>.+?),? "
    rf"(?:ma|co phieu) nao (?:tang manh hon|tang nhieu hon|co ty le tang cao hon)"
    rf"(?: ve gia dong cua)? (?:tu|giua) (?:phien |ngay )?(?P<start>{_DAY})"
    rf" (?:den|toi|va) (?:phien |ngay )?(?P<end>{_DAY})"
)
_LOOKUP = re.compile(
    rf"(?:hay )?(?:tra(?: cuu)?|xem|cho (?:minh|toi|tui) biet) (?:dong |chi tieu )?(?P<metric>.+?) "
    rf"(?:trong|theo|tu) (?:bctc|bao cao tai chinh) (?P<scope>hop nhat|rieng)"
    rf" (?:cua )?(?:ma|co phieu|cong ty) (?:do|nay|tang manh hon)"
    rf" (?:tai|ngay|vao ngay|cuoi ngay) (?:ngay )?(?P<day>{_DAY})"
)
_CHAIN = re.compile(r"[?;.!]?\s*\b(?:roi|rồi|sau\s+(?:do|đó)|tiep\s+theo|tiếp\s+theo)\s+", re.I)
_SINGLE_METRIC = re.compile(r"\b(?:chenh lech|so sanh|tinh|du bao|neu|tai sao|vi sao)\b|[/%,;:]")
_EXTRA_METRIC = re.compile(r"\b(?:va|kem|cung voi|dong thoi)\b")
_CASH = re.compile(r"tien va (?:cac khoan )?tuong duong tien")


def _market_entity(name: str, context: dict) -> dict | None:
    name = re.sub(r"^(?:co phieu |ma(?: chung khoan)? )", "", name)
    found = {
        row["ticker"]: row
        for row in context.get("entities", [])
        if "market" in row.get("services", ()) and row.get("ticker")
        and name in {fold_price_text(alias) for alias in (row["ticker"], *row.get("aliases", ()))}
    }
    return next(iter(found.values())) if len(found) == 1 else None


def _literal_day(token: str, fallback_year: int | None = None) -> date | None:
    if token.count("/") == 1:
        if fallback_year is None:
            return None
        token = f"{token}/{fallback_year}"
    return parse_price_request(token).requested_date


def _metric_label(clause: str, folded_metric: str) -> str | None:
    if _CASH.fullmatch(folded_metric):
        return "tiền và tương đương tiền"
    if _SINGLE_METRIC.search(folded_metric) or _EXTRA_METRIC.search(folded_metric):
        return None
    words = clause.split()
    count = len(folded_metric.split())
    return next((label for i in range(len(words) - count + 1)
                 if fold_price_text(label := " ".join(words[i:i + count])) == folded_metric), None)


def market_return_dependency_plan(question: str, context: dict) -> QueryPlan | None:
    """Recognize an explicit two-session return followed by a winner-only report lookup."""
    if context.get("selected_report") or len(question) > 800:
        return None
    for separator in _CHAIN.finditer(question):
        market_clause = question[:separator.start()].strip(" ?.;!")
        financial_clause = question[separator.end():].strip(" ?.;!")
        market = _COMPARISON.fullmatch(fold_price_text(market_clause))
        financial = _LOOKUP.fullmatch(fold_price_text(financial_clause))
        if market and financial:
            break
    else:
        return None
    latest = _literal_day(market["end"])
    earliest = _literal_day(market["start"], latest.year if latest else None)
    report_day = _literal_day(financial["day"])
    entities = [_market_entity(market[name], context) for name in ("left", "right")]
    metric = _metric_label(financial_clause, financial["metric"])
    if (
        not earliest or not latest or earliest >= latest or not report_day or not metric
        or any(entity is None for entity in entities) or entities[0] == entities[1]
    ):
        return None
    candidates = [entity["ticker"] for entity in entities]
    if any(not re.fullmatch(r"[A-Z][A-Z0-9.-]{1,15}", ticker) for ticker in candidates):
        return None
    source = QueryTask(
        task_id="market_return", service="market", operation="query",
        interpreted_question=(
            f"{market_clause}. Để bước sau đối chiếu, trả từng giá đóng cửa ngày theo từng mã "
            f"{', '.join(candidates)} tại đúng phiên {earliest.isoformat()} và {latest.isoformat()}. "
            "Mỗi dòng gồm mã, ngày giao dịch, giá đóng cửa, tiền tệ, khung 1D và cơ sở điều chỉnh giá."
        ),
    )
    financial_task = QueryTask(
        task_id="financial_winner", service="financial", operation="lookup",
        interpreted_question=financial_clause, metrics=[metric],
        time_scope={"kind": "date", "date": report_day},
        constraints={"scope": "consolidated" if financial["scope"] == "hop nhat" else "separate"},
        depends_on=[source.task_id], entity_dependency=MarketReturnWinnerDependency(
            source_task_id=source.task_id, candidates=candidates, start_date=earliest, end_date=latest,
        ),
    )
    return QueryPlan(original_question=question, action="execute", tasks=[source, financial_task])


def _market_session(value: object) -> date | None:
    try:
        if isinstance(value, str) and len(value) > 10:
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime):
            if value.tzinfo is None or value.astimezone(VN).time() != datetime.min.time():
                return None
            return value.astimezone(VN).date()
        return value if isinstance(value, date) else date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _return_inputs(section: dict, request: MarketReturnWinnerDependency, context: dict):
    table, trace = section.get("market_query") or {}, section.get("sql_trace") or {}
    rows = table.get("rows") or []
    if (
        section.get("status") != "complete" or table.get("verification") != "read_only_sql_execution"
        or trace.get("status") != "COMPLETED" or trace.get("sql_origin") != "model"
        or (trace.get("database_boundary") or {}).get("read_only") != "on"
        or (trace.get("model_review") or {}).get("performed") is not True
        or len(rows) != 4 or table.get("row_count") != len(rows)
    ):
        return None
    roles = trace.get("same_session_columns") or {}
    lineage = trace.get("column_lineage") or {}
    fields = {
        "ticker": "instruments.ticker", "day": "price_bars.ts", "metric": "price_bars.close",
        "currency": "instruments.currency", "adjustment": "price_bars.adjustment_type",
        "timeframe": "price_bars.timeframe",
    }
    if roles.get("measure") != fields["metric"] or any(
        not roles.get(role) or set(lineage.get(roles[role]) or ()) != {column} for role, column in fields.items()
    ):
        return None
    instruments = {
        row.get("ticker"): row for row in context.get("entities", []) if "market" in row.get("services", ())
    }
    inputs = {}
    currencies, adjustments = set(), set()
    for row in rows:
        ticker, day, price, currency, adjustment, timeframe = (row.get(roles[role]) for role in fields)
        instrument = instruments.get(ticker, {})
        session = _market_session(day)
        key = ticker, session
        if (
            ticker not in request.candidates or session not in (request.start_date, request.end_date)
            or key in inputs or instrument.get("asset_type") != "Stock"
            or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or instrument.get("currency") != currency
            or adjustment not in {"unadjusted", "adjusted"}
            or timeframe != "1D"
        ):
            return None
        try:
            price = decimal_number(price)
        except ValueError:
            return None
        if price <= 0:
            return None
        inputs[key] = price
        currencies.add(currency)
        adjustments.add(adjustment)
    if len(currencies) != 1 or len(adjustments) != 1:
        return None
    return inputs, currencies.pop(), adjustments.pop()


def bind_market_return_winner(task: QueryTask, market_section: dict, context: dict) -> tuple[QueryTask | None, dict]:
    """Use only read-only, reviewed, comparable price rows, never model prose or ranking."""
    request = task.entity_dependency
    if request is None:
        raise ValueError("Financial lookup has no Market entity dependency")
    proof = {"source_task_id": request.source_task_id, "candidates": request.candidates,
             "start_date": request.start_date.isoformat(), "end_date": request.end_date.isoformat()}
    if market_section.get("task_id") != request.source_task_id or not (
        evidence := _return_inputs(market_section, request, context)
    ):
        return None, {**proof, "reason": "market_return_incomplete"}
    inputs, currency, adjustment = evidence
    first, last = request.start_date, request.end_date
    changes = {}
    displayed = {}
    for ticker in request.candidates:
        start, end = inputs[ticker, first], inputs[ticker, last]
        changes[ticker] = Fraction(end) / Fraction(start) - 1
        with localcontext() as decimal_context:
            decimal_context.prec = 40
            percent = (end - start) * 100 / start
        displayed[ticker] = _display_amount(percent, "%")
    proof.update(
        currency=currency, adjustment=adjustment, timeframe="1D", returns=displayed,
        endpoints={ticker: {"start": str(inputs[ticker, first]), "end": str(inputs[ticker, last])}
                   for ticker in request.candidates},
    )
    left, right = request.candidates
    if changes[left] == changes[right]:
        return None, {**proof, "reason": "market_return_tie"}
    ticker = max(changes, key=changes.__getitem__)
    if changes[ticker] <= 0:
        return None, {**proof, "reason": "market_return_no_increase"}
    proof["winner"] = ticker
    report_day = task.time_scope.date.isoformat()
    documents = [
        doc for doc in context.get("documents", [])
        if doc.get("ticker") == ticker and doc.get("scope") == task.constraints.scope
        and isinstance(doc.get("id"), str)
        and report_day == (doc.get("edition_end") or (doc.get("report_period") or {}).get("end"))
    ]
    if not documents:
        return None, {**proof, "reason": "winner_report_unavailable"}
    if len(documents) != 1:
        return None, {**proof, "reason": "winner_report_ambiguous"}
    scope = "hợp nhất" if task.constraints.scope == "consolidated" else "riêng"
    bound = QueryTask.model_validate({
        **task.model_dump(), "entities": [{"mention": ticker, "ticker": ticker, "entity_id": ticker,
                                           "provenance": "verified_catalog"}],
        "interpreted_question": f"Tra {task.metrics[0]} của {ticker} trong BCTC {scope} tại {report_day}.",
        "depends_on": [], "entity_dependency": None,
        "constraints": {**task.constraints.model_dump(), "document_id": documents[0]["id"]},
    })
    return bound, {**proof, "reason": "market_return_verified"}


def market_return_tie_plan(task: QueryTask, proof: dict, question: str) -> QueryPlan | None:
    if proof.get("reason") != "market_return_tie" or task.entity_dependency is None:
        return None
    candidates = task.entity_dependency.candidates
    if proof.get("candidates") != candidates:
        return None
    lookup = QueryTask.model_validate({
        **task.model_dump(),
        "depends_on": [],
        "entity_dependency": None,
        "missing_fields": ["entity"],
    })
    return QueryPlan(
        original_question=question,
        action="clarify",
        tasks=[lookup],
        clarification={
            "fields": ["entity"],
            "task_ids": [task.task_id],
            "question": f"{' và '.join(candidates)} đồng hạng. Bạn muốn đọc BCTC của mã nào?",
            "options": [{"label": ticker, "value": ticker} for ticker in candidates],
        },
    )
