"""Final composition of News/Market evidence, with an optional grounded LLM editor.

Canonical claims remain immutable. The final agent consumes those claims rather
than handing publisher prose directly to the chat route. Cached edits are keyed
by the question, complete evidence versions and interpretation context.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import OrderedDict
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.contexts.news.application.evidence_coverage import (
    TARGET_LABELS,
    matches_dividend_fiscal_year,
    ownership_transaction_named,
    profit_target_values,
)
from app.contexts.news.application.research_intent import (
    needs_supporting_passages,
    news_research_intent,
)
from app.contexts.news.application.service import (
    _contains_prompt_injection,
    _date_tokens,
    _fold,
    _number_tokens,
    _safe_markdown_text,
)
from app.contexts.news.application.source_status import source_status_lines, specific_article_supported
from app.contexts.query.application.progress import report_progress
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    MAX_NEWS_SYNTHESIS_FACTS,
    MAX_NEWS_SYNTHESIS_INPUT_CHARS,
    GeminiRateLimitError,
    GeminiUnavailable,
    news_synthesis_request_chars,
)

VN = ZoneInfo("Asia/Ho_Chi_Minh")
PROMPT_VERSION = "news-final-v15-prediction-context"
_DENIES_SOURCE_LINK = re.compile(
    r"\b(?:(?:khong|chua|cannot|can not|does not|do not|unable to) (?:the )?"
    r"(?:co|chua|luu|cung cap|hien thi|chia se|truy cap|lay|dinh kem|"
    r"have|store|contain|provide|display|share|access|retrieve|find|show|attach)\b"
    r"[^.!?;\n]{0,55}|no)\s+(?:duong dan|links?|urls?|lien ket(?! (?:giua|voi)\b))\b"
)
MAX_SYNTHESIS_FACTS = MAX_NEWS_SYNTHESIS_FACTS
MAX_SYNTHESIS_INPUT_CHARS = MAX_NEWS_SYNTHESIS_INPUT_CHARS
MAX_SYNTHESIS_PARAGRAPHS = 24
MAX_SYNTHESIS_OUTPUT_CHARS = 9_000
SYNTHESIS_CALL_TIMEOUT_SECONDS = 14
_SYNTHESIS_ROLES = {"answer", "conditional_analysis"}
_COMMON_ACRONYMS = {
    "AI",
    "CFO",
    "CEO",
    "CPI",
    "ETF",
    "EPS",
    "GDP",
    "HNX",
    "HOSE",
    "IPO",
    "PB",
    "PE",
    "ROE",
    "USD",
    "VND",
    "VNINDEX",
    "VN30",
}
_UNSUPPORTED_CERTAINTY = (
    "da xac nhan",
    "chac chan",
    "confirmed",
    "guaranteed",
    "nen mua",
    "nen ban",
    "se tang gia",
    "se giam gia",
)
_PRICE_CAUSALITY = re.compile(
    r"\b(?:nguyen nhan(?: chinh)?|khien gia|lam gia|day gia|caused? the price|"
    r"price (?:rose|fell|increased|decreased) because)\b",
    re.IGNORECASE,
)
_TICKER_TOKEN = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]{1,5}(?![A-Za-z0-9])")
_TEMPORAL_LOOKAHEAD = (
    "hien nay",
    "hien tai",
    "den nay",
    "toi nay",
    "as of today",
    "to date",
    "currently",
)
_QUERY_PERIOD = re.compile(
    r"(?<![a-z0-9])\d+(?:[.,]\d+)?\s*(?:ngay|tuan|thang|nam|phien|"
    r"days?|weeks?|months?|years?|sessions?)(?![a-z0-9])"
)
_ISO_DATE_NUMBER_SEQUENCE = re.compile(r"\b(?:19|20)\d{2}-\d{1,2}-\d{1,2}\b")
_FULL_DATE = re.compile(r"\b(?:19|20)\d{2}-\d{1,2}-\d{1,2}\b|\b\d{1,2}/\d{1,2}/(?:19|20)\d{2}\b")
_QUOTATION_REQUEST = re.compile(r"\b(?:trich nguyen van|nguyen van|quote verbatim|verbatim quote)\b")
_MONTH_NAMES = {
    name: number for number, name in enumerate((
        "january", "february", "march", "april", "may", "june", "july", "august",
        "september", "october", "november", "december",
    ), start=1)
}
_MONTH_YEAR = re.compile(
    r"(?<![\w/.-])(?:"
    r"thang[ \t]+(?P<vi_month>\d{1,2})(?:[ \t]*[/.-][ \t]*|[ \t]+(?:nam[ \t]+)?)"
    r"(?P<vi_year>(?:19|20)\d{2})|"
    rf"(?P<en_month>{'|'.join(_MONTH_NAMES)})[ \t]+(?P<en_year>(?:19|20)\d{{2}})|"
    r"(?P<short_month>0?[1-9]|1[0-2])/(?P<short_year>(?:19|20)\d{2})|"
    r"(?P<iso_year>(?:19|20)\d{2})-(?P<iso_month>0[1-9]|1[0-2])"
    r")(?![\w/-]|\.\d)"
)
_PUBLICATION_DATE = (
    r"(?P<date>(?:ngay\s+)?\d{1,2}/\d{1,2}/(?:19|20)\d{2}"
    r"|thang\s+\d{1,2}(?:/|\s+(?:nam\s+)?)(?:19|20)\d{2})\b"
)
_PUBLICATION_DATE_MENTION = re.compile(
    r"\b(?:theo\s+)?(?:bai (?:dang|viet|bao|cong bo)|thong cao|ban tin)"
    r"(?:\s+(?:duoc )?(?:dang|cong bo))?\s+(?:vao\s+)?"
    + _PUBLICATION_DATE
)
_NAMED_PUBLICATION_DATE_MENTION = re.compile(
    r"\b(?:theo\s+)?(?:bai(?: bao| viet)?|bao|thong cao|ban tin)\s+"
    r"(?:cua\s+|tren\s+)?(?P<publisher>[^\W\d_][\w .&-]{0,55}?)"
    r"\s+(?:duoc\s+)?(?:dang|cong bo)\s+(?:vao\s+)?"
    + _PUBLICATION_DATE
)
_MISSING_EVIDENCE_ASSERTION = re.compile(
    r"\b(?:nguon|bai viet|bai bao|bao cao|tai lieu|trich doan|kho tin)\b[^.;?!]{0,55}"
    r"\b(?:chua|khong)\s+(?:he\s+|co\s+)?(?:neu|de cap|cong bo|xac nhan|cho biet|ghi nhan)\b"
)
_BARE_YEAR_AS_MONTH = re.compile(
    r"\b(?:(?P<duration>\d+|mot|hai|ba|bon|nam|bay|tam|chin|muoi)[ \t]+)?"
    r"thang[ \t]+(?:19|20)\d{2}\b(?![-/])"
)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?;])[ \t]+|\n+")
_PROJECTED_MILESTONE = re.compile(
    r"\b(?:se|du kien|du dinh|ke hoach|hen|tien toi|muc tieu|phan dau|will|would|"
    r"plans? to|is expected to|is scheduled to|aims? to)\b"
)
_CONDITIONAL_COMPLETION = re.compile(r"\bsau khi hoan thanh\b")
_MONTH_LEAD_IN = re.compile(r"\s*(?:(?:tu|vao|ke tu|den|in|by|from)\s+)?")
_OBSERVED_MILESTONE = re.compile(
    r"\b(?:da (?:chinh thuc |duoc )?(?:hoan thanh|van hanh|khai truong|cung cap|"
    r"dua vao hoat dong)|(?:has been |was )?(?:completed|launched)|"
    r"(?:has )?(?:begun|started) (?:operations|providing services))\b"
)
_BOARD_RESIGNATION_FILED = re.compile(r"\b(?:xin|don) tu nhiem\b")
_BOARD_ROLE = re.compile(r"\b(?:hdqt|hoi dong quan tri)\b")
_BOARD_RESIGNATION_COMPLETE = re.compile(
    r"\b(?:da (?:chinh thuc )?|chinh thuc )(?:tu nhiem|"
    r"roi (?:chuc vu|hdqt|hoi dong quan tri)|thoi (?:giu )?chuc)\b"
)
_BOARD_RESIGNATION_APPROVED = re.compile(
    r"\b(?:chap nhan|chap thuan|thong qua|phe duyet) (?:viec |don )?tu nhiem\b"
)
_SIGNED_NUMBER_TOKEN = re.compile(
    r"(?<![a-z0-9])(?P<sign>[+\-−]?)(?P<number>\d[\d.,]*)"
    r"(?:\s?(?P<unit>%|percent|billion|million|bn|mn|vnd|usd|ty|trieu))?"
)
_MONEY_CURRENCIES = (
    ("usd", r"us\$|usd|u\.?s\.? dollars?|do la my|do my|dollars? my"),
    ("vnd", r"vnd|vndong|vietnamese dong|dong viet nam|dong"),
    ("eur", r"eur|euros?|€"),
    ("jpy", r"jpy|japanese yen|yen nhat|yen"),
    ("gbp", r"gbp|british pounds?|pounds? sterling|£"),
    # A bare dollar sign/name does not establish which dollar is meant.
    ("dollars", r"dollars?|do la|dola|do|\$"),
)
_MONEY_CURRENCY_PATTERN = "(?:" + "|".join(
    pattern for _currency, pattern in _MONEY_CURRENCIES
) + ")(?![a-z])"
_MONEY_NUMBER_MENTION = re.compile(
    rf"(?<![a-z0-9])(?:(?P<prefix>{_MONEY_CURRENCY_PATTERN})\s*)?"
    r"(?P<sign>[+\-−]?)(?P<number>\d[\d.,]*)"
    r"(?:\s*(?P<scale>nghin ty|ngan ty|trillion|billion|million|thousand|"
    r"trieu|nghin|ngan|ty|ti|bn|mn)(?![a-z0-9]))?"
    rf"(?:\s*(?P<suffix>{_MONEY_CURRENCY_PATTERN}))?"
)
_STAGES = {
    "news_final_synthesis_rules",
    "news_final_synthesis_llm",
    "news_synthesis_cache_hit",
    "news_final_synthesis_unavailable",
    "news_final_synthesis_rejected",
    "news_synthesis_budget",
    "news_synthesis_rejected_numbers",
    "news_synthesis_rejected_time",
    "news_synthesis_rejected_entities",
    "news_synthesis_rejected_status",
    "news_synthesis_rejected_price_causality",
    "news_synthesis_rejected_citation",
    "news_synthesis_rejected_coverage",
    "news_synthesis_rejected_market_coverage",
    "news_synthesis_rejected_mandatory",
    "news_synthesis_rejected_semantic_review",
    "news_synthesis_rejected_format",
}


def _date(value: object) -> str:
    try:
        return (
            datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            .astimezone(VN)
            .strftime("%d/%m/%Y")
        )
    except (ValueError, TypeError):
        return "chưa rõ ngày đăng"


def _localized_publication_facts(facts: list[dict], *, mandatory: bool = False) -> list[dict]:
    """Use the same local calendar date in the model input and on source links."""
    localized = []
    for fact in facts:
        evidence = []
        for cited in fact.get("evidence", []):
            item = dict(cited)
            stamp = item.get("published_at")
            if stamp:
                try:
                    local_time = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone(VN)
                except (TypeError, ValueError):
                    pass
                else:
                    item["published_at"] = local_time.isoformat()
                    item["publication_date"] = local_time.strftime("%d/%m/%Y")
            evidence.append(item)
        localized.append({**fact, "mandatory": mandatory or fact.get("mandatory", False), "evidence": evidence})
    return localized


def _is_market_metric(claim: dict) -> bool:
    if claim.get("claim_type") == "market_metric":
        return True
    return bool(
        not claim.get("evidence")
        and claim.get("ticker")
        and claim.get("metric")
        and "value" in claim
        and (claim.get("source") or claim.get("dataset_snapshot_id"))
    )


def _surface_lexemes(value: str) -> dict[str, list[str]]:
    """Expose source-surface values to the editor so it can preserve formatting."""
    return {
        "number_lexemes": sorted(_number_tokens(value)),
        "date_lexemes": sorted(_date_tokens(value)),
    }


def evidence_facts(result: dict, market_answer: str | None = None) -> list[dict]:
    """Only include already selected/validated evidence, never the whole corpus."""
    facts = []
    requested_detail_ids = set(result.get("_news_requested_detail_claim_ids") or ())
    claims = [claim for claim in result.get("claims", []) if isinstance(claim, dict)]
    market_count = sum(_is_market_metric(claim) for claim in claims)
    for claim in claims:
        evidence = claim.get("evidence") or []
        if evidence:
            normalized_evidence = [
                {
                    key: item.get(key)
                    for key in (
                        "source_document_id",
                        "source_hash",
                        "source_content_hash",
                        "source_url",
                        "source",
                        "quote",
                        "char_start",
                        "char_end",
                        "published_at",
                        "updated_at",
                        "available_at",
                        "annotation_known_at",
                        "effective_from",
                        "effective_to",
                        "status",
                        "event_id",
                        "event_status",
                        "event_status_quote",
                    )
                }
                for item in evidence
                if isinstance(item, dict)
            ]
            event_id = claim.get("event_id") or next(
                (item.get("event_id") for item in normalized_evidence if item.get("event_id")),
                None,
            )
            doc_ids = sorted(
                {
                    str(item["source_document_id"])
                    for item in normalized_evidence
                    if item.get("source_document_id")
                }
            )
            event_status = claim.get("event_status", "unknown")
            status_quote = claim.get("event_status_quote") or next(
                (item.get("event_status_quote") for item in normalized_evidence
                 if item.get("event_status_quote")),
                None,
            )
            kind = claim.get("claim_type", "fact")
            status = claim.get("support_status", claim.get("status", "reported"))
            status_quote_fact = bool(
                status_quote
                and any(item.get("quote") == status_quote for item in normalized_evidence)
            )
            event_group_id = (
                f"event:{event_id}"
                if event_id
                else f"document:{doc_ids[0] if doc_ids else 'unknown'}"
            )
            surface_text = " ".join(
                [str(claim.get("statement") or "")]
                + [str(item.get("quote") or "") for item in normalized_evidence]
                + ([str(status_quote)] if status_quote else [])
            )
            facts.append(
                {
                    "id": f"f{len(facts)}",
                    "statement": claim.get("statement", ""),
                    "kind": kind,
                    "status": status,
                    "support_status": status,
                    "claim_status": claim.get("status", status),
                    "event_id": event_id,
                    "event_group_id": event_group_id,
                    "event_group_kind": "event" if event_id else "document",
                    "event_status": event_status,
                    "event_status_quote": status_quote,
                    "is_status_quote": status_quote_fact,
                    "ticker": claim.get("ticker"),
                    "coverage_documents": doc_ids,
                    "mandatory": bool(
                        status == "disputed"
                        or kind == "hypothesis"
                        or status_quote_fact
                        or event_status in {"cancelled", "retracted"}
                        or claim.get("id") in requested_detail_ids
                    ),
                    **_surface_lexemes(surface_text),
                    "evidence": normalized_evidence,
                }
            )
        elif _is_market_metric(claim):
            metric = str(claim.get("metric") or "chỉ tiêu")
            metric_label = {
                "close": "giá đóng cửa",
                "high": "giá cao nhất",
                "low": "giá thấp nhất",
                "volume": "khối lượng giao dịch",
                "change_pct": "mức thay đổi",
                "SMA20": "SMA20",
                "SMA50": "SMA50",
                "SMA200": "SMA200",
                "RSI14": "RSI14",
                "MACD": "MACD",
            }.get(metric, metric)
            value = claim.get("value")
            unit = " VND" if metric in {"close", "high", "low"} else ""
            if metric == "volume":
                unit = " cổ phiếu"
            available_at = claim.get("available_at")
            market_statement = claim.get("statement")
            if not market_statement and market_answer and market_count == 1:
                market_statement = market_answer
            if not market_statement:
                market_statement = (
                    f"{claim.get('source') or 'SSI'} ghi nhận {metric_label} "
                    f"của {claim.get('ticker') or 'mã chưa rõ'} là "
                    f"{json.dumps(value, ensure_ascii=False)}{unit}"
                    + (f" trong phiên {_date(available_at)}" if available_at else "")
                    + "."
                )
            surface_text = " ".join(
                part for part in (str(market_statement), market_answer or "") if part
            )
            facts.append(
                {
                    "id": f"f{len(facts)}",
                    "kind": "market_metric",
                    "status": claim.get("support_status", "supported"),
                    "event_group_id": (
                        "market:"
                        + ":".join(
                            str(part or "")
                            for part in (
                                claim.get("ticker"),
                                claim.get("metric"),
                                claim.get("dataset_snapshot_id"),
                            )
                        )
                    ),
                    "event_group_kind": "market",
                    "coverage_documents": [],
                    "mandatory": True,
                    **_surface_lexemes(surface_text),
                    "statement": str(market_statement),
                    "ticker": claim.get("ticker"),
                    "metric": claim.get("metric"),
                    "value": claim.get("value"),
                    "source": claim.get("source"),
                    "available_at": claim.get("available_at"),
                    "dataset_snapshot_id": claim.get("dataset_snapshot_id"),
                    # The query service's SSI sentence is a deterministic rendering of
                    # this metric. It gives the model the actual unit/date wording while
                    # the numeric value and snapshot above remain the canonical fields.
                    "market_answer": market_answer,
                }
            )
    research = result.get("_news_research")
    if isinstance(research, dict):
        source_context: dict[str, dict] = {}
        for group in research.get("groups", []):
            if not isinstance(group, dict):
                continue
            for index, item in enumerate(group.get("timeline", [])):
                if isinstance(item, dict) and item.get("source_document_id"):
                    source_context[str(item["source_document_id"])] = {
                        "research_group_id": group.get("group_id"),
                        "research_role": item.get("role"),
                        "research_order": index,
                    }
        for fact in facts:
            contexts = [
                source_context[key] for key in _fact_documents(fact) if key in source_context
            ]
            group_ids = {item.get("research_group_id") for item in contexts}
            if contexts and len(contexts) == len(_fact_documents(fact)) and len(group_ids) == 1:
                fact.update(contexts[0])
                if contexts[0].get("research_group_id"):
                    fact["event_group_id"] = contexts[0]["research_group_id"]
            if isinstance(research.get("comparison_baseline"), dict):
                new_ids = set(research.get(
                    "new_document_ids", research["comparison_baseline"].get("new_document_ids", []),
                ))
                fact["new_since_baseline"] = bool(_fact_documents(fact) & new_ids)
    return facts


def _source_link(item: dict, ordinal: int) -> str:
    source = _safe_markdown_text(str(item.get("source") or "Nguồn"))
    return f"[{ordinal}. {source}, {_date(item.get('published_at'))}](<{item['source_url']}>)"


def _assessment_notes(facts: list[dict]) -> list[str]:
    """Explain the limits implied by the selected source wording, not price effects."""
    statements = " ".join(str(fact.get("statement") or "") for fact in facts)
    text = _fold(statements)
    notes = []
    if "dang ky" in text and any(term in text for term in ("mua", "ban", "giao dich")):
        notes.append(
            "Giao dịch mới đăng ký chưa chứng minh đã thực hiện; cần báo cáo kết quả "
            "trước khi kết luận dòng tiền nội bộ thực tế."
        )
    if any(term in text for term in ("co phieu thuong", "co tuc", "phat hanh")):
        notes.append(
            "Với thông tin quyền cổ đông/phát hành, cần đối chiếu ngày chốt quyền, "
            "điều kiện thực hiện và các cập nhật sau công bố; bài gốc chưa đủ "
            "xác nhận kế hoạch đã hoàn tất hoặc còn giữ nguyên."
        )
    if "hop dong" in text and any(term in text for term in ("doanh thu", "du kien")):
        notes.append(
            "Giá trị hợp đồng hoặc doanh thu dự kiến trong tin chưa chứng minh "
            "doanh thu, lợi nhuận đã được ghi nhận; cần báo cáo thực hiện tương ứng."
        )
    if any(fact.get("kind") == "hypothesis" for fact in facts) or re.search(
        r"\b(?:sẽ|sắp|will|dự kiến)\b", statements, re.IGNORECASE
    ):
        notes.append(
            "Các từ 'sẽ' và 'dự kiến' được hiểu tại ngày đăng bài, không tự xác nhận "
            "sự kiện đã xảy ra hay ảnh hưởng còn tiếp diễn ở thời điểm hỏi."
        )
    return notes


def _fact_group_id(fact: dict) -> str:
    if fact.get("event_group_id"):
        return str(fact["event_group_id"])
    evidence = fact.get("evidence") or []
    if evidence:
        event_id = next((item.get("event_id") for item in evidence if item.get("event_id")), None)
        if event_id:
            return f"event:{event_id}"
        return f"document:{evidence[0].get('source_document_id', 'unknown')}"
    return str(fact.get("id") or "unlinked")


def _fact_documents(fact: dict) -> set[str]:
    values = set(str(item) for item in fact.get("coverage_documents", []) if item)
    values.update(
        str(item.get("source_document_id"))
        for item in fact.get("evidence", [])
        if item.get("source_document_id")
    )
    return values


def _coverage_seed(facts: list[dict]) -> list[dict]:
    """Choose a compact deterministic fallback without dropping a source/event."""
    selected_ids = {str(fact["id"]) for fact in facts if fact.get("mandatory")}
    covered_docs = {
        document_id
        for fact in facts
        if str(fact["id"]) in selected_ids
        for document_id in _fact_documents(fact)
    }
    for fact in facts:
        documents = _fact_documents(fact)
        if not documents or documents.issubset(covered_docs):
            continue
        selected_ids.add(str(fact["id"]))
        covered_docs.update(documents)
    selected = [fact for fact in facts if str(fact["id"]) in selected_ids]
    return selected


def _conditional_analysis(question: str, facts: list[dict]) -> list[str]:
    """Offer bounded follow-up lenses, clearly separated from sourced claims."""
    # The user's question requests analysis; it is not evidence that an award,
    # contract or other premise actually exists in the retrieved sources.
    text = _fold(" ".join(str(fact.get("statement") or "") for fact in facts)).replace("đ", "d")
    notes: list[str] = []

    if any(term in text for term in ("carbon", "carbon fee", "carbon tax", "phi carbon")):
        notes.append(
            "**Phí carbon — diễn giải có điều kiện:** Chi phí tuân thủ có thể gây áp lực "
            "lên biên lợi nhuận của đơn vị chịu phí; chiều và mức ảnh hưởng còn tùy lượng "
            "phát thải, mức phí, miễn trừ và khả năng chuyển chi phí. Theo dõi công bố "
            "phát thải, chi phí tuân thủ và hướng dẫn áp dụng; các tin hiện có chưa tự "
            "chứng minh mức chi phí của một doanh nghiệp cụ thể."
        )
    if any(term in text for term in ("metro", "tau dien", "toa tau", "rail", "train")):
        notes.append(
            "**Đơn hàng đường sắt — diễn giải có điều kiện:** Giá trị đơn hàng chưa đồng "
            "nghĩa doanh thu hay lợi nhuận đã được ghi nhận. Để kiểm tra tác động, cần "
            "theo dõi hợp đồng cuối cùng, mốc giao/nhận, nghiệm thu, thanh toán và lịch "
            "ghi nhận doanh thu; corpus hiện chưa thay thế được các xác nhận đó."
        )
    elif any(term in text for term in ("hop dong", "hop tac", "don hang", "ky ket")):
        notes.append(
            "**Hợp đồng/hợp tác — diễn giải có điều kiện:** Công bố kế hoạch hoặc ký kết "
            "chưa đồng nghĩa doanh thu và lợi nhuận đã được ghi nhận. Tác động còn phụ thuộc "
            "điều kiện hợp đồng cuối cùng, tiến độ thực hiện, nghiệm thu, thanh toán và chi phí. "
            "Cần theo dõi công bố thực hiện và báo cáo doanh thu, chi phí theo kỳ; nguồn hiện "
            "có chưa đủ để kết luận lợi nhuận tăng ngay."
        )
    if any(
        term in text
        for term in (
            "award",
            "awarded",
            "honor",
            "recognition",
            "vinh danh",
            "thuong hieu manh",
            "giai thuong",
        )
    ):
        notes.append(
            "**Danh hiệu — diễn giải có điều kiện:** Việc được vinh danh là ghi nhận, "
            "không tự chứng minh doanh thu, lợi nhuận hay thị phần tăng. Để kiểm tra "
            "ý nghĩa kinh doanh, cần theo dõi hợp đồng, khách hàng trả phí, doanh thu "
            "liên quan và đối chiếu báo cáo tài chính theo kỳ."
        )
    if any(
        term in text or term in _fold(question)
        for term in (
            "stock price",
            "share price",
            "closing price",
            "trading price",
            "gia co phieu",
            "gia dong cua",
            "gia tham chieu",
        )
    ):
        notes.append(
            "**Mốc giá trong bài — diễn giải có điều kiện:** Giá hoặc mức tăng/giảm được "
            "trích từ bài là dữ kiện tại thời điểm bài viết, không xác định xu hướng hiện "
            "tại. Cần đối chiếu chuỗi giá thị trường theo đúng mã và thời điểm hỏi."
        )
    if any(term in text for term in ("index", "vnindex", "chi so", "rổ diamond", "ro diamond")):
        notes.append(
            "**Cơ cấu rổ chỉ số — diễn giải có điều kiện:** Dự báo thay đổi thành phần chưa "
            "xác nhận giao dịch quỹ đã diễn ra; ảnh hưởng còn tùy kết quả rà soát, trọng số, "
            "quy mô nắm giữ và thanh khoản. Cần đối chiếu danh sách cơ cấu cuối cùng và "
            "dòng tiền thực tế trước khi quy kết áp lực giá."
        )
    elif "etf" in text or "basket" in text:
        notes.append(
            "**Dòng tiền quỹ — diễn giải có điều kiện:** Dự báo giao dịch của ETF chưa xác "
            "nhận lệnh hay dòng tiền đã thực hiện; cần đối chiếu danh sách cơ cấu và số liệu "
            "nắm giữ sau kỳ rà soát."
        )
    return notes


def _research_mode(question: str, context: dict | None = None) -> str:
    supplied = (context or {}).get("mode")
    return supplied if supplied in {"latest", "evolution", "impact"} else (
        news_research_intent(question).mode
    )


def _wants_event_history(question: str, compare_previous: bool) -> bool:
    return not compare_previous or bool(re.search(
        r"\b(?:dien bien|dong thoi gian|timeline|tien trien|tu luc cong bo|"
        r"tu khi cong bo|cac giai doan|ket qua thuc hien)\b", _fold(question),
    ))


def _research_notices(question: str, facts: list[dict], context: dict | None) -> list[str]:
    context = context or {}
    intent = news_research_intent(question)
    notes: list[str] = []
    compare_previous = bool(context.get("compare_previous") or intent.compare_previous)
    source_status = context.get("source_status") or {}
    if compare_previous:
        baseline = context.get("comparison_baseline")
        if isinstance(baseline, dict) and baseline.get("as_of") and baseline.get("snapshot_id"):
            notes.append(
                f"Mốc đối chiếu là lần đọc đã lưu ngày {_date(baseline['as_of'])}. "
                "Bài mới có trong kho từ sau mốc đọc không tự chứng minh sự kiện vừa xảy ra."
            )
            new_ids = set(context.get("new_document_ids", baseline.get("new_document_ids", [])))
            updated_annotations = set(context.get("updated_annotation_ids", []))
            if new_ids:
                notes.append(
                    f"Có {len(new_ids)} phiên bản nguồn trong lượt này được hệ thống thu nhận "
                    "sau mốc đối chiếu; ngày đăng và diễn biến thực tế vẫn được ghi riêng."
                )
            elif updated_annotations:
                notes.append(
                    f"Có {len(updated_annotations)} nguồn cũ được bổ sung liên kết hoặc chú giải "
                    "sau lần đọc trước. Đây là cập nhật cách đối chiếu nguồn, không phải bài mới "
                    "hay bằng chứng sự kiện vừa xảy ra."
                )
            else:
                if source_status.get("status") in {"failed", "partial"}:
                    notes.append(
                        "Chưa có nguồn mới được chọn so với lần đọc trước, nhưng lượt cập nhật "
                        "chưa hoàn tất; mình chưa thể kết luận không có tin mới."
                        + (" Dưới đây là phần thông tin đã có nguồn." if facts else "")
                    )
                elif source_status.get("status") in {"historical", "not_requested"}:
                    notes.append(
                        "Trong các nguồn đã lưu được chọn, chưa có phiên bản mới được thu nhận "
                        "sau lần đọc trước. Lượt này không kiểm tra tin mới trên web."
                    )
                else:
                    notes.append(
                        "Chưa có nguồn mới được chọn so với lần đọc trước trong phạm vi đã kiểm. "
                        "Kết quả chỉ áp dụng cho các nguồn đã kiểm."
                    )
        else:
            notes.append(
                "Chưa có mốc đọc trước trong hội thoại để xác định tin nào mới so với lần bạn xem. "
                "Đây là phần tổng hợp đầu theo nguồn hiện có; "
                "bạn có thể chỉ rõ ngày muốn đối chiếu."
            )
    # A request for new items since a prior read does not require a complete
    # plan -> execution history. Retain that notice when history is explicitly
    # requested as well, rather than presenting every comparison as an error.
    wants_history = _wants_event_history(question, compare_previous)
    if context.get("missing_linked_history") and wants_history:
        direct = [fact for fact in facts if fact.get("mandatory") and fact.get("evidence")]
        direct_documents = {doc for fact in direct for doc in _fact_documents(fact)}
        if len(direct) >= 2 and len(direct_documents) == 1:
            notes.append(
                "Các đoạn đối chiếu dưới đây cùng thuộc một bài. "
                "Chưa có chuỗi bài bổ sung để đối chiếu diễn biến từ nhiều nguồn."
            )
        else:
            notes.append(
                "Kho hiện có chưa đủ các mốc nguồn liên kết để xác minh toàn bộ diễn biến. "
                "Chưa tìm thấy cập nhật không có nghĩa kế hoạch chưa thực hiện, "
                "đã hoàn tất hay bị hủy."
            )
    if context.get("no_recent_update") and wants_history:
        notes.append(
            "Chỉ tìm được mốc nguồn cũ trong kho; "
            "chưa có cập nhật mới đủ điều kiện trong phạm vi hỏi."
        )
    if wants_history and any(group.get("history_truncated") for group in context.get("groups", [])):
        notes.append(
            "Một số mốc nguồn chưa nằm trong lượt truy hồi này; đây chưa phải lịch sử đầy đủ."
        )
    if context.get("unlinked_document_ids") and wants_history:
        notes.append(
            "Các bài chưa có căn cứ liên kết được trình bày riêng; cùng doanh nghiệp không đủ "
            "để kết luận đó là các giai đoạn của cùng một dự án hoặc giao dịch."
        )
    if any(fact.get("status") == "disputed" for fact in facts):
        notes.append(
            "Các nguồn còn mâu thuẫn; chưa đủ căn cứ chọn một giá trị hoặc trạng thái là đúng. "
            "Cần công bố chính thức hoặc đính chính để xác nhận."
        )
    return notes


def _final_source_status(result: dict, *, question: str | None = None) -> dict:
    """Add relevant source limits; leave execution diagnostics in the trace."""
    discovery = result.get("_news_discovery")
    if not isinstance(discovery, dict):
        return result
    coverage = result.get("_news_answer_coverage")
    has_news_evidence = any(
        isinstance(claim, dict) and claim.get("evidence")
        and not str(claim.get("claim_type") or "").startswith("market_")
        for claim in result.get("claims", [])
    )
    answer_supported = (
        has_news_evidence and result.get("status") == "success"
        and "news_answer_coverage_incomplete" not in result.get("warnings", [])
        and (not isinstance(coverage, dict) or all(coverage.values()))
    )
    lines = [] if specific_article_supported(result, question or "") else source_status_lines(
        discovery, question=question, answer_supported=answer_supported,
        answer_has_specific_gap=(
            has_news_evidence and isinstance(coverage, dict)
            and bool(coverage) and not all(coverage.values())
        ),
    )
    if subject := result.get("_news_corrected_subject"):
        lines.append(f"Mình hiểu tên bạn nhập là **{_safe_markdown_text(subject)}**.")
    focus = result.get("_news_search_focus") or {}
    if focus.get("verification"):
        if result.get("claims"):
            if focus.get("unverified_amount_literals"):
                lines.append("Chưa xác minh được số tiền bạn nêu.")
            result["answer"] = str(result.get("answer") or "").replace(
                "### Tin đáng chú ý", "### Nguồn liên quan đến thông tin cần kiểm chứng",
            )
        else:
            result["answer"] = (
                "**Chưa xác minh được thông tin bạn nêu.** Mình chưa tìm được đoạn nguồn "
                "đồng thời khớp chủ thể và sự kiện để đối chiếu. Đây chưa phải kết luận tin "
                "đúng hay sai. Bạn có thể gửi link, tên người được nhắc hoặc ngày của tin "
                "để thu hẹp việc kiểm tra."
            )
    if lines:
        result["answer"] = "\n\n".join([*lines, str(result.get("answer") or "")])
    return result


def _brief_intro(facts: list[dict]) -> str:
    evidence = [item for fact in facts for item in fact.get("evidence", [])]
    docs = {item.get("source_document_id") for item in evidence if item.get("source_document_id")}
    sources = {str(item.get("source") or "Nguồn chưa rõ") for item in evidence}
    dates = sorted(str(item["published_at"]) for item in evidence if item.get("published_at"))
    interval = f" (ngày đăng {_date(dates[0])}–{_date(dates[-1])})" if dates else ""
    return f"Đã đối chiếu **{len(docs)} bài từ {len(sources)} nguồn xuất bản**{interval}."


def _source_ordinals(facts: list[dict]) -> dict[str, int]:
    ordinals: dict[str, int] = {}
    for fact in facts:
        for item in fact.get("evidence", []):
            if item.get("source_document_id"):
                ordinals.setdefault(str(item["source_document_id"]), len(ordinals) + 1)
    return ordinals


def _fact_links(fact: dict, ordinals: dict[str, int]) -> str:
    return " ".join(dict.fromkeys(
        _source_link(item, ordinals[str(item["source_document_id"])])
        for item in fact.get("evidence", []) if str(item.get("source_document_id")) in ordinals
    ))


def _requested_news_answer(coverage: dict, facts: list[dict], question: str) -> tuple[str, set[str], list[str]]:
    """Give each requested item its own verified passage or explicit limitation."""
    ordinals = _source_ordinals(facts)
    missing = []
    by_passage: dict[str, tuple[dict, list[str]]] = {}
    selected_targets = {}
    for target, claim_ids in coverage.items():
        label = TARGET_LABELS[target]
        matching = [fact for fact in facts if fact.get("claim_id") in claim_ids]
        if not matching:
            message = {
                "actual_payment": "Các nguồn đã kiểm chưa xác nhận cổ tức đã được thanh toán.",
                "project_actual_revenue": "Các đoạn đã đối chiếu chưa nêu doanh thu thực tế của dự án.",
            }.get(target, "Chưa tìm được đoạn nguồn đủ căn cứ.")
            missing.append(f"- **{label.capitalize()}** — {message}")
            continue
        if target in {"dividend_original_plan", "dividend_revision"}:
            dates = [_fact_publication(item) for item in matching if _fact_publication(item)]
            if dates:
                date = min(dates) if target == "dividend_original_plan" else max(dates)
                matching = [item for item in matching if _fact_publication(item) == date]
        if target == "handover_schedule_impact":
            fact = matching[0]
        else:
            fact = min(matching, key=lambda item: (
                target == "dividend_amount"
                and not matches_dividend_fiscal_year(question, item["statement"]),
                target == "dividend_amount" and len(_number_tokens(item["statement"])),
                len(item["statement"]),
            ))
        selected_targets[target] = fact
        by_passage.setdefault(fact["id"], (fact, []))[1].append(label)
    lines = []
    cited_ids = {fact["claim_id"] for fact, _ in by_passage.values()}
    for fact, labels in by_passage.values():
        quote = _safe_markdown_text(fact["statement"])
        label = " và ".join(labels).capitalize()
        lines.append(f"- **{label}** — “{quote}” {_fact_links(fact, ordinals)}")
    if {"ownership_actual", "ownership_conditional"} <= selected_targets.keys():
        planned = _number_tokens(selected_targets["ownership_conditional"]["statement"])
        verified = {
            number for fact in facts
            if fact["claim_id"] in coverage["ownership_actual"]
            for number in _number_tokens(fact["statement"])
        }
        if planned and not planned.intersection(verified):
            lines.append("Các nguồn đã kiểm chưa xác nhận tỷ lệ dự kiến đã đạt được.")
    if set(coverage) & {"planned_milestone", "observed_milestone", "operating_milestone"}:
        for fact in facts:
            if fact.get("requested_detail") and fact["id"] not in by_passage:
                quote = _safe_markdown_text(fact["statement"])
                lines.append(f"- “{quote}” {_fact_links(fact, ordinals)}")
                cited_ids.add(fact["claim_id"])
    return "\n".join([*lines, *missing]), cited_ids, missing


def _fact_publication(fact: dict) -> str:
    return min((str(item["published_at"]) for item in fact.get("evidence", [])
                if item.get("published_at")), default="")


def _compose_research_rules(
    result: dict, facts: list[dict], market_answer: str | None, question: str,
) -> str:
    context = result.get("_news_research")
    context = context if isinstance(context, dict) else {}
    mode = _research_mode(question, context)
    news_facts = [fact for fact in facts if fact.get("evidence")]
    chosen = list(facts) if mode in {"evolution", "impact"} else _coverage_seed(facts)
    if mode == "latest":
        # Keep the source lead as well as mandatory status/forecast passages.
        leads = {
            next(iter(_fact_documents(fact))): str(fact["id"])
            for fact in reversed(news_facts) if len(_fact_documents(fact)) == 1
        }
        selected_ids = {str(fact["id"]) for fact in chosen} | set(leads.values())
        # For a single article the lead often states only the outcome. Keep
        # the already verified explanation, including its own source links.
        if len(leads) == 1 and needs_supporting_passages(question):
            selected_ids.update(str(fact["id"]) for fact in news_facts[:3])
        chosen = [fact for fact in facts if str(fact["id"]) in selected_ids]
    grouped: OrderedDict[str, list[dict]] = OrderedDict()
    for fact in chosen:
        if fact.get("evidence"):
            grouped.setdefault(_fact_group_id(fact), []).append(fact)
    ordinals = _source_ordinals(news_facts)
    lines = [_brief_intro(news_facts)]
    notices = _research_notices(question, facts, context)
    if mode == "evolution":
        lines.extend(notices)
        if _wants_event_history(question, bool(context.get("compare_previous"))):
            lines.append("### Diễn biến từ nguồn đã lưu")
            lines.append(
                "Các mốc dưới đây theo ngày đăng nguồn; mốc cũ là thông tin lịch sử. "
                "Nguồn đăng sau không tự xác nhận trạng thái ở hiện tại."
            )
        else:
            lines.append("### Nguồn đã đối chiếu")
    elif mode == "impact":
        lines.append("### Dữ kiện làm căn cứ")
    else:
        lines.append("### Tin đáng chú ý")

    for ordinal, group in enumerate(grouped.values(), 1):
        documents = {key for fact in group for key in _fact_documents(fact)}
        sources = {str(item.get("source") or "Nguồn")
                   for fact in group for item in fact.get("evidence", [])}
        linked = any(fact.get("event_group_kind") == "event" for fact in group)
        descriptor = (
            "Chuỗi nguồn đã đối chiếu" if len(documents) > 1 and any(
                fact.get("research_group_id") for fact in group
            ) else "Cùng sự kiện" if linked and len(documents) > 1 else "Thông tin riêng"
        )
        if mode == "evolution":
            group = sorted(group, key=lambda fact: (_fact_publication(fact), fact["id"]))
        lines.append(
            f"**{ordinal}. {descriptor}: {len(documents)} bài, {len(sources)} nguồn xuất bản.**"
        )
        seen: set[tuple[str, str]] = set()
        for fact in group:
            statement = str(fact.get("statement") or "").strip()
            identity = (statement, _fact_publication(fact))
            if not statement or identity in seen:
                continue
            seen.add(identity)
            label = "Nguồn đưa tin"
            if fact.get("status") == "disputed":
                label = "Nguồn còn mâu thuẫn"
            elif fact.get("kind") == "hypothesis":
                label = "Dự báo/ước tính của nguồn"
            elif fact.get("event_status") == "cancelled":
                label = "Nguồn thông báo hủy"
            elif fact.get("event_status") == "retracted":
                label = "Nguồn đính chính/rút lại"
            if mode == "evolution":
                role = "Mốc trước" if fact.get("research_role") == "historical" else "Mốc nguồn"
                label = f"{_date(_fact_publication(fact))} · {role} · {label}"
                if "new_since_baseline" in fact:
                    label += (
                        " · Mới trong kho sau mốc đọc" if fact["new_since_baseline"]
                        else " · Đã có trước mốc đọc"
                    )
            lines.append(
                f"- **{label}:** “{_safe_markdown_text(statement)}” {_fact_links(fact, ordinals)}"
            )
    if market_answer:
        lines.extend(["### Đối chiếu dữ liệu thị trường", market_answer])
    if mode == "impact" or news_research_intent(question).include_impact:
        lines.append("### Ý nghĩa và điều cần theo dõi")
        analysis = _conditional_analysis(question, facts)
        if not analysis:
            analysis = [
                "**Diễn giải có điều kiện:** Chỉ khi thông tin được thực hiện và có số liệu "
                "kết quả phù hợp mới có thể đánh giá tác động kinh doanh. Cần công bố tiến độ, "
                "điều kiện thực hiện và kết quả theo kỳ; các nguồn này chưa định lượng được "
                "mức tác động hoặc chứng minh nguyên nhân biến động giá."
            ]
        lines.extend(f"- {note}" for note in analysis)
        hypotheses = [str(claim.get("statement") or "") for claim in result.get("claims", [])
                      if isinstance(claim, dict) and claim.get("claim_type") == "hypothesis"
                      and not claim.get("evidence")]
        lines.extend(f"- **Giả thuyết có điều kiện, chưa được tin xác nhận:** {text}"
                     for text in hypotheses)
    if mode != "evolution":
        lines.extend(notices)
    limits = _assessment_notes(facts)
    if limits:
        lines.append("**Cần đối chiếu thêm:** " + " ".join(limits))
    lines.append(
        "**Đánh giá bằng chứng:** Các thông tin được giữ theo nguồn đưa tin; "
        "nhiều bài hoặc tên miền không tự chứng minh xác nhận độc lập."
    )
    if "news_window_expanded_to_30_days" in result.get("warnings", []):
        lines.append("Cửa sổ mặc định đã mở rộng từ 7 lên 30 ngày do thiếu bài phù hợp.")
    return "\n\n".join(lines)


def compose_rules(
    result: dict,
    facts: list[dict],
    market_answer: str | None = None,
    question: str = "",
) -> str:
    research = result.get("_news_research")
    if market_answer is None and isinstance(research, dict) and research.get("prior_effective") is True:
        return str(result.get("answer") or "Chưa đủ bằng chứng về sự kiện cũ.")
    news_facts = [fact for fact in facts if fact.get("evidence")]
    if not news_facts:
        if any(fact.get("kind") == "market_metric" for fact in facts):
            return str(
                market_answer
                or result.get("answer")
                or "SSI có dữ liệu thị trường đã đối soát cho câu hỏi này."
            )
        answer = str(result.get("answer") or "Chưa có đủ bằng chứng tin tức để tổng hợp.")
        if question:
            notices = _research_notices(
                question, facts, research if isinstance(research, dict) else None,
            )
            if notices:
                return "\n\n".join([*notices, answer])
        return answer
    if question:
        return _compose_research_rules(result, facts, market_answer, question)
    chosen = _coverage_seed(facts)
    grouped: OrderedDict[str, list[dict]] = OrderedDict()
    for fact in chosen:
        if fact.get("evidence"):
            grouped.setdefault(_fact_group_id(fact), []).append(fact)
    all_documents = {
        item["source_document_id"]
        for fact in news_facts
        for item in fact.get("evidence", [])
        if item.get("source_document_id")
    }
    sources = {
        str(item.get("source") or "Nguồn chưa rõ")
        for fact in news_facts
        for item in fact.get("evidence", [])
    }
    dates = sorted(
        str(item.get("published_at") or "")
        for fact in news_facts
        for item in fact.get("evidence", [])
        if item.get("published_at")
    )
    lines = [
        f"Đã đối chiếu **{len(all_documents)} bài từ {len(sources)} nguồn xuất bản** "
        f"(ngày đăng {_date(dates[0])}–{_date(dates[-1])}). "
        "Bài có cùng mã sự kiện được xếp cùng diễn biến; số nguồn không chứng minh tính độc lập.",
        "\n### Diễn biến theo bằng chứng",
    ]
    source_ordinals: dict[str, int] = {}
    for fact in news_facts:
        for item in fact.get("evidence", []):
            source_ordinals.setdefault(item["source_document_id"], len(source_ordinals) + 1)
    for ordinal, (_group_id, group) in enumerate(grouped.items(), 1):
        documents = {
            item["source_document_id"]
            for fact in group
            for item in fact.get("evidence", [])
            if item.get("source_document_id")
        }
        group_sources = {
            str(item.get("source") or "Nguồn chưa rõ")
            for fact in group
            for item in fact.get("evidence", [])
        }
        event_group = any(fact.get("event_group_kind") == "event" for fact in group)
        descriptor = "Cùng mã sự kiện" if event_group else "Bài chưa có mã sự kiện chung"
        lines.append(
            f"\n**{ordinal}. {descriptor}: {len(documents)} bài, "
            f"{len(group_sources)} nguồn xuất bản.**"
        )
        if len(group_sources) == 1:
            lines.append("Chỉ có một nguồn xuất bản trong nhóm; nội dung được giữ ở mức đưa tin.")
        statement_groups: OrderedDict[str, list[dict]] = OrderedDict()
        for fact in group:
            statement = str(fact.get("statement") or "").strip()
            if not statement:
                continue
            statement_groups.setdefault(statement, []).append(fact)
        for statement, statement_facts in statement_groups.items():
            links = list(
                dict.fromkeys(
                    _source_link(item, source_ordinals[item["source_document_id"]])
                    for fact in statement_facts
                    for item in fact.get("evidence", [])
                    if item.get("source_document_id") in source_ordinals
                )
            )
            statuses = {fact.get("status") for fact in statement_facts}
            event_statuses = {fact.get("event_status") for fact in statement_facts}
            kinds = {fact.get("kind") for fact in statement_facts}
            if "disputed" in statuses:
                label = "Thông tin còn mâu thuẫn"
            elif "cancelled" in event_statuses:
                label = "Nguồn trích dẫn sự kiện bị hủy"
            elif "retracted" in event_statuses:
                label = "Nguồn trích dẫn thông tin bị rút lại"
            elif "hypothesis" in kinds:
                label = "Dự báo hoặc ước tính của nguồn"
            else:
                label = "Nguồn đưa tin"
            lines.append(
                f"- **{label}:** “{_safe_markdown_text(statement)}” " + " ".join(links)
            )
    if market_answer:
        lines.extend(["\n### Đối chiếu với dữ liệu thị trường", market_answer])
    hypotheses = [
        claim
        for claim in result.get("claims", [])
        if isinstance(claim, dict)
        and claim.get("claim_type") == "hypothesis"
        and not claim.get("evidence")
    ]
    if hypotheses:
        lines.append("\n### Kênh tác động có điều kiện")
        lines.extend(str(claim.get("statement") or "") for claim in hypotheses)
        lines.append(
            "Đây là giả thuyết có điều kiện, chưa xác nhận tác động thực tế hay mức biến động giá."
        )
    lines.append("\n### Đánh giá bằng chứng")
    if any(fact.get("status") == "disputed" for fact in facts):
        lines.append(
            "Có bằng chứng mâu thuẫn hoặc đính chính. Chưa đủ căn cứ chọn một diễn giải là đúng."
        )
    else:
        lines.append(
            "Các nội dung trên được quy về từng nguồn và ngày đăng. Tin một nguồn đưa ra "
            "được giữ ở mức nguồn đưa tin; chưa tự nâng thành thông tin đã xác nhận độc lập."
        )
    notes = _assessment_notes(facts)
    if notes:
        lines.append("\n### Giới hạn cần kiểm chứng")
        lines.extend(f"- {note}" for note in notes)
    analysis = _conditional_analysis(question, facts)
    if analysis:
        lines.append("\n### Cách đọc và điều cần theo dõi")
        lines.extend(f"- {note}" for note in analysis)
    if len(grouped) < 3:
        lines.append("\n### Độ phủ")
        lines.append(
            "Độ phủ số diễn biến còn mỏng; không thêm bài ngoài chủ đề hoặc quá thời hạn "
            "để làm đầy kết quả."
        )
    if "news_window_expanded_to_30_days" in result.get("warnings", []):
        lines.append("Cửa sổ mặc định đã mở rộng từ 7 lên 30 ngày do thiếu bài phù hợp.")
    lines.append(
        "Các tin riêng lẻ chưa chứng minh nguyên nhân biến động giá hay khuyến nghị mua/bán."
    )
    return "\n\n".join(lines)


def _support_text(fact: dict, market_answer: str | None) -> str:
    parts = [str(fact.get("statement") or "")]
    parts.extend(
        str(item.get("quote") or "")
        for item in fact.get("evidence", [])
        if isinstance(item, dict)
    )
    if fact.get("event_status_quote"):
        parts.append(str(fact["event_status_quote"]))
    if fact.get("kind") == "market_metric":
        if fact.get("source"):
            parts.append(str(fact["source"]))
        if fact.get("market_answer"):
            parts.append(str(fact["market_answer"]))
        elif market_answer:
            parts.append(market_answer)
    return "\n".join(parts)


def _money_mention_parts(match: re.Match) -> tuple[tuple[str, str], str | None]:
    number = re.sub(r"[.,]+$", "", match.group("number"))
    sign = "-" if match.group("sign") in {"-", "−"} else ""
    scale = match.group("scale") or ""
    scale = {"million": "trieu", "billion": "ty", "thousand": "nghin"}.get(scale, scale)
    currency = match.group("prefix") or match.group("suffix")
    denomination = next((
        name for name, pattern in _MONEY_CURRENCIES
        if currency and re.fullmatch(pattern, currency)
    ), None)
    return (sign + number, scale), denomination


def _validate_money_units(text: str, source: str) -> None:
    """A cited monetary amount must retain its explicit source denomination."""
    def without_dates(value: str) -> str:
        folded = _ISO_DATE_NUMBER_SEQUENCE.sub(" ", _fold_synthesis(value))
        folded = re.sub(r"(?<!\d)\d{1,2}[/-]\d{1,2}[/-](?:19|20)\d{2}(?!\d)", " ", folded)
        return _MONTH_YEAR.sub(" ", folded)

    source_units: dict[tuple[str, str], set[str]] = {}
    for match in _MONEY_NUMBER_MENTION.finditer(without_dates(source)):
        amount, currency = _money_mention_parts(match)
        if currency:
            source_units.setdefault(amount, set()).add(currency)
    for match in _MONEY_NUMBER_MENTION.finditer(without_dates(text)):
        amount, currency = _money_mention_parts(match)
        if amount in source_units and currency not in source_units[amount]:
            raise ValueError("unsupported number monetary unit")


def _canonical_money_mention(match: re.Match) -> str:
    amount, currency = _money_mention_parts(match)
    if not currency:
        return match.group()
    return " ".join(part for part in (*amount, currency) if part)


def _synthesis_number_tokens(value: str) -> set[str]:
    """Preserve negative values while ignoring date dashes and trailing punctuation."""
    normalized: set[str] = set()
    folded = _fold(value).replace("đ", "d")
    folded = _FULL_DATE.sub(" ", folded)
    # The calendar gate checks the month and year together. Compare equivalent spellings here.
    folded = _MONTH_YEAR.sub(lambda match: str(_month_year(match)[0]), folded)
    # Equivalent explicit currency names share the old number/sign/date gate.
    folded = _MONEY_NUMBER_MENTION.sub(_canonical_money_mention, folded)
    for match in _SIGNED_NUMBER_TOKEN.finditer(folded):
        number = re.sub(r"[.,]+$", "", match.group("number"))
        if not number:
            continue
        sign = "-" if match.group("sign") in {"-", "−"} else ""
        unit = match.group("unit") or ""
        normalized.add(sign + number + (" " + unit if unit else ""))
    return normalized


def _fold_synthesis(value: str) -> str:
    # The shared folding helper removes accents but preserves Vietnamese đ.
    return _fold(value).replace("đ", "d")


def _synthesis_date_tokens(value: str) -> set[str]:
    """Recognize the same full publication or event day in common numeric formats."""
    days = set()
    for match in _FULL_DATE.finditer(value):
        raw = match.group()
        if "/" in raw:
            day, month, year = map(int, raw.split("/"))
        else:
            year, month, day = map(int, raw.split("-"))
        days.add(f"{year:04d}-{month:02d}-{day:02d}")
    return days | _date_tokens(_FULL_DATE.sub(" ", value))


def _remove_verified_publication_mentions(text: str, facts: list[dict]) -> str:
    published_by_source: dict[str, set[str]] = {}
    for fact in facts:
        for item in fact.get("evidence", []):
            if item.get("published_at"):
                publisher = " ".join(_fold_synthesis(str(item.get("source") or "")).split())
                published_by_source.setdefault(publisher, set()).add(_date(item["published_at"]))
    all_publication_dates = set().union(*published_by_source.values())

    def replace(match: re.Match) -> str:
        publisher = match.groupdict().get("publisher")
        published = (published_by_source.get(" ".join(publisher.split()), set())
                     if publisher else all_publication_dates)
        mention = match["date"]
        if month := _MONTH_YEAR.search(mention):
            year, month_number = _month_year(month)
            supported = any(day.endswith(f"/{month_number:02d}/{year}") for day in published)
        else:
            supported = bool(_synthesis_date_tokens(mention) & _synthesis_date_tokens(" ".join(published)))
        if not supported:
            raise ValueError("invented time: publication date not in cited sources")
        return " "

    text = _PUBLICATION_DATE_MENTION.sub(replace, text)
    return _NAMED_PUBLICATION_DATE_MENTION.sub(replace, text)


def _month_year(match: re.Match[str]) -> tuple[int, int]:
    year = match["vi_year"] or match["en_year"] or match["short_year"] or match["iso_year"]
    month = match["vi_month"] or match["short_month"] or match["iso_month"]
    return int(year), int(month) if month else _MONTH_NAMES[match["en_month"]]


def _month_milestones(source: str) -> list[tuple[tuple[int, int], str]]:
    milestones: list[tuple[tuple[int, int], str]] = []
    for sentence in _SENTENCE_BOUNDARY.split(source):
        for match in _MONTH_YEAR.finditer(sentence):
            # A future marker in a different clause may describe another milestone.
            preceding = sentence[:match.start()].rsplit(",", 1)[-1]
            following = sentence[match.end():]
            clause = following if _MONTH_LEAD_IN.fullmatch(preceding) else preceding
            if _PROJECTED_MILESTONE.search(clause) or (
                _CONDITIONAL_COMPLETION.search(preceding) and _PROJECTED_MILESTONE.search(following)
            ):
                status = "projected"
            elif _OBSERVED_MILESTONE.search(clause):
                status = "observed"
            else:
                status = "unknown"
            milestones.append((_month_year(match), status))
    return milestones


def _check_month_years(text: str, source: str) -> None:
    if any(not match["duration"] for match in _BARE_YEAR_AS_MONTH.finditer(text)):
        raise ValueError("malformed time: month is missing")
    source_milestones = _month_milestones(source)
    source_dates = {date for date, _status in source_milestones}
    projected_only = {date for date, status in source_milestones if status == "projected"} - {
        date for date, status in source_milestones if status == "observed"
    }
    for date, status in _month_milestones(text):
        if not 1 <= date[1] <= 12 or date not in source_dates:
            raise ValueError("invented time: unsupported calendar month")
        if date in projected_only and status != "projected":
            raise ValueError("unsupported status: projected calendar milestone")


def _query_period_phrases(question: str) -> set[str]:
    """Return only numeric duration phrases that frame the user's requested window."""
    folded = _fold_synthesis(question)
    return {match.group(0) for match in _QUERY_PERIOD.finditer(folded)}


