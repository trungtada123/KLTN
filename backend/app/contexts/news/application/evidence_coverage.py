"""Recognize explicit evidence needs in common multi-part news questions."""

from __future__ import annotations

import re
import unicodedata

from app.contexts.news.application.event_scope import (
    asks_dividend_form_choice,
    dividend_fiscal_years,
    named_news_scope,
    normalize_dividend_question,
)
from app.contexts.news.application.search_focus import is_private_equity_offering
from app.contexts.news.domain.models import NewsDocument

_DIVIDEND = re.compile(r"\b(?:co tuc|dividends?)\b")
_RIGHTS_OFFER = re.compile(
    r"\b(?:co dong hien huu|(?:phat hanh|chao ban)[^.!?;]{0,75} cho co dong|"
    r"quyen mua co phieu|rights (?:offering|issue))\b"
)
_RIGHTS_TERMS = re.compile(r"\b(?:dieu khoan|thong so|chi tiet dot|offering terms|issue terms)\b")
_RIGHTS_PRICE = re.compile(r"\b(?:gia (?:chao ban|phat hanh|dat mua)|(?:issue|offer) price)\b")
_RIGHTS_RATIO = re.compile(r"\b(?:ty le (?:thuc hien quyen|quyen mua|phat hanh)|rights ratio)\b")
_RIGHTS_RECORD = re.compile(r"\b(?:ngay dang ky cuoi cung|chot (?:danh sach|quyen)|record date)\b")
_RIGHTS_TRANSFER = re.compile(r"\b(?:chuyen nhuong quyen mua|rights transfer)\b")
_RIGHTS_SUBSCRIBE = re.compile(
    r"\b(?:dang ky (?:dat )?mua|nop tien mua|subscription (?:period|deadline))\b"
)
_RIGHTS_QUANTITY_REQUEST = re.compile(
    r"\b(?:so luong co phieu|bao nhieu co phieu|(?:offer|issue) size|number of shares)\b"
)
_RIGHTS_OFFERED_SHARES = re.compile(
    r"\b(?:chao ban|phat hanh|offer(?:ing|ed)?|issu(?:e|ing|ed))\b[^.;]{0,65}"
    r"\b\d[\d.,]*(?:\s+(?:nghin|ngan|trieu|ty|thousand|million|billion))?"
    r"\s+(?:co phieu|shares?)\b"
)
_RIGHTS_PRICE_VALUE = re.compile(
    r"\b\d[\d.,]*\s*(?:dong|vnd|usd)\s*(?:/|moi|per)\s*(?:co phieu|cp|shares?)\b"
)
_RIGHTS_RATIO_VALUE = re.compile(r"\b\d[\d.,]*\s*(?::|/)\s*\d[\d.,]*\b")
_PLACEMENT_QUANTITY_REQUEST = re.compile(
    r"\b(?:so luong co (?:phieu|phan)|bao nhieu co (?:phieu|phan)|"
    r"(?:offer|issue) size|(?:number of|how many) shares)\b"
)
_PLACEMENT_PRICE_REQUEST = re.compile(
    r"\b(?:gia (?:chao ban|ban|phat hanh)|(?:issue|offer(?:ing)?) price)\b"
)
_PLACEMENT_INVESTORS_REQUEST = re.compile(
    r"\b(?:(?:bao nhieu|may|so luong) nha dau tu|(?:number of|how many) investors)\b"
)
_PLACEMENT_QUANTITY = re.compile(
    r"\b(?:chao ban|ban|phat hanh|offer(?:ing|ed)?|issu(?:e|ing|ed)|private placement)\b"
    r"[^.;]{0,45}?"
    r"\b\d[\d.,]*(?:\s+(?:nghin|ngan|trieu|ty|thousand|million|billion))?"
    r"\s+(?:co phieu|co phan|shares?)\b"
)
_PLACEMENT_PRICE = re.compile(
    r"\b(?:gia (?:chao ban|ban|phat hanh)|voi gia|(?:issue|offer(?:ing)?) price)"
    r"(?:\s+(?:la|du kien|at|of|is|set at)){0,3}\s*[:=]?\s*"
    + _RIGHTS_PRICE_VALUE.pattern
)
_PLACEMENT_INVESTORS = re.compile(
    r"\b(?:cho|gom|gom co|bao gom|danh sach|to)\s+\d{1,5}\s+(?:nha dau tu|investors?)\b"
)
_CASH = re.compile(r"\b(?:tien mat|cash)\b")
_STOCK_DIVIDEND = re.compile(r"\b(?:co tuc bang co phieu|stock dividend)\b")
_FINAL_DIVIDEND_REQUEST = re.compile(r"\b(?:cuoi cung|phuong an chot|chot lai)\b")
_FINAL_DIVIDEND_SOURCE = re.compile(
    r"\b(?:nghi quyet|phe duyet|thong qua|chot phuong an|quyet dinh)\b"
)
_DIVIDEND_AMOUNT_REQUEST = re.compile(
    r"\b(?:muc|ty le|bao nhieu|how much|amount|rate|payout ratio)\b"
)
_PAYMENT = re.compile(
    r"\b(?:thanh toan|chi tra|tra co tuc|tra vao|payment|payable|paid)\b"
)
_PAYMENT_DAY = re.compile(
    r"\b(?:(?:ngay|lich) (?:du kien )?(?:thanh toan|chi tra)(?: co tuc)?"
    r"|(?:thanh toan|chi tra|tra) co tuc(?: (?:bang )?tien mat)?|tra"
    r"|payment (?:date|is)|payable|paid)"
    r"(?:\s+(?:\d+(?:[.,]\d+)?%\s+con lai|la|vao|trong|ngay|on|in|is|du kien)){0,4}\s*$"
)
_RECORD = re.compile(r"\b(?:chot quyen|dang ky cuoi cung|record date)\b")
_ASK_WHEN = re.compile(r"\b(?:khi nao|(?:ngay|luc|thoi diem) nao|ngay may|when|what date)\b")
_ASK_DAY = re.compile(r"\b(?:ngay (?:nao|may)|what date|which date)\b")
_WARRANT_BOND = re.compile(r"\b(?:trai phieu kem chung quyen|bonds with warrants)\b")
_VOTE = re.compile(r"\b(?:(?:lay|xin) y kien|lay bieu quyet|shareholder vote)\b")
_ASK_PAYMENT_WHEN = re.compile(
    r"\b(?:chi|tra|pay)\b[^?;]{0,45}\b(?:khi nao|ngay (?:nao|may)|when|what date)\b"
)
_DATE_REQUEST = re.compile(
    r"\b(?:lich (?:chi tra|thanh toan)|ngay (?:thanh toan|chi tra)|payment date)\b"
)
_ACTUAL_PAYMENT_REQUEST = re.compile(
    r"\b(?:da (?:thanh toan|chi tra|tra)|thuc te (?:thanh toan|chi tra|tra)|"
    r"(?:co dong|nha dau tu) (?:thuc te |da |thuc su )*nhan (?:tien|co tuc)|"
    r"(?:thanh toan|chi tra|tra) [^?;.]{0,50}(?:thuc te|chua)|"
    r"(?:was|were|actually|already) paid)\b"
)
_ACTUAL_PAYMENT = re.compile(
    r"\b(?:da (?:thanh toan|chi tra|tra) co tuc|hoan tat (?:thanh toan|chi tra)(?: co tuc)?|"
    r"(?:was|were|has been|have been) paid|completed payment)\b"
)
_DAY = re.compile(
    r"(?<!\d)(?:0?[1-9]|[12]\d|3[01])\s*[/.-]\s*(?:0?[1-9]|1[0-2])"
    r"(?:\s*[/.-]\s*(?:19|20)\d{2})?(?!\d)"
    r"|\b(?:19|20)\d{2}-\d{2}-\d{2}\b"
    r"|\b(?:ngay\s+)?(?:0?[1-9]|[12]\d|3[01])\s+thang\s+(?:0?[1-9]|1[0-2])\b"
    r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+(?:0?[1-9]|[12]\d|3[01])\b"
)
_DIVIDEND_AMOUNT_VALUE = re.compile(
    r"\b(?:co tuc|dividends?)\b[^.;]{0,48}?"
    r"(?:\b\d+(?:[.,]\s*\d+)*\s*(?:%|(?:dong|vnd|usd)\s*(?:/|moi|per)\s*"
    r"(?:co phieu|cp|shares?)\b)|\b\$\s*\d+(?:\.\d+)?\s+per share\b)"
)
_APPROVAL = re.compile(
    r"\b(?:dai hoi|phe duyet|thong qua|chot muc|approved|approval|shareholders? meeting)\b"
)
_APPROVED = re.compile(
    r"\b(?:da (?:phe duyet|thong qua)|(?:co dong|dhdcd|dai hoi)[^.;]{0,70}"
    r"(?:phe duyet|thong qua)|approved|adopted)\b"
)
_APPROVED_AMOUNT = re.compile(
    r"\b(?:phe duyet|thong qua|approved|adopted)\b[^.;]{0,115}"
    r"\b(?:co tuc|dividends?)\b"
)
_PROJECT = re.compile(r"\b(?:du an|project|plant|nha may|cong trinh)\b")
_MILESTONE = re.compile(
    r"\b(?:hoan thanh|hoan tat|(?:dua |di )?vao van hanh|dua vao hoat dong|"
    r"chinh thuc van hanh|complet(?:e|ed|ion)|went into operation|began operations)\b"
)
_PLAN = re.compile(
    r"\b(?:du kien|ke hoach|tien toi|muc tieu|chuan bi|se|plans?|expected|"
    r"scheduled|will|prepar(?:e|ation)|target)\b"
)
_NOT_CONFIRMED = re.compile(
    r"\b(?:chua|khong|du kien|ke hoach|tien toi|phan dau|se|sau khi|"
    r"not|never|yet to|expected|scheduled|will|aims? to)\b"
)
_NEGATED_OPERATION = re.compile(
    r"\b(?:chua|khong|se|du kien) (?:duoc |chinh thuc )?(?:dua vao |di vao )?"
    r"(?:van hanh|hoat dong)\b"
)
_OBSERVED = re.compile(
    r"\b(?:danh dau (?:viec )?hoan thanh|da (?:chinh thuc )?(?:hoan thanh|hoan tat|"
    r"di vao van hanh|van hanh|duoc dua vao van hanh)|chinh thuc (?:di vao )?van hanh|"
    r"di vao van hanh|da duoc dua vao hoat dong|"
    r"was completed|has been completed|went into operation|began operations)\b"
)
_WHOLE = re.compile(r"\b(?:toan bo|dong bo|(?:toan|ca) du an|entire|whole|fully)\b")
_BOTH_STAGES = re.compile(
    r"\b(?:hai moc|2 moc|cac moc|tu luc|tu khi|tien do|dien bien|"
    r"tung moc|tu (?:buoc )?(?:chuan bi|ke hoach|cong bo)[^?.;]{0,55}"
    r"(?:den|toi) (?:khi )?(?:hoan thanh|van hanh)|"
    r"two milestones|both stages|from planning)\b"
)
_ASK_CONFIRMED_MILESTONE = re.compile(
    r"\b(?:sau do )?co (?:cong bo|thong bao|nguon|tin) (?:nao )?xac nhan "
    r"(?:da )?(?:hoan thanh|hoan tat|van hanh)[^?.;]{0,30}\b(?:chua|khong)\b"
)
_EQUIPMENT = re.compile(
    r"\b(?:lo(?: thoi| cao| tinh luyen)?|thiet bi|may duc|may moc|day chuyen|"
    r"equipment|furnaces?|production lines?)\b"
)
_WHICH_EQUIPMENT = re.compile(
    r"\b(?:lo|thiet bi|may moc|day chuyen) nao\b|\bwhich (?:equipment|furnaces?|lines?)\b"
)
_MONTH = re.compile(
    r"\b(?:thang\s+(?:0?[1-9]|1[0-2])|quy\s+[1-4iv]+|q[1-4])\b"
    r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(?:19|20)\d{2}\b"
)

