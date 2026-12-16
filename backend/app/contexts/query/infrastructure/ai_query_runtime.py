"""Owned web execution of one grounded plan and typed domain requests.

The runtime receives authenticated conversation state. It does not read test
cases, reinterpret questions with the legacy routers, or publish private traces.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.contexts.market.application.data_catalog import build_data_catalog
from app.contexts.news.application.planner import saved_only_news_requested
from app.contexts.query.infrastructure.ssi_daily_quote import price_plan, read_external_quote, read_quote
from app.contexts.query.application.answer_synthesis import (
    market_dated_close_conclusion, market_difference_conclusion, market_intraday_conclusion,
    synthesize_answer,
)
from app.contexts.query.application.answer_synthesis_evidence import (
    market_empty_message, summary_is_limited, synthesis_evidence,
)
from app.contexts.query.application.clarification_reply import pending_clarification
from app.contexts.query.application.domain_requests import news_request_from_task
from app.contexts.query.application.financial_accounting_intent import bind_explicit_accounting_question
from app.contexts.query.application.financial_attribution_plan import bind_reported_profit_attribution
from app.contexts.query.application.financial_calculation_summary import compose_financial_calculations
from app.contexts.query.application.financial_disclosure_summary import compose_financial_disclosures
from app.contexts.query.application.financial_multi_point import (
    attach_financial_addendum,
    bind_multi_point_financial,
    split_financial_breakdown_addendum,
)
from app.contexts.query.application.financial_scope import (
    bind_component_scope_followup,
    bind_missing_annual_report_operands,
    require_financial_scope_choice,
    unproven_financial_component_scope,
)
from app.contexts.query.application.market_narrative import (
    annotate_news_price_context,
    market_narrative,
    market_period_comparison,
)
from app.contexts.query.application.market_return_dependency import (
    bind_market_return_winner,
    market_return_dependency_plan,
    market_return_tie_plan,
)
from app.contexts.query.application.market_sql_results import (
    is_exact_close_comparison,
    is_opening_gap,
    value_of_market_inputs,
)
from app.contexts.query.application.news_continuation import (
    dividend_followup_plan,
    news_topic,
    previous_read_plan,
)
from app.contexts.query.application.news_routing import (
    bounded_news_plan,
    explicit_archive_facts,
    ground_disclosure_plan,
    mixed_publisher_news_clause,
    should_ground_news_request,
    split_news_time_scopes,
)
from app.contexts.query.application.news_synthesis import synthesize_news_result
from app.contexts.query.application.plan_continuation import (
    InvalidPlanChoice,
    apply_plan_choice,
    supported_choice_indices,
)
from app.contexts.query.application.plan_execution import execute_query_plan
from app.contexts.query.application.progress import report_progress
from app.contexts.query.application.query_plan import FINANCIAL_MULTI_POINT_FORMULAS, QueryPlan, QueryTask
from app.contexts.query.application.query_recovery import (
    bind_catalog_period_comparison,
    bind_collector_close_lookup,
    bind_collector_comparison,
    bind_dated_market_refresh,
    bind_verified_balance_lookup,
    independent_financial_news,
    recover_financial_equality,
    recover_independent_sources,
    recover_literal_market_quote,
    recover_market_close_comparison,
    recover_market_dated_close,
    recover_market_news_close,
    recover_market_session_range,
    recover_revenue_choice,
)
from app.contexts.news.application.source_status import dated_publisher_answer_supported
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiUnavailable,
)
from app.contexts.query.infrastructure.general_task_service import execute_general_task
from app.contexts.query.infrastructure.public_query_context import build_public_query_context
from app.contexts.query.infrastructure.query_interpreter import (
    InterpretationError,
    interpret_question,
    plan_financial_expression,
    resolve_plan_news_source_modes,
)
from app.core.gemini_pool_budget import _deadline
from app.core.operations_status import record_gemini_stage
from app.db.models import ConversationTurnRecord, DatasetSnapshotRecord
from app.integrations import financial_ai_dialogue
from app.integrations.financial_query_tasks import FinancialTaskExecutor, lookup_composition_facts
from app.integrations.financial_report_selection import fold as fold_financial_text
from app.integrations.financial_report_selection import has_requested_scope
from app.integrations.financial_reports import ReportError, financial_stage
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)
_MONEY_UNITS = {"instrument.currency", "instrument.currency per share"}
_PLANNER_ERRORS = {
    TimeoutError: ("ai_query_planner_timeout", "Bước phân tích câu hỏi đã hết thời gian."),
    GeminiRateLimitError: (
        "ai_query_planner_rate_limited",
        "Dịch vụ phân tích đã chạm hạn mức tạm thời.",
    ),
    GeminiUnavailable: (
        "ai_query_planner_unavailable",
        "Dịch vụ phân tích câu hỏi đang gián đoạn.",
    ),
    InterpretationError: (
        "ai_query_plan_invalid",
        "Hệ thống chưa lập được kế hoạch tra cứu hợp lệ.",
    ),
}
_PLANNER_WARNING_CODES = {item[0] for item in _PLANNER_ERRORS.values()}
_NEWS_SCOPE_TITLES = {
    "publication": "Tin trong kỳ",
    "prior_effective": "Sự kiện cũ còn ảnh hưởng",
}
_SECTION_FAILURES = {
    "request_deadline": ("query_section_deadline", "Phần này đã hết thời gian xử lý."),
    "dependency_not_complete": (
        "query_section_dependency_incomplete",
        "Chưa có kết quả nguồn cần thiết để hoàn tất phần này.",
    ),
    "service_not_enabled": (
        "query_section_unavailable",
        "Chức năng này đang tắt trong cấu hình hiện tại.",
    ),
    "domain_execution_error": (
        "query_section_unavailable",
        "Dịch vụ xử lý phần này đang gián đoạn.",
    ),
    "invalid_domain_response": (
        "query_section_unavailable",
        "Dịch vụ trả kết quả ở định dạng chưa xử lý được.",
    ),
}


async def _write_financial_lookup(reports, task, section, dialogue, deadline):
    """Write the existing verified cell as prose while retaining its owner-bound source."""
    proof = section["verified_numeric"]
    public = section["financial"]
    request_context = public.setdefault("request_context", {})
    report_progress("financial", "running", "Đang tìm các đoạn liên quan trong PDF")
    facts = None
    passages = []
    try:
        facts = lookup_composition_facts(task, proof)
        remaining = min(23.0, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError
        async with asyncio.timeout(remaining):
            with financial_stage("retrieve_passages"):
                passages = await asyncio.to_thread(
                    reports._registered_passages, {"document_id": proof["document_id"]},
                    proof, task.interpreted_question,
                )
            if passages:
                report_progress("financial", "running", "AI đang diễn đạt từ ô nguồn đã kiểm")
                with financial_stage("compose_lookup"):
                    answer = await asyncio.to_thread(
                        financial_ai_dialogue.write_answer, reports.settings,
                        dialogue, facts, passages,
                        timeout=min(remaining, max(0.01, deadline - time.monotonic())),
                    )
            else:
                answer = None
    except (
        GeminiRateLimitError, GeminiUnavailable, TimeoutError, OSError,
        ValueError, TypeError, KeyError, ArithmeticError,
    ) as error:
        message, warning = {
            GeminiRateLimitError: (
                "Dịch vụ AI đang bị giới hạn lượt xử lý.", "financial_ai_composition_rate_limited",
            ),
            TimeoutError: (
                "Bước diễn đạt chưa hoàn tất trong thời gian cho phép.",
                "financial_ai_composition_timeout",
            ),
        }.get(type(error), (
            "Dịch vụ diễn đạt đang gián đoạn.", "financial_ai_composition_unavailable",
        ))
        if isinstance(error, ValueError):
            message = "Phần diễn đạt chưa qua kiểm tra nguồn."
            warning = "financial_ai_composition_unverified"
        if isinstance(error, financial_ai_dialogue.AnswerValidationError):
            request_context["validation_failure"] = error.code
            logger.info("Financial answer validation failed: %s", error.code)
        answer = None
    else:
        message = "Chưa đọc được các đoạn PDF dùng để diễn đạt."
        warning = "financial_ai_passages_unavailable"
    if not answer:
        answer = f"{message} Bạn có thể mở ô số đã xác minh trong PDF để đối chiếu."
        section["status"] = public["status"] = "partial"
        section["financial_stop"] = "draft_unverified"
        section["warnings"].append(warning)
        request_context["answer_path"] = "verified_evidence_only"
        if facts:
            public["verified_fact"] = {**facts, "source_id": proof["source_id"]}
            public["ai_processing"] = {"answer": None, "pdf_passages": len(passages)}
        claim = ""
    else:
        claim = answer
        notice = request_context.get("period_notice")
        if notice:
            answer += "\n" + notice
        request_context["answer_path"] = "top5_and_verified_cell"
        public["ai_processing"] = {"answer": "gemini", "pdf_passages": len(passages)}
        report_progress("financial", "running", "Đã đối chiếu câu trả lời với ô PDF")
    section["answer"] = public["answer"] = answer
    section.setdefault("dataset_snapshot_id", "financial_report")
    public["citations"] = [
        {
            **citation, "claim_text": claim,
            **({"metric": facts["metric"]} if facts and citation["source_id"] == proof["source_id"]
               else {}),
        }
        for citation in public.get("citations", [])
    ]


def json_values(value):
    """Preserve source Decimal precision in durable JSON and UI traces."""
    if isinstance(value, (Decimal, datetime, date)):
        return str(value) if isinstance(value, Decimal) else value.isoformat()
    if isinstance(value, dict):
        return {key: json_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_values(item) for item in value]
    return value


def owned_plan_history(db: Session, conversation_id: str, current_turn_id: str) -> list[dict]:
    turns = db.scalars(
        select(ConversationTurnRecord)
        .where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.id != current_turn_id,
            ConversationTurnRecord.status.in_(("success", "partial")),
        )
        .order_by(ConversationTurnRecord.started_at.desc(), ConversationTurnRecord.id.desc())
        .limit(6)
    )
    # No saved answer prose or selected source text goes back into the router.
    history = []
    for turn in turns:
        if (turn.request_options or {}).get("portfolio_context"):
            continue
        response = turn.response or {}
        item = {"question": turn.question, "plan": response.get("query_plan")}
        selected = (turn.request_context or {}).get("context", {}).get("document_id")
        if selected:
            item["selected_financial_report_id"] = selected
        if item["plan"] is None and _PLANNER_WARNING_CODES.intersection(response.get("warnings") or ()):
            item["planner_failed"] = True
        sections = response.get("sections") or []
        if sections and all(section.get("service") == "financial" for section in sections):
            cited_reports = {
                source["document_id"]
                for section in sections
                for source in (section.get("source_turns") or [section.get("financial")])
                if source and source.get("citations") and source.get("document_id")
            }
            if len(cited_reports) == 1:
                item["financial_report_id"] = next(iter(cited_reports))
        history.append(item)
    return history[::-1]


def _choice_plan(db, request, context, conversation_id, current_turn_id):
    choice = request.options.plan_followup
    if choice is None:
        return None
    previous = db.scalar(
        select(ConversationTurnRecord)
        .where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.id != current_turn_id,
            ConversationTurnRecord.status.in_(("success", "partial")),
        )
        .order_by(ConversationTurnRecord.started_at.desc(), ConversationTurnRecord.id.desc())
        .limit(1)
    )
    if previous is None or previous.id != str(choice.turn_id):
        raise HTTPException(status_code=409, detail="Lựa chọn làm rõ đã cũ. Hãy đặt lại câu hỏi.")
    stored = (previous.response or {}).get("query_plan")
    if not stored:
        raise HTTPException(status_code=409, detail="Không tìm thấy yêu cầu làm rõ đã lưu.")
    try:
        return apply_plan_choice(
            QueryPlan.model_validate(stored), choice.option_index, context, request.question
        )
    except (ValueError, InvalidPlanChoice) as exc:
        raise HTTPException(
            status_code=409, detail="Lựa chọn không còn phù hợp. Bạn có thể nhập lời làm rõ."
        ) from exc


def _format_market_money(value: Decimal | str) -> str:
    """Format an exact amount for display using Vietnamese separators."""
    whole, _, fraction = format(Decimal(value), ",f").partition(".")
    fraction = fraction.rstrip("0")
    return whole.replace(",", ".") + (f",{fraction}" if fraction else "")


def _requested_tickers(task) -> list[str]:
    return list(dict.fromkeys(entity.ticker for entity in task.entities if entity.ticker))


def _price_unit(ticker, currencies, asset_types=None):
    kind = (asset_types or {}).get(ticker)
    currency = (currencies or {}).get(ticker) or "đơn vị tiền tệ"
    if kind == "Index":
        return "điểm"
    if kind == "Future":
        return "đơn vị giá hợp đồng từ nguồn"
    if kind == "UNKNOWN":
        return "đơn vị giá nguồn chưa xác định"
    suffix = {
        "Bond": "trái phiếu",
        "CW Product": "chứng quyền",
        "ETF Product": "chứng chỉ quỹ",
        "Investment Fund": "chứng chỉ quỹ",
    }.get(kind, "cổ phiếu")
    return currency + "/" + suffix


def _compare_daily_prices(task, entities, currencies, asset_types=None):
    """Summarize a verified comparison of daily prices on the same session."""
    tickers = _requested_tickers(task)
    if len(tickers) < 2:
        return None, False

    prices = {}
    dates = set()
    for ticker in tickers:
        output = entities.get(ticker, {})
        inputs = output.get("inputs", [])
        if output.get("status") != "ANSWERABLE" or len(inputs) != 1 or not inputs[0].get("date"):
            return "Chưa đủ giá theo phiên cho tất cả mã để so sánh trực tiếp.", False
        prices[ticker] = Decimal(output["value"])
        dates.add(date.fromisoformat(str(inputs[0]["date"])))
    if len(dates) != 1:
        return "Các giá đang thuộc những phiên khác nhau, nên chưa thể so sánh trực tiếp.", False
    units = {
        _price_unit(ticker, currencies, asset_types)
        if currencies.get(ticker) and (asset_types or {}).get(ticker) not in {"UNKNOWN", "Future"}
        else None
        for ticker in tickers
    }
    if None in units or "" in units or len(units) != 1:
        return "Chưa xác nhận được các giá dùng cùng đơn vị tiền tệ để tính chênh lệch.", False

    session = next(iter(dates)).strftime("%d/%m/%Y")
    currency = next(iter(units))
    high, low = max(prices.values()), min(prices.values())
    if high == low:
        equal = " và ".join(tickers)
        return f"**So sánh phiên {session}:** {equal} có cùng mức giá.", True
    higher = ", ".join(ticker for ticker, price in prices.items() if price == high)
    lower = ", ".join(ticker for ticker, price in prices.items() if price == low)
    gap = _format_market_money(high - low)
    return (
        f"**So sánh phiên {session}:** {higher} cao hơn {lower} **{gap} {currency}**.",
        True,
    )


def _session_label(value: date | str) -> str:
    return date.fromisoformat(str(value)).strftime("%d/%m/%Y")


def _format_market_average(value: Decimal | str) -> str:
    amount = Decimal(value)
    if 0 < abs(amount) <= Decimal("0.005"):
        return "dưới 0,01" if amount > 0 else "âm, độ lớn dưới 0,01"
    return _format_market_money(Decimal(f"{amount:.2f}"))


def _extreme_sessions(aggregation, inputs) -> list[str]:
    values = [
        (str(row["date"]), Decimal(row["value"]))
        for row in inputs
        if row.get("date") and row.get("value") is not None
    ]
    if not values or len(values) != len(inputs):
        return []
    extreme = (min if aggregation == "min" else max)(value for _, value in values)
    return [_session_label(day) for day in sorted({day for day, v in values if v == extreme})]


def _compare_market_aggregates(task, entities, shown_units, unit, currencies):
    tickers = _requested_tickers(task)
    if len(tickers) < 2:
        return "Cần ít nhất hai mã có dữ liệu cùng phiên để so sánh.", False
    if task.parameters.comparison not in {"none", "side_by_side", "difference"}:
        return "Chưa hoàn tất phép so sánh tỷ lệ được yêu cầu.", False

    values = {}
    sample_sets = set()
    for ticker in tickers:
        output = entities.get(ticker, {})
        inputs = output.get("inputs", [])
        sessions = frozenset(str(row["date"]) for row in inputs if row.get("date"))
        if (
            output.get("status") != "ANSWERABLE"
            or not sessions
            or len(sessions) != len(inputs)
            or any(row.get("value") is None for row in inputs)
        ):
            return "Chưa đủ dữ liệu theo phiên cho tất cả mã để so sánh.", False
        sample_sets.add(sessions)
        # Both the ranking and gap use source values. SQL may round an average.
        values[ticker] = value_of_market_inputs(task, inputs)
    if len(sample_sets) != 1:
        return "Các mã có tập phiên khác nhau, nên chưa thể tính chênh lệch trực tiếp.", False
    if unit in _MONEY_UNITS and not all(currencies.get(ticker) for ticker in tickers):
        return "Chưa xác nhận được đơn vị tiền tệ của tất cả mã để so sánh.", False
    units = {shown_units[ticker] for ticker in tickers}
    if len(units) != 1 or not next(iter(units)):
        return "Chưa xác nhận được các kết quả có cùng đơn vị để so sánh.", False

    high, low = max(values.values()), min(values.values())
    sessions = len(next(iter(sample_sets)))
    if high == low:
        return f"**Kết luận:** Các mã có cùng kết quả trên cùng {sessions} phiên.", True
    higher = ", ".join(ticker for ticker, value in values.items() if value == high)
    lower = ", ".join(ticker for ticker, value in values.items() if value == low)
    with localcontext() as context:
        context.prec = 34
        gap = high - low
    if unit in {"%", "percent"}:
        gap_text = (
            "dưới 0,01 điểm phần trăm"
            if gap < Decimal("0.01")
            else f"{gap:.2f} điểm phần trăm".replace(".", ",", 1)
        )
    else:
        formatter = _format_market_average if task.aggregation == "mean" else _format_market_money
        gap_text = f"{formatter(gap)} {next(iter(units))}"
    return (
        f"**Kết luận:** {higher} cao hơn {lower} **{gap_text}** trên cùng {sessions} phiên.",
        True,
    )


def _format_gap_percent(value: Decimal | str) -> str:
    amount = Decimal(value)
    if 0 < abs(amount) <= Decimal("0.005"):
        return "tăng dưới 0,01%" if amount > 0 else "giảm dưới 0,01%"
    return f"{'+' if amount > 0 else ''}{amount:.2f}%".replace(".", ",")


def _opening_gap_summary(task, entities):
    tickers = _requested_tickers(task)
    if len(tickers) < 2:
        return None, False
    values = {}
    session_pairs = set()
    for ticker in tickers:
        output = entities.get(ticker, {})
        if output.get("status") != "ANSWERABLE":
            return "Chưa đủ hai mốc giá cho tất cả mã để kết luận mã nào mở cửa mạnh hơn.", False
        previous, current = output["inputs"]
        session_pairs.add((str(previous["date"]), str(current["date"])))
        values[ticker] = Decimal(output["value"])
    if len(session_pairs) != 1:
        return "Các mã không có cùng cặp phiên đối chiếu, nên chưa thể xếp hạng trực tiếp.", False

    high, low = max(values.values()), min(values.values())
    if high == low:
        return "**Kết luận:** Các mã có cùng tỷ lệ thay đổi lúc mở cửa.", True
    higher = ", ".join(ticker for ticker, value in values.items() if value == high)
    lower = ", ".join(ticker for ticker, value in values.items() if value == low)
    gap = high - low
    difference = (
        "dưới 0,01 điểm phần trăm"
        if gap < Decimal("0.01")
        else f"{gap:.2f} điểm phần trăm".replace(".", ",", 1)
    )
    conclusion = (
        f"**Kết luận:** {higher} mở cửa mạnh hơn {lower} theo tỷ lệ thay đổi "
        f"so với phiên trước, chênh **{difference}**."
    )
    if high < 0:
        conclusion += f" Tất cả các mã đều mở cửa giảm, trong đó {lower} giảm mạnh nhất."
    return conclusion, True


def question_led_market_plan(plan: QueryPlan, *, scoped_close: bool = False) -> QueryPlan:
    """Dispatch Market to model SQL unless a known price request is recovering from planning."""
    if plan.action != "execute":
        return plan
    markets = [task for task in plan.tasks if task.service == "market"]
    if not markets:
        return plan
    only_market = len(markets) == len(plan.tasks)
    coalesce = only_market and not any(task.depends_on or task.missing_fields for task in markets)
    selected = markets[:1] if coalesce else plan.tasks
    tasks = []
    for task in selected:
        if task.service != "market" or task.missing_fields or scoped_close:
            tasks.append(task)
            continue
        assigned = (
            "\n".join(dict.fromkeys(item.interpreted_question for item in markets))
            if coalesce else task.interpreted_question
        )
        question = assigned
        if only_market and assigned != plan.original_question:
            question = f"{plan.original_question}\n\nNgữ cảnh yêu cầu Market: {assigned}"[:8000]
        tasks.append(task.model_copy(update={
            "operation": "query", "aggregation": "none", "interpreted_question": question,
        }))
    return plan.model_copy(update={"tasks": tasks})


def render_market_section(
    task, section: dict, currencies: dict | None = None, asset_types: dict | None = None,
    *, original_question: str | None = None,
) -> dict:
    if section.get("reason") in {"original_price_unavailable", "adjusted_price_unavailable"}:
        return section
    if "market_query" in section:
        table = section["market_query"]
        rows = table.get("rows", [])
        columns = table.get("columns", [])
        if table.get("verification") == "scoped_session_range":
            row = rows[0]
            ticker, used, requested = row["ticker"], row["used_sessions"], row["requested_sessions"]
            value = row["average_percent"]
            if value is None:
                answer = f"**{ticker}:** Chưa có phiên đủ dữ liệu để tính biên độ bình quân."
            else:
                percent = f"{Decimal(value):.2f}%".replace(".", ",")
                period = f"{_session_label(row['start_date'])} đến {_session_label(row['end_date'])}"
                answer = f"**{ticker}:** Biên độ bình quân **{percent}**, từ {period} ({used} phiên)."
            if used < requested:
                answer += f" Nguồn SSI chỉ có {used}/{requested} phiên đủ dữ liệu để tính."
            return {**section, "answer": answer, "claims": []}
        may_be_empty = not rows
        answer = market_empty_message(task.model_dump(mode="json"), original_question) if may_be_empty else ""
        empty_evidence = {"market_empty_message": answer} if may_be_empty else {}
        if rows:
            answer = f"Tìm thấy {len(rows)} dòng dữ liệu thị trường."
        # Keep verified cells visible to clients without a table renderer.
        if rows and 0 < len(columns) <= 8:
            multiple_rows = len(rows) > 1
            rows_preview = []
            for row in rows[:4]:
                cells = []
                for column in columns:
                    value = row.get(column["name"])
                    label = (column.get("description") or column["name"]).strip()
                    unit = column.get("unit") or ""
                    if value is None:
                        shown = "chưa có dữ liệu"
                    elif column.get("kind") == "number":
                        try:
                            number = Decimal(str(value))
                        except InvalidOperation:
                            number = None
                        shown = "chưa có dữ liệu"
                        if number is not None and number.is_finite():
                            shown = _format_market_money(number)
                            if unit and unit != "none":
                                shown += unit if unit == "%" else f" {unit}"
                    else:
                        shown = str(value)
                        if len(shown) > 160:
                            shown = shown[:159] + "…"
                    if multiple_rows and len(label) > 80:
                        label = label[:79] + "…"
                    cells.append(f"{label}: {shown}")
                rows_preview.append("• " + " · ".join(cells) if multiple_rows else "\n".join(cells))
            answer = "\n".join(rows_preview)
            if len(rows) > len(rows_preview):
                answer += f"\nHiển thị {len(rows_preview)}/{len(rows)} dòng dữ liệu thị trường."
        update = section.get("source_update", {})
        if update.get("mode") == "refresh_failed":
            answer += " Lượt này chưa cập nhật được SSI. Kết quả dựa trên dữ liệu đã công bố."
        elif update.get("refresh_queued"):
            answer += " Đã xếp hàng cập nhật SSI. Kết quả hiện dùng dữ liệu đã công bố."
        return {**section, **empty_evidence, "answer": answer, "claims": []}
    result = section.get("market", {})
    update = section.get("source_update", {})
    entities = result.get("entities", {})
    metrics = build_data_catalog()["metrics"]
    metric = task.metrics[0] if task.metrics else ""
    # The dictionary can be list- or mapping-shaped; this is display metadata,
    # never a replacement for SQL output or result verification.
    items = list(metrics.values()) if isinstance(metrics, dict) else metrics
    metadata = (
        metrics.get(metric, {})
        if isinstance(metrics, dict)
        else next(
            (
                item
                for item in items
                if isinstance(item, dict)
                and metric in {item.get("id"), item.get("column"), item.get("name")}
            ),
            {},
        )
    )
    opening_gap = is_opening_gap(task)
    unit = "%" if task.operation == "return" or opening_gap else metadata.get("unit", "")
    label = (metadata.get("aliases") or [metric])[-1]
    if task.operation == "quote" and task.aggregation == "none" and metric in {
        "price_bars.open", "price_bars.high", "price_bars.low", "price_bars.close"
    }:
        inputs = [row for item in entities.values() for row in (item.get("inputs") or [])]
        if inputs and all(row.get("timeframe") == "1D" and row.get("adjustment_type") == "adjusted"
                          for row in inputs):
            label += " đã điều chỉnh"
    if opening_gap:
        label = "Mức thay đổi lúc mở cửa so với phiên trước"
    if task.operation == "indicator" and task.parameters.period:
        label = f"{metric.rsplit('.', 1)[-1].upper()}{task.parameters.period}"
        unit = "index 0..100" if metric.endswith("rsi") else "instrument.currency per share"
    aggregate_label = {"mean": "Trung bình", "min": "Thấp nhất", "max": "Cao nhất", "sum": "Tổng"}
    if task.aggregation in aggregate_label:
        label = aggregate_label[task.aggregation] + " — " + label
    if task.operation == "return":
        label = "Thay đổi giá"
    elif task.operation == "calculate" and task.parameters.formula == "subtract":
        label = "Chênh lệch " + label
    format_value = str
    if task.aggregation == "count":
        unit = "phiên" if metadata.get("table") == "price_bars" else "quan sát"
        format_value = _format_market_money
    elif unit in {"%", "percent"}:
        format_value = _format_gap_percent
    elif task.aggregation == "mean" or unit == "index 0..100":
        format_value = _format_market_average
    elif unit in _MONEY_UNITS | {"shares per bar"}:
        format_value = _format_market_money
    lines, claims = [], []
    shown_units = {}
    if opening_gap and entities:
        lines.append(
            "So sánh theo tỷ lệ thay đổi từ giá đóng cửa phiên liền trước có dữ liệu SSI "
            "đến giá mở cửa phiên được hỏi."
        )
    if not entities:
        # Source/refresh notices supplement an execution failure; they must not
        # replace its explanation when SQL never produced an entity result.
        lines.append(
            section.get("answer") or "Chưa xác minh được dữ liệu thị trường cho yêu cầu này."
        )
    for ticker, output in entities.items():
        if output.get("status") != "ANSWERABLE":
            scope = task.time_scope
            requested = ""
            if scope.date:
                requested = f" tại ngày {scope.date.isoformat()}"
            elif scope.start and scope.end:
                requested = f" từ {scope.start.isoformat()} đến {scope.end.isoformat()}"
            elif is_exact_close_comparison(task):
                earlier, later = (item.date for item in scope.intervals)
                requested = f" cho hai phiên {_session_label(earlier)} và {_session_label(later)}"
            elif scope.count:
                span = "phiên" if scope.unit == "trading_sessions" else "ngày"
                requested = f" trong {scope.count} {span} được yêu cầu"
            if task.quote_kind == "matched_trade":
                lines.append(f"**{ticker}:** Chưa có bản ghi khớp lệnh SSI đã xác minh{requested}.")
            elif task.quote_kind == "minute_close":
                lines.append(f"**{ticker}:** Chưa có nguồn giá nến phút đã xác minh{requested}.")
            else:
                lines.append(
                    f"**{ticker} — {label}:** Chưa có đủ dữ liệu{requested} "
                    f"({output.get('status', 'unavailable')})."
                )
            if scope.date and scope.date.weekday() >= 5:
                weekday = "Thứ Bảy" if scope.date.weekday() == 5 else "Chủ nhật"
                lines.append(
                    f"Ngày được hỏi rơi vào {weekday}; nguồn đã kiểm không có số liệu "
                    "phù hợp cho ngày đó. Mình không lấy phiên khác để trả thay."
                )
            continue
        inputs = output.get("inputs", [])
        currency = (currencies or {}).get(ticker) or "đơn vị tiền tệ"
        price_unit = _price_unit(ticker, currencies, asset_types)
        shown_unit = {
            "instrument.currency per share": price_unit,
            "instrument.currency": currency,
            "shares per bar": "cổ phiếu/phiên" if task.aggregation == "mean" else "cổ phiếu",
            "shares, cumulative within trading day": "cổ phiếu (lũy kế trong ngày)",
            "percent": "%",
            "index 0..100": "điểm",
            "ratio": "lần",
        }.get(unit, unit)
        if (asset_types or {}).get(ticker) not in {None, "Stock"} and unit in {
            "shares per bar",
            "shares, cumulative within trading day",
        }:
            shown_unit = "đơn vị khối lượng nguồn"
        shown_units[ticker] = shown_unit
        suffix = "" if shown_unit == "%" or not shown_unit else f" {shown_unit}"
        if opening_gap:
            previous, current = inputs
            previous_price = _format_market_money(previous["value"])
            current_price = _format_market_money(current["value"])
            percent = _format_gap_percent(output["value"])
            lines.append(
                f"**{ticker}: {percent}**. Mở cửa {_session_label(current['date'])} "
                f"ở {current_price} {price_unit}, so với đóng cửa "
                f"{_session_label(previous['date'])} ở {previous_price} {price_unit}."
            )
        elif task.operation == "calculate" and len(inputs) == 2:
            first, second = inputs
            lines.append(
                f"**{ticker} — {label}: {format_value(output['value'])}{suffix}**. "
                f"Phiên {_session_label(first['date'])}: {format_value(first['value'])}{suffix}, "
                f"trừ phiên {_session_label(second['date'])}: "
                f"{format_value(second['value'])}{suffix}."
            )
            earlier, later = sorted(inputs, key=lambda row: row["date"])
            direction = (
                "tăng"
                if later["value"] > earlier["value"]
                else "giảm"
                if later["value"] < earlier["value"]
                else "không đổi"
            )
            measure = label.removeprefix("Chênh lệch ")
            lines.append(f"Từ phiên trước đến phiên sau, {measure} {direction}.")
        elif task.operation == "return" and len(inputs) == 2:
            first, last = inputs
            change = ""
            if is_exact_close_comparison(task):
                delta = Decimal(last["value"]) - Decimal(first["value"])
                if delta:
                    movement = "tăng" if delta > 0 else "giảm"
                    percent = abs(Decimal(output["value"]))
                    percent_text = f"{percent:.2f}%".replace(".", ",")
                    if percent < Decimal("0.005"):
                        percent_text = "dưới 0,01%"
                    change = (
                        f"{movement} {_format_market_money(abs(delta))} {price_unit} "
                        f"({percent_text})"
                    )
                else:
                    change = "không đổi (0,00%)"
            lines.append(
                f"**{ticker} — {label}: {change or format_value(output['value'])}**. "
                f"Giá đóng cửa phiên {_session_label(first['date'])}: "
                f"{_format_market_money(first['value'])} {price_unit}; "
                f"phiên {_session_label(last['date'])}: "
                f"{_format_market_money(last['value'])} {price_unit}."
            )
            if task.time_scope.kind == "calendar_period" and task.parameters.baseline == "interval_start":
                lines.append("Mốc đầu kỳ là giá đóng cửa phiên đầu có dữ liệu trong kỳ, "
                             "không phải giá đóng cửa cuối kỳ trước.")
        elif task.operation == "history":
            values = "; ".join(
                f"{row['date']}: {format_value(row['value'])}{suffix}" for row in inputs
            )
            lines.append(f"**{ticker} — {label}:** {values}.")
        elif task.operation == "quote" and metric == "quote_events.price" and len(inputs) == 1:
            row = inputs[0]
            source = row.get("source_row") or row
            if source.get("channel") == "daily_summary_snapshot":
                lines.append(
                    f"**{ticker} — giá theo bản tổng hợp ngày SSI: "
                    f"{format_value(output['value'])}{suffix}**. "
                    f"Phiên {_session_label(row['date'])}."
                )
            elif task.quote_kind == "matched_trade":
                stamp = datetime.fromisoformat(str(source["event_time"])).astimezone(
                    ZoneInfo("Asia/Ho_Chi_Minh")
                )
                lines.append(
                    f"**{ticker} — giá khớp lệnh SSI đã ghi nhận: "
                    f"{format_value(output['value'])}{suffix}**. "
                    f"Khớp lúc {stamp:%H:%M:%S ngày %d/%m/%Y} (giờ Việt Nam)."
                )
            else:
                lines.append(
                    f"**{ticker} — {label}: {format_value(output['value'])}{suffix}**. "
                    f"Kỳ dữ liệu: {row['date']}; 1 quan sát."
                )
        else:
            dates = [str(row.get("date", "")) for row in inputs]
            period = f"{dates[0]} đến {dates[-1]}" if len(dates) > 1 else dates[0] if dates else ""
            lines.append(
                f"**{ticker} — {label}: {format_value(output['value'])}{suffix}**. "
                f"Kỳ dữ liệu: {period}; {len(inputs)} quan sát."
            )
            if task.aggregation in {"min", "max"}:
                level = "thấp nhất" if task.aggregation == "min" else "cao nhất"
                extreme_dates = _extreme_sessions(task.aggregation, inputs)
                if extreme_dates:
                    lines.append(f"Đạt mức {level} vào phiên {', '.join(extreme_dates)}.")
                else:
                    lines.append(f"Chưa xác minh được phiên đạt mức {level}.")
                    if section.get("status") == "complete":
                        section = {**section, "status": "source_limited"}
            if task.operation == "return":
                prices = "; ".join(
                    f"{row['date']}: {_format_market_money(row['value'])} {price_unit}"
                    for row in inputs
                )
                lines.append(f"Hai giá dùng tính: {prices}.")
        claims.append(
            {
                "id": f"{task.task_id}_{ticker}",
                "ticker": ticker,
                "metric": "opening_gap_pct" if opening_gap else metric,
                "claim_type": "market_metric",
                "support_status": "supported",
                "value": {
                    "value": output["value"],
                    "unit": shown_unit,
                    "sample_count": output.get("sample_count"),
                    "inputs": inputs,
                },
                "source": {
                    "fixture": "fixture", "cache": "ssi-fcdata-cache",
                }.get(update.get("mode"), "SSI FCData → PostgreSQL → SQL đã kiểm"),
                "market_data": {
                    "scope": section.get("sql_trace", {}).get("scope"),
                    "source_update": section.get("source_update"),
                    "inputs": inputs,
                },
            }
        )
    if opening_gap and entities:
        summary, comparable = _opening_gap_summary(task, entities)
        if summary:
            lines.append(summary)
            if not comparable and section.get("status") == "complete":
                section = {**section, "status": "source_limited"}
    elif task.operation == "compare" and task.aggregation != "none" and entities:
        comparison, comparable = _compare_market_aggregates(
            task,
            entities,
            shown_units,
            unit,
            currencies or {},
        )
        lines.append(comparison)
        if not comparable and section.get("status") == "complete":
            section = {**section, "status": "source_limited"}
    elif (
        task.operation == "compare"
        and task.aggregation == "none"
        and metric in {"price_bars.open", "price_bars.high", "price_bars.low", "price_bars.close"}
        and task.parameters.comparison in {"none", "side_by_side"}
    ):
        comparison, comparable = _compare_daily_prices(
            task, entities, currencies or {}, asset_types
        )
        if comparison:
            lines.append(comparison)
            if not comparable and section.get("status") == "complete":
                section = {**section, "status": "source_limited"}
            if comparable and metric == "price_bars.open":
                lines.append(
                    "Để biết mã nào mở cửa tăng hoặc giảm mạnh hơn, cần đối chiếu tỷ lệ "
                    "thay đổi của từng mã so với giá đóng cửa phiên trước."
                )
    if update.get("mode") == "fixture":
        lines.append("Nguồn: dữ liệu thị trường mô phỏng.")
    elif update.get("mode") == "cache":
        lines.append("Nguồn: dữ liệu SSI đã lưu.")
    elif (
        update.get("mode") == "collector_cache"
        and update.get("collector_phase") not in {None, "ready"}
        and task.metrics
        and task.metrics[0].split(".")[0] in {"price_bars", "market_features"}
    ):
        lines.append(
            "Collector đang cập nhật lịch sử; kết quả sử dụng snapshot đã công bố, "
            "theo đúng ngày nguồn ghi trên từng số, không phải báo giá trực tiếp."
        )
        section.setdefault("warnings", []).append("market_collector_update_pending")
    elif update.get("mode") == "refresh_failed":
        lines.append(
            "Chưa cập nhật được SSI trong lượt này; các số trên là dữ liệu đã lưu, "
            "giữ đúng ngày nguồn được ghi."
        )
        section.setdefault("warnings", []).append("market_refresh_failed_using_stored_source")
    if update.get("mode") == "fixed_source_replay":
        lines.append("Chế độ kiểm lại trên bộ nguồn cố định; đây không phải báo giá trực tiếp.")
    elif update.get("mode") in {"updated", "recent_refresh_reused"}:
        lines.append(
            "Nguồn: SSI FCData. Đã kiểm tra/cập nhật nguồn lúc "
            + str(update.get("received_at", "chưa xác định"))
            + ". Ngày nhận dữ liệu khác với ngày phiên giao dịch ghi trên từng số."
        )
    return {
        **section,
        "answer": "\n\n".join(lines)
        or section.get("answer")
        or "Chưa xác minh được dữ liệu thị trường cho yêu cầu này.",
        "claims": claims,
    }


def _news_baseline(db, task, conversation_id, current_turn_id, as_of):
    if not task.constraints.compare_previous:
        return None
    topic = news_topic(task)
    for turn in db.scalars(
        select(ConversationTurnRecord)
        .where(
            ConversationTurnRecord.conversation_id == conversation_id,
            ConversationTurnRecord.id != current_turn_id,
            ConversationTurnRecord.status.in_(("success", "partial")),
        )
        .order_by(ConversationTurnRecord.started_at.desc(), ConversationTurnRecord.id.desc())
        .limit(6)
    ):
        for section in (turn.response or {}).get("sections", []):
            if section.get("service") != "news" or section.get("status") not in {
                "complete",
                "partial",
            }:
                continue
            try:
                old_task = QueryTask.model_validate(section.get("task"))
            except ValueError:
                continue
            document_ids = {
                str(e["source_document_id"])
                for claim in section.get("claims", [])
                for e in claim.get("evidence", [])
                if e.get("source_document_id")
            }
            snapshot_id = section.get("dataset_snapshot_id")
            if not document_ids or not snapshot_id or news_topic(old_task) != topic:
                continue
            snapshot = db.get(DatasetSnapshotRecord, snapshot_id)
            if snapshot is None or snapshot.slug != "news" or snapshot.status != "published":
                continue
            boundary = snapshot.as_of
            if boundary.tzinfo is None:
                boundary = boundary.replace(tzinfo=UTC)
            if boundary > as_of:
                continue
            return {
                "as_of": boundary.isoformat(),
                "snapshot_id": snapshot.id,
                "document_ids": sorted(document_ids),
            }
    return None


def _complete_financial_archive_lookup(plan, sections, independent_request) -> bool:
    """Recognize two independently sufficient, source-backed answers."""
    if not independent_request or plan.action != "execute" or len(plan.tasks) != 2:
        return False
    financial_clause, archived = independent_request
    tasks = {task.service: task for task in plan.tasks}
    if tasks.keys() != {"financial", "news"} or any(task.depends_on for task in plan.tasks):
        return False
    financial, news = tasks["financial"], tasks["news"]
    if (
        financial.operation != "lookup" or len(financial.metrics) != 1
        or "lan luot" in fold_financial_text(financial_clause)
        or news.operation != archived.operation or news.constraints.source_mode not in {"saved", "snapshot"}
        or news.time_scope.date != archived.time_scope.date
        or [entity.ticker for entity in news.entities] != [entity.ticker for entity in archived.entities]
    ):
        return False
    by_service = {section["service"]: section for section in sections}
    if any(section["status"] != "complete" or not section["answer"].strip() for section in sections):
        return False
    finance_result = by_service["financial"]
    proof = finance_result.get("verified_numeric") or {}
    public = finance_result.get("financial") or {}
    validation = public.get("publication_validation") or {}
    source_id = proof.get("source_id")
    scope = proof.get("scope")
    return bool(
        scope and has_requested_scope(financial_clause, scope=scope)
        and source_id and validation.get("valid") is True and validation.get("source_id") == source_id
        and any(citation.get("source_id") == source_id for citation in public.get("citations", []))
        and any(evidence.get("source_url") for claim in by_service["news"]["claims"]
                for evidence in claim.get("evidence", []))
    )


async def execute_owned_ai_query(
    request,
    *,
    db,
    reports,
    owner,
    user_id,
    current_turn_id,
    settings,
    gateway,
    market_service,
    now=None,
    news_replay=None,
    isolated: bool = False,
) -> dict:
    started = time.monotonic()
    deadline = min(
        started + settings.gemini_pool_turn_timeout_seconds, _deadline.get() or float("inf")
    )
    token = _deadline.set(deadline)
    conversation_id = str(request.conversation_id)
    clock = now or datetime.now(UTC)
    base = {
        "trace_id": f"aq_{uuid4().hex}",
        "owner_scoped": True,
        "claims": [],
        "warnings": [],
        "dataset_snapshot_id": "not_queried",
    }
    try:
        history = [] if isolated else owned_plan_history(db, conversation_id, current_turn_id)
        arguments = dict(
            now=clock,
            question=request.question,
            history=history,
            source_mode=request.options.news_mode or "auto",
            as_of=request.context.as_of,
            snapshot_id=request.dataset_snapshot_id,
            pinned_document_id=request.context.document_id,
        )
        try:
            context = build_public_query_context(db, reports=reports, **arguments)
        except (OSError, ValueError, RuntimeError, ReportError) as exc:
            # A stopped Financial worker/registry must not stop Market or News.
            context = build_public_query_context(db, reports=None, **arguments)
            base["warnings"].append("financial_catalog_unavailable_" + type(exc).__name__)
        if request.context.document_id:
            selected = next(
                (
                    document
                    for document in context["documents"]
                    if document["id"] == request.context.document_id
                ),
                None,
            )
            if selected is None:
                raise HTTPException(status_code=422, detail="Báo cáo đã chọn chưa được đăng ký.")
            context["selected_report"] = {
                "document_id": selected["id"],
                "ticker": selected.get("ticker"),
                "scope": selected.get("scope"),
                "report_period": selected.get("report_period"),
                "metadata_status": "verified",
            }
        plan = _choice_plan(db, request, context, conversation_id, current_turn_id)
        financial_ai = (
            getattr(reports, "ai_dialogue_enabled", False) and reports.unified_chat_enabled
        )
        interpreted_by_ai = False
        continued_news = False
        bound_dividend = False
        recovered_news = False
        pending = pending_clarification(context) if plan is None else None
        if plan is None and pending is None and settings.news_enabled:
            plan = split_news_time_scopes(
                request.question, context, as_of=request.context.as_of or clock,
                default_mode=settings.news_mode, ticker=request.context.ticker,
            )
        if plan is None and pending is None and settings.query_mixed_financial_enabled:
            plan = market_return_dependency_plan(request.question, context)
        session_range_plan = (
            recover_market_session_range(request.question, context)
            if plan is None and pending is None and not request.options.force_refresh else None
        )
        scoped_session_range = session_range_plan is not None
        plan = plan or session_range_plan
        explicit_prices = (
            price_plan(request, context, market_service)
            if plan is None and pending is None and not news_replay
            and getattr(settings, "ssi_parquet_enabled", False) else None
        )
        dated_close_plan = explicit_prices or (
            recover_market_dated_close(request.question, context, as_of=request.context.as_of or clock)
            if plan is None and pending is None and not request.options.force_refresh else None
        )
        plan = plan or dated_close_plan
        current_close_plan = (
            recover_literal_market_quote(request.question, context)
            if isolated and plan is None and pending is None else None
        )
        plan = plan or current_close_plan
        comparison_recovery_plan = (
            recover_market_close_comparison(request.question, context)
            if plan is None and pending is None and not request.options.force_refresh else None
        )
        mixed_recovery_plan = (
            recover_market_news_close(
                request.question, context, as_of=request.context.as_of or clock,
                default_news_mode=settings.news_mode, allow_partial=True,
            )
            if plan is None and pending is None and settings.news_enabled
            and not request.options.force_refresh else None
        )
        recovered_mixed = False
        recovered_comparison = False
        recovered_independent = False
        skipped_requests = []
        financial_addendum = None
        if plan is None and reports is not None and reports.unified_chat_enabled:
            if pending:
                plan = recover_revenue_choice(request.question, pending, context)
            if plan is None and pending is None:
                plan = bind_component_scope_followup(request.question, context)
            if plan is None and pending is None:
                plan = bind_reported_profit_attribution(request.question, context)
            if plan is None and pending is None:
                plan = bind_missing_annual_report_operands(request.question, context)
            if plan is None and pending is None:
                plan = bind_multi_point_financial(request.question, context)
            if plan is None and pending is None:
                plan = bind_explicit_accounting_question(request.question, context)
            if plan is None and pending is None:
                plan = bind_verified_balance_lookup(request.question, context)
            if plan is None and pending is None and financial_ai:
                financial_addendum = split_financial_breakdown_addendum(request.question, context)
            if plan is None and financial_addendum is None:
                plan = bind_catalog_period_comparison(request.question, context)
        if (
            plan is None and pending is None and settings.news_enabled
            and not context.get("selected_report")
        ):
            if continuation := previous_read_plan(request.question, context):
                plan = continuation
                continued_news = True
            elif continuation := dividend_followup_plan(request.question, context):
                plan = continuation
                bound_dividend = True
            elif explicit_archive_facts(request.question):
                plan = bounded_news_plan(
                    request.question, context, as_of=request.context.as_of or clock,
                    default_mode=settings.news_mode, ticker=request.context.ticker,
                )
        independent_request = (
            independent_financial_news(
                request.question, context, as_of=request.context.as_of or clock, ticker=request.context.ticker,
            )
            if plan is None and pending is None and financial_ai and settings.news_enabled
            and settings.query_mixed_financial_enabled and not request.options.force_refresh else None
        )
        independent = independent_request
        financial_clause = None
        financial_planning_failure = None
        financial_addendum_failure = None
        if plan is None:
            report_progress("routing", "running", "AI đang phân tích câu hỏi và chọn chức năng")
            try:
                if independent:
                    clause, archive_task = independent
                    # Leave a share of the request deadline for the archived News lookup.
                    async with asyncio.timeout(max(0.0, deadline - time.monotonic()) * 0.5):
                        financial_plan = await plan_financial_expression(clause, context, gateway, user_id)
                    if financial_plan:
                        financial_plan = require_financial_scope_choice(financial_plan, context)
                        plan = QueryPlan.model_validate({
                            **financial_plan.model_dump(), "original_question": request.question,
                            "tasks": [*financial_plan.tasks, archive_task],
                        })
                        financial_clause = clause
                    independent = None
                if plan is None:
                    # Routing can use more than one call. Each call has its own
                    # transport limit and all of them share the turn deadline.
                    async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                        if financial_addendum:
                            primary, addition = financial_addendum
                            extra = await interpret_question(addition, context, user_id, gateway)
                            plan = attach_financial_addendum(request.question, primary, extra)
                            if plan is None:
                                raise InterpretationError("Phần hỏi thêm chưa có kế hoạch tính cho đủ hai mốc.")
                        else:
                            plan = await interpret_question(request.question, context, user_id, gateway)
                interpreted_by_ai = True
                record_gemini_stage("routing", "ok", model=settings.gemini_model)
            except tuple(_PLANNER_ERRORS) as exc:
                code, message = next(value for kind, value in _PLANNER_ERRORS.items()
                                     if isinstance(exc, kind))
                status = {
                    "ai_query_planner_timeout": "timeout",
                    "ai_query_planner_rate_limited": "rate_limited",
                    "ai_query_plan_invalid": "rejected",
                }.get(code, "failed")
                record_gemini_stage("routing", status, error=exc, model=settings.gemini_model)
                logger.warning(
                    "Query planner failed: trace=%s code=%s reason=%s http=%s statuses=%s transport=%s",
                    base["trace_id"], code,
                    str(exc) if isinstance(exc, InterpretationError) else (
                        getattr(exc, "reason", "") or type(exc).__name__
                    ),
                    getattr(exc, "status_code", None),
                    getattr(exc, "provider_status_codes", ()),
                    getattr(exc, "provider_transport_errors", ()),
                )
                if financial_addendum:
                    primary, addition = financial_addendum
                    unavailable = QueryTask(task_id="financial_addendum_unplanned", service="financial",
                                            operation="calculate", interpreted_question=addition)
                    plan = QueryPlan(original_question=request.question, action="execute",
                                     tasks=[*primary.tasks, unavailable])
                    financial_addendum_failure = {
                        "status": "unavailable", "warnings": [code],
                        "answer": "Phần hỏi thêm chưa được xác minh cho cả hai mốc. " + message,
                    }
                elif independent:
                    financial_clause, archive_task = independent
                    unavailable = QueryTask(
                        task_id="financial_unplanned", service="financial", operation="calculate",
                        interpreted_question=financial_clause,
                    )
                    plan = QueryPlan(original_question=request.question, action="execute", tasks=[unavailable, archive_task])
                    financial_planning_failure = {
                        "status": "unavailable", "warnings": [code],
                        "answer": message + " Phần báo cáo tài chính chưa được truy vấn.",
                    }
                    recovered_news = True
                elif comparison_recovery_plan:
                    plan = comparison_recovery_plan
                    recovered_comparison = True
                    base["warnings"].append("market_close_comparison_planner_fallback")
                elif mixed_recovery_plan:
                    plan = mixed_recovery_plan
                    recovered_mixed = True
                elif pending is None and not request.options.force_refresh:
                    plan, skipped_requests = recover_independent_sources(
                        request.question, context, as_of=request.context.as_of or clock,
                        default_news_mode=settings.news_mode,
                    )
                    recovered_independent = plan is not None
                    if recovered_independent:
                        base["warnings"].append("ai_query_planner_fallback")
                        if skipped_requests:
                            base["warnings"].append(code)
                if plan is None and pending is None and settings.news_enabled:
                    plan = bounded_news_plan(
                        request.question, context, as_of=request.context.as_of or clock,
                        default_mode=settings.news_mode, ticker=request.context.ticker,
                    )
                if plan is not None and not (
                    recovered_comparison or recovered_independent or financial_addendum_failure
                ):
                    recovered_news = True
                    base["warnings"].append(
                        "market_news_planner_fallback" if recovered_mixed else "news_planner_fallback"
                    )
                if plan is None:
                    report_progress("routing", "warning", message)
                    return {
                        **base, "status": "partial", "warnings": [*base["warnings"], code],
                        "answer": message + " Lượt này chưa truy vấn nguồn. Bạn có thể thử lại.",
                    }
                report_progress(
                    "routing", "warning", message,
                    "Đang xử lý phần yêu cầu đã xác định rõ.", agents=plan.services,
                )
            if interpreted_by_ai and financial_clause is None and pending is None and settings.news_enabled and (
                should_ground_news_request(request.question)
            ):
                literal = bounded_news_plan(
                    request.question, context, as_of=request.context.as_of or clock,
                    default_mode=settings.news_mode, ticker=request.context.ticker,
                )
                if literal:
                    if len(plan.tasks) == 1 and plan.services in (["market"], ["general"]):
                        plan = literal
                        base["warnings"].append("news_route_corrected_from_literal")
                    else:
                        plan = ground_disclosure_plan(plan, literal)
        recover_financial_equality(plan)
        if interpreted_by_ai and financial_clause is None:
            plan = require_financial_scope_choice(plan, context)
        if not recovered_independent or saved_only_news_requested(request.question):
            resolve_plan_news_source_modes(plan, context, request_question=request.question)
        # The channel's explicit refresh control must not depend on whether
        # the planner repeated that request in its natural-language rewrite.
        # Fixed-source replay and saved-only requests retain their boundaries.
        if (
            request.options.force_refresh
            and request.context.as_of is None and request.dataset_snapshot_id is None
            and getattr(market_service, "pinned_scope", None) is None
        ):
            tasks = []
            for task in plan.tasks:
                if task.service == "market" and task.constraints.source_mode in {"auto", "live"}:
                    if task.operation == "query":
                        # A confirmed ticker and metric scope the source refresh;
                        # the original question still drives SQL generation.
                        task = bind_dated_market_refresh(
                            task, context,
                            question=request.question if len(plan.tasks) == 1 else None,
                        )
                        if not (task.entities and task.metrics):
                            explicit = recover_literal_market_quote(task.interpreted_question, context)
                            if explicit:
                                target = explicit.tasks[0]
                                task = task.model_copy(update={"entities": target.entities, "metrics": target.metrics})
                    task = task.model_copy(update={"constraints": task.constraints.model_copy(update={"refresh": True})})
                tasks.append(task)
            plan = plan.model_copy(update={"tasks": tasks})
        scoped_recovery = (
            scoped_session_range or dated_close_plan is not None
            or current_close_plan is not None
            or recovered_mixed or recovered_comparison or recovered_independent
        )
        plan = question_led_market_plan(plan, scoped_close=scoped_recovery)
        close_fallback = None
        if (mixed_recovery_plan and not recovered_mixed and len(plan.tasks) == 2
                and set(plan.services) == {"market", "news"}
                and not any(task.depends_on or task.missing_fields for task in plan.tasks)):
            close_fallback = next((task for task in mixed_recovery_plan.tasks
                                   if task.service == "market" and task.operation == "quote"), None)
        elif (
            comparison_recovery_plan and not recovered_comparison and plan.action == "execute"
            and plan.services == ["market"] and len(plan.tasks) == 1
            and not (plan.tasks[0].depends_on or plan.tasks[0].missing_fields)
        ):
            close_fallback = comparison_recovery_plan.tasks[0]
        base["query_plan"] = plan.model_dump(mode="json")
        compose_scalar = financial_ai and any(
            task.service == "financial" and task.operation == "lookup" for task in plan.tasks
        )
        report_progress("routing", "completed", "Đã xác định yêu cầu", agents=plan.services)
        if (
            "financial" in plan.services
            and len(plan.services) > 1
            and not settings.query_mixed_financial_enabled
        ):
            return {
                **base,
                "status": "partial",
                "answer": "Chế độ phối hợp báo cáo tài chính chưa được bật.",
                "warnings": [*base["warnings"], "mixed_financial_disabled"],
            }

        # Keep a bounded part of the shared turn for the final AI. A slow
        # unrelated branch must not consume all time after another has evidence.
        available = max(0.0, deadline - time.monotonic())
        standalone_market_query = (
            len(plan.tasks) == 1 and plan.services == ["market"]
            and plan.tasks[0].operation == "query" and not scoped_session_range
        )
        reserve = min(settings.gemini_pool_request_timeout_seconds, available * 0.3) if (
            settings.query_synthesis_enabled and "market" in plan.services and not standalone_market_query
        ) else 0.0
        execution_deadline = deadline - reserve
        # Count planning, dependency waits and synthesis against the same financial
        # turn. Do not give an unrelated Market or News task extra time.
        financial_deadline = None
        if "financial" in plan.services and reports is not None and reports.unified_chat_enabled:
            financial_deadline = started + settings.financial_reports_answer_wait_seconds
        market_traces = {}
        endpoint_contracts = {
            task.entity_dependency.source_task_id: task.entity_dependency
            for task in plan.tasks if task.entity_dependency is not None
        }
        collector_lookup = None
        if (
            plan.action == "execute" and not request.options.force_refresh
            and request.context.as_of is None and request.dataset_snapshot_id is None
            and (plan.services == ["market"] or set(plan.services) == {"market", "news"})
            and sum(task.service == "market" for task in plan.tasks) == 1
            and not any(task.depends_on or task.missing_fields for task in plan.tasks)
        ):
            collector_lookup = bind_collector_close_lookup(
                request.question, context, mixed="news" in plan.services,
            )
            if collector_lookup is None and plan.services == ["market"] and plan.tasks[0].operation == "query":
                collector_lookup = bind_collector_comparison(request.question, context, as_of=clock)

        async def market(task, dependencies):
            if explicit_prices is not None and task.task_id == explicit_prices.tasks[0].task_id:
                report_progress("market", "running", "Đang đối chiếu giá phiên từ SSI Parquet")
                read_dsn = getattr(settings, "ssi_parquet_read_dsn", None)
                if read_dsn:
                    quote = await asyncio.to_thread(
                        read_external_quote, read_dsn, task, clock, _format_market_money
                    )
                else:
                    quote = read_quote(db, task, clock, _format_market_money)
                ok = quote["status"] == "complete"
                report_progress("market", "completed" if ok else "warning",
                                "Đã đối chiếu giá phiên" if ok else "Chưa xác minh được giá phiên")
                return {**quote, "task": task.model_dump(mode="json")}
            if recovered_mixed and task.operation == "query":
                return {
                    "status": "unavailable", "reason": "market_ai_unavailable",
                    "source_status": "not_queried",
                    "answer": "Dịch vụ phân tích đang gián đoạn. Phần Thị trường chưa được truy vấn.",
                }
            report_progress("market", "running", "Đang cập nhật nguồn và truy vấn SQL")
            audit = {}
            market_traces[task.task_id] = audit
            recovery = {}
            if scoped_session_range:
                recovery["session_range"] = True
            elif scoped_recovery:
                recovery["prefer_scoped_sql"] = True
            elif close_fallback:
                recovery["fallback_close"] = close_fallback.model_copy(update={"task_id": task.task_id})
            if task.task_id in endpoint_contracts:
                recovery["endpoint_contract"] = endpoint_contracts[task.task_id]
            if task.operation == "query" and collector_lookup and not scoped_session_range:
                recovery["collector_lookup"] = collector_lookup
            if (getattr(settings, "ssi_parquet_enabled", False)
                    and not getattr(market_service, "pinned_scope", None)
                    and not scoped_session_range and task.task_id not in endpoint_contracts):
                from app.contexts.query.infrastructure.ssi_price_window import price_window

                window = price_window(request, plan, task, context, clock)
                if window:
                    recovery["ssi_window"] = window
            response = await market_service.execute(
                task,
                user_id=user_id,
                deadline=execution_deadline,
                as_of=request.context.as_of,
                snapshot_id=request.dataset_snapshot_id,
                audit_sink=audit,
                **recovery,
            )
            if close_fallback and audit.get("fallback_reason") == "model_close_unavailable":
                task = recovery["fallback_close"]
            response = render_market_section(
                task,
                response,
                {
                    entity["ticker"]: entity.get("currency")
                    for entity in context["entities"]
                    if entity.get("ticker")
                },
                {
                    entity["ticker"]: entity.get("asset_type")
                    for entity in context["entities"]
                    if entity.get("ticker")
                },
                original_question=plan.original_question if standalone_market_query else None,
            )
            report_progress(
                "market",
                "completed" if response["status"] == "complete" else "warning",
                "Đã kiểm kết quả SQL và nguồn" if response["status"] == "complete"
                else "Chưa hoàn tất xác minh dữ liệu hoặc truy vấn thị trường",
            )
            return {**response, "task": task.model_dump(mode="json")}

        async def news(task, dependencies):
            from app.api.v1.news_query import answer_news_request
            from app.api.v1.query import _news_evidence_changes

            source_boundary = request.context.as_of or (
                news_replay["as_of"] if news_replay and not request.dataset_snapshot_id else clock
            )
            replay = news_replay if news_replay and not request.dataset_snapshot_id else None
            literal_question = task.interpreted_question
            if not continued_news and not bound_dividend:
                if len(plan.tasks) == 1:
                    literal_question = plan.original_question
                elif set(plan.services) == {"market", "news"} and sum(
                    item.service == "news" for item in plan.tasks
                ) == 1:
                    literal_question = (
                        mixed_publisher_news_clause(plan.original_question, task) or literal_question
                    )
            # Independent DB session: News commits cannot interfere with the
            # conversation or parallel Market read-only transaction.
            with Session(db.get_bind(), autoflush=False, expire_on_commit=False) as news_db:
                if request.dataset_snapshot_id:
                    snapshot = news_db.get(DatasetSnapshotRecord, request.dataset_snapshot_id)
                    if snapshot and snapshot.slug == "news" and snapshot.status == "published":
                        pinned_as_of = snapshot.as_of
                        if pinned_as_of.utcoffset() is None:
                            pinned_as_of = pinned_as_of.replace(tzinfo=UTC)
                        source_boundary = min(source_boundary, pinned_as_of)
                query = news_request_from_task(
                    task,
                    as_of=source_boundary,
                    snapshot_id=request.dataset_snapshot_id,
                    top_k=request.options.top_k,
                    literal_question=literal_question,
                )
                if replay:
                    if request.context.as_of and request.context.as_of < replay["as_of"]:
                        raise ValueError(
                            "Replay snapshot is later than the requested knowledge boundary"
                        )
                    query = type(query).model_validate(
                        {
                            **query.model_dump(),
                            "mode": "snapshot",
                            "snapshot_id": replay["snapshot_id"],
                        }
                    )
                domain_request = request.model_copy(update={"question": task.interpreted_question})
                if replay:
                    domain_request = domain_request.model_copy(
                        update={
                            "dataset_snapshot_id": replay["snapshot_id"],
                        }
                    )
                result = await answer_news_request(
                    domain_request, news_db, user_id,
                    planned_query=query, force_refresh=task.constraints.refresh,
                    ranking_question=plan.original_question if len(plan.tasks) == 1 else literal_question,
                )
                if task.constraints.compare_previous and isinstance(
                    research := result.get("_news_research"),
                    dict,
                ):
                    effective_as_of = (result.get("_news_query_context") or {}).get("as_of")
                    baseline = _news_baseline(
                        news_db,
                        task,
                        conversation_id,
                        current_turn_id,
                        datetime.fromisoformat(effective_as_of) if effective_as_of else query.as_of,
                    )
                    if baseline:
                        research["comparison_baseline"] = baseline
                        boundary = datetime.fromisoformat(baseline["as_of"])
                        research.update(_news_evidence_changes(result.get("claims", []), boundary))
                        if continued_news:
                            changed = set(research["new_document_ids"])
                            changed.update(research["updated_annotation_ids"])
                            # The prior answer keeps the original source links.
                            result["claims"] = [
                                claim
                                for claim in result.get("claims", [])
                                if any(
                                    evidence.get("source_document_id") in changed
                                    for evidence in claim.get("evidence", [])
                                )
                            ]
                            if not result["claims"]:
                                result["answer"] = (
                                    "Bạn có thể xem lại các mốc và nguồn ở lượt trước."
                                )
                            result.get("_news_discovery", {}).pop("cited_versions", None)
                # Only this News section enters synthesis, never a mixed PDF
                # question/answer. Public cache is disabled for owned requests.
                result = await synthesize_news_result(
                    request.question if continued_news else query.question,
                    result,
                    gateway,
                    user_id=user_id,
                    cache_root=None,
                    allow_model=task.constraints.news_scope != "prior_effective"
                    and not task.constraints.compare_previous and (
                        not recovered_news or bool(result.get("_news_answer_coverage"))
                    ),
                    deadline=execution_deadline,
                    interpretation_context={
                        "news_mode": query.mode,
                        "resolved_news_window": result.get("_news_query_context"),
                    },
                )
                if replay:
                    result["source_replay"] = {
                        "snapshot_id": replay["snapshot_id"],
                        "as_of": replay["as_of"].isoformat(),
                        "requested_mode": task.constraints.source_mode,
                        "web_attempted": False,
                    }
                    result["answer"] = (
                        "**Kiểm lại trên nguồn cố định:** lượt này không gọi web cập nhật.\n\n"
                        + result["answer"]
                    )
            warnings = list(result.get("warnings", []))
            source_status = (result.get("_news_discovery") or {}).get("status")
            compared_previous = bool(
                continued_news and (result.get("_news_research") or {}).get("comparison_baseline")
            )
            if source_status == "failed":
                warnings = list(dict.fromkeys([*warnings, "news_discovery_unavailable"]))
            unavailable = (
                bool({"news_storage_unavailable", "news_snapshot_integrity_failed"} & set(warnings))
                or source_status == "failed"
                and not result.get("claims")
            )
            if source_status == "failed" and not result.get("claims") and not compared_previous:
                result["answer"] = (
                    "Chưa cập nhật được nguồn tin trên web trong lượt này. "
                    "Kho đã lưu chưa có bài phù hợp để trả lời phần được hỏi."
                )
            discovery_required = source_status in {"partial", "failed"} and not dated_publisher_answer_supported(
                result, source_ids=query.source_ids, requested_day=query.requested_day if query.explicit_window else None,
                question=request.question, force_refresh=request.options.force_refresh or task.constraints.refresh,
            )
            return {
                **result,
                "status": "unavailable"
                if unavailable
                else "complete"
                if result.get("status") == "success" and not discovery_required
                else "partial"
                if result.get("claims") or compared_previous and source_status == "partial"
                else "source_limited",
                **({"title": _NEWS_SCOPE_TITLES[task.constraints.news_scope]}
                   if task.constraints.news_scope else {}),
                **({"source_status": "verified"} if any(
                    claim.get("evidence") for claim in result.get("claims", [])
                ) else {"source_status": "insufficient"} if not unavailable else {}),
                "warnings": warnings,
                "task": task.model_dump(mode="json"),
            }

        async def general(task, dependencies):
            report_progress("general", "running", "Đang giải thích yêu cầu", agents=["general"])
            result = await execute_general_task(
                task, gateway, user_id=user_id, deadline=execution_deadline
            )
            report_progress(
                "general", "completed" if result["status"] == "complete" else "warning",
                "Đã xử lý phần giải thích", agents=["general"],
            )
            return result

        executors = {"market": market, "general": general}
        if settings.news_enabled:
            executors["news"] = news
        if reports is not None and reports.unified_chat_enabled:
            financial_question = financial_clause or plan.original_question
            financial_as_of = min(clock, request.context.as_of or clock).astimezone(
                ZoneInfo("Asia/Ho_Chi_Minh"),
            ).date()
            financial_executor = FinancialTaskExecutor(
                reports, owner, financial_deadline if financial_deadline is not None else execution_deadline,
                as_of=financial_as_of,
                defer_scalar_composition=compose_scalar,
                original_question=financial_question,
            )
            async def financial(task, dependencies):
                if financial_addendum_failure is not None and task.task_id == "financial_addendum_unplanned":
                    return financial_addendum_failure
                if financial_planning_failure is not None:
                    return financial_planning_failure
                if dependency := task.entity_dependency:
                    bound, proof = bind_market_return_winner(
                        task, dependencies.get(dependency.source_task_id, {}), context,
                    )
                    if bound is not None:
                        result = await financial_executor(bound, {})
                        return {**result, "market_dependency": proof}
                    reason = proof["reason"]
                    first, second = dependency.candidates
                    messages = {
                        "market_return_tie": f"{first} và {second} đồng hạng. Bạn muốn đọc BCTC của mã nào?",
                        "market_return_no_increase": "Cả hai mã đều không tăng trong hai phiên được hỏi.",
                        "market_return_incomplete": "Chưa có đủ giá đúng phiên để chọn mã mở BCTC.",
                        "winner_report_unavailable": (
                            f"Kho chưa có BCTC của {proof.get('winner')} đúng kỳ và phạm vi bạn yêu cầu."
                        ),
                        "winner_report_ambiguous": (
                            f"Có nhiều BCTC phù hợp của {proof.get('winner')}. Bạn muốn xem bản nào?"
                        ),
                    }
                    return {
                        "status": "clarify" if reason in {
                            "market_return_tie", "winner_report_ambiguous",
                        } else "source_limited",
                        "reason": reason,
                        "source_status": "not_queried",
                        "answer": messages[reason],
                        "market_dependency": proof,
                    }
                if message := unproven_financial_component_scope(task, financial_question, context):
                    return {
                        "status": "source_limited", "answer": message, "claims": [],
                        "warnings": ["financial_component_scope_unverified"],
                        "financial_stop": "insufficient_evidence",
                    }
                return await financial_executor(task, dependencies)

            async def timed_financial(task, dependencies):
                budget = _deadline.set(financial_deadline)
                try:
                    return await financial(task, dependencies)
                finally:
                    _deadline.reset(budget)

            executors["financial"] = timed_financial
        outcome = await execute_query_plan(
            plan, executors, deadline=execution_deadline, financial_deadline=financial_deadline,
        )
        if financial_deadline is not None:
            deadline = financial_deadline
            _deadline.set(deadline)
        sections = outcome["sections"]
        has_market_dependencies = any(task.entity_dependency for task in plan.tasks)
        market_by_id = {section["task_id"]: section for section in sections if section["service"] == "market"}
        clarification_plan = plan
        tasks_by_id = {task.task_id: task for task in plan.tasks}
        for section in sections:
            if not (proof := section.get("market_dependency")):
                continue
            source = market_by_id[proof["source_task_id"]]
            if proof["reason"] == "market_return_incomplete" and source["status"] == "complete":
                table = source.get("market_query") or {}
                source["status"] = "partial" if table.get("rows") else "source_limited"
                source["answer"] = "Chưa xác minh đủ giá đóng cửa cho cả hai mã ở hai phiên để so sánh."
                if table:
                    table["narrative"] = source["answer"]
            if not proof.get("returns"):
                continue
            comparison = " và ".join(f"{ticker} {change}" for ticker, change in proof["returns"].items())
            conclusion = f" {proof['winner']} tăng mạnh hơn." if proof.get("winner") else ""
            source["answer"] = f"Mức thay đổi giá đóng cửa lần lượt là {comparison}.{conclusion}"
            source["market_query"]["narrative"] = source["answer"]
            source["market_return_proof"] = proof
            if tie_plan := market_return_tie_plan(tasks_by_id[section["task_id"]], proof, request.question):
                clarification_plan = tie_plan
                base["query_plan"] = tie_plan.model_dump(mode="json")
                outcome["clarification"] = tie_plan.clarification.model_dump(mode="json")
        for section in sections:
            if section.get("service") == "market" and not section.get("sql_trace"):
                interrupted = market_traces.get(section.get("task_id"))
                if interrupted:
                    section["sql_trace"] = {**interrupted, "status": "INTERRUPTED"}
        financial_context = {}
        synthesis_sections = []
        market_instruments = {
            entity["ticker"]: {"currency": entity.get("currency"), "asset_type": entity.get("asset_type")}
            for entity in context["entities"] if entity.get("ticker") and "market" in entity.get("services", ())
        }
        for section in sections:
            lookup = section.pop("_financial_lookup_context", None)
            if lookup:
                financial_context[section["task_id"]] = lookup["passages"]
                section = {
                    **section,
                    "verified_numeric": {
                        **section["verified_numeric"],
                        "value": lookup["value"],
                        "unit": lookup["unit"],
                    },
                }
            if section.get("market_query") and market_instruments:
                section = {**section, "_market_session_instruments": market_instruments}
            synthesis_sections.append(section)
        standalone_period_comparison = False
        for section in sections:
            if failure := _SECTION_FAILURES.get(section.get("reason")):
                code, message = failure
                if code == "query_section_dependency_incomplete" and section["service"] == "financial":
                    if tasks_by_id[section["task_id"]].entity_dependency is not None:
                        message = "Chưa truy vấn BCTC vì bước đối chiếu giá chưa hoàn tất."
                        section["source_status"] = "not_queried"
                    else:
                        message = "Chưa tính được kết quả vì ít nhất một số gốc chưa được xác minh."
                section.setdefault("warnings", []).append(code)
                section.setdefault("answer", message)
            section.setdefault(
                "answer",
                {
                    "clarify": "Cần làm rõ yêu cầu trước khi tìm nguồn.",
                    "source_limited": "Chưa đủ bằng chứng đúng yêu cầu để hoàn tất phần này.",
                    "unavailable": (
                        "Dịch vụ xử lý phần này đang gián đoạn; những phần khác vẫn được giữ."
                    ),
                    "review_required": "Phần này cần người rà soát nguồn.",
                }.get(section["status"], ""),
            )
            section.setdefault("claims", [])
            section.setdefault("warnings", [])
            if section["service"] == "market":
                period_comparison = market_period_comparison(section, plan.original_question)
                if period_comparison:
                    section["answer"] = period_comparison
                    standalone_period_comparison = len(sections) == 1
                narrative = period_comparison or market_narrative(
                    section, plan.original_question, instruments=market_instruments,
                )
                if narrative:
                    section["market_query"].setdefault("narrative", narrative)
        annotate_news_price_context(sections, plan.original_question)
        clarification = outcome.get("clarification")
        if clarification:
            clarification["supported_option_indices"] = supported_choice_indices(clarification_plan, context)
        composed_financial = False
        if compose_scalar and not clarification:
            calculated_inputs = {
                dependency
                for task, section in zip(plan.tasks, sections, strict=True)
                if (task.service, task.operation) == ("financial", "calculate")
                and section["status"] == "complete"
                and (section.get("calculation") or section.get("verified_numerics"))
                for dependency in task.depends_on
            }
            for task, section in zip(plan.tasks, sections, strict=True):
                proof = section.get("verified_numeric") or {}
                if (task.service, task.operation) != ("financial", "lookup") or (
                    section["status"] != "complete" or not proof.get("unit")
                    or task.task_id in calculated_inputs
                    or proof.get("parent_source_id")
                ):
                    continue
                public = section["financial"]
                validation = public.get("publication_validation") or {}
                if (
                    task.time_scope.kind in {"date", "date_range"}
                    and validation.get("valid") is True
                    and validation.get("source_id") == proof.get("source_id")
                    and section["answer"] == public.get("answer")
                    and any(c.get("source_id") == proof["source_id"]
                            for c in public.get("citations", []))
                ):
                    section.setdefault("dataset_snapshot_id", "financial_report")
                    composed_financial = True
                    continue
                text = plan.original_question if len(sections) == 1 else task.interpreted_question
                dialogue = [{"role": "user", "text": text}]
                if (plan.request_relation == "clarification_reply" and pending
                        and pending.clarification):
                    dialogue[:0] = [
                        {"role": "user", "text": pending.original_question},
                        {"role": "assistant", "text": pending.clarification.question},
                    ]
                await _write_financial_lookup(reports, task, section, dialogue, deadline)
                if interpreted_by_ai and (processing := section["financial"].get("ai_processing")):
                    processing["interpretation"] = "gemini"
                composed_financial = True
        handled_disclosure = False
        if financial_ai and not clarification:
            handled_disclosure = await compose_financial_disclosures(
                plan.original_question, sections, reports, owner, gateway,
                user_id=user_id, deadline=deadline,
                request_timeout_seconds=settings.gemini_pool_request_timeout_seconds,
            )
        labels = {
            "market": "Thị trường",
            "news": "Tin tức",
            "financial": "Báo cáo tài chính",
            "general": "Hỗ trợ",
        }
        answer = "\n\n".join(
            (f"### {section.get('title') or labels[section['service']]}\n\n" if len(sections) > 1 else "")
            + section["answer"]
            for section in sections
        )
        if clarification:
            answer += "\n\n" + clarification["question"]
        complete = outcome["status"] == "complete"
        if composed_financial or handled_disclosure:
            complete = complete and all(section["status"] == "complete" for section in sections)
        base.update(
            status="success" if complete else "partial",
            sections=sections,
            clarification=clarification,
            answer=answer.strip(),
            claims=[claim for section in sections for claim in section["claims"]],
            warnings=[
                *base["warnings"],
                *dict.fromkeys(warning for section in sections for warning in section["warnings"]),
            ],
        )
        snapshots = {
            section.get("dataset_snapshot_id")
            for section in sections
            if section.get("dataset_snapshot_id")
        }
        if snapshots:
            base["dataset_snapshot_id"] = (
                next(iter(snapshots)) if len(snapshots) == 1 else "owned-multi-source"
            )
        financial_summary = None
        if financial_ai and not clarification:
            question = financial_clause or plan.original_question
            if plan.request_relation == "clarification_reply":
                question = "\n".join(task.interpreted_question for task in plan.tasks)
            financial_summary, summarized = await compose_financial_calculations(
                question, sections, gateway, user_id=user_id, deadline=deadline,
                settings=getattr(reports, "settings", settings),
            )
            if financial_summary:
                base["financial_summary"] = financial_summary
                calculation_sources = {
                    proof["source_id"] for section in sections if section["task_id"] in summarized
                    for proof in section["calculation"]["operand_proofs"]
                }
                other_answers = [
                    section["answer"] for section in sections
                    if section["task_id"] not in summarized
                    and (section.get("verified_numeric") or {}).get("source_id") not in calculation_sources
                ]
                base["answer"] = "\n\n".join([financial_summary["answer"], *filter(None, other_answers)])
        verified_close_comparison = recovered_comparison or any(
            (section.get("sql_trace") or {}).get("sql_generation")
            == "NOT_REQUIRED_TYPED_CLOSE_COMPARISON"
            for section in sections if section["service"] == "market"
        )
        standalone_news = plan.services == ["news"] and (
            len(sections) == 1 or all(task.constraints.news_scope for task in plan.tasks)
        )
        verified_financial_breakdown = (
            len(plan.tasks) == 1 and plan.tasks[0].parameters.formula in FINANCIAL_MULTI_POINT_FORMULAS
        )
        # The News executor has already synthesized and checked this answer.
        # The cross-section editor is useful when combining independent tasks.
        if ((settings.query_synthesis_enabled or financial_context) and not recovered_news
                and not recovered_independent and not has_market_dependencies
                and not verified_close_comparison and not standalone_period_comparison
                and not scoped_session_range and dated_close_plan is None
                and not standalone_news
                and not verified_financial_breakdown
                and not clarification and not financial_summary
                and not (handled_disclosure and plan.services == ["financial"])
                and not (composed_financial and len(sections) == 1)):
            synthesis_question = plan.original_question
            if plan.request_relation == "clarification_reply":
                synthesis_question = "\n".join(task.interpreted_question for task in plan.tasks)
            standalone_lookup = len(sections) == 1 and bool(financial_context)
            market_rows_ready = (
                standalone_market_query and len(sections) == 1
                and sections[0]["status"] == "complete"
                and (sections[0].get("sql_trace") or {}).get("sql_origin") == "model"
                and bool((sections[0].get("market_query") or {}).get("rows"))
            )
            market_empty_verified = (
                standalone_market_query and len(sections) == 1
                and sections[0]["status"] == "complete"
                and (sections[0].get("market_query") or {}).get("rows") == []
            )
            market_evidence = synthesis_evidence(synthesis_sections) if market_rows_ready else []
            verified_narrative = (
                sections[0]["market_query"].get("narrative") if market_rows_ready else None
            )
            market_conclusion = (
                market_intraday_conclusion(market_evidence) or market_difference_conclusion(market_evidence)
                or market_dated_close_conclusion(synthesis_question, market_evidence)
            )
            market_note = "\n\nCó số liệu. Phần nhận xét chưa hoàn tất."
            if standalone_lookup:
                report_progress("financial", "running", "Đang diễn giải số liệu và đối chiếu nguồn")
            report_progress(
                "synthesis", "running", "Đang tổng hợp câu trả lời", agents=["synthesis"]
            )
            synthesis, warning = await synthesize_answer(
                synthesis_question,
                synthesis_sections,
                gateway,
                user_id=user_id,
                deadline=deadline,
                request_timeout_seconds=settings.gemini_pool_request_timeout_seconds,
                **({"financial_context": financial_context} if financial_context else {}),
            )
            report_progress(
                "synthesis", "completed" if synthesis is not None or verified_narrative else "warning",
                "Đã tổng hợp câu trả lời" if synthesis is not None
                else "Đã trình bày dữ liệu đã xác minh" if verified_narrative
                else "Giữ kết quả nguồn; chưa có bản tổng hợp đã kiểm",
                agents=["synthesis"],
            )
            if synthesis is not None:
                if standalone_lookup:
                    # Keep one visible result and its already owner-bound PDF.
                    financial = sections[0]["financial"]
                    request_context = financial["request_context"]
                    answer = synthesis["answer"] + "\n" + request_context["period_notice"]
                    financial["answer"] = sections[0]["answer"] = base["answer"] = answer
                    request_context["answer_path"] = "top5_and_verified_cell"
                else:
                    base["synthesis"] = synthesis
                    if market_rows_ready and not summary_is_limited(
                        synthesis_sections, market_evidence
                    ):
                        if market_conclusion and not synthesis.get("market_conclusion"):
                            synthesis["market_conclusion"] = market_conclusion
                            if market_conclusion not in synthesis["answer"]:
                                synthesis["answer"] += "\n\n" + market_conclusion
                        base["answer"] = synthesis["answer"]
            if warning is not None and not standalone_lookup:
                base["warnings"].append(warning)
                if synthesis is None and market_rows_ready and not verified_narrative:
                    sections[0]["warnings"].append("market_interpretation_unavailable")
                    base["answer"] += market_note
                elif (
                    synthesis is None and not verified_narrative and close_fallback is None and not market_empty_verified
                    and not _complete_financial_archive_lookup(plan, sections, independent_request)
                ):
                    if (
                        warning == "query_synthesis_unavailable" and complete
                        and not skipped_requests and len(plan.services) > 1
                        and all(s["status"] == "complete" and s["answer"].strip() for s in sections)
                    ):
                        # Completion of the tasks does not prove cross-source synthesis.
                        base["warnings"].append("query_sections_preserved")
                        base["answer"] += (
                            "\n\nCác phần trên là kết quả riêng của từng nhánh. "
                            "Hệ thống chưa tổng hợp được câu trả lời chung."
                        )
                    base["status"] = "partial"
            if synthesis is None and market_conclusion:
                sections[0]["market_query"]["conclusion"] = market_conclusion
                base["answer"] = base["answer"].removesuffix(market_note) + "\n\n" + market_conclusion + market_note
            checked_conclusion = (synthesis or {}).get("market_conclusion") or market_conclusion
            if verified_narrative and checked_conclusion:
                verified_narrative = market_narrative(
                    sections[0], synthesis_question, checked_conclusion, instruments=market_instruments,
                )
                sections[0]["market_query"]["narrative"] = verified_narrative
            if verified_narrative and synthesis is None:
                base["answer"] = verified_narrative
        if len(sections) == 1 and sections[0].get("service") == "market":
            section = sections[0]
            table = section.get("market_query") or {}
            basis = (table.get("source_context") or {}).get("daily_price_basis")
            if section.get("reason") in {"original_price_unavailable", "adjusted_price_unavailable"}:
                base["answer"] = section["answer"]
            elif (basis == "adjusted" and table.get("rows")
                  and any(name.startswith("price_bars.") for name in
                          (section.get("sql_trace") or {}).get("source_columns", ()))):
                note = "Dữ liệu giá lịch sử do SSI cung cấp đã được điều chỉnh."
                for item in (base, section):
                    if item.get("answer") and note not in item["answer"]:
                        item["answer"] += "\n\n" + note
        if skipped_requests:
            base["status"] = "partial"
            base["warnings"].append("ai_query_planner_partial_fallback")
            for service, clause in skipped_requests:
                message = f"Phần {labels[service]} chưa được truy vấn trong lượt này."
                base["sections"].append({
                    "service": service,
                    "task_id": f"not_queried_{len(base['sections']) + 1}",
                    "status": "unavailable",
                    "source_status": "not_queried",
                    "reason": "planning_incomplete",
                    "answer": message,
                    "requested_clause": clause,
                    "claims": [],
                    "warnings": [],
                })
                base["answer"] = "\n\n".join(filter(None, [base["answer"], message]))
        return json_values(base)
    except HTTPException:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return {
            **base,
            "status": "partial",
            "answer": "Chưa hoàn tất việc phân tích yêu cầu trong lượt này. "
            "Câu hỏi được giữ lại; bạn có thể thử lại sau.",
            "warnings": [*base["warnings"], "ai_query_unavailable_" + type(exc).__name__],
        }
    finally:
        _deadline.reset(token)
