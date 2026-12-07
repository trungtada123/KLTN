"""Bounded, private projection of executor results for answer synthesis."""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from itertools import islice
from zoneinfo import ZoneInfo

from app.contexts.market.application.price_request import parse_price_request
from app.contexts.query.application.date_display import display_iso_day
from app.contexts.query.application.query_plan import FINANCIAL_FACTOR_PATTERN

_USABLE = ("complete", "partial", "source_limited")
MAX_SYNTHESIS_REFERENCES = 32
_MAX_PER_TASK = 8
_MAX_SESSIONS = 64
_MAX_EXCERPT = 1000
_MARKET_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_PRIVATE_TEXT = re.compile(
    r"https?://\S+|(?:AIza[A-Za-z0-9_-]{25,}|AQ\.[A-Za-z0-9_-]{30,})", re.I
)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _items(value, limit):
    return islice(value, limit) if isinstance(value, (list, tuple)) else ()


def _text(value, limit=160):
    if not isinstance(value, str):
        return None
    return _PRIVATE_TEXT.sub("[đã ẩn]", value[: limit * 4]).strip()[:limit] or None


def _symbol(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Z0-9.-]{1,16}", value) else None


def _iso(value, *, day=False):
    try:
        if day:
            if isinstance(value, datetime):
                return None
            return (value if isinstance(value, date) else date.fromisoformat(value)).isoformat()
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        return stamp.isoformat() if stamp.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def _number(value):
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
        return None
    try:
        raw = str(value)
        number = Decimal(raw) if len(raw) <= 64 else None
    except (InvalidOperation, ValueError):
        return None
    if number is None or not number.is_finite() or not -40 <= number.adjusted() <= 30:
        return None
    if number == 0:
        return "0"
    result = format(number, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def _index(value, *, minimum=0):
    return value if type(value) is int and minimum <= value <= 10000 else None


def _present(**values):
    return {key: value for key, value in values.items() if value is not None}


def _context(task):
    entities = list(_items(task.get("entities"), 2))
    window = _dict(task.get("time_scope"))
    constraints = _dict(task.get("constraints"))
    scope = constraints.get("scope")
    return _present(
        ticker=_symbol(_dict(entities[0]).get("ticker")) if len(entities) == 1 else None,
        operation=_text(task.get("operation"), 32),
        aggregation=_text(task.get("aggregation"), 32),
        scope=scope if scope in ("separate", "consolidated") else None,
        period_start=_iso(window.get("start"), day=True),
        period_end=_iso(window.get("date") or window.get("end"), day=True),
    )


def market_empty_message(task, question: str | None = None):
    window = _dict(task.get("time_scope"))
    day = _iso(window.get("date"), day=True) if window.get("kind") == "date" else None
    if day is None:
        request = parse_price_request(question or _text(task.get("interpreted_question"), 8000) or "")
        day = request.requested_date.isoformat() if request.requested_date else None
    tickers = [_symbol(_dict(entity).get("ticker")) for entity in _items(task.get("entities"), 10)]
    tickers = list(dict.fromkeys(filter(None, tickers)))
    scope = f" cho {', '.join(tickers)}" if tickers else ""
    if day:
        scope += f" trong phiên {display_iso_day(day)}"
    return f"Không tìm thấy dữ liệu thị trường{scope}."


def _market_dimension(value, kind):
    if kind == "date":
        if local_day := _iso(value, day=True):
            return date.fromisoformat(local_day).strftime("%d/%m/%Y")
        if timestamp := _iso(value):
            local = datetime.fromisoformat(timestamp).astimezone(_MARKET_TZ)
            date_format = "%d/%m/%Y %H:%M:%S" if local.time() != datetime.min.time() else "%d/%m/%Y"
            return local.strftime(date_format)
    if kind == "boolean" and type(value) is bool:
        return "Có" if value else "Không"
    return _text(str(value), 160) if value is not None else None


def _market_query(section, task):
    table = _dict(section.get("market_query"))
    columns = [column for column in _items(table.get("columns"), 32) if isinstance(column, dict)]
    trace = _dict(section.get("sql_trace"))
    lineage = _dict(trace.get("column_lineage"))
    if lineage:
        # Constant labels may help display a SQL table, but they are not source
        # evidence and must not become observed dates or fabricated narratives.
        columns = [column for column in columns if lineage.get(column.get("name"))]
    ticker_source = "instruments.ticker"
    ticker_column = next((name for name, sources in lineage.items()
                          if sources in ([ticker_source], (ticker_source,))), "ticker")
    session_columns = _dict(trace.get("same_session_columns"))
    if table.get("rows") == []:
        yield ("empty",), {"kind": "passage", "required": True,
            "text": _text(section.get("market_empty_message")) or market_empty_message(task),
            "source": {"name": "SSI FCData · SQL"}}
        return
    for index, row in enumerate(_items(table.get("rows"), 501)):
        if not isinstance(row, dict):
            continue
        dimensions = []
        for column in columns:
            name, kind = column.get("name"), column.get("kind")
            if name == ticker_column or kind not in {"text", "date", "boolean"}:
                continue
            value = row.get(name)
            if value == "VND" and (
                lineage.get(name) in (["instruments.currency"], ("instruments.currency",))
                or name == "currency"
            ):
                continue
            label = _text(column.get("description") or name, 160)
            if label and (shown := _market_dimension(value, kind)):
                dimensions.append({"label": label, "value": shown})
        context = "; ".join(
            str(column.get("description") or column.get("name")) + ": " + str(row.get(column.get("name")))
            for column in columns if column.get("kind") in {"text", "date", "boolean"}
            and column.get("name") != ticker_column
            and row.get(column.get("name")) is not None
        )
        missing = [str(column.get("description") or column.get("name")) for column in columns
                   if row.get(column.get("name")) is None]
        if missing:
            yield (index, "missing"), {"kind": "passage", "required": True,
                "text": "Dòng kết quả " + (str(row.get(ticker_column)) if row.get(ticker_column) else str(index+1))
                        + ": các trường " + ", ".join(missing) + " trả về NULL, chưa có giá trị để kết luận.",
                "source": {"name": "SSI FCData · SQL"}}
        numeric = False
        for column in columns:
            name = column.get("name")
            if column.get("kind") != "number" or (value := _number(row.get(name))) is None:
                continue
            numeric = True
            session_price = None
            if name == session_columns.get("metric"):
                session_price = _market_session_price(
                    section, table, trace, session_columns, row, lineage,
                )
            yield (index, name), {
                "kind": "number", "metric": _text(column.get("description") or name, 240),
                "value": value, "unit": _text(column.get("unit"), 80) or "",
                "ticker": _symbol(row.get(ticker_column)), "operation": "query",
                "result_column": name,
                "result_row": index,
                "column_sources": list(lineage.get(name) or []),
                "row_context": _text(context, 500),
                "row_dimensions": dimensions,
                "verification": table.get("verification"), "source": {"name": "SSI FCData · SQL"},
                **({"same_session_price": session_price} if session_price else {}),
            }
        if not numeric:
            text = "; ".join(str(column.get("description") or column.get("name")) + ": "
                + (str(row.get(column.get("name"))) if row.get(column.get("name")) is not None else "chưa có dữ liệu")
                for column in columns)
            yield (index, "text"), {"kind": "passage", "text": _text(text, 1000),
                                      "source": {"name": "SSI FCData · SQL"}}


def _market_session_price(section, table, trace, columns, row, lineage):
    """Project the observed date and instrument currency independently of model labels."""
    if (section.get("status") != "complete"
            or table.get("verification") != "read_only_sql_execution"
            or trace.get("sql_origin") != "model" or trace.get("status") != "COMPLETED"
            or _dict(trace.get("model_review")).get("performed") is not True):
        return None
    measure = columns.get("measure")
    if measure not in {"price_bars.open", "price_bars.high", "price_bars.low", "price_bars.close"}:
        return None
    sources = {"ticker": "instruments.ticker", "day": "price_bars.ts", "metric": measure}
    if "currency" in columns:
        sources["currency"] = "instruments.currency"
    if any(lineage.get(columns.get(role)) not in ([source], (source,))
           for role, source in sources.items()):
        return None
    ticker = _symbol(row.get(columns["ticker"]))
    raw_day = row.get(columns["day"])
    day = _iso(raw_day, day=True)
    if day is None and (timestamp := _iso(raw_day)):
        day = datetime.fromisoformat(timestamp).astimezone(_MARKET_TZ).date().isoformat()
    instrument = _dict(_dict(section.get("_market_session_instruments")).get(ticker))
    currency = instrument.get("currency")
    if (not ticker or not day or instrument.get("asset_type") != "Stock"
            or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or ("currency" in columns and row.get(columns["currency"]) != currency)):
        return None
    return {"ticker": ticker, "day": day, "metric": measure, "currency": currency}


def _market(section, task):
    if "market_query" in section:
        yield from _market_query(section, task)
        return
    for claim in _items(section.get("claims"), _MAX_PER_TASK):
        if not isinstance(claim, dict) or claim.get("claim_type") != "market_metric":
            continue
        if claim.get("support_status") != "supported":
            continue
        ticker, metric = _symbol(claim.get("ticker")), _text(claim.get("metric"), 64)
        observation = _dict(claim.get("value"))
        value, unit = _number(observation.get("value")), _text(observation.get("unit"), 64)
        inputs = observation.get("inputs")
        if not (ticker and metric and unit and isinstance(inputs, (list, tuple)) and inputs):
            continue
        dates = [_iso(_dict(row).get("date"), day=True) for row in _items(inputs, 10001)]
        if len(dates) != len(inputs) or None in dates:
            continue
        sessions = sorted(set(dates))
        source = _dict(_dict(inputs[0]).get("source_row")) or _dict(inputs[0])
        operation = _text(task.get("operation"), 32)
        if operation == "history":
            for row, day in zip(inputs, dates, strict=True):
                number = _number(_dict(row).get("value"))
                if number is not None:
                    yield (ticker, metric, day, number), {
                        "kind": "number", "ticker": ticker, "metric": metric,
                        "value": number, "unit": unit, "operation": operation,
                        "period_end": day, "source": {"name": "SSI FCData"},
                    }
            continue
        if value is None:
            continue
        channel = _text(source.get("channel"), 64) if len(inputs) == 1 else None
        aggregation = _text(task.get("aggregation"), 32)
        extreme_dates = (
            sorted({day for row, day in zip(inputs, dates, strict=True)
                    if _number(_dict(row).get("value")) == value})
            if aggregation in {"min", "max"} else []
        )
        yield (ticker, metric, tuple(sessions), value), _present(
            kind="number", ticker=ticker, metric=metric, value=value, unit=unit,
            operation=operation, aggregation=aggregation,
            indicator_period=_index(_dict(task.get("parameters")).get("period"), minimum=1)
            if operation == "indicator" else None,
            quote_kind=_text(task.get("quote_kind"), 32),
            period_start=sessions[0] if len(sessions) > 1 else None,
            period_end=sessions[-1],
            sample_count=_index(observation.get("sample_count"), minimum=1),
            session_dates=sessions if len(sessions) <= _MAX_SESSIONS else None,
            extreme_dates=extreme_dates if 0 < len(extreme_dates) <= _MAX_SESSIONS else None,
            event_time=_iso(source.get("event_time")) if len(inputs) == 1 else None,
            source=_present(name="SSI FCData", channel=channel),
        )


def _financial_label(value):
    label = _text(value)
    return re.sub(r"\s*<br\s*/?>\s*", " ", label, flags=re.IGNORECASE) if label else None


def _financial_source(identity, report_title=None):
    return _present(
        name=_text(report_title) or "Báo cáo tài chính",
        page=_index(identity.get("page"), minimum=1),
        table=_text(identity.get("table_id"), 64),
        row=_index(identity.get("row")), col=_index(identity.get("col")),
        row_code=_text(identity.get("row_code"), 32),
        unit_page=_index(identity.get("unit_page"), minimum=1),
        heading=_text(identity.get("heading")), column=_financial_label(identity.get("column_label")),
    )


def _cell(proof, context):
    if not isinstance(proof, dict):
        return None
    document, source_id = proof.get("document_id"), proof.get("source_id")
    value, unit = _number(proof.get("value")), _text(proof.get("unit"), 64)
    metric, day = _financial_label(proof.get("label")), _iso(proof.get("day"), day=True)
    proof_ticker = _symbol(proof.get("ticker"))
    task_ticker = context.get("ticker")
    if proof_ticker and task_ticker and proof_ticker != task_ticker:
        return None
    ticker = proof_ticker or task_ticker
    source = _financial_source(proof, proof.get("report_title"))
    if (not all(isinstance(part, str) and part for part in (document, source_id))
            or not (unit and metric and day and ticker and "page" in source)
            or value is None):
        return None
    return (document, source_id), _present(
        kind="number", ticker=ticker, metric=metric, value=value, unit=unit, source=source,
        scope=context.get("scope"), operation=context.get("operation"),
        period_start=_iso(proof.get("period_start"), day=True), period_end=day,
        period_role=_text(proof.get("period_role"), 32),
    )


def _financial(section, task):
    context = _context(task)
    proved = set()
    for proof in (section.get("verified_numeric"), *_items(section.get("verified_numerics"), 8)):
        if cell := _cell(proof, context):
            proved.add(cell[0])
            yield cell

    calculation = _dict(section.get("calculation"))
    formula = calculation.get("formula")
    value, unit = _number(calculation.get("value")), _text(calculation.get("unit"), 64)
    factor = calculation.get("factor") if formula == "multiply" else None
    operands = [_cell(proof, context) for proof in _items(calculation.get("operand_proofs"), 5)]
    if formula == "multiply":
        valid_operands = (
            len(operands) == 1 and isinstance(factor, str)
            and re.fullmatch(FINANCIAL_FACTOR_PATTERN, factor) is not None
        )
    elif formula in ("add", "mean"):
        valid_operands = 2 <= len(operands) <= 4
    elif formula == "sum_minus":
        valid_operands = len(operands) == 3 and all(operands) and len({cell[0] for cell in operands}) == 3
    else:
        valid_operands = (
            formula in ("subtract", "ratio", "percent_change", "percent_of_total", "loss_margin")
            and len(operands) == 2
        )
    if (section.get("status") == "complete" and value is not None and unit
            and valid_operands and all(operands)):
        order = list(_items(calculation.get("operand_order"), 5))
        if len(order) != len(operands):
            order = [None] * len(operands)
        for cell, operand_task in zip(operands, order, strict=True):
            proved.add(cell[0])
            yield cell[0], {**cell[1], "_operand_task": operand_task}
        keys = tuple(cell[0] for cell in operands)
        metrics = {cell[1].get("metric") for cell in operands}
        yield ("calculation", formula, keys, factor), _present(
            kind="number", ticker=context.get("ticker"), operation="calculate",
            metric=next(iter(metrics)) if len(metrics) == 1 else None,
            value=value, unit=unit, formula=formula, factor=factor, _operand_keys=keys,
            source={"name": "Báo cáo tài chính"},
        )

    sources = (section.get("financial"), *_items(section.get("source_turns"), 8))
    for report in sources:
        if not isinstance(report, dict) or report.get("status") not in ("draft", "partial"):
            continue
        if _dict(report.get("publication_validation")).get("valid") is False:
            continue
        document = report.get("document_id")
        if not isinstance(document, str) or not document:
            continue
        for citation in _items(report.get("citations"), _MAX_PER_TASK):
            if not isinstance(citation, dict) or any(
                citation.get(key) is not None for key in ("table_id", "row", "col")
            ):
                continue
            source_id, quote = citation.get("source_id"), _text(citation.get("quote"), _MAX_EXCERPT)
            source = _financial_source(citation, report.get("report_title"))
            if (isinstance(source_id, str) and source_id and (document, source_id) not in proved
                    and quote and "page" in source):
                yield (document, source_id), {**context, "kind": "passage", "text": quote,
                                               "source": source}


def _news(section, task):
    context = _context(task)
    groups = []
    for index, claim in enumerate(_items(section.get("claims"), 16)):
        if not isinstance(claim, dict) or claim.get("claim_type") != "fact":
            continue
        status = claim.get("support_status")
        if status not in ("confirmed", "reported", "disputed"):
            continue
        priority = status == "disputed" or claim.get("event_status") in ("retracted", "cancelled")
        ticker = _symbol(claim.get("ticker")) or context.get("ticker")
        entries = []
        seen = set()
        for evidence in _items(claim.get("evidence"), _MAX_PER_TASK):
            evidence = _dict(evidence)
            quote = _text(evidence.get("quote"), _MAX_EXCERPT)
            published = _iso(evidence.get("published_at"))
            name = _text(evidence.get("source"))
            if not (quote and published and name):
                continue
            identity = (index, name, published, quote, ticker, status)
            if identity in seen:
                continue
            seen.add(identity)
            entries.append((identity, _present(
                kind="passage", ticker=ticker, operation=context.get("operation"),
                news_claim=index, full_quote=True if priority else None,
                text=quote, support_status=status, published_at=published,
                event_time=_iso(claim.get("event_time")), source={"name": name},
            )))
        if entries:
            groups.append((priority, entries))
    # Give each claim a representative before adding corroborating sources.
    # Local ordinals keep distinct claims separate without exposing private IDs.
    groups.sort(key=lambda group: not group[0])
    for position in range(_MAX_PER_TASK):
        for _priority, entries in groups:
            if position < len(entries):
                yield entries[position]


def news_claims_covered(sections, evidence):
    """Refuse synthesis if its budgets excluded an eligible News claim entirely."""
    covered = {(row["task_id"], row["news_claim"]) for row in evidence
               if row.get("service") == "news" and "news_claim" in row}
    for section in _items(sections, 16):
        if (not isinstance(section, dict) or section.get("service") != "news"
                or section.get("status") not in _USABLE):
            continue
        claims = section.get("claims")
        if isinstance(claims, (list, tuple)) and len(claims) > 16:
            return False
        # Unscanned evidence may contain a correction even when the claim's
        # support label is confirmed. Keep the branch answer in that case.
        if any(isinstance(claim, dict) and claim.get("claim_type") == "fact"
               and claim.get("support_status") in ("confirmed", "reported", "disputed")
               and isinstance(claim.get("evidence"), (list, tuple))
               and len(claim["evidence"]) > _MAX_PER_TASK
               for claim in _items(claims, 16)):
            return False
        for _key, fields in _news(section, _dict(section.get("task"))):
            if (section.get("task_id"), fields["news_claim"]) not in covered:
                return False
    return True


def _general(section, task):
    explanation = _dict(section.get("explanation"))
    text = _text(explanation.get("text"), 1000)
    if text and explanation.get("basis") == "general_knowledge":
        yield ("conceptual", text), {"kind": "explanation", "text": text,
                                     "basis": "general_knowledge"}


def synthesis_evidence(sections) -> list[dict]:
    """Return local references to eligible facts without exposing source access tokens."""
    refs = []
    emitted = {}
    projectors = {"market": _market, "news": _news, "financial": _financial, "general": _general}
    for section in _items(sections, 16):
        if not isinstance(section, dict) or section.get("status") not in _USABLE:
            continue
        service, task_id = section.get("service"), section.get("task_id")
        project = projectors.get(service) if isinstance(service, str) else None
        if project is None or not isinstance(task_id, str):
            continue
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", task_id):
            continue
        local_refs = {}
        entries = project(section, _dict(section.get("task")))
        for key, fields in entries:
            if key in local_refs:
                continue
            operand_task = fields.pop("_operand_task", None)
            if isinstance(operand_task, str) and (service, operand_task, key) in emitted:
                local_refs[key] = emitted[(service, operand_task, key)]
                continue
            operand_keys = fields.pop("_operand_keys", ())
            if operand_keys:
                if not all(operand in local_refs for operand in operand_keys):
                    continue
                fields["operand_refs"] = [local_refs[operand] for operand in operand_keys]
            ref = f"E{len(refs) + 1}"
            local_refs[key] = ref
            emitted[(service, task_id, key)] = ref
            refs.append({"ref": ref, "task_id": task_id, "service": service, **fields})
            if len(refs) >= MAX_SYNTHESIS_REFERENCES:
                return refs
            if len(local_refs) >= _MAX_PER_TASK:
                break
    return refs


def summary_is_limited(sections, evidence):
    """Report bounded summaries explicitly; detailed branch results remain available."""
    for section in _items(sections, 16):
        if not isinstance(section, dict) or section.get("status") not in _USABLE:
            continue
        claims = section.get("claims")
        if isinstance(claims, list) and len(claims) > _MAX_PER_TASK:
            return True
        if section.get("service") == "news":
            available = sum(row.get("service") == "news"
                            and row.get("task_id") == section.get("task_id") for row in evidence)
            if sum(1 for _ in _news(section, _dict(section.get("task")))) > available:
                return True
            # The projector itself bounds claims and evidence scanning.
            if any(isinstance(claim, dict) and isinstance(claim.get("evidence"), (list, tuple))
                   and len(claim["evidence"]) > _MAX_PER_TASK
                   for claim in _items(claims, 16)):
                return True
        if section.get("service") == "market":
            available = sum(row.get("task_id") == section.get("task_id") for row in evidence)
            seen = set()
            for key, _fields in _market(section, _dict(section.get("task"))):
                seen.add(key)
                if len(seen) > available:
                    return True
    return False