TARGET_LABELS = {
    "dividend_amount": "mức cổ tức",
    "payment_date": "lịch thanh toán cổ tức",
    "record_date": "ngày đăng ký cuối cùng",
    "actual_payment": "xác nhận cổ tức đã được thanh toán",
    "planned_milestone": "mốc chuẩn bị hoặc kế hoạch",
    "observed_milestone": "mốc hoàn thành hoặc vận hành đã được xác nhận",
    "operating_milestone": "thiết bị hoặc dây chuyền đã vận hành",
    "offering_quantity": "số cổ phiếu chào bán",
    "offering_price": "giá chào bán",
    "offering_ratio": "tỷ lệ thực hiện quyền mua",
    "offering_record_date": "ngày đăng ký cuối cùng",
    "offering_transfer": "thời gian chuyển nhượng quyền mua",
    "offering_subscription": "thời gian đăng ký mua và nộp tiền",
    "placement_quantity": "số cổ phiếu chào bán riêng lẻ",
    "placement_price": "giá chào bán riêng lẻ",
    "placement_investors": "số nhà đầu tư trong đợt chào bán",
    "bond_vote_record_date": "ngày chốt danh sách cổ đông để lấy ý kiến về trái phiếu",
}


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.casefold().replace("đ", "d"))
    return "".join(char for char in normalized if not unicodedata.combining(char))


