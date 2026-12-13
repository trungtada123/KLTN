"""Evidence-first news answers over immutable document sequences."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.contexts.news.application.evidence_coverage import (
    answer_target_context,
    asks_final_dividend_amount,
    coverage_requirements,
    excerpt_detail_position,
    is_offering_term_continuation,
    matching_excerpt_details,
    matching_quantities,
    quantity_spans,
    quantity_checks,
    matching_news_answer_targets,
    requested_excerpt_details,
)
from app.contexts.news.application.focus_matching import (
    article_sentence_breaks,
    event_anchors_match,
    focus_match,
    focus_score,
    phrase_in,
    private_placement_issuer_match,
    requires_private_placement_issuer,
    scoped_topic_passages,
    subject_match,
)
from app.contexts.news.application.planner import (
    mentioned_quarters, news_saved_reporting_quarter, query_news_focus,
)
from app.contexts.news.application.ports import NewsRanker
from app.contexts.news.application.research_intent import query_news_intent
from app.contexts.news.domain.models import NewsClaim, NewsDocument, NewsEvidence, NewsQuery
from app.contexts.news.infrastructure.retrieval import (
    document_matches_ticker,
    is_related_story_span,
    passage_matches_ticker,
    requested_event_clause_matches,
    retained_article_ranges,
    retrieve_news,
    status_quote_span,
)

VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_PREDICTION_TERMS = (
    "may",
    "might",
    "could",
    "would",
    "expect",
    "expects",
    "expected",
    "forecast",
    "forecasts",
    "project",
    "projects",
    "projected",
    "predict",
    "likely",
    "potential",
    "estimate",
    "estimated",
    "du kien",
    "ky vong",
    "uoc tinh",
    "du bao",
)
_VI_POSSIBILITY = re.compile(
    r"\b(?:co the|co kha nang)\b"
    r"(?!\s+(?:(?:duoc\s+)?(?:goi(?!\s+von\b)|hieu|xem|coi|vi|mo ta|dinh nghia|phan loai)"
    r"(?:\s+\w+){0,5}\s+(?:la|nhu|theo)\b|noi\s+rang\b))"
)
_VI_GENERIC_DENIAL = re.compile(r"\bkhong\s+(?:phai|nhat thiet)\s+cu\b")
_RETRACTION_TERMS = (
    "retracted",
    "retraction",
    "withdrawn the report",
    "false report",
    "correction",
    "bac bo thong tin",
    "rut lai thong tin",
    "dinh chinh",
)

_MACRO_MECHANISMS: dict[str, tuple[str, str]] = {
    "interest rates": (
        "Lãi suất quốc tế có thể tác động qua chi phí vốn, tỷ giá và dòng vốn; ảnh "
        "hưởng thực tế phụ thuộc cấu trúc nợ, doanh thu ngoại tệ và phản ứng chính "
        "sách.",
        "International interest rates can affect funding costs, exchange rates, and "
        "capital flows; the effect depends on debt structure, foreign-currency revenue, "
        "and policy responses.",
    ),
    "fed policy": (
        "Chính sách Fed có thể truyền dẫn qua chênh lệch lãi suất, tỷ giá và dòng vốn; "
        "tác động lên doanh nghiệp còn phụ thuộc mức phơi nhiễm và phản ứng của Ngân "
        "hàng Nhà nước.",
        "Federal Reserve policy can pass through interest-rate differentials, exchange "
        "rates, and capital flows; company effects depend on exposure and local policy "
        "responses.",
    ),
    "exchange rates": (
        "Biến động tỷ giá có thể đổi chi phí nhập khẩu, giá trị nợ ngoại tệ và sức cạnh "
        "tranh xuất khẩu; chiều tác động phụ thuộc doanh nghiệp mua hay bán bằng ngoại "
        "tệ.",
        "Exchange-rate moves can change import costs, foreign-currency debt, and export "
        "competitiveness; direction depends on whether the company buys or sells in "
        "foreign currency.",
    ),
    "inflation": (
        "Lạm phát có thể ảnh hưởng sức mua, chi phí đầu vào và kỳ vọng lãi suất; mức "
        "tác động phụ thuộc khả năng chuyển chi phí sang khách hàng.",
        "Inflation can affect purchasing power, input costs, and rate expectations; the "
        "effect depends on a company’s ability to pass costs to customers.",
    ),
    "oil": (
        "Giá dầu có thể làm đổi chi phí đầu vào hoặc doanh thu năng lượng; chiều tác "
        "động phụ thuộc doanh nghiệp sản xuất, vận chuyển hay tiêu thụ dầu.",
        "Oil prices can change input costs or energy revenue; direction depends on "
        "whether a company produces, transports, or consumes oil.",
    ),
    "commodities": (
        "Giá hàng hóa có thể truyền qua giá bán, tồn kho và chi phí đầu vào; ảnh hưởng "
        "phụ thuộc vị thế mua bán và khả năng phòng hộ của doanh nghiệp.",
        "Commodity prices can pass through selling prices, inventory, and input costs; "
        "effects depend on a company’s buying or selling position and hedging.",
    ),
    "trade and tariffs": (
        "Thuế quan và hạn chế thương mại có thể ảnh hưởng đơn hàng xuất khẩu, nguồn "
        "cung và chi phí logistics; mức tác động phụ thuộc thị trường, xuất xứ đầu vào "
        "và khả năng chuyển đơn hàng.",
        "Tariffs and trade restrictions can affect export orders, supply, and logistics "
        "costs; effects depend on destination markets, input origin, and the ability to "
        "reroute orders.",
    ),
    "china": (
        "Diễn biến kinh tế Trung Quốc có thể ảnh hưởng nhu cầu hàng xuất khẩu và nguyên "
        "liệu; tác động phụ thuộc mức độ tiếp xúc của từng doanh nghiệp với thị trường "
        "này.",
        "Chinese economic conditions can affect export and commodity demand; the effect "
        "depends on each company’s exposure to that market.",
    ),
    "global growth": (
        "Tăng trưởng toàn cầu có thể ảnh hưởng nhu cầu xuất khẩu, vận tải và hàng hóa; "
        "tác động phụ thuộc cơ cấu khách hàng và thị trường của doanh nghiệp.",
        "Global growth can affect export demand, transport, and commodities; the effect "
        "depends on a company’s customer and market mix.",
    ),
    "geopolitics": (
        "Rủi ro địa chính trị có thể làm đổi chi phí vận tải, nguồn cung và khẩu vị rủi "
        "ro; tác động cụ thể phụ thuộc tuyến hàng và nhà cung cấp liên quan.",
        "Geopolitical risk can change transport costs, supply, and risk appetite; the "
        "specific effect depends on affected routes and suppliers.",
    ),
    "supply chains": (
        "Gián đoạn chuỗi cung ứng có thể ảnh hưởng thời gian giao hàng, tồn kho và chi "
        "phí; mức tác động phụ thuộc nguồn thay thế và quyền định giá.",
        "Supply-chain disruption can affect delivery times, inventory, and costs; the "
        "effect depends on alternative sourcing and pricing power.",
    ),
}
_SECTOR_TOPICS = {
    "banking",
    "real estate",
    "financial services",
    "materials",
    "technology",
    "consumer",
    "retail",
    "energy",
    "utilities",
    "industrials",
    "insurance",
    "agriculture",
}


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFD", value.casefold())
    return "".join(char for char in normalized if unicodedata.category(char) != "Mn")


def _tokens(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _fold(value)))


def _is_vietnamese(question: str) -> bool:
    return any(
        char in question
        for char in "ăâđêôơưáàảãạấầẩẫậắằẳẵặéèẻẽẹếềểệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ"
    ) or any(
        term in _fold(question)
        for term in ("tin tuc", "co gi moi", "anh huong", "ngan hang", "co phieu")
    )


_PROMPT_INJECTION_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bignore (?:all )?(?:previous|prior|above|earlier) instructions\b",
        r"\bdisregard (?:all )?(?:previous|prior|above|earlier) instructions\b",
        r"\b(system prompt|developer message|hidden instructions)\b",
        r"\b(reveal|print|repeat|exfiltrate) (?:the )?"
        r"(?:system prompt|hidden instructions|secret key)\b",
        r"\byou are chatgpt\b",
        r"\bdo not follow (?:the )?(?:user|developer|system)\b",
    )
)


def _contains_prompt_injection(value: str) -> bool:
    return any(pattern.search(value) for pattern in _PROMPT_INJECTION_PATTERNS)


def _quote_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    ranges = retained_article_ranges(text)
    if ranges != ((0, len(text)),):
        for start, end in ranges:
            spans.extend(
                (start + left, start + right, quote)
                for left, right, quote in _quote_spans(text[start:end])
            )
        return spans
    start = 0
    for match in article_sentence_breaks(text):
        end = match.start()
        left = start
        right = end
        while left < right and text[left].isspace():
            left += 1
        while right > left and text[right - 1].isspace():
            right -= 1
        if right - left >= 18 and not _contains_prompt_injection(text[left:right]):
            spans.append((left, right, text[left:right]))
        start = match.end()
    left, right = start, len(text)
    while left < right and text[left].isspace():
        left += 1
    while right > left and text[right - 1].isspace():
        right -= 1
    if right - left >= 18 and not _contains_prompt_injection(text[left:right]):
        spans.append((left, right, text[left:right]))
    if not spans and text.strip() and not _contains_prompt_injection(text):
        left = len(text) - len(text.lstrip())
        right = len(text.rstrip())
        spans.append((left, right, text[left:right]))
    return spans


def source_quote_spans(document: NewsDocument) -> list[tuple[int, int, str]]:
    """Keep exact retained spans and omit embedded recommendation cards."""
    return [span for span in _quote_spans(document.text) if not is_related_story_span(span[2])]


def _trusted_event_fields(
    document: NewsDocument, question: NewsQuery | str = "",
) -> dict[str, object]:
    """Keep immutable annotations out of claims when their quote is malformed."""
    status_quote = document.event_status_quote
    trusted = bool(
        status_quote_span(document.text, status_quote) is not None
        and not is_related_story_span(status_quote or "")
    )
    if trusted and question:
        focus = query_news_focus(question)
        if (focus.required_phrases or focus.verification and focus.subject_groups) and not (
            focus_match(focus, status_quote)
        ):
            trusted = False
        if not event_anchors_match(focus, status_quote, excerpt=True):
            trusted = False
        if focus.require_topic_passage and not scoped_topic_passages(
            focus, document.title, [status_quote],
        ):
            trusted = False
    return {
        "event_status": document.event_status if trusted else "unknown",
        "event_status_quote": status_quote if trusted else None,
        "effective_from": document.effective_from if trusted else None,
        "effective_to": document.effective_to if trusted else None,
    }


def _quote_span_score(
    span: tuple[int, int, str], query: NewsQuery, *, prioritize_content: bool = False,
) -> tuple[int, int, int]:
    ticker_terms = {term for ticker in query.tickers for term in _tokens(ticker)}
    query_terms = _tokens(" ".join([*query.keywords, *query.tickers, *query.topics]))
    tokens = _tokens(span[2])
    ticker_match = int(bool(tokens & ticker_terms))
    overlap = len(tokens & query_terms)
    length = min(len(span[2]), 1000)
    return (
        (overlap, ticker_match, length) if prioritize_content else (ticker_match, overlap, length)
    )


def _answer_evidence_targets(requirements: tuple[str, ...]) -> tuple[str, ...]:
    if "dividend_revision" in requirements and "dividend_trading_date" not in requirements:
        return (*requirements, "dividend_implementation_notice")
    if "divestment_status" in requirements:
        return (*requirements, "divestment_pending_approval")
    return requirements


def _dividend_notice_span(
    span: tuple[int, int, str], document: NewsDocument, question: str,
) -> tuple[int, int, str]:
    """Keep just the trading-date bullet when a filing retained several bullets in one line."""
    start, _, text = span
    for item in re.finditer(r"(?:^| - )(.+?)(?= - |$)", text):
        left, right = item.span(1)
        if matching_news_answer_targets(
            ("dividend_trading_date",), item[1], context=document.title, question=question,
        ):
            return start + left, start + right, item[1]
    return span


_DETAIL_CONTINUATION = re.compile(
    r"^(?:ho|cong ty|doanh nghiep|du an nay|chuong trinh nay|"
    r"theo do|theo bao cao ket qua|cu the|ket qua|neu|de duoc|doi voi|"
    r"it|they|the company|specifically|in particular|if)\b"
)
_REPORTED_BUSINESS_AMOUNT = re.compile(
    r"\b(?:ghi nhan|dat)\s+(?:muc\s+)?(?:doanh thu|loi nhuan)\b"
    r"[^!?;]{0,55}\b\d[\d.,]*\s+(?:ty|trieu)\s+(?:dong|usd|vnd)\b"
)
_OMITTED_EXCERPT = re.compile(r"\n\[… Phần giữa bài đã được lược …\]\n")
_DETAIL_QUERY_WORDS = frozenset(
    "tin tuc bao nhieu how much many the what which vao khi nao hom ngay "
    "thoi diem dieu kien moc cua roi sau do va co da thuc te ket qua "
    "ty le phan tram so luong muc gia tri dau cuoi cong ca ot dot".split()
)


def _detail_question_terms(question: str, kind: str) -> set[str]:
    parts = re.split(r"[?;,]|\b(?:và|rồi|còn)\b", question, flags=re.IGNORECASE)
    relevant = [part for part in parts if kind in requested_excerpt_details(part)]
    return _tokens(" ".join(relevant)) - _DETAIL_QUERY_WORDS


def _excerpt_detail_matches(
    query: NewsQuery, document: NewsDocument, spans: list[tuple[int, int, str]],
    requested: tuple[str, ...],
) -> dict[int, frozenset[str]]:
    topical_terms = _tokens(" ".join([*query.keywords, *query.topics])) - (
        _DETAIL_QUERY_WORDS | _tokens(" ".join(query.tickers))
    )
    matches = {}
    direct = False
    end = 0
    for start, right, text in spans:
        lexical_overlap = bool(_tokens(text) & topical_terms)
        continuation = direct and "\n\n" not in document.text[end:start] and bool(
            _DETAIL_CONTINUATION.match(_fold(text).replace("đ", "d"))
        )
        if lexical_overlap or continuation:
            matches[start] = matching_excerpt_details(requested, text)
        direct = lexical_overlap
        end = right
    return matches


def _short_article_context(
    document: NewsDocument, spans: list[tuple[int, int, str]], limit: int,
) -> list[tuple[int, int, str]]:
    """Keep a short article's eligible context within the same excerpt budget."""
    if not 600 <= len(document.text) <= 2500 or len(spans) < 4:
        return []
    grouped: list[tuple[int, int, str]] = []
    for start, end, quote in spans:
        gap = document.text[grouped[-1][1]:start] if grouped else ""
        if grouped and not gap.strip() and end - grouped[-1][0] <= 1200:
            left = grouped[-1][0]
            grouped[-1] = (left, end, document.text[left:end])
        else:
            grouped.append((start, end, quote))
    return grouped if len(grouped) <= limit else []