def _requires_impact_analysis(question: str) -> bool:
    folded = _fold_synthesis(question)
    return any(
        term in folded
        for term in (
            "tac dong",
            "anh huong",
            "impact",
            "price reaction",
            "co y nghia gi",
            "danh gia tin",
            "co nen mua",
            "co nen ban",
        )
    )


def _validate_entities(text: str, source: str, facts: list[dict]) -> None:
    allowed = set(_COMMON_ACRONYMS)
    allowed.update(str(fact.get("ticker") or "") for fact in facts)
    allowed.update(_TICKER_TOKEN.findall(source))
    invented = set(_TICKER_TOKEN.findall(text)) - allowed
    if invented:
        raise ValueError("unsupported ticker or acronym")


def _rejection_warning(exc: Exception) -> str:
    message = str(exc)
    categories = (
        ("dropped mandatory evidence", "mandatory"),
        ("dropped market evidence", "market_coverage"),
        ("dropped source coverage", "coverage"),
        ("number", "numbers"),
        ("time", "time"),
        ("ticker", "entities"),
        ("acronym", "entities"),
        ("status", "status"),
        ("certainty", "status"),
        ("price causality", "price_causality"),
        ("citation", "citation"),
        ("semantic", "semantic_review"),
        ("mandatory", "mandatory"),
        ("evidence", "coverage"),
        ("source", "coverage"),
    )
    category = next((key for marker, key in categories if marker in message.casefold()), "format")
    return f"news_synthesis_rejected_{category}"


