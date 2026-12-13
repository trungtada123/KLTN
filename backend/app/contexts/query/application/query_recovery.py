"""Recover explicit, independently executable requests when planning fails."""

import re
from calendar import monthrange
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.contexts.market.application.price_request import fold_price_text, market_calendar_month, parse_price_request
from app.contexts.news.application.event_scope import named_news_month_range, named_news_scope
from app.contexts.news.application.evidence_coverage import coverage_requirements
from app.contexts.news.application.planner import (
    AMBIGUOUS_TICKER_WORDS,
    explicit_web_news_requested,
    infer_news_mode,
    saved_only_news_requested,
)
from app.contexts.news.application.search_focus import SearchFocus, bind_named_event
from app.contexts.query.application.news_routing import bounded_news_plan, dated_archived_article_requested
from app.contexts.query.application.plan_continuation import InvalidPlanChoice, apply_plan_choice
from app.contexts.query.application.query_plan import EntityReference, QueryPlan, QueryTask, TimeScope
from app.integrations.financial_explicit_intent import disclosure_subjects, report_calendar_matches
from app.integrations.financial_report_selection import has_requested_scope

_PRICE = (
    r"\b(?:gia\s+(?:dong\s+cua|mo\s+cua|cao\s+nhat|thap\s+nhat|khop(?:\s+lenh)?)|"
    r"dong\s+cua\s+(?:bao\s+nhieu|phien)|khoi\s+luong\s+(?:giao\s+dich|binh\s+quan|trung\s+binh)|"
    r"gia\s+tri\s+giao\s+dich|sma\s*\d+)\b"
)
_PRICE_POLITENESS = r"(?:,? (?:di(?: ban)?|ban(?: oi)?|nha|nhe|a|vay|voi))*"
_PRICE_RECENCY = r"(?:gan nhat|moi nhat)"
_PRICE_SUBJECT = (
    r"(?P<stock>co phieu |ma(?: chung khoan)? )?(?P<name>.+?)"
    r"(?: \((?P<ticker>[a-z][a-z0-9&]{1,11})\))?"
)
_PLAIN_PRICE = (
    re.compile(r"cap nhat gia dong cua phien gan nhat cua " + _PRICE_SUBJECT + _PRICE_POLITENESS),
    re.compile(
        r"(?:(?:cho (?:minh|toi|tui)(?: xem| biet)?|xem|tra) )?gia "
        + rf"(?:{_PRICE_RECENCY} )?(?:cua )?"
        + _PRICE_SUBJECT
        + rf"(?: (?:phien )?{_PRICE_RECENCY})?(?: (?:la )?bao nhieu(?: dong| vnd)?)?"
        + _PRICE_POLITENESS
    ),
    re.compile(
        _PRICE_SUBJECT + r" (?:dang )?(?:co )?gia (?:la )?bao nhieu(?: dong| vnd)?"
        + _PRICE_POLITENESS
    ),
)
_NEWS = (
    r"\b(?:tin\s+tuc|tin\s+moi|tin\s+(?:gi\s+)?moi|kho\s+tin|"
    r"tin\s+(?:da\s+luu|trong\s+kho)|kho\s+da\s+luu|bai\s+bao|tim\s+bai\s+ve)\b"
)
_BALANCE = (
    (r"(?:tong\s+cong\s+tai\s+san|tong\s+tai\s+san)", "tổng cộng tài sản", "270"),
    (r"(?:tong\s+no\s+phai\s+tra|no\s+phai\s+tra)", "nợ phải trả", "300"),
    (r"(?:tong\s+von\s+chu\s+so\s+huu|von\s+chu\s+so\s+huu)", "vốn chủ sở hữu", "400"),
    (r"tien\s+va\s+(?:cac\s+khoan\s+)?tuong\s+duong\s+tien", "tiền và tương đương tiền", "110"),
)
_BALANCE_TERMS = "|".join(item[0] for item in _BALANCE)
_REPORT = (
    r"\b(?:" + _BALANCE_TERMS
    + r"|bang can doi|bao cao tinh hinh tai chinh|bao cao tai chinh|bctc"
      r"|bang rui ro tien te|bao cao (?:rieng|hop nhat)|bao cao luu chuyen tien te)\b"
)
_DATE = re.compile(r"(?<!\d)(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{4})(?!\d)")
_DATED_CLOSE = re.compile(
    r"(?:(?:cho (?:minh|toi|tui)(?: xem| biet)?|xem|tra) )?gia dong cua "
    r"(?:cua )?" + _PRICE_SUBJECT + r" (?:vao )?(?:ngay |phien )?"
    + _DATE.pattern + r"(?: (?:la )?bao nhieu(?: dong| vnd)?)?" + _PRICE_POLITENESS
)
_CLOSE_COMPARISON = re.compile(
    r"(?:hay |giup (?:minh|toi|tui) )?so sanh gia dong cua (?:cua )?"
    + _PRICE_SUBJECT + r" (?:trong )?(?:hai phien |2 phien )?(?:ngay |phien )?"
    + _DATE.pattern + r" va (?:ngay |phien )?" + _DATE.pattern
    + r"(?:[?,.;]? (?:chenh(?: lech| nhau)?|tang hay giam|thay doi)"
      r" bao nhieu(?: dong(?:/co phieu| moi co phieu)?| phan tram| ?%)?"
      r"(?: va (?:bao nhieu )?(?:phan tram|%))?)?"
    + _PRICE_POLITENESS
)
_SESSION_RANGE_AVERAGE = re.compile(
    r"(?:hay )?(?:tinh|cho (?:minh|toi|tui) biet) (?:muc )?(?:trung binh|binh quan)"
    r"(?: cua)?(?: ty le)? \(\s*(?:gia cao nhat|high)\s*(?:-|−|tru)\s*"
    r"(?:gia thap nhat|low)\s*\)\s*(?:/|÷|chia(?: cho)?)\s*(?:gia mo cua|open)"
    r"\s*(?:\*|×|x|nhan)\s*100 (?:trong|qua|tren) (?P<count>[1-9]\d{0,2}) "
    r"phien(?: giao dich)? gan nhat cua " + _PRICE_SUBJECT
    + r"(?:,? (?:tinh )?(?:toi|den)(?: het)?(?: ngay)? (?P<cutoff>" + _DATE.pattern + r"))?"
    + r"(?:[.,;?]? (?:cho biet|ghi|neu)(?: da tinh du| da tinh| duoc dung| luon)? "
    r"(?:bao nhieu phien|so phien(?: da tinh| duoc dung)?))?"
    + _PRICE_POLITENESS
)
_PUBLISHED_ON = re.compile(r"\b(?:dang|xuat ban) (?:dung |vao )?ngay " + _DATE.pattern)
_ADDITIONAL_REQUEST = re.compile(
    r"\b(?:va|dong thoi|kem theo) (?:cho biet|cho (?:minh|toi|tui) (?:xem|biet)|"
    r"tinh|kiem tra|giai thich|tra cuu|du doan|cho xem)\b"
)
_COMPLEX_PRICE = re.compile(
    r"\b(?:so sanh|chenh lech|thay doi|trung binh|cao nhat|thap nhat|dinh gia|"
    r"mo cua|khoi luong|rsi|sma|toi thieu|it nhat|phan tram|lam tron)\b|%"
)
_GUIDANCE = re.compile(
    r"^(?:trinh bay (?:tung|rieng|theo bang|ngan gon)|dan nguon|dan bai goc|"
    r"dan (?:ca |dung |tung )?(?:(?:hai|ba|bon) )?o\b|ket hop nhieu chuc nang|"
    r"ghi (?:ro )?(?:ngay phien|phien giao dich|ngay va nguon|nguon ssi)|"
    r"dan doan (?:trong bai|nguon|thuyet minh)|dan link bai goc|neu dong hang|"
    r"dan (?:ca )?(?:hai|ba|bon) phien\b|"
    r"cho (?:minh |toi )?(?:biet ky|o goc|thoi gian khop)|"
    r"(?:ghi|neu) (?:ro )?(?:hai so|ba so|hai ky|dau chenh lech))"
)
_RELATION = re.compile(
    r"\b(?:vi sao|tai sao|tac dong|anh huong|dan den|tu do|lien he|du doan|"
    r"co nen mua|co nen ban|khuyen nghi|khong lay|khong dung)\b"
)
_INDEPENDENT_NEWS_START = re.compile(
    r"^(?:tach rieng\s*:\s*)?chi (?:trong|xem|doc|tra|dung|tim trong) kho tin\b"
)
_LINKED_FINANCIAL_NEWS = re.compile(
    r"\b(?:ket hop|dua vao bai|bai (?:do|nay)|ket qua (?:tren|nay)|so lieu (?:tren|nay)|"
    r"doi chieu (?:hai|2) nguon|giai thich bien|lien quan gi den|tu hai thong tin|vua tinh)\b"
)
_ARCHIVE_CITATION_GUIDANCE = re.compile(r"(?:vui long )?(?:dan|kem|cho) (?:link|duong dan|nguon)(?: bai)? goc[.!]?")
_FINANCIAL_OPERAND_GUIDANCE = re.compile(r"(?:neu|ghi|cho biet) (?:ca )?(?:hai|cac) so goc")
_CUMULATIVE = re.compile(r"\bluy ke (\d{1,2}) thang (?:nam )?(20\d{2})\b")
_EXPLICIT_ROW_METRICS = (
    ("chung khoan dau tu giu den (?:ngay )?dao han",
     "chứng khoán đầu tư giữ đến ngày đáo hạn", "statement_of_financial_position", None),
    ("du phong suy giam gia tri (?:cac )?khoan phai thu",
     "dự phòng suy giảm giá trị các khoản phải thu", "statement_of_financial_position", "129"),
    ("chi phi quan ly doanh nghiep",
     "chi phí quản lý doanh nghiệp", "income_statement", "26"),
    ("loi nhuan sau thue(?: tndn| thu nhap doanh nghiep)?",
     "lợi nhuận sau thuế", "income_statement", "60"),
    ("thu nhap lai thuan", "thu nhập lãi thuần", "income_statement", None),
    ("chi phi lai vay", "chi phí lãi vay", "income_statement", None),
    ("tien lai vay da tra", "tiền lãi vay đã trả", "cash_flow", None),
)
_STATEMENT_PERIOD = re.compile(
    r"\b(?:(?:rieng )?quy\s*(?P<quarter>iv|iii|ii|i|[1-4])"
    r"|(?:luy ke )?(?P<months>6|9|sau|chin) thang(?: dau)?|nua dau|ban nien)"
    r"(?:\s*[/.-]\s*|\s+(?:nam )?)(?P<year>20\d{2})\b"
)
_VERBAL_DATE = re.compile(r"\b(?:ngay )?(\d{1,2}) thang (\d{1,2}) (?:nam )?(20\d{2})\b")
_SOURCE_AMOUNT_SUFFIX = re.compile(
    r"(?:[.?!]\s*|,\s*)(?:dan (?:tung|ca hai) o(?: nguon)?"
    r"(?: va giu dau theo bang)?|cho (?:minh|toi) hai so goc, "
    r"chenh lech(?: co dau)? va don vi cua bang)[.?!]?$"
)
_STATEMENT_NAMES = {
    "ket qua kinh doanh": "income_statement",
    "ket qua hoat dong kinh doanh": "income_statement",
    "luu chuyen tien te": "cash_flow",
}
_YOY = r"(?:so voi |voi )?(?:cung k[yi](?: nam (?:truoc|ngoai))?|nua dau nam (?:truoc|ngoai))"
_YOY_SCOPE = re.compile(
    r"\b(?:(?:theo |trong )?(?:ban|bctc|bao cao(?: tai chinh)?) "
    r"(nay|rieng|cong ty me|hop nhat|tong hop)|(?:cua|o|tai) (rieng|cong ty me))\b"
)
_YOY_METRICS = (
    (r"doanh thu (?:tu )?hoat dong tai chinh|doanh thu tai chinh",
     "Doanh thu hoạt động tài chính", "income_statement"),
    (r"doanh thu thuan(?: (?:ve |tu )?(?:ban hang va )?cung cap dich vu)?",
     "Doanh thu thuần", "income_statement"),
    (r"doanh thu ban hang va (?:cung cap )?dich vu sau (?:khi tru )?(?:cac khoan )?giam tru",
     "Doanh thu thuần", "income_statement"),
    (r"(?:tien )?(?:thuc )?thu (?:tu )?lai cho vay,? co tuc va loi nhuan duoc chia",
     "Tiền thu lãi cho vay, cổ tức và lợi nhuận được chia", "cash_flow"),
    (r"doanh thu dich vu sau khi tru (?:cac khoan )?giam tru",
     "Doanh thu thuần về cung cấp dịch vụ", "income_statement"),
    (r"doanh thu (?:dich vu|cung cap dich vu) truoc khi tru (?:cac khoan )?giam tru",
     "Doanh thu cung cấp dịch vụ", "income_statement"),
    (r"(?:tien lai thuan|thu nhap lai thuan)", "Thu nhập lãi thuần", "income_statement"),
    (r"truoc khi tru chi phi lai,? thu nhap lai|thu nhap lai truoc khi tru chi phi lai",
     "Thu nhập lãi và các khoản thu nhập tương tự", "income_statement"),
    (r"(?:loi nhuan|lai) gop(?: ve cung cap dich vu)?", "Lợi nhuận gộp", "income_statement"),
    (r"(?:loi nhuan|lai) truoc thue", "Lợi nhuận trước thuế", "income_statement"),
    *((pattern, metric, table) for pattern, metric, table, _ in _EXPLICIT_ROW_METRICS),
)