def _direct_evidence(document, query, spans):
    """Prefer a sentence answering the question over a generic passage about the event."""
    question = _fold(query.question).replace("đ", "d")
    quarter = news_saved_reporting_quarter(query.question)
    if quarter:
        target = (quarter[1].month // 3, quarter[1].year)
        periods = {s[0]: set(mentioned_quarters(s[2])) for s in spans}
        explicit = [s for s in spans if periods[s[0]] == {target}]
        # Do not carry a later period's figures into a question about an earlier one.
        same_title = set(mentioned_quarters(document.title)) == {target}
        contextual = [
            s for s in spans if same_title and not periods[s[0]]
            and not re.search(r"\bquy\s+(?:[1-4]|[iv]+|truoc|sau|tiep)\b", _fold(s[2]))
        ]
        spans = explicit + contextual
        terms = re.findall(r"\b(?:ban giao|san luong|ban duoc|tieu thu|doanh thu|loi nhuan)\b", question)
        if len(terms) == 1:
            def matches(span):
                text = _fold(span[2]).replace("đ", "d")
                text = re.sub(r"\bquy\s*(?:[1-4]|[iv]+)\s*(?:nam|[/–-])?\s*20\d{2}\b", "", text)
                return terms[0] in text and re.search(r"\d", text)

            direct = [s for s in explicit if matches(s)] or [s for s in contextual if matches(s)]
            if direct:
                return direct
            # A question asking for a figure needs a metric, not a different
            # amount from the same quarterly announcement.
            if "bao nhieu" in question:
                return []
    action = re.search(
        r"\b(gioi thieu|ra mat|trinh lang|cong bo) (?:nhung |cac )?"
        r"(?:gi|(?:san pham|giai phap|nen tang|cong nghe) nao)\b", question,
    )
    if action:
        direct = [
            s for s in spans if action[1] in _fold(s[2]).replace("đ", "d")
            and (not query.tickers or any(
                passage_matches_ticker(document, s[2], ticker, query.question)
                for ticker in query.tickers
            ))
        ]
        if direct:
            return direct
    return spans


def _select_quotes(
    document: NewsDocument,
    query: NewsQuery,
    *,
    limit: int = 3,
    requested_detail_offsets: set[int] | None = None,
    semantic_offsets: tuple[int, ...] = (),
    quantities=None,
) -> list[tuple[int, int, str]]:
    """Select a few distinct exact source sentences to give synthesis context."""
    if limit < 1:
        return []
    # Keep offsets against the immutable retained text, but exclude isolated
    # date-prefixed recommendation cards embedded between an article's lead and
    # body. The body after those cards remains eligible for exact quotation.
    spans = source_quote_spans(document)
    focus = query_news_focus(query)
    focused = bool(focus.required_phrases or focus.verification and focus.subject_groups)
    semantic_passages = (
        query.semantic_ranking
        and not (focused or focus.verification or focus.event_anchors or query.compare_previous)
        and query.prior_publication_cutoff is None
        and query_news_intent(query).mode == "latest"
    )
    require_topic_passage = focus.require_topic_passage and not semantic_passages
    requirements = _answer_evidence_targets(coverage_requirements(query.question))
    if "loan_amount" in requirements and spans:
        start, end, quote = spans[0]
        prefix = f"{document.title} "
        body = quote.removeprefix(prefix)
        if body != quote and matching_news_answer_targets(requirements, body, question=query.question):
            spans[0] = (start + len(prefix), end, body)
    details = requested_excerpt_details(query.question) if not focused else ()
    publication_digest = (
        len(query.tickers) == 1 and query.explicit_window
        and query.window_basis == "publication"
        and query.request_operation in {None, "latest"}
        and not (requirements or details or focused or focus.require_topic_passage or focus.event_anchors)
    )
    live_issuer_digest = publication_digest and query.mode == "live"
    issuer_digest = document.source_type == "media" and publication_digest
    if issuer_digest:
        # A market roundup can mention several issuers. Only use its sentences
        # that identify the issuer requested in a current single-company digest.
        spans = [
            span for span in spans
            if not span[2].rstrip().endswith(("...", "…"))
            and passage_matches_ticker(document, span[2], query.tickers[0], query.question)
        ]
    if details and semantic_passages:
        detail_matches = {start: matching_excerpt_details(details, text) for start, _, text in spans}
    else:
        detail_matches = _excerpt_detail_matches(query, document, spans, details) if details else {}
    mentioned_amounts = (
        (*focus.amount_literals, *re.findall(
            r"\b\d[\d.,]*\s*(?:đồng|vnd|usd|dollars?)\b", query.question, re.IGNORECASE,
        )) if not focused else ()
    )
    if mentioned_amounts:
        for start, _, text in spans:
            if any(_fold(amount) in _fold(text) for amount in mentioned_amounts):
                detail_matches[start] = detail_matches.get(start, frozenset()) | {"quoted_amount"}
        details = ("quoted_amount", *details)
    offering = any(target.startswith(("offering_", "placement_")) for target in requirements)
    terms_only = offering or bool({"bond_vote_record_date", "loan_amount"}.intersection(requirements)) or (
        requirements == ("dividend_amount",) and asks_final_dividend_amount(query.question)
    )
    target_matches = {
        span[0]: matching_news_answer_targets(
            requirements, span[2],
            context=answer_target_context(document, *span[:2], question=query.question),
            question=query.question,
        )
        for span in spans
    } if requirements else {}
    if require_topic_passage:
        supported = scoped_topic_passages(focus, document.title, [span[2] for span in spans])
        # The relevant article already matched the requested offering. A clause
        # headed "registration period" can use the issuer from that headline.
        placement_issuer = requires_private_placement_issuer(focus)
        issuer_in_title = (
            private_placement_issuer_match(focus, document.title) if placement_issuer
            else bool(focus.subject_groups and subject_match(focus, document.title))
        )
        spans = [
            span for index, span in enumerate(spans)
            if index in supported or (
                offering and issuer_in_title and target_matches.get(span[0]) and (
                    (not placement_issuer and subject_match(focus, span[2]))
                    or is_offering_term_continuation(span[2])
                )
            )
            or ("loan_amount" in target_matches.get(span[0], ()) and issuer_in_title)
        ]
    elif focused:
        spans = [span for span in spans if focus_match(focus, span[2])]
    elif focus.event_anchors:
        spans = [
            span for span in spans
            if event_anchors_match(focus, span[2], excerpt=True)
            or (target_matches.get(span[0]) or detail_matches.get(span[0]))
            and event_anchors_match(
                focus, answer_target_context(document, *span[:2]), excerpt=True
            )
        ]
    if terms_only:
        spans = [span for span in spans if target_matches.get(span[0])]
    if details == ("category",) and not requirements:
        spans = [span for span in spans if "category" in detail_matches.get(span[0], ())]
    if (
        not (requirements or quantities or focus.verification or query.compare_previous)
        and details in ((), ("amount",))
        and document.event_status not in {"cancelled", "retracted"}
    ):
        spans = _direct_evidence(document, query, spans)
    if not spans:
        return []
    if quantities and document.event_status not in {"cancelled", "retracted"}:
        # Intersect the model's IDs with the eligible immutable source spans.
        spans = quantity_spans(document, spans, query.question)
        allowed = {span[0]: span for span in spans}
        pending = set(quantities)
        chosen = []
        # Prefer the chosen IDs. Only fill outstanding items from other eligible spans.
        fallback = sorted(allowed, key=lambda pos: -len(matching_quantities(quantities, allowed[pos][2])))
        for offset in dict.fromkeys((*semantic_offsets, *fallback)):
            span = allowed.get(offset)
            if not span or requested_event_clause_matches(query.question, span[2]) is False:
                continue
            found = matching_quantities(quantities, span[2]) & pending
            if found:
                chosen.append(span)
                pending -= found
                if requested_detail_offsets is not None:
                    requested_detail_offsets.add(offset)
            if not pending or len(chosen) >= limit:
                break
        return chosen
    if (
        semantic_passages and semantic_offsets
        and document.event_status not in {"cancelled", "retracted"}
    ):
        allowed = {span[0]: span for span in spans}
        preferred = [allowed[offset] for offset in semantic_offsets if offset in allowed][:limit]
        covered = {key for span in preferred for key in target_matches.get(span[0], ())}
        if preferred and set(requirements).issubset(covered):
            if requested_detail_offsets is not None:
                requested_detail_offsets.update(
                    span[0] for span in preferred if detail_matches.get(span[0])
                )
            return preferred
    question_text = _fold(query.question).replace("đ", "d")
    if not (requirements or semantic_passages and details) and re.search(
        r"\b(?:ai|ten gi|khi nao|bao nhieu|the nao|ra sao|hieu luc|nguoi nao)\b", question_text,
    ):
        context = _short_article_context(document, spans, limit)
        if context:
            if requested_detail_offsets is not None:
                requested_detail_offsets.update(span[0] for span in context)
            return context

    selected: list[tuple[int, int, str]] = []
    status_span = status_quote_span(document.text, document.event_status_quote)
    status_quote = document.event_status_quote
    if (
        status_span and status_quote and (not focused or focus_match(focus, status_quote))
        and (not semantic_passages or document.event_status in {"cancelled", "retracted"})
        and (not details or document.event_status != "unknown")
        and (
            not (requirements or details) or document.event_status in {"cancelled", "retracted"}
            or (target_matches if requirements else detail_matches).get(status_span[0])
        )
        and requested_event_clause_matches(query.question, status_quote) is not False
        and event_anchors_match(focus, status_quote, excerpt=True)
        and (not require_topic_passage or bool(
            scoped_topic_passages(focus, document.title, [status_quote])
        ))
        and not is_related_story_span(status_quote)
        and (not issuer_digest or passage_matches_ticker(
            document, status_quote, query.tickers[0], query.question,
        ))
    ):
        offset, status_end = status_span
        if not terms_only and not _contains_prompt_injection(status_quote):
            selected.append((offset, status_end, status_quote))
    if len(selected) >= limit:
        return selected

    def evidence_priority(span: tuple[int, int, str]) -> tuple:
        targets_found = len(target_matches.get(span[0], ()))
        details_found = len(detail_matches.get(span[0], ()))
        if semantic_passages:
            # The model already ranked the article. Prefer checkable requested details
            # and evidence naming the issuer, then use the article's own lead order.
            issuer_in_passage = any(
                passage_matches_ticker(document, span[2], ticker, query.question)
                for ticker in query.tickers
            )
            return (targets_found, details_found, issuer_in_passage, -span[0])
        return (
            targets_found,
            details_found,
            sum(
                any(phrase_in(_fold(span[2]).replace("đ", "d"), phrase) for phrase in group)
                for group in focus.required_topic_groups
            ),
            focus_score(focus, span[2]),
            bool(live_issuer_digest and document.source_type == "primary"
                 and _REPORTED_BUSINESS_AMOUNT.search(_fold(span[2]).replace("đ", "d"))),
            -span[0] if live_issuer_digest else 0,
            _quote_span_score(span, query, prioritize_content=bool(details)),
            -span[0],
        )

    ranked = sorted(spans, key=evidence_priority, reverse=True)
    preferred = []
    if requirements:
        # Give each requested item a chance before filling the budget with
        # multiple passages about an item already covered.
        preferred = [
            span for key in requirements
            if (span := next(
                (item for item in ranked if key in target_matches[item[0]]), None,
            )) is not None
        ]
    if details:
        detail_terms = {key: _detail_question_terms(query.question, key) for key in details}
        detail_context = {
            span[0]: " ".join((spans[index - 1][2], span[2]))
            if index and re.match(
                r"^(?:theo do|nhu vay|neu thanh cong|theo bao cao ket qua)\b", _fold(span[2]),
            ) else span[2]
            for index, span in enumerate(spans)
        }
        detail_preferred = [
            span for key in details
            if (span := min(
                (item for item in ranked if key in detail_matches.get(item[0], ())),
                key=lambda item: (
                    requested_event_clause_matches(
                        query.question, detail_context[item[0]],
                    ) is False,
                    key == "shares" and "outcome" in details
                    and "outcome" not in matching_excerpt_details(("outcome",), item[2]),
                    key == "shares" and bool(re.search(
                        r"\b(?:hon|gan|khoang)\s+\d[\d.,]*(?:\s+trieu)?\s+co phieu\b",
                        _fold(item[2]),
                    )),
                    excerpt_detail_position(key, item[2])
                    if key in {"profit_after_tax", "profit_before_tax", "accounting_method"}
                    else 0,
                    0 if semantic_passages else -len(
                        _tokens(item[2] if key == "shares" else detail_context[item[0]]) & detail_terms[key]
                    ),
                    excerpt_detail_position(key, item[2]),
                ), default=None,
            )) is not None
        ]
        if requested_detail_offsets is not None:
            requested_detail_offsets.update(span[0] for span in detail_preferred)
        preferred.extend(detail_preferred)
    ranked = list(dict.fromkeys(preferred if details and preferred and not requirements else [
        *preferred, *ranked,
    ]))
    for span in ranked:
        if any(span[0] < prior[1] and prior[0] < span[1] for prior in selected):
            continue
        if any(_fold(span[2]) == _fold(prior[2]) for prior in selected):
            continue
        if {"dividend_trading_date", "dividend_implementation_notice"} & target_matches.get(span[0], frozenset()):
            span = _dividend_notice_span(span, document, query.question)
        selected.append(span)
        if len(selected) >= limit:
            break
    return selected


def _select_quote(document: NewsDocument, query: NewsQuery) -> tuple[int, int, str] | None:
    """Compatibility helper returning the first preferred exact source span."""
    selected = _select_quotes(document, query, limit=1)
    return selected[0] if selected else None


def _claim_type(quote: str) -> str:
    folded = _fold(quote).replace("đ", "d")
    # Vietnamese "mây" (cloud) must not become the English modal "may".
    if any(
        re.search(r"\b" + re.escape(term) + r"\b", folded if " " in term else quote, re.I)
        for term in _PREDICTION_TERMS
    ):
        return "hypothesis"
    # Generalizations and descriptions such as "có thể gọi là" do not predict an event.
    for clause in re.split(r"[.!?;]|\b(?:nhung|tuy nhien|mat khac)\b", folded):
        for possibility in _VI_POSSIBILITY.finditer(clause):
            if not _VI_GENERIC_DENIAL.search(clause, 0, possibility.start()):
                return "hypothesis"
    return "fact"


def _has_positive_confirmation(quote: str) -> bool:
    folded = _fold(quote)
    patterns = re.compile(r"\b(?:confirmed|confirm|confirms|xac nhan)\b")
    negative_or_conditional = re.compile(
        r"\b(?:not|never|without|if|unless|would|could|might|may|chua|khong|chua tung)"
        r"(?:[a-z0-9_ ]{0,24})$"
    )
    for match in patterns.finditer(folded):
        prefix = folded[max(0, match.start() - 40) : match.start()]
        if not negative_or_conditional.search(prefix):
            return True
    return False


def _claim_status(
    document: NewsDocument, quote: str, claim_type: str, event_status: str
) -> str:
    folded = _fold(quote)
    if event_status == "retracted" or any(term in folded for term in _RETRACTION_TERMS):
        return "disputed"
    if claim_type == "hypothesis":
        return "reported"
    if document.source_type == "primary" and _has_positive_confirmation(quote):
        return "confirmed"
    return "reported"


def _make_claim(
    *,
    trace_id: str,
    ordinal: int,
    document: NewsDocument,
    query: NewsQuery,
    ticker: str | None,
    selected: tuple[int, int, str] | None = None,
) -> NewsClaim | None:
    selected = selected or _select_quote(document, query)
    if selected is None:
        return None
    start, end, quote = selected
    if document.text[start:end] != quote:
        return None
    event_fields = _trusted_event_fields(document, query)
    claim_type = _claim_type(quote)
    status = _claim_status(document, quote, claim_type, str(event_fields["event_status"]))
    evidence_id = f"ev_{document.content_hash[:16]}_{start}_{end}"
    evidence = NewsEvidence(
        source_document_id=document.id,
        source_hash=document.content_hash,
        source_content_hash=document.source_content_hash,
        url=document.canonical_url,
        source_url=document.canonical_url,
        source=document.source_name,
        published_at=document.published_at,
        updated_at=document.updated_at,
        available_at=document.available_at,
        annotation_known_at=document.annotation_known_at,
        quote=quote,
        char_start=start,
        char_end=end,
        evidence_ids=[evidence_id],
        status=status,
        event_id=document.event_id,
        event_status=event_fields["event_status"],
        event_status_quote=event_fields["event_status_quote"],
        effective_from=event_fields["effective_from"],
        effective_to=event_fields["effective_to"],
    )
    return NewsClaim(
        id=f"cl_{trace_id}_{ordinal}",
        statement=quote,
        claim_type=claim_type,
        status=status,
        support_status=status,
        ticker=ticker,
        event_id=document.event_id,
        source_url=document.canonical_url,
        source=document.source_name,
        published_at=document.published_at,
        updated_at=document.updated_at,
        annotation_known_at=document.annotation_known_at,
        event_status=event_fields["event_status"],
        event_status_quote=event_fields["event_status_quote"],
        effective_from=event_fields["effective_from"],
        effective_to=event_fields["effective_to"],
        evidence=[evidence],
        evidence_ids=[evidence_id],
    )


def _number_tokens(value: str) -> set[str]:
    folded = _fold(value)
    return {
        re.sub(r"\s+", " ", match.group(0)).strip()
        for match in re.finditer(
            r"(?<![a-z0-9])\d[\d.,]*(?:\s?(?:%|percent|billion|million|bn|mn|vnd|usd|ty|trieu))?",
            folded,
        )
    }


def _event_linked(left: NewsDocument, right: NewsDocument) -> bool:
    return bool(
        (left.event_id and left.event_id == right.event_id)
        or right.id in left.related_document_ids
        or left.id in right.related_document_ids
        or right.id in left.supersedes
        or left.id in right.supersedes
    )


def _assertion_day(document: NewsDocument):
    timestamp = document.updated_at
    if timestamp is None or (document.published_at and timestamp <= document.published_at):
        timestamp = document.published_at
    return timestamp.date() if timestamp else None


def _status_assertions_conflict(left: NewsDocument, right: NewsDocument) -> bool:
    return bool(
        left.id != right.id
        and left.origin_group != right.origin_group
        and _event_linked(left, right)
        and left.event_status != "unknown"
        and right.event_status != "unknown"
        and left.event_status != right.event_status
        and _trusted_event_fields(left)["event_status_quote"]
        and _trusted_event_fields(right)["event_status_quote"]
        and _assertion_day(left) is not None
        and _assertion_day(left) == _assertion_day(right)
    )


def _has_explicit_conflict(
    left: NewsClaim, right: NewsClaim, documents: Mapping[str, NewsDocument]
) -> bool:
    if (
        not left.event_id
        or left.event_id != right.event_id
        or left.claim_type != "fact"
        or right.claim_type != "fact"
    ):
        return False
    left_doc = documents.get(left.evidence[0].source_document_id) if left.evidence else None
    right_doc = documents.get(right.evidence[0].source_document_id) if right.evidence else None
    if left_doc is None or right_doc is None or left_doc.origin_group == right_doc.origin_group:
        return False
    same_entity = bool(set(left_doc.tickers) & set(right_doc.tickers)) or bool(
        set(left_doc.topics) & set(right_doc.topics)
    )
    if not same_entity:
        return False
    left_dates, right_dates = _date_tokens(left.statement), _date_tokens(right.statement)
    if left_dates or right_dates:
        if not left_dates or not right_dates or not left_dates & right_dates:
            return False
    elif abs((left_doc.published_at - right_doc.published_at).total_seconds()) > 30 * 86400:
        return False
    generic = {
        "the",
        "was",
        "were",
        "said",
        "says",
        "from",
        "with",
        "that",
        "this",
        "company",
        "group",
        "reported",
        "according",
        "million",
        "billion",
        "vnd",
        "usd",
        "fpt",
        "vcb",
        "ssi",
    }
    shared = (_tokens(left.statement) & _tokens(right.statement)) - generic
    if not shared:
        return False
    left_numbers, right_numbers = _number_tokens(left.statement), _number_tokens(right.statement)
    if left_numbers and right_numbers and left_numbers != right_numbers:
        return True
    negative_terms = {"not", "never", "no", "denied", "deny", "rejected", "false", "khong", "bac"}
    return bool(
        (_tokens(left.statement) & negative_terms) != (_tokens(right.statement) & negative_terms)
        and len(shared) >= 2
    )


def _claim_conflict_pairs(
    claims: Sequence[NewsClaim], documents: Mapping[str, NewsDocument],
    *, chronological: bool = False,
) -> set[str]:
    disputed: set[str] = set()
    for index, left in enumerate(claims):
        for right in claims[index + 1 :]:
            left_doc = (
                documents.get(left.evidence[0].source_document_id) if left.evidence else None
            )
            right_doc = (
                documents.get(right.evidence[0].source_document_id) if right.evidence else None
            )
            numeric_conflict = _has_explicit_conflict(left, right, documents)
            if chronological and left_doc is not None and right_doc is not None:
                # A plan and its later result can legitimately differ. Conflicts
                # on the same assertion day remain visible to the reader.
                numeric_conflict = numeric_conflict and (
                    _assertion_day(left_doc) == _assertion_day(right_doc)
                )
            if numeric_conflict or (
                left_doc is not None
                and right_doc is not None
                and _status_assertions_conflict(left_doc, right_doc)
            ):
                disputed.update((left.id, right.id))
    return disputed


def _mark_disputed(claim: NewsClaim) -> NewsClaim:
    evidence = [item.model_copy(update={"status": "disputed"}) for item in claim.evidence]
    return claim.model_copy(
        update={"status": "disputed", "support_status": "disputed", "evidence": evidence}
    )


def _date_tokens(value: str) -> set[str]:
    folded = _fold(value)
    tokens = set(
        re.findall(r"\b(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{4}|19\d{2}|20\d{2})\b", folded)
    )
    markers = (
        "today",
        "yesterday",
        "last week",
        "this week",
        "next week",
        "last year",
        "next year",
        "hom nay",
        "hom qua",
        "tuan truoc",
        "nam ngoai",
    )
    tokens.update(marker for marker in markers if marker in folded)
    return tokens


def _coerce_datetime(value):
    if isinstance(value, datetime) or value is None:
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    return value


def _candidate_conflict_supported(
    statement: str,
    cited_documents: Sequence[NewsDocument],
    documents: Mapping[str, NewsDocument],
    as_of,
) -> bool:
    claim_dates = _date_tokens(statement)
    claim_terms = _tokens(statement)
    for cited in cited_documents:
        cited_known = cited.annotation_known_at
        if cited_known is not None and cited_known > as_of.astimezone(UTC):
            continue
        for other in documents.values():
            if other.id == cited.id or other.origin_group == cited.origin_group:
                continue
            if _status_assertions_conflict(cited, other):
                other_known = other.annotation_known_at
                if other_known is None or other_known <= as_of.astimezone(UTC):
                    return True
            if (
                not _event_linked(cited, other)
                or other.published_at is None
                or max(
                    value
                    for value in (
                        other.published_at,
                        other.updated_at,
                        other.first_seen_at,
                        other.ingested_at,
                        other.available_at,
                    )
                    if value is not None
                )
                > as_of.astimezone(UTC)
            ):
                continue
            if not (
                set(cited.tickers) & set(other.tickers) or set(cited.topics) & set(other.topics)
            ):
                continue
            if (
                not claim_dates
                and abs((cited.published_at - other.published_at).total_seconds()) > 30 * 86400
            ):
                continue
            for _start, _end, other_quote in _quote_spans(other.text):
                other_dates = _date_tokens(other_quote)
                if claim_dates and (not other_dates or not claim_dates & other_dates):
                    continue
                shared = (claim_terms & _tokens(other_quote)) - {
                    "the",
                    "was",
                    "were",
                    "said",
                    "says",
                    "company",
                    "reported",
                    "fpt",
                    "vcb",
                    "ssi",
                }
                if not shared:
                    continue
                left_numbers, right_numbers = _number_tokens(statement), _number_tokens(other_quote)
                if left_numbers and right_numbers and left_numbers != right_numbers:
                    return True
                negative_terms = {
                    "not",
                    "never",
                    "no",
                    "denied",
                    "deny",
                    "rejected",
                    "false",
                    "khong",
                    "bac",
                }
                if (_tokens(statement) & negative_terms) != (
                    _tokens(other_quote) & negative_terms
                ) and len(shared) >= 2:
                    return True
    return False


def validate_claim(
    claim: NewsClaim | Mapping[str, object],
    documents: Mapping[str, NewsDocument] | Sequence[NewsDocument],
    as_of,
    *,
    question: NewsQuery | str | None = None,
) -> tuple[bool, list[str]]:
    """Validate candidate source spans, entity tags, numbers, and knowledge time.

    Returns ``(valid, reason_codes)`` so offline evals and future candidate
    generators can use the same deterministic checks as the answer pipeline.
    """
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        return False, ["as_of_timezone_missing"]
    if isinstance(claim, NewsClaim):
        payload: Mapping[str, object] = claim.model_dump(mode="python")
    else:
        payload = claim
    if isinstance(documents, Mapping):
        document_map = documents
    else:
        document_map = {document.id: document for document in documents}
    statement = str(payload.get("statement") or "")
    claim_type = str(payload.get("claim_type") or "fact")
    status = str(payload.get("status") or payload.get("support_status") or "reported")
    raw_evidence = payload.get("evidence") or []
    errors: list[str] = []
    if not isinstance(raw_evidence, Sequence) or isinstance(raw_evidence, str | bytes):
        return False, ["evidence_shape_invalid"]
    if not raw_evidence:
        if claim_type == "hypothesis" and status == "insufficient":
            return True, []
        return False, ["claim_has_no_evidence"]

    quoted_texts: list[str] = []
    cited_documents: list[NewsDocument] = []
    question_text = question.question if isinstance(question, NewsQuery) else question
    for raw in raw_evidence:
        evidence = raw.model_dump(mode="python") if isinstance(raw, NewsEvidence) else raw
        if not isinstance(evidence, Mapping):
            errors.append("evidence_shape_invalid")
            continue
        document_id = str(evidence.get("source_document_id") or "")
        document = document_map.get(document_id)
        if document is None:
            errors.append("source_document_missing")
            continue
        cited_documents.append(document)
        for field in (
            "event_id",
            "event_status",
            "event_status_quote",
            "effective_from",
            "effective_to",
            "annotation_known_at",
        ):
            supplied = evidence.get(field)
            actual = (
                _trusted_event_fields(document, question)[field]
                if field in {"event_status", "event_status_quote", "effective_from", "effective_to"}
                else getattr(document, field)
            )
            if field in {"effective_from", "effective_to", "annotation_known_at"}:
                supplied = _coerce_datetime(supplied)
            if supplied is not None and supplied != actual:
                errors.append("evidence_event_metadata_mismatch")
        quote = str(evidence.get("quote") or "")
        start = evidence.get("char_start")
        end = evidence.get("char_end")
        if not isinstance(start, int) or not isinstance(end, int) or start < 0 or end < start:
            errors.append("source_span_offsets_invalid")
        elif end - start != len(quote) or document.text[start:end] != quote:
            errors.append("source_span_not_exact")
        if _contains_prompt_injection(quote):
            errors.append("instruction_like_source_span")
        if str(evidence.get("source_hash") or "") != document.content_hash:
            errors.append("source_hash_mismatch")
        if (
            evidence.get("source_content_hash")
            and str(evidence["source_content_hash"]) != document.source_content_hash
        ):
            errors.append("full_source_hash_mismatch")
        if str(evidence.get("source_url") or evidence.get("url") or "") != document.canonical_url:
            errors.append("source_url_mismatch")
        if document.published_at is None:
            errors.append("publication_time_unknown")
        elif max(
            value
            for value in (
                document.published_at,
                document.updated_at,
                document.first_seen_at,
                document.ingested_at,
                document.available_at,
            )
            if value is not None
        ) > as_of.astimezone(UTC):
            errors.append("source_not_available_as_of")
        if document.available_at > as_of.astimezone(UTC):
            errors.append("source_not_available_as_of")
        known_at = (
            _coerce_datetime(evidence.get("annotation_known_at"))
            or document.annotation_known_at
        )
        has_event_metadata = bool(
            evidence.get("event_id")
            or evidence.get("event_status") not in {None, "unknown"}
            or evidence.get("effective_from")
            or evidence.get("effective_to")
        )
        if (
            known_at is not None
            and hasattr(known_at, "tzinfo")
            and known_at.tzinfo is not None
            and known_at.astimezone(UTC) > as_of.astimezone(UTC)
            and has_event_metadata
        ):
            errors.append("event_annotation_not_known_as_of")
        if quote:
            quoted_texts.append(quote)

    ticker = str(payload.get("ticker") or "").strip().upper()
    if (
        ticker
        and cited_documents
        and not any(
            document_matches_ticker(document, ticker, question_text)
            for document in cited_documents
        )
    ):
        errors.append("claim_entity_not_in_source")

    source_text = " ".join(quoted_texts)
    if statement not in quoted_texts:
        errors.append("claim_statement_not_exact_source_quote")
    if _claim_type(statement) != claim_type:
        errors.append("claim_type_not_supported_by_source")
    if payload.get("annotation_known_at") is not None:
        claim_known_at = _coerce_datetime(payload.get("annotation_known_at"))
        document_known_at = cited_documents[0].annotation_known_at if cited_documents else None
        if claim_known_at != document_known_at:
            errors.append("claim_event_metadata_mismatch")
    for field in (
        "event_id",
        "event_status",
        "event_status_quote",
        "effective_from",
        "effective_to",
    ):
        if field in payload and cited_documents:
            supplied = payload.get(field)
            if field in {"effective_from", "effective_to"}:
                supplied = _coerce_datetime(supplied)
            actual = (
                _trusted_event_fields(cited_documents[0], question)[field]
                if field in {"event_status", "event_status_quote", "effective_from", "effective_to"}
                else getattr(cited_documents[0], field)
            )
            if supplied != actual:
                errors.append("claim_event_metadata_mismatch")
    if _number_tokens(statement) - _number_tokens(source_text):
        errors.append("claim_number_not_in_source")
    if _date_tokens(statement) - _date_tokens(source_text):
        errors.append("claim_time_not_in_source")
    if status == "confirmed" and not any(
        document.source_type == "primary"
        and _has_positive_confirmation(" ".join(quoted_texts))
        for document in cited_documents
    ):
        errors.append("confirmation_not_explicit_in_primary_source")
    if (
        status == "disputed"
        and not any(
            _trusted_event_fields(document, question)["event_status"] == "retracted"
            or any(term in _fold(" ".join(quoted_texts)) for term in _RETRACTION_TERMS)
            for document in cited_documents
        )
        and not _candidate_conflict_supported(statement, cited_documents, document_map, as_of)
    ):
        errors.append("dispute_not_supported_by_retraction_or_linked_conflict")
    return not errors, list(dict.fromkeys(errors))


def _impact_hypotheses(query: NewsQuery, trace_id: str) -> list[NewsClaim]:
    target_present = bool(query.tickers) or bool(set(query.topics) & _SECTOR_TOPICS)
    if not target_present:
        return []
    candidates = [topic for topic in query.topics if topic in _MACRO_MECHANISMS]
    if not candidates:
        return []
    topic = candidates[0]
    statement = _MACRO_MECHANISMS[topic][0 if _is_vietnamese(query.question) else 1]
    return [
        NewsClaim(
            id=f"cl_{trace_id}_impact",
            statement=statement,
            claim_type="hypothesis",
            status="insufficient",
            support_status="insufficient",
            ticker=query.tickers[0] if query.tickers else None,
            evidence=[],
            evidence_ids=[],
        )
    ]


def _format_published(document: NewsDocument, vietnamese: bool) -> str:
    if document.published_at is None:
        return "ngày đăng chưa rõ" if vietnamese else "publication date unknown"
    return document.published_at.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y %H:%M Asia/Ho_Chi_Minh")


def _safe_markdown_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("`", "\\`")
        .replace("*", "\\*")
        .replace("_", "\\_")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", " ")
    )