def asks_final_dividend_amount(question: str) -> bool:
    return bool(_FINAL_DIVIDEND_REQUEST.search(_fold(question)))


def coverage_requirements(question: str) -> tuple[str, ...]:
    """Return requirements only when the question makes these outputs explicit."""
    question = normalize_dividend_question(question)
    text = _fold(question)
    if all(pattern.search(text) for pattern in (_WARRANT_BOND, _VOTE, _RIGHTS_RECORD, _ASK_DAY)):
        return ("bond_vote_record_date",)
    if is_private_equity_offering(question):
        return tuple(
            target for target, pattern in (
                ("placement_quantity", _PLACEMENT_QUANTITY_REQUEST),
                ("placement_price", _PLACEMENT_PRICE_REQUEST),
                ("placement_investors", _PLACEMENT_INVESTORS_REQUEST),
            ) if pattern.search(text)
        )
    if _RIGHTS_OFFER.search(text):
        broad = _RIGHTS_TERMS.search(text)
        return tuple(
            target for target, pattern in (
                ("offering_quantity", _RIGHTS_QUANTITY_REQUEST),
                ("offering_price", _RIGHTS_PRICE),
                ("offering_ratio", _RIGHTS_RATIO),
                ("offering_record_date", _RIGHTS_RECORD),
                ("offering_transfer", _RIGHTS_TRANSFER),
                ("offering_subscription", _RIGHTS_SUBSCRIBE),
            ) if broad or pattern.search(text)
        )
    if _DIVIDEND.search(text):
        amount = _DIVIDEND_AMOUNT_REQUEST.search(text)
        actual = _ACTUAL_PAYMENT_REQUEST.search(text)
        payment_date = _DATE_REQUEST.search(text) or _ASK_PAYMENT_WHEN.search(text) or (
            _PAYMENT.search(text) and _ASK_WHEN.search(text)
        )
        return tuple(
            key for key, found in (
                ("dividend_amount", amount),
                ("record_date", _RECORD.search(text)),
                ("payment_date", payment_date and (not actual or _DATE_REQUEST.search(text))),
                ("actual_payment", actual),
            ) if found
        )
    if _MILESTONE.search(text) and (
        _PROJECT.search(text) or (scope := named_news_scope(question)) and scope.project
    ):
        both = bool(_BOTH_STAGES.search(text))
        equipment = _WHICH_EQUIPMENT.search(text)
        planned = _PLAN.search(text)
        wants_actual = (
            both or _OBSERVED.search(text) or _ASK_CONFIRMED_MILESTONE.search(text)
            or not planned and _ASK_WHEN.search(text)
        )
        return tuple(
            key for key, found in (
                ("planned_milestone", (both or planned) and not equipment),
                ("observed_milestone", wants_actual and (not equipment or _WHOLE.search(text))),
                ("operating_milestone", equipment),
            ) if found
        )
    return ()