def _comparison_catalog_document(documents, ticker, scopes, end, *, half_year, as_of):
    candidates = []
    for doc in documents:
        if doc.get("ticker") != ticker or (scopes and doc.get("scope") not in scopes):
            continue
        cover = doc.get("report_period") or {}
        closing = cover.get("end") or doc.get("edition_end")
        if not closing or (as_of and closing > as_of):
            continue
        if end:
            if end.isoformat() != closing:
                continue
        elif cover.get("kind") != "duration" or not cover.get("start"):
            continue
        if half_year and not end and (cover["start"][5:], closing[5:]) != ("01-01", "06-30"):
            continue
        candidates.append((closing, doc))
    if not candidates:
        return None
    latest = max(closing for closing, _ in candidates)
    matches = [doc for closing, doc in candidates if closing == latest]
    return matches[0] if len(matches) == 1 else None


def bind_catalog_period_comparison(question: str, context: dict) -> QueryPlan | None:
    """Bind a standalone same-period comparison to an unambiguous catalog report."""
    selected = context.get("selected_report") or {}
    if selected and selected.get("metadata_status") != "verified":
        return None
    text = fold_price_text(question).strip(" .?!")
    if not re.search(rf"\b{_YOY}\b", text):
        return None
    entities = _entity(text, context, "financial")
    if entities is None or (not selected and len(entities) != 1):
        return None
    if selected and any(entity["ticker"] != selected.get("ticker") for entity in entities):
        return None
    if entities:
        mention = re.escape(fold_price_text(entities[0]["mention"]))
        text = re.sub(rf"\b(?:cua )?{mention}\b", " ", text)
    scope_names = {"rieng": "separate", "cong ty me": "separate",
                   "hop nhat": "consolidated", "tong hop": "combined"}
    requested_scopes = {scope_names[scope] for match in _YOY_SCOPE.finditer(text)
                        if (scope := match[1] or match[2]) in scope_names}
    if len(requested_scopes) > 1 or (selected and requested_scopes - {selected.get("scope")}):
        return None
    text = _YOY_SCOPE.sub(" ", text)
    text = re.sub(rf"\b(?:trong|vao|o) +(?={_STATEMENT_PERIOD.pattern})", " ", text)
    periods, remainder = _literal_row_periods(text)
    if len(periods) > 1 or periods and "date" in periods[0]:
        return None
    half_year = bool(re.search(r"\bnua dau nam (?:truoc|ngoai)\b", text))
    automatic = not selected
    if automatic:
        if context.get("as_of") or context.get("snapshot_id"):
            return None
        anchor = context.get("calendar_anchor")
        boundary = (
            datetime.fromisoformat(anchor).astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
            if anchor else ""
        )
        document = _comparison_catalog_document(
            context.get("documents", []), entities[0]["ticker"], requested_scopes,
            periods[0]["end"] if periods else None, half_year=half_year,
            as_of=boundary,
        )
        if not document:
            return None
        selected = {**document, "document_id": document["id"]}
    cover = selected.get("report_period") or {}
    if not selected.get("ticker") or not selected.get("document_id"):
        return None
    if not periods and cover.get("kind") != "duration":
        return None
    start, end = (
        (periods[0]["start"], periods[0]["end"]) if periods
        else (date.fromisoformat(cover["start"]), date.fromisoformat(cover["end"]))
    )
    if half_year and (start.month, start.day, end.month, end.day) != (1, 1, 6, 30):
        return None
    prior_start = start.replace(year=start.year - 1, day=min(
        start.day, monthrange(start.year - 1, start.month)[1],
    ))
    prior_end = end.replace(year=end.year - 1, day=min(
        end.day, monthrange(end.year - 1, end.month)[1],
    ))
    remainder = " ".join(remainder.split()).strip(" ,")
    if not re.search(r"\b(?:so voi|so sanh|thay doi|tang|giam|hon|chenh|lech)\b", remainder):
        return None
    # A full match leaves exclusions, other measures, and competing periods to the planner.
    match = re.fullmatch(
        rf"(?:(?:cho (?:tui|minh|toi) (?:biet|xem)|(?:tui|minh|toi) muon biet|"
        rf"xem giup (?:tui|minh|toi)|so sanh|con|ghi nhan) )?(?:khoan )?"
        rf"(?P<label>.+?)(?: dang)?(?:,? (?:tang hay giam|giam hay tang|thay doi|tang giam|"
        rf"tang|giam|chenh|lech|nhieu hon|it hon|lon hon|nho hon)"
        rf"(?: (?:bao nhieu(?: %| phan tram)?|the nao|ra sao|may phan tram))?)?"
        rf"[, ]+{_YOY}"
        rf"(?:,? (?:nhu the nao|the nao|ra sao|bao nhieu(?: %| phan tram)?|tang hay giam|"
        rf"(?:tang|giam|thay doi|chenh|lech)"
        rf"(?: (?:bao nhieu(?: %| phan tram)?|the nao|ra sao|may phan tram))?))?"
        rf"(?: (?:nha|nhe|vay|a|voi|ban oi))?"
        rf"(?:[.,?!] (?:(?:co )?(?:bao nhieu|may) phan tram|"
        rf"dan (?:ca |tung )?(?:hai )?o(?: nguon)?|dan nguon))?",
        remainder,
    )
    if not match:
        return None
    label = match["label"]
    available = next((group for group in context.get("metric_ambiguities", [])
                      if group.get("document_id") == selected["document_id"]
                      and group.get("field") == "revenue_type"), {})
    choices = available.get("candidates", [])
    clarification = None
    table = "income_statement"
    metric = next((option["value"] for option in choices
                   if fold_price_text(option["label"]) == label), None)
    if metric is None and label == "doanh thu thuan":
        net = [choice["value"] for choice in choices
               if fold_price_text(choice["label"]).startswith("doanh thu thuan ")]
        if len(net) == 1:
            metric = net[0]
    if label == "doanh thu" and choices:
        clarification = dict(
            fields=["revenue_type"], question=available["question"],
            options=choices, task_ids=["report_yoy"],
        )
        metric = "Doanh thu"
    elif metric is None:
        named = next(((name, statement) for pattern, name, statement in _YOY_METRICS
                      if re.fullmatch(pattern, label)), None)
        if named is None:
            return None
        metric, table = named
    task = QueryTask(
        task_id="report_yoy", service="financial", operation="compare",
        interpreted_question=question, metrics=[metric],
        entities=entities or [dict(mention=selected["ticker"], ticker=selected["ticker"],
                                  entity_id=selected["ticker"], provenance="confirmed_turn")],
        constraints=dict(document_id=selected["document_id"],
                         scope=selected.get("scope") or "unspecified", table=table),
        time_scope=dict(kind="comparison", intervals=[dict(start=start, end=end),
                                                       dict(start=prior_start, end=prior_end)]),
        parameters=dict(comparison="percent_change", baseline="comparison_interval"),
        missing_fields=["revenue_type"] if clarification else [],
        field_provenance=[dict(field="time_scope", source="verified_catalog",
                               evidence=selected["title"][:400])] if automatic and not periods else [],
    )
    return QueryPlan(original_question=question, action="clarify" if clarification else "execute",
                     tasks=[task], clarification=clarification)


def recover_revenue_choice(question: str, pending: QueryPlan, context: dict) -> QueryPlan | None:
    """Accept a typed choice from the same options available as buttons."""
    clarification = pending.clarification
    if not clarification or clarification.fields != ["revenue_type"]:
        return None
    selected_id = (context.get("selected_report") or {}).get("document_id")
    if selected_id and any(
        task.constraints.document_id != selected_id for task in pending.tasks
        if task.task_id in clarification.task_ids
    ):
        return None
    reply = fold_price_text(question).strip(" .?!")
    matches = [index for index, option in enumerate(clarification.options)
               if reply in {fold_price_text(option.label), fold_price_text(option.value)}]
    if len(matches) != 1:
        return None
    index = matches[0]
    try:
        return apply_plan_choice(pending, index, context, clarification.options[index].label)
    except InvalidPlanChoice:
        return None


def _kind(text: str) -> str | None:
    found = [
        service
        for service, pattern in (("market", _PRICE), ("news", _NEWS), ("financial", _REPORT))
        if re.search(pattern, text)
    ]
    if "news" not in found and dated_archived_article_requested(text):
        found.append("news")
    return found[0] if len(found) == 1 else None


def explicit_market_data_request(question: str) -> bool:
    """Identify an explicit Market request for provider selection only."""
    text = fold_price_text(question)
    kind = _kind(text)
    if kind is not None:
        return kind == "market"
    # Include analytical language in provider admission without changing the
    # recovery rules or imposing a SQL shape on the planner.
    return bool(
        re.search(r"\b(?:rsi\s*\d*|macd|phien giao dich|gia binh quan|bien do gia)\b", text)
        and not re.search(_NEWS, text)
        and not re.search(_REPORT, text)
        and not dated_archived_article_requested(text)
    )