def _validate_edit(
    value: object,
    facts: list[dict],
    *,
    question: str = "",
    market_answer: str | None = None,
    required_answer_ids: frozenset[str] = frozenset(),
    has_missing_items: bool = False,
) -> list[dict]:
    """Check the structured paraphrase before asking the Gateway for a semantic review.

    These deterministic gates catch common unsupported changes. They do not prove
    that a model paraphrase is true; the separate semantic review is a conservative
    rejection step, not a truth oracle.
    """
    if not isinstance(value, dict) or set(value) != {"paragraphs"}:
        raise ValueError("invalid synthesis structure")
    paragraphs = value["paragraphs"]
    if not isinstance(paragraphs, list) or not 1 <= len(paragraphs) <= MAX_SYNTHESIS_PARAGRAPHS:
        raise ValueError("invalid synthesis length")
    by_id = {str(fact["id"]): fact for fact in facts}
    has_source_links = any(item.get("source_url") for fact in facts for item in fact.get("evidence", []))
    covered: set[str] = set()
    answered: set[str] = set()
    direct_text_by_id: dict[str, list[str]] = {}
    output_size = 0
    roles: set[str] = set()
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict) or set(paragraph) != {"text", "fact_ids", "role"}:
            raise ValueError("invalid paragraph")
        text, ids, role = paragraph.get("text"), paragraph.get("fact_ids"), paragraph.get("role")
        if (
            not isinstance(text, str)
            or not 12 <= len(text.strip()) <= 1800
            or not isinstance(ids, list)
            or not isinstance(role, str)
            or role not in _SYNTHESIS_ROLES
        ):
            raise ValueError("invalid synthesis paragraph")
        output_size += len(text)
        roles.add(role)
        if not ids or len(ids) > 12 or any(
            not isinstance(key, str) or key not in by_id for key in ids
        ) or len(set(ids)) != len(ids):
            raise ValueError("uncited synthesis paragraph")
        cited = [by_id[key] for key in ids]
        source = "\n".join(_support_text(fact, market_answer) for fact in cited)
        folded_text = _fold_synthesis(text)
        folded_source = _fold_synthesis(source)
        if has_source_links and _DENIES_SOURCE_LINK.search(folded_text):
            raise ValueError("generated citation notice conflicts with an attached source link")
        dated_text = _remove_verified_publication_mentions(folded_text, cited)
        _check_month_years(dated_text, folded_source)
        if has_missing_items and _MISSING_EVIDENCE_ASSERTION.search(folded_text):
            raise ValueError("unsupported evidence scope")
        if _BOARD_ROLE.search(folded_source) and _BOARD_RESIGNATION_FILED.search(folded_source):
            for stage in (_BOARD_RESIGNATION_COMPLETE, _BOARD_RESIGNATION_APPROVED):
                if stage.search(folded_text) and not stage.search(folded_source):
                    raise ValueError("unsupported status: board resignation request")
        number_check_text = dated_text
        for query_period in _query_period_phrases(question):
            number_check_text = number_check_text.replace(query_period, " ")
        if _contains_prompt_injection(text) or re.search(r"https?://|\]\(|<[^>]+>", text):
            raise ValueError("unsafe generated citation")
        _validate_money_units(text, source)
        if _synthesis_number_tokens(number_check_text) - _synthesis_number_tokens(source):
            raise ValueError("invented number")
        if _synthesis_date_tokens(dated_text) - _synthesis_date_tokens(source):
            raise ValueError("invented time")
        _validate_entities(text, source, cited)
        if any(term in folded_text and term not in folded_source for term in _TEMPORAL_LOOKAHEAD):
            raise ValueError("unsupported current-time claim")
        if any(
            term in folded_text and term not in folded_source
            for term in _UNSUPPORTED_CERTAINTY
        ):
            raise ValueError("unsupported certainty or recommendation")
        if _PRICE_CAUSALITY.search(folded_text):
            raise ValueError("unsupported price causality")
        if role == "conditional_analysis":
            conditional_markers = (
                "neu",
                "co the",
                "phu thuoc",
                "con tuy",
                "chi khi",
                "trong truong hop",
                "may",
                "could",
                "depends",
            )
            if not any(marker in folded_text for marker in conditional_markers):
                raise ValueError("conditional analysis is not marked as conditional")
            if any(
                phrase in folded_text
                for phrase in ("gia se tang", "gia se giam", "se tang gia", "se giam gia")
            ):
                raise ValueError("unsupported directional price prediction")
        else:
            if required_answer_ids.intersection(ids):
                body = dated_text.strip(" .?!,:")
                if len(body.split()) >= 10 and any(
                    body in _fold_synthesis(str(fact["statement"])).strip(" .?!")
                    for fact in cited
                ):
                    raise ValueError("repeated source excerpt")
            answered.update(ids)
            for key in ids:
                direct_text_by_id.setdefault(key, []).append(folded_text)
        covered.update(ids)
    if output_size > MAX_SYNTHESIS_OUTPUT_CHARS or "answer" not in roles:
        raise ValueError("missing direct answer or synthesis exceeds output budget")
    # Focused answer items ask for reported evidence. The focused prompt allows
    # only direct answers, including when the question asks about a reported effect.
    if not required_answer_ids and _requires_impact_analysis(question) and "conditional_analysis" not in roles:
        raise ValueError("impact question requires a conditional analysis paragraph")

    required_docs = {document_id for fact in facts for document_id in _fact_documents(fact)}
    used_docs = {document_id for key in covered for document_id in _fact_documents(by_id[key])}
    mandatory = {str(fact["id"]) for fact in facts if fact.get("mandatory")}
    required_market = {
        str(fact["id"]) for fact in facts if fact.get("kind") == "market_metric"
    }
    if not required_docs.issubset(used_docs):
        raise ValueError("dropped source coverage")
    if not mandatory.issubset(covered):
        raise ValueError("dropped mandatory evidence")
    if not required_answer_ids.issubset(answered):
        raise ValueError("dropped requested evidence from direct answer")
    for key in required_answer_ids:
        fact = by_id[key]
        direct = "\n".join(direct_text_by_id[key])
        if fact.get("requires_ownership_transaction") and not ownership_transaction_named(direct):
            raise ValueError("dropped transaction detail from requested evidence")
        if expected := fact.get("required_target_values"):
            numbers = {match["number"].rstrip(".,") for match in _SIGNED_NUMBER_TOKEN.finditer(direct)}
            if not set(expected).issubset(numbers):
                raise ValueError("dropped number from requested target comparison")
    if not required_market.issubset(covered):
        raise ValueError("dropped market evidence")
    return paragraphs