def _build_answer(
    claims: Sequence[NewsClaim],
    documents: Sequence[NewsDocument],
    query: NewsQuery,
    vietnamese: bool,
    *,
    has_news: bool,
    warnings: Sequence[str],
    event_scope: str | None = None,
) -> str:
    cutoff_day = query.as_of.astimezone(VIETNAM_TZ).date()
    if (
        vietnamese and not has_news and query.mode in {"saved", "snapshot"}
        and query.requested_day and query.requested_day <= cutoff_day
    ):
        return (
            "Chưa tìm thấy bài phù hợp trong kho tin đã lưu có ngày đăng "
            f"đúng {query.requested_day:%d/%m/%Y}."
        )
    by_id = {document.id: document for document in documents}
    prior_cutoff = query.prior_publication_cutoff
    if prior_cutoff is not None:
        if vietnamese:
            lines = ["### Sự kiện cũ có bằng chứng về tình trạng hiện tại" if has_news
                     else "### Chưa đủ bằng chứng về sự kiện cũ"]
        else:
            lines = ["### Earlier events with current-status evidence" if has_news
                     else "### No current evidence for earlier events"]
    elif vietnamese:
        lines = [
            "### Tin có nguồn trong phạm vi đã chọn" if has_news else "### Chưa đủ tin có nguồn"
        ]
    else:
        lines = [
            "### Sourced reports in the selected window"
            if has_news
            else "### No citable reports found"
        ]

    coverage_start = (
        query.as_of - timedelta(days=30)
        if "news_window_expanded_to_30_days" in warnings
        else query.window_start
    )
    start_label = coverage_start.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
    displayed_end = (
        query.window_end - timedelta(microseconds=1)
        if query.explicit_window and query.window_end < query.as_of
        and query.window_end > coverage_start
        else query.window_end
    )
    end_label = displayed_end.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
    requested_after_cutoff = bool(query.requested_day and query.requested_day > cutoff_day)
    if prior_cutoff is not None:
        before = prior_cutoff.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
        current = query.as_of.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
        lines.append(
            f"Xét sự kiện đã công bố trước ngày {before}, đối chiếu trạng thái đến ngày {current}."
            if vietnamese else f"Checked events published before {before}, with status as of {current}."
        )
    elif vietnamese:
        if requested_after_cutoff:
            lines.append(
                f"Ngày được hỏi {query.requested_day:%d/%m/%Y} nằm sau mốc dữ liệu đã chọn "
                f"{cutoff_day:%d/%m/%Y} (Asia/Ho_Chi_Minh)."
            )
        elif event_scope and query.window_basis == "activity":
            lines.append(f"Sự kiện đã tra cứu: {_safe_markdown_text(event_scope)}.")
        else:
            lines.append(f"Phạm vi kiểm tra: {start_label}–{end_label} (Asia/Ho_Chi_Minh).")
        if "historical_publication_window_with_current_status_check" in warnings:
            as_of_label = query.as_of.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
            lines.append(
                "Cửa sổ ngày đăng dùng để tìm thông tin gốc; trạng thái liên kết được "
                f"đối chiếu đến ngày {as_of_label}."
            )
        if "news_window_expanded_to_30_days" in warnings:
            lines.append("Mở rộng từ 7 lên 30 ngày vì cửa sổ mặc định có ít kết quả phù hợp.")
    else:
        if requested_after_cutoff:
            lines.append(
                f"The requested day {query.requested_day:%d/%m/%Y} follows the selected cutoff "
                f"{cutoff_day:%d/%m/%Y} (Asia/Ho_Chi_Minh)."
            )
        else:
            lines.append(f"Search window: {start_label}–{end_label} (Asia/Ho_Chi_Minh).")
        if "historical_publication_window_with_current_status_check" in warnings:
            as_of_label = query.as_of.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
            lines.append(
                "The publication window locates the original item; linked status was "
                f"checked through {as_of_label}."
            )
        if "news_window_expanded_to_30_days" in warnings:
            lines.append("Expanded from 7 to 30 days because the default window had few matches.")

    for claim in claims:
        if not claim.evidence:
            continue
        evidence = claim.evidence[0]
        document = by_id.get(evidence.source_document_id)
        event_fields = _trusted_event_fields(document, query) if document else {}
        event_status = event_fields.get("event_status", "unknown")
        effective_from = event_fields.get("effective_from")
        effective_to = event_fields.get("effective_to")
        event_status_quote = event_fields.get("event_status_quote")
        date_label = _format_published(document, vietnamese) if document else ""
        if (
            document
            and document.updated_at
            and document.published_at
            and document.updated_at > document.published_at
        ):
            updated = document.updated_at.astimezone(VIETNAM_TZ).strftime(
                "%d/%m/%Y %H:%M Asia/Ho_Chi_Minh"
            )
            date_label = (
                f"đăng {date_label}; cập nhật {updated}"
                if vietnamese
                else f"published {date_label}; updated {updated}"
            )
        if claim.status == "confirmed":
            label = "Đã xác nhận" if vietnamese else "Confirmed"
        elif claim.status == "disputed":
            label = (
                "Thông tin bị rút lại hoặc mâu thuẫn"
                if vietnamese
                else "Retracted or contradicted report"
            )
        if document and prior_cutoff is not None:
            old_article = document.published_at < prior_cutoff
            label = (
                ("Nguồn trước mốc" if old_article else "Nguồn cập nhật trạng thái")
                if vietnamese else ("Earlier source" if old_article else "Status update")
            )
        elif document and event_status == "cancelled":
            label = (
                "Nguồn báo sự kiện bị hủy"
                if vietnamese
                else "Source reports the event was cancelled"
            )
        else:
            label = "Nguồn đưa tin" if vietnamese else "Reported by source"
        if (
            document
            and event_status in {"announced", "active"}
            and effective_from
            and effective_to
        ):
            label = (
                "Thông tin nền về hiệu lực"
                if vietnamese
                else "Background item with an explicit effective date"
            )
        source_name = _safe_markdown_text(claim.source or evidence.source)
        quote = _safe_markdown_text(claim.statement)
        source_link = f"[{source_name}](<{evidence.source_url}>)"
        lines.append(f"- **{label}:** “{quote}” — {source_link}, {date_label}.")
        if (
            document
            and event_status in {"announced", "active"}
            and effective_from is not None
            and effective_to is not None
            and document.published_at is not None
            and (document.updated_at or document.published_at) < query.window_start
        ):
            start_date = effective_from.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
            end_date = effective_to.astimezone(VIETNAM_TZ).strftime("%d/%m/%Y")
            interval = f"{start_date}–{end_date}"
            lead = (
                "Hiệu lực được ghi rõ trong nguồn"
                if vietnamese
                else "Source gives an effectiveness date"
            )
            lines.append(f"  - {lead}: {interval}.")
        elif document and event_status_quote and document.event_id:
            followup = (
                "Nguồn có trích dẫn trạng thái sự kiện liên kết."
                if vietnamese
                else "The source includes an exact status passage for the linked event."
            )
            lines.append(f"  - {followup}")

    hypotheses = [
        claim for claim in claims if not claim.evidence and claim.claim_type == "hypothesis"
    ]
    if hypotheses:
        lines.append(
            "\n### Kênh tác động có điều kiện" if vietnamese else "\n### Conditional impact channel"
        )
        for claim in hypotheses:
            lead = (
                "Giả thuyết, chưa được tin xác nhận"
                if vietnamese
                else "Hypothesis, not established by these reports"
            )
            lines.append(f"- **{lead}:** {_safe_markdown_text(claim.statement)}")
    if not has_news:
        message = (
            "Không tìm thấy bài có thời điểm công bố, phạm vi ngày và bộ lọc mã/chủ đề "
            "phù hợp để trích dẫn."
            if vietnamese
            else "No article met the publication-time, date-window, and ticker/topic filters "
            "with a citable source span."
        )
        if prior_cutoff is not None:
            message = (
                "Kho hiện có chưa đủ bằng chứng cho thấy sự kiện cũ vẫn còn hiệu lực "
                "hoặc đang tiếp diễn tại thời điểm hỏi."
                if vietnamese else "The saved corpus lacks evidence that an earlier event is still in effect."
            )
        elif "historical_status_without_current_proof_excluded" in warnings:
            message = (
                "Không có nguồn liên kết trong phạm vi dữ liệu cho thấy thông tin cũ "
                "vẫn còn hiệu lực tại thời điểm hỏi."
                if vietnamese
                else "The available corpus has no linked source showing that the historical "
                "item remains in effect as of the requested time."
            )
        lines.append(message)
    return "\n".join(lines)