def _parts(question: str, *, strict_guidance: bool = False) -> list[str]:
    # Commas and conjunctions split only across independently named domains.
    # Keep arithmetic, amount punctuation, company groups and report constraints together.
    parts = []
    question = re.sub(r"(?m)^\s*\d{1,3}[.)]\s+", "", question.strip())
    for sentence in re.split(r"[;\n]+|(?<=[.?!])\s+", question):
        folded = fold_price_text(sentence)
        guidance = (_GUIDANCE.fullmatch(folded.rstrip(" .?!")) if strict_guidance
                    else _GUIDANCE.match(folded))
        if not sentence.strip() or guidance:
            continue
        if parts and re.fullmatch(
            r"(?:gia tang hay giam|chenh (?:nhau )?bao nhieu"
            r"(?: co phieu moi phien| dong moi co phieu)?)\?", folded,
        ):
            parts[-1] += " " + sentence
            continue
        if parts and re.match(r"^(?:ket qua )?co bang\b", folded):
            parts[-1] += " " + sentence
            continue
        if parts and re.match(r"^(?:neu dong hang|chi dung bao cao|dan doan)\b", folded):
            parts[-1] += " " + sentence
            continue
        active = ""
        chunks = re.split(r"(,\s+|\s+và\s+)", sentence, flags=re.IGNORECASE)
        for index in range(0, len(chunks), 2):
            part = chunks[index]
            if not part.strip():
                continue
            left, right = _kind(fold_price_text(active)), _kind(fold_price_text(part))
            if left and right and left != right:
                parts.append(active)
                active = part
            else:
                active = active + chunks[index - 1] + part if active else part
        if active:
            parts.append(active)
    return parts


def _entity(text: str, context: dict, service: str, *, multiple=False) -> list[dict] | None:
    matches = {}
    for row in context.get("entities", []):
        if service not in row.get("services", []) or not row.get("ticker"):
            continue
        for alias in [row["ticker"], *row.get("aliases", [])]:
            label = fold_price_text(str(alias))
            if len(label) >= 3 and re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text):
                matches[row["id"]] = {
                    "mention": alias,
                    "ticker": row["ticker"],
                    "entity_id": row["id"],
                    "provenance": "explicit_user",
                }
    return list(matches.values()) if len(matches) <= (4 if multiple else 1) else None


def _literal_price_entity(match: re.Match, question: str, context: dict) -> dict | None:
    name = match["name"]
    # Match the full subject so a parent ticker cannot capture a different company.
    entities = {
        row["ticker"]: row
        for row in context.get("entities", [])
        if "market" in row.get("services", []) and row.get("ticker")
        and name in {fold_price_text(alias) for alias in (row["ticker"], *row.get("aliases", []))}
        and (match["ticker"] is None or match["ticker"].upper() == row["ticker"])
    }
    if len(entities) != 1:
        return None
    ticker, row = next(iter(entities.items()))
    if not (match["stock"] or match["ticker"]):
        if name == "vnd" or (
            name == ticker.casefold() and ticker in AMBIGUOUS_TICKER_WORDS
            and not re.search(rf"\b{re.escape(ticker)}\b", question)
        ):
            return None
    return {"mention": name, "ticker": ticker, "entity_id": row["id"]}