def answer_target_context(document: NewsDocument, start: int, end: int) -> str:
    """Keep title context available for exact sentences that omit the topic."""
    return document.title


def _matching_offering_targets(text: str, title: str) -> set[str]:
    """Read exact offer terms in a clause about the offer named in its headline."""
    if not (_RIGHTS_OFFER.search(text) or _RIGHTS_OFFER.search(title)):
        return set()
    matched = set()
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", text):
        if _DIVIDEND.search(clause):
            continue
        offered_shares = _RIGHTS_OFFERED_SHARES.search(clause)
        if offered_shares:
            matched.add("offering_quantity")
        if (
            (_RIGHTS_PRICE.search(clause) or (
                _RIGHTS_OFFER.search(clause) and re.search(r"\bvoi gia\b", clause)
            ))
            and _RIGHTS_PRICE_VALUE.search(clause)
        ):
            matched.add("offering_price")
        if _RIGHTS_RATIO.search(clause) and _RIGHTS_RATIO_VALUE.search(clause):
            matched.add("offering_ratio")
        if _DAY.search(clause):
            for target, pattern in (
                ("offering_record_date", _RIGHTS_RECORD),
                ("offering_transfer", _RIGHTS_TRANSFER),
                ("offering_subscription", _RIGHTS_SUBSCRIBE),
            ):
                if pattern.search(clause):
                    matched.add(target)
    return matched