def _fact_citations(fact: dict, source_ordinals: dict[str, int]) -> list[str]:
    citations = [
        _source_link(item, source_ordinals[item["source_document_id"]])
        for item in fact.get("evidence", [])
        if item.get("source_document_id") in source_ordinals
    ]
    if fact.get("kind") == "market_metric":
        source = _safe_markdown_text(str(fact.get("source") or "SSI"))
        citations.append(f"**{source}, {_date(fact.get('available_at'))}**")
    return list(dict.fromkeys(citations))


def _status_note(fact: dict) -> str | None:
    if fact.get("status") == "disputed":
        return "Nguồn đang có thông tin mâu thuẫn; chưa đủ căn cứ chọn một diễn giải là đúng."
    if fact.get("event_status") == "cancelled":
        return "Trạng thái được ghi nhận trong nguồn: sự kiện bị hủy."
    if fact.get("event_status") == "retracted":
        return "Trạng thái được ghi nhận trong nguồn: thông tin bị rút lại."
    if fact.get("kind") == "hypothesis":
        return "Đây là dự báo hoặc ước tính của nguồn."
    if fact.get("kind") != "market_metric" and fact.get("event_status") in {
        None,
        "unknown",
        "unknown_status",
    }:
        return "Bằng chứng hiện có chưa xác minh trạng thái tiếp theo của thông tin."
    return None