def recover_literal_market_quote(question: str, context: dict) -> QueryPlan | None:
    """Use the latest daily close for an unqualified quote of one registered issuer."""
    if context.get("selected_report") or len(question) > 400:
        return None
    text = fold_price_text(question).strip(" .?!")
    match = next((match for pattern in _PLAIN_PRICE if (match := pattern.fullmatch(text))), None)
    if not match or not (entity := _literal_price_entity(match, question, context)):
        return None
    task = QueryTask(
        task_id="literal_market_quote", service="market", operation="quote",
        interpreted_question=question,
        entities=[entity],
        metrics=["price_bars.close"], quote_kind="daily_close",
        time_scope={"kind": "latest_available"},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def bind_dated_market_refresh(task: QueryTask, context: dict, *, question: str | None = None) -> QueryTask:
    """Keep explicit daily-close source bounds alongside a question-led SQL task."""
    question = question or task.interpreted_question
    cue = parse_price_request(question)
    if not cue.explicit_close or cue.wants_intraday or not cue.date_tokens or cue.invalid_date:
        return task
    subject = fold_price_text(question)
    if re.search(r"\b(?:gia|dong cua) (?:da )?dieu chinh\b|\badjusted close\b", subject):
        return task
    subject = re.sub(r"\b(?:tu|qua|nguon(?: du lieu)?(?: cua)?|theo(?: du lieu)?|from|via) "
                     r"ssi(?: fcdata)?\b", " ", subject)
    matches = _entity(subject, context, "market", multiple=True)
    if not matches:
        return task
    dates = sorted(set(_dates(question)))
    time_scope = (
        TimeScope(kind="date", date=dates[0]) if len(dates) == 1
        else TimeScope(kind="date_range", start=dates[0], end=dates[-1])
    )
    return task.model_copy(update={
        "entities": [EntityReference.model_validate(match) for match in matches],
        "metrics": ["price_bars.close"],
        "time_scope": time_scope, "quote_kind": "daily_close",
    })


def _dated_market_close(question: str, context: dict) -> QueryTask | None:
    text = fold_price_text(question).strip(" .?!")
    match = _DATED_CLOSE.fullmatch(text)
    cue = parse_price_request(question)
    if not match or not cue.requested_date or cue.wants_intraday or cue.force_refresh:
        return None
    if not (entity := _literal_price_entity(match, question, context)):
        return None
    return QueryTask(
        task_id="literal_market_close", service="market", operation="quote", interpreted_question=question,
        entities=[entity], metrics=["price_bars.close"], quote_kind="daily_close",
        time_scope={"kind": "date", "date": cue.requested_date},
    )


def recover_market_dated_close(question: str, context: dict, *, as_of: datetime) -> QueryPlan | None:
    """Use the published daily bar when an exact, past session was requested."""
    if context.get("selected_report") or len(question) > 400:
        return None
    task = _dated_market_close(question, context)
    if task is None or task.time_scope.date >= as_of.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date():
        return None
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def bind_collector_close_lookup(question: str, context: dict, *, mixed: bool) -> QueryTask | None:
    """Bind a literal single-stock close without changing how the plan runs."""
    candidates = [
        part for part in _parts(question)
        if not re.fullmatch(
            r"(?:neu|ghi|cho biet) (?:ro )?(?:(?:ngay giao dich|don vi)(?: va nguon(?: du lieu)?)?|nguon(?: du lieu)?)",
            fold_price_text(part).strip(" .?!"),
        )
    ]
    if mixed:
        candidates = [*candidates, re.split(r"\s+và\s+", question, maxsplit=1, flags=re.IGNORECASE)[0]]
    if not mixed and len(candidates) != 1:
        return None
    matches = {}
    for part in candidates:
        text = fold_price_text(part).strip(" .?!")
        text = re.sub(r"^cho biet ", "", text)
        text = re.sub(r" (?:dong moi co phieu|vnd/co phieu)$", "", text)
        text = re.sub(
            rf"^(.+?) dong cua (?:o muc nao|bao nhieu) (?:ngay|phien) ({_DATE.pattern})$",
            r"gia dong cua \1 ngay \2", text,
        )
        match = _DATED_CLOSE.fullmatch(text)
        cue = parse_price_request(part)
        if not match or not cue.requested_date or cue.invalid_date or cue.wants_intraday or cue.force_refresh:
            continue
        if entity := _literal_price_entity(match, part, context):
            matches[(entity["ticker"], cue.requested_date)] = QueryTask(
                task_id="collector_close_lookup", service="market", operation="quote",
                interpreted_question=part, entities=[entity], metrics=["price_bars.close"],
                quote_kind="daily_close", time_scope={"kind": "date", "date": cue.requested_date},
            )
    return next(iter(matches.values())) if len(matches) == 1 else None


def bind_collector_comparison(question: str, context: dict, *, as_of: datetime) -> QueryTask | None:
    """Bind the named issuers of a historical price comparison to a common source."""
    text = fold_price_text(question)
    intent = parse_price_request(question)
    if (
        not (intent.is_price_request and intent.requires_history)
        or intent.invalid_date or intent.wants_intraday or intent.force_refresh
        or not re.search(r"\b(?:so sanh|doi chieu|compare|versus)\b", text)
    ):
        return None
    entities = _entity(text, context, "market", multiple=True)
    if not entities or len(entities) < 2:
        return None
    window = market_calendar_month(question, as_of)
    if not window and len(intent.date_tokens) == 2:
        window = tuple(sorted(parse_price_request(token).requested_date for token in intent.date_tokens))
    scope = {"kind": "date_range", "start": window[0], "end": window[1]} if window else {
        "kind": "latest_available",
    }
    return QueryTask(
        task_id="collector_price_comparison", service="market", operation="compare",
        interpreted_question=question, entities=entities, time_scope=scope,
        metrics=["price_bars.close"],
    )


def recover_market_news_close(
    question: str, context: dict, *, as_of: datetime, default_news_mode: str,
    allow_partial: bool = False,
) -> QueryPlan | None:
    """Recover independent saved news and a dated close when explicitly identified."""
    parts = _parts(question, strict_guidance=True)
    if context.get("selected_report") or len(parts) != 2:
        return None
    by_service = {_kind(fold_price_text(part)): part for part in parts}
    if set(by_service) != {"market", "news"}:
        return None
    price, news = by_service["market"], by_service["news"]
    price_text = fold_price_text(price).strip(" .?!")
    news_text = fold_price_text(news)
    news_dates = _dates(news_text)
    if (
        not saved_only_news_requested(news) or not _PUBLISHED_ON.search(news_text)
        or _RELATION.search(price_text)
        or _RELATION.search(news_text) or _ADDITIONAL_REQUEST.search(news_text)
        or len(news_dates) != 1 or news_dates[0] is None
    ):
        return None
    market = _dated_market_close(price, context)
    if market is None and not allow_partial:
        return None
    archived = bounded_news_plan(news, context, as_of=as_of, default_mode=default_news_mode)
    if not archived or archived.tasks[0].time_scope.date != news_dates[0]:
        return None
    market = market or QueryTask(task_id="literal_market_close", service="market", operation="query",
                                 interpreted_question=price)
    tasks = {"market": market, "news": archived.tasks[0]}
    return QueryPlan(original_question=question, action="execute",
                     tasks=[tasks[key] for key in by_service])


def independent_financial_news(
    question: str, context: dict, *, as_of: datetime, ticker: str | None,
) -> tuple[str, QueryTask] | None:
    """Keep a separately stated archive search apart from the full financial clause."""
    if context.get("selected_report") or len(question) > 2000:
        return None
    matches = []
    for boundary in re.finditer(r"[.!?;\n]\s+|\n+", question):
        tail = question[boundary.end():].strip()
        if _INDEPENDENT_NEWS_START.match(fold_price_text(tail)):
            matches.append((question[:boundary.start() + 1].strip(), tail))
    if len(matches) != 1:
        return None
    financial, news = matches[0]
    finance_text = fold_price_text(financial)
    if (
        _kind(finance_text) != "financial" or not has_requested_scope(financial)
        or _kind(fold_price_text(news)) != "news"
    ):
        return None
    tail_financial = re.split(r"[;!?\n]+|\.(?:\s+|$)", finance_text)[1:]
    if _ADDITIONAL_REQUEST.search(finance_text) or any(part.strip() and not (
        _FINANCIAL_OPERAND_GUIDANCE.fullmatch(part.strip())
        or re.match(r"^tinh\s", part.strip())
    ) for part in tail_financial):
        return None
    if any(pattern.search(fold_price_text(part)) for part in (financial, news)
           for pattern in (_RELATION, _LINKED_FINANCIAL_NEWS)):
        return None
    if fold_price_text(news).startswith("tach rieng"):
        news = news.split(":", 1)[1].strip()
    text = fold_price_text(news)
    trailing = re.split(r"[;!?\n]+|\.(?:\s+|$)", text)[1:]
    if (
        len(_dates(text)) != 1 or _ADDITIONAL_REQUEST.search(text)
        or re.search(r"\b(?:tren web|internet|online)\b", text)
        or any(part.strip() and not _ARCHIVE_CITATION_GUIDANCE.fullmatch(part.strip()) for part in trailing)
    ):
        return None
    archived = bounded_news_plan(news, context, as_of=as_of, default_mode="snapshot", ticker=ticker)
    if not archived or archived.tasks[0].time_scope.kind != "date":
        return None
    return financial, archived.tasks[0]


def _dates(text: str) -> list:
    return [parse_price_request(item).requested_date for item in _DATE.findall(text)]


def recover_market_close_comparison(question: str, context: dict) -> QueryPlan | None:
    """Bind one issuer, two exact historical sessions and a chronological close comparison."""
    if context.get("selected_report") or len(question) > 400:
        return None
    text = fold_price_text(question).strip(" .?!")
    match = _CLOSE_COMPARISON.fullmatch(text)
    if not match or not (entity := _literal_price_entity(match, question, context)):
        return None
    days = _dates(text)
    if len(days) != 2 or None in days or days[0] == days[1]:
        return None
    task = QueryTask(
        task_id="literal_close_comparison", service="market", operation="return",
        interpreted_question=question, entities=[entity], metrics=["price_bars.close"],
        quote_kind="daily_close", time_scope={
            "kind": "comparison", "intervals": [{"date": day} for day in sorted(days)],
        },
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def recover_market_session_range(question: str, context: dict) -> QueryPlan | None:
    """Bind an explicit average of per-session (high - low) * 100 / open."""
    if context.get("selected_report") or len(question) > 400:
        return None
    text = fold_price_text(question).strip(" .?!")
    match = _SESSION_RANGE_AVERAGE.fullmatch(text)
    if not match or not (entity := _literal_price_entity(match, question, context)):
        return None
    cutoff = match["cutoff"]
    day = parse_price_request(cutoff).requested_date if cutoff else None
    if cutoff and day is None:
        return None
    task = QueryTask(
        task_id="market_session_range", service="market", operation="aggregate",
        interpreted_question=question, entities=[entity], metrics=["session_range_percent"],
        aggregation="mean", time_scope={"kind": "rolling", "unit": "trading_sessions",
                                       "count": int(match["count"]), "end": day},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def _literal_row_periods(text: str) -> tuple[list[dict], str]:
    text = _VERBAL_DATE.sub(r"\1/\2/\3", text)
    if days := _dates(text):
        if len(days) != 1 or not days[0]:
            return [], text
        return [{"date": days[0]}], _DATE.sub(" ", text)
    quarters = {"i": 1, "ii": 2, "iii": 3, "iv": 4}
    periods = []
    for match in _STATEMENT_PERIOD.finditer(text):
        year = int(match["year"])
        if quarter := match["quarter"]:
            number = int(quarter) if quarter.isdigit() else quarters[quarter]
            first, last = number * 3 - 2, number * 3
        else:
            first, last = 1, 9 if match["months"] in {"chin", "9"} else 6
        periods.append({"start": date(year, first, 1),
                        "end": date(year, last, monthrange(year, last)[1])})
    return periods, _STATEMENT_PERIOD.sub(" ", text)


def _literal_report_calculations(question: str, context: dict) -> QueryPlan | None:
    """Bind explicitly named table rows and same-period comparisons."""
    text = fold_price_text(question)
    prompt = _SOURCE_AMOUNT_SUFFIX.sub("", text.rstrip(" \\")).strip(" .?!")
    entities = _entity(prompt, context, "financial")
    if not entities:
        return None
    issuer = re.escape(fold_price_text(entities[0]["mention"]))
    periods, remainder = _literal_row_periods(prompt)
    if len(periods) != 1 or "date" in periods[0]:
        return None
    period = periods[0]
    remainder = " ".join(remainder.split())
    task_constraints = {}
    if selected := context.get("selected_report"):
        task_constraints["document_id"] = selected["document_id"]

    table_names = "|".join(_STATEMENT_NAMES)
    row_names = "|".join(pattern for pattern, _, _, _ in _EXPLICIT_ROW_METRICS)
    row_request = rf"({row_names}) tren bao cao ({table_names})"
    match = re.fullmatch(
        rf"trong (?:bao cao|bctc) (?:tai chinh )?(rieng|hop nhat) {issuer}\s*,\s*"
        rf"{row_request} va {row_request} (?:lan luot )?la bao nhieu",
        remainder,
    )
    if match and match[2] != match[4]:
        scope = "separate" if match[1] == "rieng" else "consolidated"
        requests = []
        for label, table_name in ((match[2], match[3]), (match[4], match[5])):
            table = _STATEMENT_NAMES[table_name]
            metric = next(
                (metric for pattern, metric, family, _ in _EXPLICIT_ROW_METRICS
                 if family == table and re.fullmatch(pattern, label)),
                None,
            )
            if metric is None:
                return None
            requests.append((metric, table))
        tasks = [
            QueryTask(
                task_id=f"literal_financial_{index}", service="financial", operation="lookup",
                interpreted_question=question, entities=entities, metrics=[metric],
                constraints={**task_constraints, "scope": scope, "table": table},
                time_scope={"kind": "date_range", **period},
            )
            for index, (metric, table) in enumerate(requests, 1)
        ]
        return QueryPlan(original_question=question, action="execute", tasks=tasks)

    labels = {
        pattern: metric for pattern, metric, table, _ in _EXPLICIT_ROW_METRICS
        if table == "income_statement"
    }
    match = re.fullmatch(
        rf"(?:lay )?({'|'.join(labels)}) (?:cua )?{issuer} tru cung ky (?:nam )?(20\d{{2}})",
        remainder,
    )
    if not match:
        return None
    start, end = period["start"], period["end"]
    metric = next(metric for pattern, metric in labels.items() if re.fullmatch(pattern, match[1]))
    prior_year = int(match[2])
    if prior_year >= start.year:
        return None
    prior = {
        "start": start.replace(year=prior_year),
        "end": date(prior_year, end.month, monthrange(prior_year, end.month)[1]),
    }
    task = QueryTask(
        task_id="literal_financial_1", service="financial", operation="calculate",
        interpreted_question=question, entities=entities, metrics=[metric],
        constraints={**task_constraints, "table": "income_statement"},
        time_scope={"kind": "comparison", "intervals": [period, prior]},
        parameters={
            "formula": "subtract", "comparison": "difference",
            "operands": [str(end), str(prior["end"])],
        },
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def _latest_balance_lookup(
    question: str, text: str, entities: list[dict], context: dict,
) -> QueryPlan | None:
    """Default only standalone, unambiguous balance-sheet row requests to latest."""
    [entity] = entities
    issuer = re.escape(fold_price_text(str(entity["mention"])))
    report = r"(?:bao cao(?: tai chinh| tinh hinh tai chinh)?|bctc)"
    prefix = r"(?:cho (?:(?:minh|toi)(?: biet)?|biet) )?"
    amount = r"(?: (?:la )?bao nhieu(?: (?P<unit>trieu dong|trieu vnd|dong|vnd))?)?"
    latest = r"(?: (?:gan|moi) nhat)?"
    for label, metric, code in _BALANCE:
        row = rf"(?:{label})"
        named_row = rf"(?:{row}{latest} (?:cua )?{issuer}|{issuer} (?:co )?{row})"
        optional_code = rf"(?:[ ,(]+(?:dong )?ma(?: dong)? {code}\)?)?"
        basic = rf"{named_row}{optional_code}{latest}"
        scoped = (
            rf"theo {report}(?: (?P<scope>rieng|hop nhat|cong ty me))? "
            rf"(?:cua )?{issuer},? {row}{optional_code}{latest}"
        )
        match = re.fullmatch(
            rf"{prefix}(?:{basic}|{scoped}){amount}{latest}", text.strip(" .?!"),
        )
        if not match:
            continue
        scope = match["scope"]
        constraints = {
            "scope": {"hop nhat": "consolidated", "rieng": "separate",
                      "cong ty me": "separate"}.get(scope, "unspecified"),
            "table": "statement_of_financial_position",
            "row_code": code,
        }
        if unit := match["unit"]:
            constraints["unit"] = "triệu đồng" if unit.startswith("trieu") else "đồng"
        selected = context.get("selected_report")
        if selected and entity.get("ticker") and selected.get("ticker") == entity["ticker"]:
            constraints["document_id"] = selected["document_id"]
        # Banks publish the same accounting concept without the enterprise
        # chart-of-accounts code. Keep a code binding only when explicitly asked.
        if not re.search(r"\bma(?: dong)?\b", text):
            constraints.pop("row_code")
        task = QueryTask(
            task_id="literal_financial_1", service="financial", operation="lookup",
            interpreted_question=question, entities=entities, metrics=[metric],
            constraints=constraints, time_scope={"kind": "latest_available"},
        )
        return QueryPlan(original_question=question, action="execute", tasks=[task])
    return None


def bind_verified_balance_lookup(question: str, context: dict) -> QueryPlan | None:
    """Use a dated balance-sheet row when the selected report confirms its scope."""
    selected = context.get("selected_report") or {}
    if selected.get("metadata_status") != "verified":
        return None
    text = fold_price_text(question).strip(" .?!")
    # Presentation requirements do not add another accounting operation.
    text = re.sub(
        r"[.?!]\s*(?:dan|ghi|neu) (?:ro )?(?:trang(?: nguon)?(?: va don vi)?|don vi)(?: tinh)?$",
        "", text,
    )
    entities = _entity(text, context, "financial")
    if not entities or entities[0]["ticker"] != selected.get("ticker"):
        return None
    issuer = re.escape(fold_price_text(entities[0]["mention"]))
    match = re.fullmatch(
        rf"(?:trong|theo|tu) (?:bao cao(?: tai chinh| tinh hinh tai chinh)?|bctc)"
        rf" (?P<scope>rieng|hop nhat|cong ty me) (?:cua )?{issuer} "
        rf"(?:tai |vao )?(?:ngay )?(?P<day>{_DATE.pattern})\s*[,:\-]?\s*"
        r"(?P<label>.+?)\s*[\s(]+ma(?: so| dong)?\s+(?P<code>\d{2,4})\)?"
        r" (?:la )?bao nhieu(?: (?:dong|vnd))?",
        text,
    )
    if not match:
        return None
    scope = "consolidated" if match["scope"] == "hop nhat" else "separate"
    if scope != selected.get("scope"):
        return None
    day = parse_price_request(match["day"]).requested_date
    if day is None:
        return None
    document = next(
        (entry for entry in context.get("documents", []) if entry["id"] == selected["document_id"]),
        None,
    )
    if document is None or day.isoformat() not in {
        document.get("edition_end"), *document.get("instant_dates", []),
        (document.get("report_period") or {}).get("end"),
    }:
        return None
    metric = next(
        (label for pattern, label, code in _BALANCE
         if code == match["code"] and re.fullmatch(pattern, match["label"])),
        None,
    )
    if metric is None:
        return None
    task = QueryTask(
        task_id="verified_balance_lookup", service="financial", operation="lookup",
        interpreted_question=question, entities=entities, metrics=[metric],
        time_scope={"kind": "date", "date": day},
        constraints={"scope": scope, "table": "statement_of_financial_position",
                     "row_code": match["code"], "document_id": selected["document_id"]},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def recover_literal_financial_plan(question: str, context: dict) -> QueryPlan | None:
    """Resolve standalone requests whose row and periods are named literally."""
    if len(question) > 2000:
        return None
    if plan := _literal_report_calculations(question, context):
        return plan
    parts = _parts(question)
    # A follow-up sentence naming the row and column is still part of the lookup.
    if len(parts) == 2 and re.fullmatch(
        r"(?:lay )?dong ma \d+(?:, cot [a-z ]+)?[.!]?",
        fold_price_text(parts[1]),
    ):
        parts = [" ".join(parts)]
    if len(parts) != 1:
        return None
    if narrative := _recover_report_narrative(question, context):
        return QueryPlan(original_question=question, action="execute", tasks=[narrative])
    text = fold_price_text(parts[0])
    if (re.search(_PRICE, text) or re.search(_NEWS, text)
            or _RELATION.search(fold_price_text(question))):
        return None
    if re.search(r"\b(?:truoc|sau|gan|quanh|tu) ngay\b", text):
        return None
    entities = _entity(text, context, "financial")
    if entities is not None and not entities:
        # Keep a literal unsupported ticker distinguishable from no issuer.
        # The same complete grammar must still match, and only the report
        # registry may bind a company to a source.
        for ticker in dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9]{2,5}\b", question)):
            unresolved = [{"mention": ticker, "provenance": "explicit_user"}]
            if latest := _latest_balance_lookup(question, text, unresolved, context):
                return latest
    if not entities:
        return None
    if latest := _latest_balance_lookup(question, text, entities, context):
        return latest
    if not re.search(r"\b(?:bao nhieu|cho (?:biet|minh|toi))\b", text):
        return None
    rows = [(pattern, metric, table, code) for pattern, metric, table, code in _EXPLICIT_ROW_METRICS
            if re.search(rf"\b{pattern}\b", text)]
    if len(rows) != 1:
        return None
    pattern, metric, table, code = rows[0]
    periods, remainder = _literal_row_periods(text)
    if not 1 <= len(periods) <= 2 or any(
        ("date" in period) != (table == "statement_of_financial_position") for period in periods
    ):
        return None
    # Decline mixed measurements, alternate report tables, arithmetic, and
    # qualifiers outside this literal grammar. The planner still handles them.
    remainder = re.sub(rf"\b{pattern}\b", " ", remainder)
    if len(periods) == 2:
        remainder = re.sub(r"\bva\b", " ", remainder, count=1)
    row_codes = set(re.findall(r"\bma(?: dong)?\s+(\d+)\b", remainder))
    remainder = re.sub(r"\bma(?: dong)?\s+\d+\b", " ", remainder)
    if row_codes and (len(row_codes) != 1 or code and row_codes != {code}):
        return None
    if re.search(
        r"\d|\b(?:va|hoac|hay|cung ky|nam truoc|ky truoc|so voi|so sanh|chenh|"
        r"tru|chia|ty le|ty trong|chiem|gap|tang|giam|uoc tinh|du kien|ngoai te|usd|ty dong|"
        r"rui ro tien te|luu chuyen tien te|giai thich|tu van)\b|%",
        remainder,
    ):
        return None
    if table == "income_statement" and re.search(r"\b(?:can doi|tinh hinh tai chinh)\b", text):
        return None
    if table != "income_statement" and "ket qua hoat dong kinh doanh" in text:
        return None
    scopes = {scope for token, scope in (
        (r"(?:bao cao(?: tai chinh)?|bctc) rieng|rieng(?! quy)|cong ty me", "separate"),
        ("hop nhat", "consolidated"),
    ) if re.search(rf"\b(?:{token})\b", text)}
    if len(scopes) > 1:
        return None
    constraints = {"scope": next(iter(scopes), "unspecified"), "table": table,
                   "row_code": next(iter(row_codes), None)}
    columns = re.findall(r"\bcot (?:so )?(ky nay|dau ky|cuoi ky|tong cong|usd|ky truoc)\b", text)
    if "cot " in text and len(columns) != 1:
        return None
    if columns:
        constraints["column"] = {"ky nay": "Kỳ này", "dau ky": "Số đầu kỳ",
                                 "cuoi ky": "Số cuối kỳ", "tong cong": "Tổng cộng",
                                 "usd": "USD", "ky truoc": "Kỳ trước"}[columns[0]]
    if re.search(r"\btrieu (?:dong|vnd)\b", text):
        constraints["unit"] = "triệu đồng"
    elif re.search(r"\bbao nhieu (?:dong|vnd)\b", text):
        constraints["unit"] = "đồng"
    if selected := context.get("selected_report"):
        constraints["document_id"] = selected["document_id"]
    if len(periods) == 2:
        if periods[0] == periods[1] or columns:
            return None
        operation = "compare"
        time_scope = {"kind": "comparison", "intervals": periods}
        parameters = {"comparison": "side_by_side"}
    else:
        operation, parameters = "lookup", {}
        time_scope = {"kind": "date" if "date" in periods[0] else "date_range", **periods[0]}
    task = QueryTask(
        task_id="literal_financial_1", service="financial", operation=operation,
        interpreted_question=question, entities=entities, metrics=[metric], constraints=constraints,
        time_scope=time_scope, parameters=parameters,
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def _market_days(text: str) -> list:
    days = _dates(text)
    if len(days) == 1 and days[0]:
        # A common shorthand supplies the year on the second date.
        match = re.search(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])", text)
        if match:
            try:
                first = date(days[0].year, int(match[2]), int(match[1]))
            except ValueError:
                return [None]
            return [first, days[0]]
    return days


def _market_fields(part: str, text: str, context: dict, entities: list[dict]) -> dict | None:
    cue = parse_price_request(part)
    days = _market_days(text)
    if any(day is None for day in days) or len(days) > 2:
        return None
    kinds = [
        key for key, pattern in (
            ("close", r"\bdong cua\b"), ("open", r"\bmo cua\b"),
            ("high", r"\bgia cao nhat\b"), ("low", r"\bgia thap nhat\b"),
            ("volume", r"\bkhoi luong\b"), ("value", r"\bgia tri giao dich\b"),
        ) if re.search(pattern, text)
    ]
    unsupported = r"\b(?:dieu chinh|lam tron|ngoai te|usd|toi thieu|it nhat)\b"
    if len(kinds) > 1 or re.search(unsupported, text):
        return None
    if not days and cue.wants_today:
        days = [datetime.fromisoformat(context["calendar_anchor"]).astimezone(
            ZoneInfo("Asia/Ho_Chi_Minh")
        ).date()]
    scope = {"kind": "date", "date": days[0]} if len(days) == 1 else {"kind": "latest_available"}
    base = {"constraints": {"refresh": cue.force_refresh}}
    trade = re.search(r"\b(?:gia khop|gia vua khop)\b", text)
    if trade and not kinds and len(days) <= 1 and len(entities) <= 1:
        if not days and not re.search(r"\bgan nhat\b", text):
            scope = {"kind": "date", "date": datetime.fromisoformat(
                context["calendar_anchor"]
            ).astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()}
        return {**base, "operation": "quote", "metrics": ["quote_events.price"],
                "quote_kind": "matched_trade", "time_scope": scope}
    if not kinds and not re.search(r"\bsma\s*\d+\b", text):
        return None
    metric = kinds[0] if kinds else "close"
    if len(days) == 2:
        scope = {"kind": "date_range", "start": min(days), "end": max(days)}
        if re.search(r"\b(?:tru|bot)\b", text):
            if days[0] == days[1] or len(entities) > 1:
                return None
            return {**base, "operation": "calculate", "metrics": [f"price_bars.{metric}"],
                    "parameters": {"formula": "subtract"}, "time_scope": {
                        "kind": "comparison", "intervals": [{"date": day} for day in days],
                    }}
        if re.search(r"\b(?:lech nhau|chenh nhau|chenh lech)\b", text) and len(entities) <= 1:
            if days[0] == days[1] or "%" in text or "phan tram" in text:
                return None
            return {**base, "operation": "calculate", "metrics": [f"price_bars.{metric}"],
                    "parameters": {"formula": "subtract"}, "time_scope": scope}
    if "%" in text or re.search(r"\bphan tram\b", text):
        if len(days) != 2 or metric != "close" or len(entities) > 1:
            return None
        return {**base, "operation": "return", "metrics": ["price_bars.close"], "time_scope": scope}
    if indicator := re.search(r"\bsma\s*(\d{1,3})\b", text):
        if len(days) != 1 or len(entities) > 1 or not int(indicator[1]):
            return None
        return {**base, "operation": "indicator", "metrics": ["sma"],
                "parameters": {"period": int(indicator[1])}, "time_scope": scope}
    window = re.search(r"\b(\d{1,3})\s+(?:phien|phien giao dich)\b", text)
    if window and len(days) <= 1:
        if not int(window[1]):
            return None
        scope = {"kind": "rolling", "count": int(window[1]), "unit": "trading_sessions",
                 **({"end": days[0]} if days else {})}
    stats = [
        operator for operator, words in (
            ("mean", "trung binh|binh quan"), ("sum", "tong gia tri|tong khoi luong"),
            ("min", "thap nhat"), ("max", "cao nhat"),
        ) if re.search(rf"\b(?:{words})\b", text)
    ]
    if len(stats) == 1 and (window or len(days) == 2):
        return {**base, "operation": "compare" if len(entities) > 1 else "aggregate",
                "metrics": [f"price_bars.{metric}"], "aggregation": stats[0], "time_scope": scope,
                "parameters": {"comparison": "difference" if len(entities) > 1 else "none"}}
    if len(days) == 2 and re.search(r"\b(?:liet ke|tung phien|lich su)\b", text) and not stats:
        return {**base, "operation": "history", "metrics": [f"price_bars.{metric}"],
                "time_scope": scope}
    if (
        len(entities) <= 1 and metric == "close" and len(days) <= 1
        and not (window or stats or cue.is_date_range or cue.requires_history or cue.wants_intraday)
        and not _COMPLEX_PRICE.search(text)
    ):
        return {**base, "operation": "quote", "metrics": ["price_bars.close"],
                "quote_kind": "daily_close", "time_scope": scope}
    return None


def _financial_fields(text: str, day, entities: list[dict]) -> dict | None:
    labels = [
        (pattern, label, code)
        for pattern, label, code in _BALANCE
        if re.search(rf"\b{pattern}\b", text)
    ]
    if not day or _RELATION.search(text):
        return None
    if not labels:
        return _explicit_financial_row(text)
    if re.search(r"\b(?:ty dong|usd|ngoai te|phan tram|luy ke)\b", text):
        return None
    if re.search(
        r"\b(?:loi nhuan|doanh thu|dong tien|no ngan han|no dai han|"
        r"tai san dai han|tai san ngan han|ty le|ty trong|bien dong)\b",
        text,
    ):
        return None
    named_codes = set(re.findall(r"\bma(?: dong)?\s+(\d+)\b", text))
    if named_codes - {item[2] for item in labels}:
        return None
    constraints = {"table": "statement_of_financial_position"}
    if re.search(r"\b(?:hop nhat|consolidated)\b", text):
        constraints["scope"] = "consolidated"
    elif re.search(r"\b(?:rieng|cong ty me|standalone)\b", text):
        constraints["scope"] = "separate"
    operands = []
    for index, (pattern, label, _) in enumerate(labels):
        match = re.search(rf"\b{pattern}\b", text)
        operands.append((match.start(), index, label))
    metrics = [label for _, _, label in sorted(operands)]
    if len(labels) == 1 and not re.search(r"\b(?:tru|cong voi|chia|chenh|co bang)\b", text):
        constraints["row_code"] = labels[0][2]
        if re.search(r"\btrieu (?:dong|vnd)\b", text):
            constraints["unit"] = "triệu đồng"
        if column := _balance_column(text):
            constraints["column"] = column
        return {"operation": "lookup", "metrics": metrics, "constraints": constraints}
    if len(labels) in {2, 3}:
        ordered = [labels[index][0] for _, index, _ in sorted(operands)]
        issuer = re.escape(fold_price_text(entities[0]["mention"])) if entities else ""
        suffix = rf"(?:\s+(?:cua\s+)?{issuer})?" if issuer else ""
        expression = (
            rf"\b{ordered[0]}{suffix}(?:\s*\(ma(?: dong)?\s+\d+\))?"
            rf"\s+(?:tru|bot)\s+{ordered[1]}\b"
        )
        if not re.search(expression, text):
            return None
        equality = len(labels) == 3 and re.search(
            rf"\b(?:co bang|bang voi|bang)\s+(?:dong\s+)?{ordered[2]}\b", text
        )
        if len(labels) == 3 and not equality:
            return None
        return {
            "operation": "calculate",
            "metrics": metrics,
            "constraints": constraints,
            "parameters": {
                "formula": "subtract",
                "operands": metrics,
                "comparison": "equals" if equality else "none",
            },
        }
    return None


def _balance_column(text: str) -> str | None:
    match = re.search(r"\bcot (?:so )?(dau ky|cuoi ky|tong cong|usd)\b", text)
    return {"dau ky": "Số đầu kỳ", "cuoi ky": "Số cuối kỳ", "tong cong": "Tổng cộng",
            "usd": "USD"}[match[1]] if match else None


def _explicit_financial_row(text: str) -> dict | None:
    if re.search(r"\b(?:tru|chenh|so sanh|ty dong|luy ke|loi nhuan|dong tien thuan)\b", text):
        return None
    constraints = {}
    if re.search(r"\b(?:rieng|cong ty me)\b", text):
        constraints["scope"] = "separate"
    if re.search(r"\bhop nhat\b", text):
        if constraints.get("scope"):
            return None
        constraints["scope"] = "consolidated"
    if re.search(r"\btrieu (?:dong|vnd)\b", text):
        constraints["unit"] = "triệu đồng"
    if column := _balance_column(text):
        constraints["column"] = column
    named = set(re.findall(r"\bma(?: dong)?\s+(\d+)\b", text))
    metrics = [label for phrase, label in (
        (r"phai thu ngan han (?:cua )?khach hang", "phải thu ngắn hạn của khách hàng"),
        (r"tai san dai han", "tài sản dài hạn"),
        (r"tien gui tai ngan hang nha nuoc", "tiền gửi tại Ngân hàng Nhà nước"),
        (r"tien gui (?:cua )?khach hang", "tiền gửi của khách hàng"),
    ) if re.search(rf"\b{phrase}\b", text)]
    if len(metrics) != 1 or len(named) > 1:
        return None
    if named:
        constraints["row_code"] = next(iter(named))
    if "rui ro tien te" in text:
        if not column:
            return None
        constraints["table"] = "currency_risk"
    elif "bang can doi" in text or "tinh hinh tai chinh" in text:
        constraints["table"] = "statement_of_financial_position"
    return {"operation": "lookup", "metrics": metrics, "constraints": constraints}


def _cash_flow_difference(text: str) -> dict | None:
    if "bao cao luu chuyen tien te" not in text or not re.search(r"\btru\b", text):
        return None
    labels = [label for phrase, label in (
        ("luu chuyen tien thuan trong ky", "lưu chuyển tiền thuần trong kỳ"),
        ("tien vay ngan han, dai han nhan duoc", "tiền vay ngắn hạn, dài hạn nhận được"),
    ) if phrase in text]
    row = re.search(r"\bma(?: dong)?\s+(\d+)\b", text)
    before, after = re.split(r"\btru\b", text, maxsplit=1)
    first, second = _CUMULATIVE.search(before), _CUMULATIVE.search(after)
    if len(labels) != 1 or not row or not first or _DATE.search(text):
        return None
    if re.search(r"\b(?:trieu|ty|phan tram|chia|hop nhat)\b", text):
        return None
    same = re.search(r"\bcung ky (?:nam )?(20\d{2})\b", after)
    if not second and not same:
        return None
    terms = [(int(first[1]), int(first[2])), (int(second[1]), int(second[2]))
             if second else (int(first[1]), int(same[1]))]
    if len(set(terms)) != 2 or any(not 1 <= months <= 12 for months, _ in terms):
        return None
    periods = [{"start": date(year, 1, 1), "end": date(year, months, monthrange(year, months)[1])}
               for months, year in terms]
    return {
        "operation": "calculate", "metrics": labels,
        "time_scope": {"kind": "comparison", "intervals": periods},
        "parameters": {
            "formula": "subtract", "operands": [str(period["end"]) for period in periods],
        },
        "constraints": {"table": "cash_flow", "row_code": row[1],
                        "scope": "separate" if "bao cao luu chuyen tien te rieng" in text
                        else "unspecified"},
    }


def _balance_difference(text: str, days: list) -> dict | None:
    if len(days) != 2 or days[0] == days[1] or "bang can doi" not in text:
        return None
    left, marker, right = text.partition(" tru ")
    if not marker or len(_dates(left)) != 1 or len(_dates(right)) != 1:
        return None
    if not re.match(r"(?:so |ngay |tai )*(?:\d{1,2}/|20\d{2}-)", right):
        return None
    target = _explicit_financial_row(left)
    if not target or re.search(r"\b(?:phan tram|ty dong|usd|ngoai te)\b", right):
        return None
    if re.search(r"\btrieu (?:dong|vnd)\b", right):
        target["constraints"]["unit"] = "triệu đồng"
    return {
        **target,
        "operation": "calculate",
        "parameters": {"formula": "subtract", "operands": [str(day) for day in days]},
        "time_scope": {"kind": "comparison", "intervals": [{"date": day} for day in days]},
    }


def _news_fields(text: str, part: str, context: dict) -> dict | None:
    if re.search(r"\b(?:so voi|lan truoc|truoc do|lich su|theo dong thoi gian|tu ngay)\b", text):
        return None
    rolling = re.search(r"\b(\d{1,2}) ngay qua\b", text)
    if _DATE.search(text) or re.search(r"\b(?:tuan|thang)\b", text):
        return None
    if not rolling and re.search(r"\b\d+ ngay\b", text):
        return None
    source_mode = infer_news_mode(part)
    if re.search(r"\b(?:tin trong kho|tin da luu|kho tin|kho da luu)\b", text):
        source_mode = "snapshot"
    if context.get("as_of") or context.get("snapshot_id"):
        source_mode = "snapshot"
    elif context.get("source_mode") in {"live", "saved", "snapshot"}:
        source_mode = context["source_mode"]
    constraints = {"source_mode": source_mode or "live"}
    awards = re.search(r"\b(?:hang muc giai thuong|giai thuong) cua ([^?.;,]+)", text)
    if not awards:
        awards = re.search(
            r"(?:^|,\s*|\b(?:cho minh|cho toi|kiem tra)\s+)([^?,.;]+?)"
            r"\s+(?:duoc vinh danh|duoc trao|dat|nhan)\s+(?:o\s+)?hang muc\b",
            text,
        )
    topic = awards or re.search(r"\b(?:tin tuc|tin moi|bai bao)\s+ve\s+([^?.;,]+)", text)
    if topic:
        name = re.split(r"\b(?:theo tin|trong kho|da luu|dan|cho biet)\b", topic[1], maxsplit=1)[0]
        name = name.strip()
        if awards:
            name = re.sub(
                r"^(?:trong|chi dung|theo) kho(?: tin)? da luu\s*[:,]?\s*",
                "", name,
            )
        if not 2 <= len(name.split()) <= 12 or len(name) > 160:
            return None
        constraints["event"] = name
        if awards:
            constraints["topics"] = ["giải thưởng"]
            if re.search(r"\bhang muc\b", text):
                constraints["topics"].append("hạng mục")
        return {"operation": "verify", "constraints": constraints}
    if re.search(r"\b(?:moi nhat|gan day|co tin gi|tin moi|tin tuc)\b", text):
        result = {"operation": "latest", "constraints": constraints}
        if rolling and 1 <= int(rolling[1]) <= 31:
            result["time_scope"] = {
                "kind": "rolling", "unit": "calendar_days", "count": int(rolling[1]),
            }
        elif rolling:
            return None
        return result
    return None


def _task(part: str, context: dict, index: int) -> QueryTask | None:
    if len(part) > 2000:
        return None
    text = fold_price_text(part)
    service = _kind(text)
    if service is None or _RELATION.search(text):
        return None
    entities = _entity(text, context, service, multiple=service == "market")
    if entities is None:
        return None
    if service == "market":
        if not (fields := _market_fields(part, text, context, entities)):
            return None
        return QueryTask(
            task_id=f"recovery_{index}", service=service, entities=entities,
            interpreted_question=part, **fields,
        )
    days = _dates(text)
    if entities is None or len(days) > 2 or any(day is None for day in days):
        return None
    scope = {"kind": "date", "date": days[0]} if days else {"kind": "latest_available"}
    if service == "financial":
        fields = (
            _balance_difference(text, days) if len(days) == 2
            else _financial_fields(text, days[0] if days else None, entities)
        )
        if not fields:
            fields = _cash_flow_difference(text)
        if not fields:
            return None
        if selected := context.get("selected_report"):
            fields["constraints"]["document_id"] = selected["document_id"]
    else:
        if not entities or not (fields := _news_fields(text, part, context)):
            return None
        if fields["operation"] == "verify":
            scope = {"kind": "unspecified"}
    return QueryTask(
        task_id=f"recovery_{index}",
        service=service,
        entities=entities,
        interpreted_question=part,
        time_scope=fields.pop("time_scope", scope),
        **fields,
    )


def recover_explicit_plan(question: str, context: dict) -> tuple[QueryPlan | None, bool]:
    """Return only recognized clauses and flag any unsupported user requests."""
    if narrative := _recover_report_narrative(question, context):
        return QueryPlan(original_question=question, action="execute", tasks=[narrative]), False
    parts = _parts(question)
    if not parts or len(parts) > 4:
        return None, False
    tasks = [task for index, part in enumerate(parts, 1) if (task := _task(part, context, index))]
    if not tasks:
        return None, False
    unresolved = [task for task in tasks if not task.entities]
    for task in unresolved:
        task.missing_fields = ["entity"]
    clarification = (
        {
            "fields": ["entity"],
            "question": "Bạn muốn xem dữ liệu của công ty hoặc mã cổ phiếu nào?",
            "task_ids": [task.task_id for task in unresolved],
        }
        if unresolved
        else None
    )
    return QueryPlan(
        original_question=question,
        action="clarify" if unresolved else "execute",
        tasks=tasks,
        clarification=clarification,
    ), len(tasks) < len(parts)


def recover_independent_sources(
    question: str, context: dict, *, as_of: datetime, default_news_mode: str,
) -> tuple[QueryPlan | None, list[tuple[str, str]]]:
    """Recover express, independent requests without widening their source scope."""
    text = fold_price_text(question)
    if (context.get("selected_report") or _RELATION.search(text)
            or _LINKED_FINANCIAL_NEWS.search(text) or re.search(
                r"\b(?:ma do|co phieu do|cong ty do|dua vao|roi tu|sau do)\b", text,
            )):
        return None, []
    parts = _parts(question, strict_guidance=True)
    source_directives = [
        part for part in parts
        if re.fullmatch(
            r"(?:chi (?:doc|dung|tra cuu)(?: trong)? kho(?: tin)?(?: da luu)?|khong (?:tim|tra cuu)(?: them)?(?: tren)? web)",
            fold_price_text(part).strip(" .!?:"),
        )
    ]
    parts = [part for part in parts if part not in source_directives]
    issuer = None
    if parts and (intro := re.fullmatch(
        r"(?:cho (?:minh|toi|tui) |hay )?(?:hai|ba|bon|[234]) y rieng ve (.+)",
        fold_price_text(parts[0]).strip(" .!?:"),
    )):
        registered = {
            row["ticker"] for row in context.get("entities", []) if row.get("ticker")
            and intro[1] in {fold_price_text(alias) for alias in (row["ticker"], *row.get("aliases", []))}
        }
        if len(registered) != 1:
            return None, []
        issuer = registered.pop()
        parts = parts[1:]
    services = [_kind(fold_price_text(part)) for part in parts]
    if not 2 <= len(parts) <= 4 or len(set(services) - {None}) < 2:
        return None, []
    if any(service is None for service in services):
        return None, []
    scoped_context = {
        **context,
        **({"source_mode": "saved"} if source_directives else {}),
    }
    local_day = as_of.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    tasks, skipped = [], []
    for index, (part, service) in enumerate(zip(parts, services, strict=True), 1):
        if issuer and _entity(fold_price_text(part), scoped_context, service, multiple=True) == []:
            part = f"{issuer} {part}"
        if service == "news":
            news = (
                None if source_directives and explicit_web_news_requested(part)
                else bounded_news_plan(part, scoped_context, as_of=as_of, default_mode=default_news_mode)
            )
            task = news.tasks[0] if news and len(news.tasks) == 1 else None
        else:
            task = _task(part, scoped_context, index)
        if (task is None or task.service != service or not task.entities
                or task.missing_fields or task.depends_on
                or service == "market" and (
                    task.operation != "quote" or task.time_scope.kind != "date"
                    or task.quote_kind != "daily_close" or task.time_scope.date >= local_day
                )
                or service == "financial" and (
                    task.operation != "lookup" or task.time_scope.kind != "date"
                    or task.constraints.scope == "unspecified"
                )):
            skipped.append((service, part))
            continue
        tasks.append(task.model_copy(update={"task_id": f"recovery_{index}"}))
    if not tasks:
        return None, []
    return QueryPlan(original_question=question, action="execute", tasks=tasks), skipped


def _recover_report_narrative(question: str, context: dict) -> QueryTask | None:
    """Pass a clear standalone disclosure question directly to the registered report reader."""
    text = fold_price_text(question)
    if len(question) > 2000 or not re.search(r"\b(?:thuyet minh|bao cao tai chinh|bctc)\b", text):
        return None
    fx_policy = (
        "thuyet minh" in text
        and re.search(r"\b(?:danh gia lai|quy doi)\b", text)
        and re.search(r"\bty gia (?:nao|gi)\b", text)
        and "tien te co goc ngoai te" in text
    )
    land_policy = (
        "thuyet minh" in text and "quyen su dung dat" in text
        and re.search(r"\b(?:xu ly|hach toan|ghi nhan)\b", text)
        and re.search(r"\b(?:the nao|nhu the nao)\b", text)
    )
    if (re.search(_PRICE, text) or re.search(_NEWS, text)
            or re.search(_BALANCE_TERMS, text) and not fx_policy):
        return None
    if re.search(
        r"\b(?:bao nhieu|so du|chenh lech|so sanh|so voi|ky truoc|ty le|"
        r"gia co phieu|thi truong|phan tich ky thuat|khuyen nghi)\b", text,
    ):
        return None
    if not (fx_policy or land_policy) and not re.search(
        r"\b(?:cong bo|trinh bay|phuong phap|nguyen tac|chinh sach|khau hao|phan bo)\b", text,
    ):
        return None
    if not disclosure_subjects(question) or not re.search(r"\b20\d{2}\b", text):
        return None
    entities = _entity(text, context, "financial")
    if not entities:
        return None
    scope = "unspecified"
    if re.search(r"\b(?:rieng|cong ty me)\b", text):
        scope = "separate"
    if re.search(r"\bhop nhat\b", text):
        if scope != "unspecified":
            return None
        scope = "consolidated"
    selected = (context.get("selected_report") or {}).get("document_id")
    documents = [
        document for document in context.get("documents", [])
        if document.get("ticker") == entities[0]["ticker"]
        and (not selected or document["id"] == selected)
        and (scope == "unspecified" or document.get("scope") == scope)
        and report_calendar_matches(question, document.get("report_period") or {})
    ]
    if len(documents) != 1:
        return None
    return QueryTask(
        task_id="recovery_1", service="financial", operation="narrative", entities=entities,
        interpreted_question=question,
        constraints={"document_id": documents[0]["id"], "scope": scope},
    )


def recover_company_reply(question: str, pending: QueryPlan, context: dict) -> QueryPlan | None:
    """Bind a bare, catalog-exact company reply to the owned pending plan."""
    clarification = pending.clarification
    if not clarification or clarification.fields != ["entity"]:
        return None
    text = fold_price_text(question).strip(" .!?;")
    allowed = {task.service for task in pending.tasks if task.task_id in clarification.task_ids}
    matches = [row for row in context.get("entities", []) if allowed <= set(row.get("services", []))
               and any(fold_price_text(str(alias)) == text for alias in row.get("aliases", []))]
    if len(matches) != 1 or not allowed:
        return None
    plan = pending.model_copy(deep=True)
    plan.clarification.options = [{"label": question.strip(), "value": matches[0]["id"]}]
    try:
        return apply_plan_choice(plan, 0, context, question)
    except InvalidPlanChoice:
        return None


def recover_financial_equality(plan: QueryPlan) -> None:
    """Keep an explicit third metric when older planner outputs omit the comparison."""
    for task in plan.tasks:
        parameters = task.parameters
        if (
            task.service != "financial"
            or task.operation != "calculate"
            or task.depends_on
            or parameters.formula != "subtract"
            or parameters.comparison != "none"
            or len(task.metrics) != 3
            or parameters.operands != task.metrics[:2]
        ):
            continue
        target = re.escape(fold_price_text(task.metrics[2]))
        equality = rf"\b(?:co bang|bang voi|bang)\s+(?:dong\s+)?{target}\b"
        if all(
            re.search(equality, fold_price_text(text))
            for text in (
                task.interpreted_question,
                plan.original_question,
            )
        ):
            parameters.operands = list(task.metrics)
            parameters.comparison = "equals"


def bind_literal_news_categories(plan: QueryPlan, explicit: QueryPlan | None) -> set[str]:
    """Keep an explicitly named award category tied to a directly citable source."""
    if not explicit or plan.action != "execute":
        return set()
    literal = [task for task in explicit.tasks if "hạng mục" in task.constraints.topics]
    planned = [task for task in plan.tasks if task.service == "news"]
    if len(literal) != 1 or len(planned) != 1:
        return set()
    source, task = literal[0], planned[0]
    if (
        {entity.ticker for entity in source.entities} != {entity.ticker for entity in task.entities}
        or task.operation not in {"verify", "latest"}
        or task.time_scope.kind not in {"unspecified", "latest_available"}
    ):
        return set()
    task.operation = "verify"
    task.time_scope = source.time_scope
    task.constraints.event = source.constraints.event
    task.constraints.topics = source.constraints.topics
    task.constraints.source_mode = source.constraints.source_mode
    # Use the literal clause so evidence search never sees a rewritten product name.
    task.interpreted_question = source.interpreted_question
    return {task.task_id}


def recover_saved_award_plan(question: str, context: dict) -> QueryPlan | None:
    """Route a complete, explicit saved-source award lookup without waiting on the model."""
    if not re.match(
        r"^(?:trong|chi dung|theo) kho(?: tin)? da luu\b", fold_price_text(question),
    ):
        return None
    plan, partial = recover_explicit_plan(question, context)
    if not plan or partial or plan.action != "execute" or len(plan.tasks) != 1:
        return None
    [task] = plan.tasks
    if (
        task.service == "news" and task.operation == "verify"
        and task.constraints.source_mode in {"snapshot", "saved"}
        and "hạng mục" in task.constraints.topics and task.constraints.event
    ):
        return plan
    return None


def _named_corporate_event_plan(question: str, context: dict) -> QueryPlan | None:
    text = fold_price_text(question)
    scope = named_news_scope(question)
    if (
        not scope or not coverage_requirements(question)
        or context.get("selected_report")
        or re.search(
            rf"{_PRICE}|{_REPORT}|{_RELATION.pattern}|"
            r"\b(?:thi truong|gia co phieu|rsi|eps|loi nhuan|doanh thu|lai suat|"
            r"bao cao thuong nien|chia bang co phieu|so voi lan truoc)\b", text,
        )
    ):
        return None
    clauses = [fold_price_text(part).strip(" .?!") for part in _parts(question)]
    clauses = [part for part in clauses if part not in {
        "chi doc kho", "chi dung kho", "chi dung tin da luu",
    }]
    if len(clauses) != 1 and not (
        len(clauses) == 2 and scope.project and scope.evolution
        and re.fullmatch(
            r"(?:va )?(?:sau do |roi )?(?:co (?:cong bo |nguon )?xac nhan |da )"
            r"(?:hoan thanh|hoan tat|van hanh|dua vao van hanh)(?: (?:chua|khong))?",
            clauses[1],
        )
    ):
        return None
    entities = _entity(text, context, "news")
    if not entities:
        return None
    days = _dates(text)
    bounds = named_news_month_range(question)
    if days:
        if len(days) != 2 or None in days or days[0] > days[1] or not re.search(
            r"\b(?:tu|trong khoang)\b.+\b(?:den|toi)\b", text,
        ):
            return None
        bounds = days
    if not bounds and scope.action_year and not re.search(
        r"\b(?:thang|quy|tuan)\s+\d", text,
    ):
        bounds = (date(scope.action_year, 1, 1), date(scope.action_year, 12, 31))
    if not bounds and re.search(
        r"\b(?:hom nay|hom qua|gan day|tin moi|(?:tuan|thang|quy|nam) (?:nay|truoc)|"
        r"(?:thang|quy|tuan) \d|\d+ (?:ngay|thang|nam) qua|"
        r"(?:tu|truoc|sau|den|vao|trong) (?:ngay |nam )?\d)\b", text,
    ):
        return None
    task = QueryTask(
        task_id="literal_news_1", service="news",
        operation="evolution" if scope.evolution else "latest",
        interpreted_question=question, entities=entities,
        constraints={
            "event": scope.label,
            "source_mode": infer_news_mode(question, assume_news=True) or "auto",
        },
        time_scope=(
            {"kind": "date_range", "start": bounds[0], "end": bounds[1]} if bounds
            else {"kind": "unspecified"}
        ),
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def _saved_news_lookup(question: str, context: dict) -> QueryPlan | None:
    """Preserve an explicit saved-source lookup when its subject and event are clear."""
    prefix = re.match(
        r"^(?:(?:theo|trong) (?:kho tin|tin da luu)|chi (?:dung|doc) (?:kho tin|tin da luu))"
        r"(?:[,.:]\s*|\s+)", fold_price_text(question),
    )
    if not prefix or len(_parts(question)) != 1:
        return None
    body = prefix.string[prefix.end():].strip(" .?!")
    scope = {"kind": "latest_available"}
    if len(days := _dates(body)) == 2 and all(days) and days[0] <= days[1] and re.match(
        rf"^tu {_DATE.pattern} den {_DATE.pattern}(?:,| )", body,
    ):
        scope = {"kind": "date_range", "start": days[0], "end": days[1]}
        body = re.sub(rf"^tu {_DATE.pattern} den {_DATE.pattern}[, ]+", "", body)
    elif len(days) == 1 and days[0] and re.search(rf"\bngay {_DATE.pattern}$", body):
        scope = {"kind": "date", "date": days[0]}
        body = re.sub(rf"\bngay {_DATE.pattern}$", "", body).rstrip()
    elif days:
        return None
    elif recent := re.match(r"^trong thang (\d{1,2})/(20\d{2})[, ]+", body):
        month, year = int(recent[1]), int(recent[2])
        if not 1 <= month <= 12:
            return None
        scope = {"kind": "date_range", "start": date(year, month, 1),
                 "end": date(year, month, monthrange(year, month)[1])}
        body = body[recent.end():]
    if re.search(rf"{_REPORT}|{_RELATION.pattern}|\b(?:khong|truoc do|tuan truoc)\b", body):
        return None
    patterns = (
        (r"(?P<issuer>[\w ]+?) (?:dinh |du kien )?(?:chao )?ban rieng le "
         r"bao nhieu co phieu va gia (?:chao )?ban (?:la )?bao nhieu", "bán riêng lẻ cổ phiếu"),
        (r"dot (?:chao )?ban rieng le co phieu cua (?P<issuer>[\w ]+?) "
         r"co bao nhieu co phan, gia ban bao nhieu va danh cho may nha dau tu",
         "bán riêng lẻ cổ phiếu"),
        (r"gia (?:phat hanh|chao ban) rieng le (?:moi )?co phieu (?:cua )?(?P<issuer>[\w ]+?) "
         r"va so luong co (?:phieu|phan) chao ban (?:la )?bao nhieu", "bán riêng lẻ cổ phiếu"),
        (r"(?P<issuer>[\w ]+?) chot danh sach co dong ngay nao de lay y kien "
         r"sua phuong an trai phieu kem chung quyen", "trái phiếu kèm chứng quyền"),
        (r"(?P<issuer>[\w ]+?) (?:kien nghi|de xuat) (?:giam|dieu chinh) ty le tai che "
         r"dien thoai(?: di dong)? tu muc nao xuong muc nao", "tỷ lệ tái chế điện thoại"),
        (r"(?P<issuer>[\w ]+?) bi phat bao nhieu vi khai sai thue", "khai sai thuế"),
        (r"(?P<issuer>[\w ]+?) cong bo viec nhap may chu (?:[a-z]+ )?"
         r"(?P<equipment>[a-z]{2,8} [a-z]{1,4}\d{2,5}) dau tien ngay nao", None),
        (r"(?P<issuer>[\w ]+?) va (?P<partner>[\w ]+?) (?:da )?hop tac gi"
         r"(?:, o (?:nhung )?thi truong nao)?", "hợp tác"),
        (r"(?P<issuer>[\w ]+?) (?:da )?chot danh sach co dong ngay nao de "
         r"(?:xin |lay )y kien (?:ve )?trai phieu kem chung quyen", "trái phiếu kèm chứng quyền"),
    )
    for pattern, topic in patterns:
        if match := re.fullmatch(pattern, body):
            event = topic
            break
    else:
        return None
    if event is None:
        if scope["kind"] == "latest_available":
            return None
        event = match["equipment"]
    entities = []
    words = re.findall(r"\w+", question)
    for issuer in filter(None, (match["issuer"], match.groupdict().get("partner"))):
        count = len(issuer.split())
        if not 1 <= count <= 6:
            return None
        literal = next((name for index in range(len(words) - count + 1)
                        if fold_price_text(name := " ".join(words[index:index + count]))
                        == issuer), None)
        if literal is None:
            return None
        catalog = _entity(issuer, context, "news") or []
        exact = [row for row in catalog if fold_price_text(row["mention"]) == issuer]
        entities.extend(exact or [{"mention": literal}])
    task = QueryTask(
        task_id="literal_saved_news", service="news", operation="latest",
        interpreted_question=question, entities=entities, time_scope=scope,
        constraints={"event": event, "source_mode": "saved"},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def recover_named_news_plan(question: str, context: dict) -> QueryPlan | None:
    """Preserve a literal project and place or partner on narrow news requests."""
    if len(question) > 2000 or context.get("selected_report"):
        return None
    if event := _named_corporate_event_plan(question, context):
        return event
    if saved := _saved_news_lookup(question, context):
        return saved
    parts = _parts(question)
    historical = re.fullmatch(
        r"(?:hay )?(?:tim|tra cuu) tren web tin (?:tuc )?(?P<event>.+?) "
        r"trong thang (?P<month>\d{1,2})\s*(?:/| nam )\s*(?P<year>20\d{2})",
        fold_price_text(parts[0]).strip(" .?!"),
    ) if parts else None
    if historical and (len(parts) == 1 or len(parts) == 2 and re.fullmatch(
        r"(?:[\w ]+ )?(?:cong bo|dang bai|dang) (?:vao )?ngay nao",
        fold_price_text(parts[1]).strip(" .?!"),
    )):
        month, year = int(historical["month"]), int(historical["year"])
        event = historical["event"]
        entities = _entity(event, context, "news")
        if (1 <= month <= 12 and entities and len(event) <= 160
                and not re.search(rf"{_PRICE}|{_REPORT}|{_RELATION.pattern}", event)):
            task = QueryTask(
                task_id="literal_news_archive", service="news", operation="latest",
                interpreted_question=question, entities=entities,
                constraints={"event": event, "source_mode": "live"},
                time_scope={"kind": "date_range", "start": date(year, month, 1),
                            "end": date(year, month, monthrange(year, month)[1])},
            )
            return QueryPlan(original_question=question, action="execute", tasks=[task])
    recent = re.fullmatch(
        r"(?:hay )?tim (?:tren web )?tin (?:tuc )?moi hom nay ve (?:viec )?(?P<event>.+)",
        fold_price_text(parts[0]).strip(" .?!"),
    ) if parts else None
    recent_detail = (
        len(parts) == 2 and recent and "thue" in recent["event"].split()
        and re.fullmatch(
            r"(?:muc |so )?tien phat (?:la )?bao nhieu(?: va ly do (?:la )?gi)?",
            fold_price_text(parts[1]).strip(" .?!"),
        )
    )
    if recent and (len(parts) == 1 or recent_detail):
        event = recent["event"]
        entities = _entity(event, context, "news")
        if (entities and len(event) <= 160 and not _DATE.search(event)
                and not re.search(rf"{_PRICE}|{_REPORT}|{_RELATION.pattern}", event)):
            today = datetime.fromisoformat(context["calendar_anchor"]).astimezone(
                ZoneInfo("Asia/Ho_Chi_Minh")
            ).date()
            task = QueryTask(
                task_id="literal_news_today", service="news", operation="latest",
                interpreted_question=question, entities=entities,
                constraints={"event": event, "source_mode": "live"},
                time_scope={"kind": "date", "date": today},
            )
            return QueryPlan(original_question=question, action="execute", tasks=[task])
    # A quoted follow-up instruction names a future chat turn, not an existing baseline.
    initial = re.sub(
        r"[.!?]\s+sau đó hỏi\s+[“\"]\s*so với lần (?:xem|đọc|hỏi) trước có gì mới\s*\?"
        r"\s*[”\"]\s*[.!]?\s*$", "", question, flags=re.I,
    )
    parts = _parts(initial)
    if len(parts) != 1:
        return None
    part = parts[0].strip(" ?.!")
    topical = re.fullmatch(
        r"(?P<subject>[\w ]{2,100}?) có tin gì mới về (?P<topic>[\w ]{3,100})", part, re.I,
    )
    if topical and not re.search(
        rf"{_PRICE}|{_REPORT}|{_RELATION.pattern}|"
        r"\b(?:hom nay|hom qua|ngay|tuan|thang|nam|va|hoac|bao nhieu|dan nguon)\b",
        fold_price_text(topical["topic"]),
    ):
        subject = topical["subject"].strip()
        named = _entity(fold_price_text(subject), context, "news") or []
        exact = [
            row for row in named if fold_price_text(row["mention"]) == fold_price_text(subject)
        ]
        explicit_name = subject[0].isupper() and (
            2 <= len(subject.split()) <= 5 or bool(re.fullmatch(r"[A-Z][\w]{1,15}", subject))
        )
        partnership = re.fullmatch(
            r"(?:hợp tác|bắt tay|ký kết) với (?P<partner>[\w ]{2,60})", topical["topic"], re.I,
        )
        entities = exact or [{"mention": subject}]
        if partnership and partnership["partner"][0].isupper():
            entities = [*entities, {"mention": partnership["partner"]}]
        if exact or explicit_name:
            task = QueryTask(
                task_id="literal_topical_news", service="news", operation="latest",
                interpreted_question=initial, entities=entities,
                constraints={"event": topical["topic"], "source_mode": "live"},
                time_scope={"kind": "latest_available"},
            )
            return QueryPlan(original_question=question, action="execute", tasks=[task])
    chronology = re.fullmatch(
        r"(?P<project>.+?)\s+(?:đã )?thay đổi (?:thế nào|như thế nào)"
        r"\s+từ (?:lúc |khi )?công bố ban đầu(?: đến nay)?",
        part, re.I,
    )
    if chronology is None:
        chronology = re.fullmatch(
            r"(?:(?:chỉ (?:dùng|đọc|xem) (?:tin đã lưu|kho(?: tin)?)|theo kho tin)\s*[,;:]?\s*)?"
            r"(?:cho (?:mình|tôi|tui)\s+|liệt kê\s+|tóm tắt\s+)?"
            r"(?:các |những )?mốc\s+(?:hợp tác\s+)?(?P<project>.+?\s+"
            r"(?:hợp tác )?với\s+.+)", part, re.I,
        )
    live = re.fullmatch(
        r"(?:hãy )?(?:tìm|cập nhật) trên web tin (?:tức )?mới về (?P<project>.+)",
        part, re.I,
    )
    match = chronology or live
    if not match:
        return None
    project = match["project"]
    if re.search(r"[,;?!]", project) or re.search(
        rf"{_PRICE}|{_REPORT}|{_RELATION.pattern}", fold_price_text(project),
    ):
        return None
    issuer_text = fold_price_text(project)
    if chronology:
        issuer_text = re.split(r"\b(?:hop tac (?:voi )?|voi )", issuer_text, maxsplit=1)[0]
    entities = _entity(issuer_text, context, "news")
    if not entities:
        return None
    [issuer] = entities
    if not bind_named_event(
        SearchFocus(), project, question, (issuer["ticker"], issuer["mention"]),
    ).event_anchors:
        return None
    mode = context.get("source_mode")
    if context.get("as_of") or context.get("snapshot_id"):
        mode = "snapshot"
    elif mode not in {"live", "saved", "snapshot"}:
        mode = infer_news_mode(initial, assume_news=True) or "live"
    task = QueryTask(
        task_id="literal_news_1", service="news",
        operation="evolution" if chronology else "latest", interpreted_question=initial,
        entities=entities, constraints={"event": project, "source_mode": mode},
    )
    return QueryPlan(original_question=question, action="execute", tasks=[task])


def restore_missing_lookup_metrics(plan: QueryPlan, explicit: QueryPlan | None) -> None:
    """Recover a dropped, unambiguous row from the user's literal request."""
    if not explicit or plan.action != "execute":
        return
    for task in plan.tasks:
        if (task.service != "financial" or task.operation != "lookup" or task.metrics
                or task.constraints.row_code or not task.time_scope.date):
            continue
        tickers = {entity.ticker for entity in task.entities}
        candidates = [
            source for source in explicit.tasks
            if source.service == "financial" and source.operation == "lookup"
            and source.time_scope.date == task.time_scope.date
            and {entity.ticker for entity in source.entities} == tickers
            and source.constraints.scope == task.constraints.scope
            and task.constraints.table in {None, source.constraints.table}
        ]
        if len(candidates) == 1:
            [source] = candidates
            task.metrics = source.metrics
            task.constraints.table = source.constraints.table
            task.constraints.row_code = source.constraints.row_code