def is_offering_term_continuation(quote: str) -> bool:
    """Recognize term-only sentences that can inherit a verified offering title."""
    return bool(re.match(
        r"^(?:ngay dang ky cuoi cung|thoi gian (?:chuyen nhuong quyen mua|dang ky (?:dat )?mua)|"
        r"(?:voi )?gia (?:chao ban|ban|phat hanh)|ty le thuc hien quyen|"
        r"danh sach (?:gom )?\d{1,5} nha dau tu|"
        r"record date|rights transfer|subscription (?:period|deadline)|(?:offer|issue) price)\b",
        _fold(quote),
    ))


def matches_dividend_fiscal_year(question: str, quote: str) -> bool:
    """Prefer the passage that names the dividend's fiscal basis explicitly."""
    return bool(dividend_fiscal_years(question) & dividend_fiscal_years(quote))


def _matching_placement_targets(text: str, title: str) -> set[str]:
    placement = is_private_equity_offering(text)
    if not placement and not is_private_equity_offering(title):
        return set()
    matched = set()
    for clause in re.split(r"(?<=[.!?;])\s+|\n+", text):
        if _DIVIDEND.search(clause) or _RIGHTS_OFFER.search(clause):
            continue
        # A new transaction quantity must be attached to a private placement,
        # not another issuance mentioned in the same article.
        own_offer = is_private_equity_offering(clause)
        if own_offer and _PLACEMENT_QUANTITY.search(clause):
            matched.add("placement_quantity")
        if (own_offer or is_offering_term_continuation(clause)) and _PLACEMENT_PRICE.search(clause):
            matched.add("placement_price")
        if (own_offer or re.match(r"^(?:danh sach|dot chao ban nay)\b", clause)) and (
            _PLACEMENT_INVESTORS.search(clause)
        ):
            matched.add("placement_investors")
    return matched