def _render_edit(
    paragraphs: list[dict],
    facts: list[dict],
    baseline: str,
    *,
    question: str = "",
    research_context: dict | None = None,
    focused: bool = False,
) -> str:
    by_id = {str(fact["id"]): fact for fact in facts}
    source_ordinals: dict[str, int] = {}
    for fact in facts:
        for item in fact.get("evidence", []):
            source_ordinals.setdefault(item["source_document_id"], len(source_ordinals) + 1)

    has_news = any(fact.get("evidence") for fact in facts)
    has_conditional_paragraph = any(
        paragraph["role"] == "conditional_analysis" for paragraph in paragraphs
    )
    if focused:
        return "\n\n".join(
            _safe_markdown_text(paragraph["text"].strip()) + " " + " ".join(dict.fromkeys(
                link for key in paragraph["fact_ids"] for link in _fact_citations(by_id[key], source_ordinals)
            ))
            for paragraph in paragraphs
        )
    if question and has_news:
        return _render_research_edit(
            paragraphs, facts, question, research_context, source_ordinals,
        )
    lines: list[str] = []
    intro = baseline.split("\n\n", 1)[0]
    if has_news and intro:
        lines.append(intro)
    lines.append("### Trả lời")
    conditional_started = False
    emitted_unknown_status_note = False
    for paragraph in paragraphs:
        if paragraph["role"] == "conditional_analysis" and not conditional_started:
            lines.extend(["\n### Phân tích có điều kiện"])
            conditional_started = True
        cited = [by_id[key] for key in paragraph["fact_ids"]]
        text = _safe_markdown_text(paragraph["text"].strip())
        citations = list(
            dict.fromkeys(
                citation
                for fact in cited
                for citation in _fact_citations(fact, source_ordinals)
            )
        )
        prefix = "" if paragraph["role"] == "answer" else "**Phân tích có điều kiện:** "
        lines.append(prefix + text + (" " + " ".join(citations) if citations else ""))
        notes = list(dict.fromkeys(note for fact in cited if (note := _status_note(fact))))
        unknown_note = "Bằng chứng hiện có chưa xác minh trạng thái tiếp theo của thông tin."
        if emitted_unknown_status_note:
            notes = [note for note in notes if note != unknown_note]
        elif unknown_note in notes:
            emitted_unknown_status_note = True
        lines.extend(f"- {note}" for note in notes)

    # Retain deterministic evidence limits and coverage notes. The model's
    # conditional analysis replaces generic templates when it supplied one.
    tail_headings = [
        "### Đánh giá bằng chứng",
        "### Giới hạn cần kiểm chứng",
        "### Cách đọc và điều cần theo dõi",
        "### Độ phủ",
    ]
    if not has_conditional_paragraph:
        tail_headings.insert(0, "### Kênh tác động có điều kiện")
    for heading in tail_headings:
        if heading in baseline:
            tail = baseline.split(heading, 1)[1]
            if "\n\n### " in tail:
                tail = tail.split("\n\n### ", 1)[0]
            lines.append(heading + tail)
    price_caution = (
        "Các tin riêng lẻ chưa chứng minh nguyên nhân biến động giá hay khuyến nghị mua/bán."
    )
    if has_news and price_caution not in baseline:
        lines.append(price_caution)
    return "\n\n".join(lines)