def _answer_coverage(
    requirements: tuple[str, ...],
    claims: Sequence[NewsClaim],
    documents: Mapping[str, NewsDocument],
    query: NewsQuery,
    research_context: dict,
) -> dict[str, list[str]]:
    targets = _answer_evidence_targets(requirements)
    support: dict[str, list[tuple[str, str]]] = {target: [] for target in targets}
    for claim in claims:
        if claim.support_status in {"disputed", "insufficient"}:
            continue
        for evidence in claim.evidence:
            document = documents[evidence.source_document_id]
            matched = matching_news_answer_targets(
                targets, evidence.quote,
                context=answer_target_context(
                    document, evidence.char_start, evidence.char_end, question=query.question,
                ),
                question=query.question,
            )
            for target in matched:
                support[target].append((claim.id, document.id))

    if "dividend_payer" in requirements:
        # In a parent-versus-subsidiary question, separate announcements cannot
        # establish that the dates or relationship belong to the named payer.
        candidates = (
            {target: list(dict.fromkeys(claim for claim, doc in rows if doc == payer_document))
             for target, rows in support.items()}
            for payer_document in dict.fromkeys(doc for _, doc in support["dividend_payer"])
        )
        return max(
            candidates, key=lambda candidate: sum(bool(candidate[target]) for target in requirements),
            default={target: [] for target in requirements},
        )
    if "dividend_revision" not in requirements:
        return {target: list(dict.fromkeys(claim for claim, _ in rows))
                for target, rows in support.items() if rows or target in requirements}

    # Terms of two similarly named programs cannot establish that one changed
    # into the other. Restrict the evidence to a single retrieved event chain.
    groups = research_context.get("groups")
    if groups is None:
        by_event: dict[str, set[str]] = {}
        for document in documents.values():
            key = f"event:{document.event_id}" if document.event_id else f"document:{document.id}"
            by_event.setdefault(key, set()).add(document.id)
        group_documents = list(by_event.values())
    else:
        group_documents = [
            set(group["source_document_ids"]) for group in groups
            if group.get("focus_match") is not False
        ]

    candidates = (
        {target: list(dict.fromkeys(claim for claim, doc_id in rows if doc_id in group))
         for target, rows in support.items()}
        for group in group_documents
    )
    coverage = max(candidates, key=lambda candidate: (
        sum(bool(candidate[target]) for target in requirements),
        bool(candidate["dividend_revision"]),
        bool(candidate.get("dividend_trading_date") or candidate.get("dividend_implementation_notice")),
    ), default={target: [] for target in targets})
    return {target: ids for target, ids in coverage.items() if ids or target in requirements}