def matching_news_answer_targets(
    requirements: tuple[str, ...],
    quote: str,
    *,
    context: str = "",
    question: str = "",
) -> frozenset[str]:
    """Recognize support from an exact quote, allowing topic context from its headline."""
    if not requirements:
        return frozenset()
    question = normalize_dividend_question(question)
    text = _fold(quote)
    title = _fold(context)
    requested = _fold(question)
    matched: set[str] = set()
    if any(target.startswith("placement_") for target in requirements):
        return frozenset(_matching_placement_targets(text, title).intersection(requirements))
    if any(target.startswith("offering_") for target in requirements):
        return frozenset(_matching_offering_targets(text, title).intersection(requirements))
    if "bond_vote_record_date" in requirements:
        if all(pattern.search(text) for pattern in (_RIGHTS_RECORD, _DAY, _VOTE)) and not (
            _DIVIDEND.search(text)
        ):
            return frozenset({"bond_vote_record_date"})
        return frozenset()
    has_dividend = _DIVIDEND.search(text) or _DIVIDEND.search(title)
    fiscal_years = dividend_fiscal_years(question)
    quoted_years = dividend_fiscal_years(quote)
    has_wrong_form = _CASH.search(requested) and not asks_dividend_form_choice(requested) and (
        _STOCK_DIVIDEND.search(text) and not _CASH.search(text)
        or not _CASH.search(text) and not _CASH.search(title)
    )
    if has_dividend and not has_wrong_form and (
        not fiscal_years or not quoted_years or bool(fiscal_years & quoted_years)
    ):
        if (
            "dividend_amount" in requirements
            and _DIVIDEND.search(text)
            and _DIVIDEND_AMOUNT_VALUE.search(text)
            and (
                not asks_final_dividend_amount(requested) or _FINAL_DIVIDEND_SOURCE.search(text)
            )
            and (
                not _APPROVAL.search(requested)
                or _APPROVED.search(text) and _APPROVED_AMOUNT.search(text)
            )
        ):
            matched.add("dividend_amount")
        # A day must occur in the same clause as the corresponding shareholder action.
        for clause in re.split(r"(?<=[.!?;])\s+|\n+", text):
            day = _DAY.search(clause)
            if "record_date" in requirements and day and _RECORD.search(clause):
                matched.add("record_date")
            payment_times = list(_DAY.finditer(clause))
            if not _ASK_DAY.search(requested):
                payment_times.extend(_MONTH.finditer(clause))
            if "payment_date" in requirements and any(
                (prefix := re.split(r"[,;]", clause[:match.start()])[-1])
                and _PAYMENT_DAY.search(prefix) and not _RECORD.search(prefix)
                for match in payment_times
            ):
                matched.add("payment_date")
            if (
                "actual_payment" in requirements
                and _ACTUAL_PAYMENT.search(clause)
                and not _NOT_CONFIRMED.search(clause)
            ):
                matched.add("actual_payment")
    if _PROJECT.search(text) or _PROJECT.search(title) or _EQUIPMENT.search(text):
        dated = _DAY.search(text) or _MONTH.search(text)
        if "planned_milestone" in requirements and _PLAN.search(text) and dated:
            if _MILESTONE.search(text):
                matched.add("planned_milestone")
        for clause in re.split(r"[,;]", text):
            if not _OBSERVED.search(clause) or _NOT_CONFIRMED.search(clause):
                continue
            if "observed_milestone" in requirements and dated:
                if not _WHOLE.search(requested) or _WHOLE.search(clause):
                    matched.add("observed_milestone")
        if (
            "operating_milestone" in requirements
            and _EQUIPMENT.search(text)
            and _OBSERVED.search(text)
            and not _NEGATED_OPERATION.search(text)
            and (not _ASK_WHEN.search(requested) or dated)
        ):
            matched.add("operating_milestone")
    return frozenset(matched)