def _render_research_edit(
    paragraphs: list[dict], facts: list[dict], question: str,
    context: dict | None, source_ordinals: dict[str, int],
) -> str:
    """Keep the model's grounded prose without appending the old report template."""
    mode = _research_mode(question, context)
    by_id = {str(fact["id"]): fact for fact in facts}
    lines = [_brief_intro([fact for fact in facts if fact.get("evidence")])]
    notices = _research_notices(question, facts, context)
    if mode == "evolution":
        lines.extend(notices)
        lines.append("### Diễn biến từ nguồn đã lưu")
        lines.append(
            "Mốc theo ngày đăng nguồn. Thông tin lịch sử và nguồn đăng sau được giữ riêng; "
            "không tự suy ra tình trạng hiện tại."
        )
        paragraphs = sorted(
            paragraphs,
            key=lambda paragraph: (
                paragraph["role"] != "answer",
                min((_fact_publication(by_id[key]) for key in paragraph["fact_ids"]), default=""),
            ),
        )
    else:
        lines.append("### Dữ kiện và ý nghĩa" if mode == "impact" else "### Tin đáng chú ý")
    conditional_started = False
    emitted_status: set[str] = set()
    for paragraph in paragraphs:
        cited = [by_id[key] for key in paragraph["fact_ids"]]
        if paragraph["role"] == "conditional_analysis" and not conditional_started:
            lines.append("### Phân tích có điều kiện")
            conditional_started = True
        text = _safe_markdown_text(paragraph["text"].strip())
        prefix = (
            "**Phân tích có điều kiện:** " if paragraph["role"] == "conditional_analysis" else ""
        )
        if mode == "evolution" and paragraph["role"] == "answer":
            dates = sorted({_fact_publication(fact) for fact in cited if _fact_publication(fact)})
            if dates:
                prefix = f"**{_date(dates[0])}"
                if len(dates) > 1:
                    prefix += f" → {_date(dates[-1])}"
                prefix += ":** "
        citations = list(dict.fromkeys(
            citation for fact in cited for citation in _fact_citations(fact, source_ordinals)
        ))
        lines.append(prefix + text + (" " + " ".join(citations) if citations else ""))
        for fact in cited:
            note = _status_note(fact)
            if note and note not in emitted_status:
                emitted_status.add(note)
                # Source-attribution unknowns can be explained once at the end;
                # cancellation, dispute and estimates stay next to the claim.
                if fact.get("status") == "disputed" or fact.get("event_status") in {
                    "cancelled", "retracted",
                } or fact.get("kind") == "hypothesis":
                    lines.append(note)
    if mode != "evolution":
        lines.extend(notices)
    if mode == "impact" or news_research_intent(question).include_impact:
        analysis = _conditional_analysis(question, facts)
        if analysis:
            lines.append("### Điều cần theo dõi")
            lines.extend(f"- {note}" for note in analysis)
        elif not conditional_started:
            lines.append(
                "Chưa đủ căn cứ phân tích tác động cụ thể; cần dữ liệu thực hiện và kết quả "
                "theo kỳ, không suy từ một bản tin ra mức biến động giá."
            )
    limits = _assessment_notes(facts)
    if limits:
        lines.append("**Cần đối chiếu thêm:** " + " ".join(limits))
    lines.append(
        "**Đánh giá bằng chứng:** Nguồn đưa tin được phân biệt với suy luận; "
        "nhiều bài không tự chứng minh xác nhận độc lập."
    )
    return "\n\n".join(lines)