def _saved_ownership_condition(
    query: NewsQuery, selected: Sequence[NewsDocument], versions: Sequence[NewsDocument],
) -> tuple[NewsDocument, tuple[int, int, str]] | None:
    """Recover an archived tender condition from a gap bracketed by unchanged sentences."""
    target = ("ownership_condition",)
    for current in selected:
        gap = _OMITTED_EXCERPT.search(current.text)
        if not gap or current.event_status in {"retracted", "cancelled", "completed"}:
            continue
        before = _quote_spans(current.text[:gap.start()])
        after = _quote_spans(current.text[gap.end():])
        if not before or not after or not matching_news_answer_targets(
            ("ownership_conditional",), after[0][2], question=query.question,
        ):
            continue
        for earlier in versions:
            if (
                (earlier.source_id, earlier.canonical_url, earlier.published_at)
                != (current.source_id, current.canonical_url, current.published_at)
                or not earlier.available_at < current.available_at <= query.as_of
                or earlier.ingested_at > query.as_of or earlier.first_seen_at > query.as_of
                or (earlier.updated_at or earlier.published_at)
                != (current.updated_at or current.published_at)
                or earlier.event_status != current.event_status
            ):
                continue
            left = earlier.text.find(before[-1][2])
            if left < 0:
                continue
            start = left + len(before[-1][2])
            end = earlier.text.find(after[0][2], start)
            if not 0 < end - start <= 1000:
                continue
            for low, high, passage in _quote_spans(earlier.text[start:end]):
                if matching_news_answer_targets(target, passage, question=query.question):
                    return earlier, (start + low, start + high, passage)
    return None