def _validate_semantic_review(value: object, paragraph_count: int) -> None:
    if not isinstance(value, dict) or set(value) != {"supported", "unsupported_indices"}:
        raise ValueError("invalid semantic review structure")
    unsupported = value.get("unsupported_indices")
    if (
        value.get("supported") is not True
        or not isinstance(unsupported, list)
        or unsupported
        or any(
            not isinstance(index, int) or index < 0 or index >= paragraph_count
            for index in unsupported
        )
    ):
        raise ValueError("semantic support review rejected synthesis")


async def synthesize_news_result(
    question: str,
    result: dict,
    gateway,
    *,
    user_id: str,
    cache_root: Path | None = None,
    market_answer: str | None = None,
    interpretation_context: dict | None = None,
    allow_model: bool = True,
    deadline: float | None = None,
) -> dict:
    report_progress(
        "synthesis",
        "running",
        "Agent tổng hợp đang kết nối các bằng chứng",
        "Nhóm diễn biến, đối chiếu nguồn và giữ các giới hạn đã kiểm tra.",
    )
    research_context = result.get("_news_research")
    research_context = research_context if isinstance(research_context, dict) else {}
    interpretation_context = {**(interpretation_context or {}), "news_research": research_context}
    coverage = result.get("_news_answer_coverage")
    facts = evidence_facts(result, market_answer)
    baseline = compose_rules(result, facts, market_answer, question)
    required_answer_ids: frozenset[str] = frozenset()
    missing_items: list[str] = []
    if coverage and market_answer is None:
        # Canonical claim IDs belong to this result; don't put them in the
        # reusable synthesis input or its cross-turn cache key.
        cited_claims = (claim for claim in result["claims"] if claim.get("evidence"))
        focused_facts = [
            {**fact, "claim_id": claim["id"], "requested_detail": claim["id"] in set(
                result.get("_news_requested_detail_claim_ids") or (),
            )}
            for fact, claim in zip(
                (fact for fact in facts if fact.get("evidence")), cited_claims, strict=True,
            )
        ]
        focused_answer, cited_ids, missing_items = _requested_news_answer(coverage, focused_facts, question)
        if cited_ids:
            # The user and the channel renderers should see the same evidence
            # used in the focused answer. Other validated excerpts remain part
            # of retrieval diagnostics rather than a second unsolicited answer.
            result["claims"] = [claim for claim in result["claims"] if claim["id"] in cited_ids]
            result["_news_answer_coverage"] = {
                target: [claim_id for claim_id in claim_ids if claim_id in cited_ids]
                for target, claim_ids in coverage.items()
            }
            if detail_ids := result.get("_news_requested_detail_claim_ids"):
                result["_news_requested_detail_claim_ids"] = [
                    claim_id for claim_id in detail_ids if claim_id in cited_ids
                ]
        if not any(coverage.values()) and not facts:
            focused_answer = f"{focused_answer}\n\n{baseline}"
        baseline = focused_answer
        resolved = result["_news_answer_coverage"]
        supported_items = sum(bool(ids) for ids in resolved.values())
        status = result.get("status")
        can_edit = (status == "success" and supported_items == len(resolved)) or (
            status == "partial" and supported_items >= 2
        )
        wants_exact_quote = _QUOTATION_REQUEST.search(_fold_synthesis(question)) or (
            result.get("_news_requested_detail_claim_ids")
            and not any(key.startswith("project_") for key in resolved)
        )
        if cited_ids and can_edit and not wants_exact_quote:
            facts = _localized_publication_facts(evidence_facts(result), mandatory=True)
            required_answer_ids = frozenset(fact["id"] for fact in facts)
            ids_by_claim = {claim["id"]: fact["id"] for claim, fact in zip(result["claims"], facts, strict=True)}
            for claim, fact in zip(result["claims"], facts, strict=True):
                if claim["id"] in resolved.get("ownership_condition", ()):
                    fact["requires_ownership_transaction"] = True
                if claim["id"] in resolved.get("profit_target_change", ()):
                    fact["required_target_values"] = profit_target_values(fact["statement"])
            interpretation_context["requested_answer_items"] = [
                {"item": TARGET_LABELS[target], "fact_ids": [ids_by_claim[key] for key in claim_ids]}
                for target, claim_ids in resolved.items() if claim_ids
            ]
        else:
            allow_model = False
    result["answer"] = baseline
    warnings = [str(item) for item in result.get("warnings", []) if item not in _STAGES]
    if not facts:
        result["warnings"] = [*warnings, "news_final_synthesis_rules"]
        report_progress(
            "synthesis",
            "completed",
            "Chưa có claim để tổng hợp",
            "Giữ nguyên câu trả lời hiện có vì không có claim tin tức hoặc SSI.",
        )
        return _final_source_status(result, question=question)
    if "news_semantic_model_unavailable_using_bm25" in warnings:
        # Do not spend another provider call when the ranking step was interrupted.
        allow_model = False
    if not allow_model or gateway is None or not gateway.enabled():
        result["warnings"] = [*warnings, "news_final_synthesis_rules"]
        report_progress(
            "synthesis",
            "completed",
            "Đã tổng hợp theo quy tắc",
            "Câu trả lời dùng bằng chứng đã kiểm tra trong lượt này.",
        )
        return _final_source_status(result, question=question)
    if not required_answer_ids:
        facts = _localized_publication_facts(facts)
    payload = {
        "version": PROMPT_VERSION,
        "question": question,
        "facts": facts,
        "baseline": baseline,
        "market_answer": market_answer,
        "interpretation_context": interpretation_context or {},
        "warnings": warnings,
    }
    serialized_payload = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    model_input_chars = news_synthesis_request_chars(
        question,
        facts,
        market_answer=market_answer,
        interpretation_context=interpretation_context,
    )
    if (
        len(facts) > MAX_SYNTHESIS_FACTS
        or model_input_chars > MAX_SYNTHESIS_INPUT_CHARS
    ):
        result["warnings"] = [*warnings, "news_final_synthesis_rules", "news_synthesis_budget"]
        report_progress(
            "synthesis",
            "warning",
            "Đã tổng hợp theo quy tắc",
            "Khối bằng chứng vượt giới hạn của bước tổng hợp LLM.",
        )
        return _final_source_status(result, question=question)
    key = sha256(serialized_payload.encode()).hexdigest()
    path = cache_root / f"{key}.json" if cache_root else None
    try:
        cached = json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None
        paragraphs = (
            _validate_edit(cached, facts, question=question, market_answer=market_answer,
                           required_answer_ids=required_answer_ids, has_missing_items=bool(missing_items))
            if cached
            else None
        )
    except (OSError, ValueError, TypeError):
        paragraphs = None
    cache_hit = paragraphs is not None

    def model_timeout() -> float:
        if deadline is None:
            return SYNTHESIS_CALL_TIMEOUT_SECONDS
        return min(SYNTHESIS_CALL_TIMEOUT_SECONDS, max(0, deadline - monotonic() - 0.25))

    try:
        if paragraphs is None:
            edited = await asyncio.wait_for(
                gateway.synthesize_news(
                    question,
                    facts,
                    user_id=user_id,
                    market_answer=market_answer,
                    interpretation_context=interpretation_context,
                ),
                timeout=model_timeout(),
            )
            paragraphs = _validate_edit(
                edited, facts, question=question, market_answer=market_answer,
                required_answer_ids=required_answer_ids, has_missing_items=bool(missing_items),
            )
            reviewer = getattr(gateway, "verify_news_synthesis", None)
            if not callable(reviewer):
                raise GeminiUnavailable("Semantic reviewer is unavailable")
            review = await asyncio.wait_for(
                reviewer(
                    question,
                    paragraphs,
                    facts,
                    user_id=user_id,
                    market_answer=market_answer,
                    interpretation_context=interpretation_context,
                ),
                timeout=model_timeout(),
            )
            _validate_semantic_review(review, len(paragraphs))
            if path:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
                    temporary.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
                    temporary.replace(path)
                except OSError:
                    warnings.append("news_synthesis_cache_unavailable")
        result["answer"] = _render_edit(
            paragraphs, facts, baseline, question=question, research_context=research_context,
            focused=bool(required_answer_ids),
        )
        if missing_items:
            result["answer"] += "\n\n" + "\n".join(missing_items)
        warnings.append("news_final_synthesis_llm")
        if cache_hit:
            warnings.append("news_synthesis_cache_hit")
    except (TimeoutError, GeminiRateLimitError, GeminiUnavailable):
        warnings.extend(["news_final_synthesis_rules", "news_final_synthesis_unavailable"])
    except ValueError as exc:
        warnings.extend(
            ["news_final_synthesis_rules", "news_final_synthesis_rejected", _rejection_warning(exc)]
        )
    except (TypeError, KeyError):
        warnings.extend(
            [
                "news_final_synthesis_rules",
                "news_final_synthesis_rejected",
                "news_synthesis_rejected_format",
            ]
        )
    result["warnings"] = list(dict.fromkeys(warnings))
    mode = "Đã tái sử dụng bản tổng hợp hợp lệ" if cache_hit else "Đã hoàn tất tổng hợp"
    fallback = "news_final_synthesis_rules" in result["warnings"]
    report_progress(
        "synthesis",
        "warning" if fallback else "completed",
        mode,
        "Dùng tổng hợp dự phòng theo quy tắc."
        if fallback
        else "Câu trả lời được đối chiếu với các bằng chứng đã chọn.",
    )
    return _final_source_status(result, question=question)