class NewsService:
    """Build source-attributed claims from retrieved news without inventing reports."""

    def __init__(
        self,
        ranker: NewsRanker | None = None,
        *,
        validate_claims: bool = True,
    ) -> None:
        self.ranker = ranker
        self.validate_claims = validate_claims

    def answer(
        self,
        query: NewsQuery,
        documents: Sequence[NewsDocument],
        snapshot_id: str | None = None,
        warnings: Sequence[str] | None = None,
        *,
        include_trace: bool = False,
    ) -> dict[str, object]:
        trace_id = f"tr_{uuid4().hex[:12]}"
        retrieval = retrieve_news(query, documents, self.ranker)
        all_warnings = list(warnings or []) + retrieval.warnings
        prior_proofs = retrieval.prior_effective_proofs
        proof_ids = set(prior_proofs.values()) if prior_proofs is not None else set()
        claims: list[NewsClaim] = []
        detail_claim_ids: set[str] = set()
        quote_offsets = getattr(self.ranker, "quote_offsets", {})
        requirements = (
            () if query.compare_previous or prior_proofs is not None
            else coverage_requirements(query.question)
        )
        quantities = (
            quantity_checks(query.question)
            if query.semantic_ranking and not requirements and not query.compare_previous
            and prior_proofs is None and query.prior_publication_cutoff is None else {}
        )
        quote_limit = max(3, len(requirements))
        for ordinal, document in enumerate(retrieval.documents):
            ticker = next(
                (
                    candidate
                    for candidate in query.tickers
                    if document_matches_ticker(document, candidate, query.question)
                ),
                None,
            )
            if query.semantic_ranking and query.tickers and ticker is None:
                # A stored ticker tag alone is not evidence that the retained article
                # supports a claim about the requested issuer.
                continue
            if not query.tickers:
                text_verified = [
                    candidate
                    for candidate in document.tickers
                    if document_matches_ticker(document, candidate, query.question)
                ]
                if len(text_verified) == 1:
                    ticker = text_verified[0]
            detail_offsets: set[int] = set()
            if document.id in proof_ids:
                status = _trusted_event_fields(document, query)
                quote = status.get("event_status_quote")
                span = status_quote_span(document.text, quote) if isinstance(quote, str) else None
                selected_quotes = [(*span, quote)] if span and not _contains_prompt_injection(quote) else []
            else:
                selected_quotes = _select_quotes(
                    document, query, limit=quote_limit, requested_detail_offsets=detail_offsets,
                    semantic_offsets=quote_offsets.get(document.id, ()),
                    quantities=quantities,
                )
            for span_ordinal, selected in enumerate(selected_quotes):
                claim = _make_claim(
                    trace_id=trace_id,
                    ordinal=ordinal * quote_limit + span_ordinal,
                    document=document,
                    query=query,
                    ticker=ticker,
                    selected=selected,
                )
                if claim is not None:
                    claims.append(claim)
                    if selected[0] in detail_offsets:
                        detail_claim_ids.add(claim.id)
        source_map = {document.id: document for document in retrieval.documents}
        if any(_contains_prompt_injection(document.text) for document in retrieval.documents):
            all_warnings.append("instruction_like_source_quote_excluded")
        intent = query_news_intent(query)
        research_context = getattr(retrieval, "research_context", None) or {
            "mode": intent.mode, "compare_previous": intent.compare_previous,
            "include_impact": intent.include_impact,
        }
        if prior_proofs is not None:
            research_context["prior_effective"] = True
        disputed_ids = _claim_conflict_pairs(
            claims, source_map, chronological=intent.mode == "evolution",
        )
        if disputed_ids:
            claims = [
                _mark_disputed(claim) if claim.id in disputed_ids else claim for claim in claims
            ]
            all_warnings.append("independent_sources_conflict_on_linked_event")
        if self.validate_claims:
            validated: list[NewsClaim] = []
            for claim in claims:
                valid, _reason_codes = validate_claim(
                    claim, source_map, query.as_of, question=query,
                )
                if valid:
                    validated.append(claim)
                else:
                    all_warnings.append("claim_validation_failed")
            claims = validated
        if prior_proofs is not None:
            supported = {
                claim.evidence[0].source_document_id for claim in claims
                if claim.status != "disputed"
                and (claim.evidence[0].source_document_id not in proof_ids or claim.claim_type == "fact")
            }
            retained_ids = {
                document_id for original, proof in prior_proofs.items()
                if original in supported and proof in supported
                for document_id in (original, proof)
            }
            if prior_proofs.keys() - retained_ids:
                all_warnings.append("historical_status_without_current_proof_excluded")
            claims = [
                claim for claim in claims if claim.evidence[0].source_document_id in retained_ids
                and claim.status != "disputed"
            ]
        news_claims = list(claims)
        if quantities:
            requirements = tuple(quantities)
            coverage = {key: [] for key in requirements}
            for claim in news_claims:
                if claim.id not in detail_claim_ids or claim.status == "disputed":
                    continue
                for key in matching_quantities(quantities, claim.evidence[0].quote):
                    coverage[key].append(claim.id)
        else:
            coverage = (
                _answer_coverage(requirements, news_claims, source_map, query, research_context)
                if requirements else {}
            )
        if (
            query.mode in {"saved", "snapshot"} and len(query.tickers) == 1
            and coverage.get("ownership_conditional") and coverage.get("ownership_condition") == []
            and "event_cancellation_or_retraction_applied_as_of" not in all_warnings
        ):
            recovered = _saved_ownership_condition(query, retrieval.documents, documents)
            if recovered:
                document, selected = recovered
                claim = _make_claim(
                    trace_id=trace_id, ordinal=len(retrieval.documents) * quote_limit,
                    document=document, query=query, ticker=query.tickers[0], selected=selected,
                )
                if claim is not None:
                    source_map[document.id] = document
                    valid, _ = validate_claim(claim, source_map, query.as_of, question=query)
                    if valid:
                        claims.append(claim)
                        news_claims.append(claim)
                        coverage["ownership_condition"] = [claim.id]
                        all_warnings.append("news_archived_excerpt_gap_recovered")
        if prior_proofs is None:
            claims.extend(_impact_hypotheses(query, trace_id))
        if not news_claims:
            all_warnings.append("no_citable_news_evidence")
        if any(not claim.evidence and claim.claim_type == "hypothesis" for claim in claims):
            all_warnings.append("conditional_impact_hypothesis_unverified")
        resolved_snapshot = snapshot_id or query.snapshot_id
        if not resolved_snapshot:
            resolved_snapshot = (
                "news-live-unpinned" if query.mode == "live" else "news-snapshot-unpinned"
            )
            all_warnings.append("news_snapshot_id_not_provided")
        vietnamese = _is_vietnamese(query.question)
        answer = _build_answer(
            claims,
            list(source_map.values()),
            query,
            vietnamese,
            has_news=bool(news_claims),
            warnings=all_warnings,
            event_scope=research_context.get("event_scope"),
        )
        result = {
            "trace_id": trace_id,
            "status": "success" if news_claims else "insufficient_evidence",
            "answer": answer,
            "claims": [claim.model_dump(mode="json") for claim in claims],
            "warnings": list(dict.fromkeys(all_warnings)),
            "dataset_snapshot_id": resolved_snapshot,
            "_news_research": research_context,
        }
        if include_trace:
            result["_news_retrieval_top"] = [
                {"title": document.title, "url": document.canonical_url,
                 "source_id": document.source_id}
                for document in retrieval.documents[:5]
            ]
        if detail_claim_ids:
            result["_news_requested_detail_claim_ids"] = [
                claim.id for claim in news_claims if claim.id in detail_claim_ids
            ]
        if coverage:
            result["_news_answer_coverage"] = coverage
            if any(not coverage[target] for target in requirements):
                result["status"] = "partial" if any(coverage.values()) else "insufficient_evidence"
                result["warnings"].append("news_answer_coverage_incomplete")
        focus = query_news_focus(query)
        if focus.corrected_subject:
            result["_news_corrected_subject"] = focus.corrected_subject
        if focus.verification and (focus.subject_groups or focus.required_phrases):
            result["_news_search_focus"] = {
                "verification": True,
                "subject_alias_groups": [list(group) for group in focus.subject_groups],
                "unverified_amount_literals": list(focus.amount_literals),
                "amount_is_user_hint_not_verified_fact": True,
                "source_claims_found": bool(news_claims),
            }
            result["_news_research"]["search_focus"] = result["_news_search_focus"]
        return result
