"""Deterministic planner for bounded, point-in-time news searches."""

from __future__ import annotations

import calendar
import re
import unicodedata
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.contexts.market.application.price_request import parse_price_request
from app.contexts.market.infrastructure.fixture_provider import INSTRUMENT_CATALOG
from app.contexts.news.application.disclosure_intent import (
    corporate_disclosure_requested,
    dividend_time_is_event_schedule,
)
from app.contexts.news.application.event_scope import has_only_dividend_fiscal_year, named_news_scope
from app.contexts.news.application.research_intent import (
    news_research_intent,
    news_research_search_text,
)
from app.contexts.news.application.search_focus import bind_scoped_event
from app.contexts.news.domain.models import NewsQuery, NewsQueryFocus, NewsWindowBasis
from app.contexts.news.infrastructure.sources import requested_media_sources

VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_DEFAULT_WINDOW = timedelta(days=7)
_MAX_TOP_K = 8


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value.casefold())
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn").replace(
        "đ", "d"
    )


def _slug(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", _fold(value)))


_UNIVERSE_ROWS = INSTRUMENT_CATALOG
_TICKER_NAMES = {ticker.upper(): name for ticker, _exchange, name, _sector in _UNIVERSE_ROWS}
_TICKER_NAMES.update({
    "BSR": "Lọc hóa dầu Bình Sơn",
    "FOX": "FPT Telecom",
    "ORS": "Chứng khoán Tiên Phong",
    "TLG": "Tập đoàn Thiên Long",
})
_TICKER_SECTORS = {ticker.upper(): sector for ticker, _exchange, _name, sector in _UNIVERSE_ROWS}
AMBIGUOUS_TICKER_WORDS = frozenset({"BID", "CEO", "DIG", "GAS", "HAG", "PAN", "POW"})

# Names and sectors are sourced from the same supported-symbol universe used by
# the market context. The compact aliases below cover common Vietnamese query
# wording and frequently used abbreviations.
_COMPANY_ALIASES: dict[str, str] = {}
for _ticker, _name in _TICKER_NAMES.items():
    _COMPANY_ALIASES[_slug(_ticker)] = _ticker
    _COMPANY_ALIASES[_slug(_name)] = _ticker
_COMPANY_ALIASES.update(
    {
        "vietjet": "VJC",
        "vietjetair": "VJC",
        "fpt corp": "FPT",
        "vien thong fpt": "FOX",
        "fpt digital retail": "FRT",
        "fpt retail": "FRT",
        "fpt shop": "FRT",
        "nha thuoc long chau": "FRT",
        "hcm securities": "HCM",
        "vietcombank": "VCB",
        "vndirect": "VND",
        "ngoai thuong": "VCB",
        "ngan hang ngoai thuong viet nam": "VCB",
        "hoa phat": "HPG",
        "hoa phat group": "HPG",
        "vinhomes": "VHM",
        "vingroup": "VIC",
        "mb": "MBB",
        "mb bank": "MBB",
        "ngan hang quan doi": "MBB",
        "ngan hang tmcp quan doi": "MBB",
        "techcombank": "TCB",
        "vietinbank": "CTG",
        "bidv": "BID",
        "sacombank": "STB",
        "masan": "MSN",
        "the gioi di dong": "MWG",
        "mobile world": "MWG",
        "petrolimex": "PLX",
        "vinamilk": "VNM",
        "thien long": "TLG",
        "tien phong securities": "ORS",
        "ssi securities": "SSI",
    }
)
_COMPANY_ALIAS_PATTERNS = tuple(
    (
        ticker,
        re.compile(
            r"(?<![a-z0-9])"
            + r"[\s\-–]+".join(re.escape(word) for word in alias.split())
            + r"(?![a-z0-9])"
        ),
    )
    for alias, ticker in sorted(_COMPANY_ALIASES.items(), key=lambda item: -len(item[0]))
    if alias and alias.upper() != ticker
)

_SECTOR_ALIASES = {
    "banking": ("banking", "bank", "banks", "ngan hang", "tin dung"),
    "real estate": ("real estate", "property", "bat dong san", "dia oc"),
    "financial services": (
        "financial services",
        "securities",
        "chung khoan",
        "cong ty chung khoan",
    ),
    "materials": ("materials", "steel", "thep", "vat lieu", "hoa chat", "phan bon"),
    "technology": ("technology", "tech", "cong nghe", "phan mem"),
    "consumer": ("consumer", "hang tieu dung", "thuc pham", "do uong"),
    "retail": ("retail", "ban le"),
    "energy": ("energy", "dau khi", "nang luong", "xang dau"),
    "utilities": ("utilities", "dien", "tien ich"),
    "industrials": ("industrials", "cong nghiep", "logistics", "van tai"),
    "insurance": ("insurance", "bao hiem"),
    "agriculture": ("agriculture", "nong nghiep"),
}

_TOPIC_ALIASES: dict[str, tuple[str, ...]] = {
    "interest rates": (
        "interest rates",
        "interest rate",
        "rates",
        "lai suat",
        "lai suat my",
        "fed funds",
    ),
    "fed policy": ("fed", "federal reserve", "fed policy", "cuc du tru lien bang"),
    "inflation": ("inflation", "lam phat", "cpi"),
    "exchange rates": (
        "exchange rate",
        "exchange rates",
        "forex",
        "currency",
        "ty gia",
        "usd vnd",
        "dong viet nam",
    ),
    "oil": ("oil", "crude", "dau tho", "gia dau", "opec"),
    "commodities": ("commodities", "commodity", "hang hoa", "kim loai", "nong san"),
    "trade and tariffs": (
        "trade",
        "tariff",
        "tariffs",
        "trade war",
        "thue quan",
        "chien tranh thuong mai",
        "xuat khau",
        "nhap khau",
    ),
    "china": ("china", "chinese", "trung quoc", "kinh te trung quoc"),
    "global growth": (
        "global growth",
        "global economy",
        "world economy",
        "tang truong toan cau",
        "kinh te the gioi",
    ),
    "geopolitics": (
        "geopolitics",
        "geopolitical",
        "chien su",
        "xung dot",
        "dia chinh tri",
    ),
    "supply chains": ("supply chain", "supply chains", "chuoi cung ung"),
}

_STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "but",
    "by",
    "cac",
    "from",
    "last",
    "past",
    "co",
    "cua",
    "cho",
    "dang",
    "de",
    "den",
    "duoc",
    "gi",
    "hay",
    "how",
    "in",
    "is",
    "la",
    "lieu",
    "mai",
    "mot",
    "nao",
    "ngay",
    "news",
    "of",
    "on",
    "or",
    "qua",
    "se",
    "the",
    "thi",
    "this",
    "tin",
    "to",
    "trong",
    "tu",
    "ve",
    "voi",
    "what",
    "when",
    "which",
    "who",
    "why",
    "will",
    "with",
    "xem",
    "y",
    "anh",
    "huong",
    "nhu",
    "hien",
    "nay",
    "hom",
    "tuan",
    "today",
    "week",
    "latest",
    "moi",
    "nhat",
    "happened",
    "happens",
    "happen",
    "tell",
    "me",
    "please",
    "gan",
    "day",
    "nhung",
    "thong",
    "va",
    "old",
    "event",
    "events",
    "still",
    "ongoing",
    "continue",
    "continues",
    "current",
    "recent",
    "affect",
    "affects",
    "impacts",
    "impacted",
    "su",
    "kien",
    "cu",
    "con",
    "gia",
    "phieu",
    "chung",
    "khoan",
    "ngan",
    "hang",
}


def _known_ticker(value: str | None) -> str | None:
    if not value:
        return None
    normalized = re.sub(r"[^A-Z0-9]", "", value.upper())
    return normalized if normalized in _TICKER_NAMES else None


def is_catalog_ticker(value: str) -> bool:
    return value.upper() in _TICKER_NAMES


_VND_TOKEN = re.compile(r"(?<![A-Za-z0-9])VND(?![A-Za-z0-9])", re.IGNORECASE)
_VND_INSTRUMENT_PREFIX = re.compile(
    r"\b(?:ma(?: co phieu| chung khoan)?|co phieu|chung khoan|ticker|stock|shares|equity)"
    r"[\s:(-]+$"
)
_VND_INSTRUMENT_SUFFIX = re.compile(r"^[\s:(-]+(?:stock|shares?|ticker|equity|co phieu)\b")
_VND_RATE_OR_CURRENCY_PREFIX = re.compile(
    r"\b(?:lai suat(?: cho vay| tien gui| huy dong| lien ngan hang| qua dem)?"
    r"|ty gia|ngoai hoi|tien te|tien gui|dong tien|tien dong|dong|noi te|bang"
    r"|(?:nguon )?von|(?:nhu cau )?su dung|nhu cau|(?:usd|eur|ngoai te) sang"
    r"|(?:interest|deposit|lending|exchange) rates?|currency)\s*$"
)
_OTHER_CURRENCY = r"(?:usd|eur|gbp|jpy|cny|krw|thb|sgd|hkd|aud|cad|chf)"
_VND_CURRENCY_PAIR_SUFFIX = re.compile(
    r"^\s*(?:[/–-]\s*|(?:(?:tang(?: gia)?|giam(?: gia)?|manh|yeu|len gia|mat gia)"
    rf"(?: hon)?\s+)?(?:so voi|voi|against)\s+){_OTHER_CURRENCY}\b"
)
_VND_CURRENCY_PAIR_PREFIX = re.compile(rf"\b{_OTHER_CURRENCY}\s*[/–-]\s*$")


def _is_vnd_currency_occurrence(question: str, start: int, end: int) -> bool:
    prefix = _fold(question[max(0, start - 64) : start])
    suffix = _fold(question[end : end + 64])
    if _VND_INSTRUMENT_PREFIX.search(prefix) or _VND_INSTRUMENT_SUFFIX.match(suffix):
        return False
    if any((
        _VND_RATE_OR_CURRENCY_PREFIX.search(prefix),
        _VND_CURRENCY_PAIR_PREFIX.search(prefix),
        _VND_CURRENCY_PAIR_SUFFIX.match(suffix),
    )):
        return True
    before = _slug(prefix)
    after = _slug(suffix)
    if re.match(r"\s*\d", suffix):
        return True
    if re.search(r"\d[\d.,]*(?:\s*(?:billion|million|bn|mn|ty|trieu))?\s*$", before):
        return True
    if re.search(r"\b(?:in|using|denominated in|currency)\s*$", before):
        return True
    if re.search(r"\b(?:bao nhieu|how much|tinh bang|tinh theo|don vi(?: la)?)\s*$", before):
        return True
    if re.search(r"\busd\s*$", before):
        return True
    return bool(re.match(r"\s*(?:currency|denominated|equivalent|balance|value)\b", after))


def has_vnd_currency_mention(text: str) -> bool:
    """Check whether the text uses VND as a currency at least once."""
    return any(
        _is_vnd_currency_occurrence(text, match.start(), match.end())
        for match in _VND_TOKEN.finditer(text)
    )


def _is_explicit_vnd_instrument(question: str, start: int, end: int) -> bool:
    context = _slug(question[max(0, start - 48) : end + 48])
    return bool(
        re.search(
            r"\b(?:stock|shares|share|ticker|listed|equity|co phieu|ma chung khoan)\b",
            context,
        )
    )


def _has_local_instrument_cue(text: str, start: int, end: int) -> bool:
    return bool(
        _VND_INSTRUMENT_PREFIX.search(_fold(text[max(0, start - 64):start]))
        or _VND_INSTRUMENT_SUFFIX.match(_fold(text[end:end + 64]))
    )


def _extract_entities(
    question: str,
    context_ticker: str | None,
    *,
    user_query: bool = False,
) -> tuple[list[str], list[str]]:
    search_text = news_research_search_text(question)
    folded = _slug(search_text)
    issuer_text = _fold(question)
    name_matches = [
        (ticker, span.start(), span.end())
        for ticker, pattern in _COMPANY_ALIAS_PATTERNS
        for span in pattern.finditer(issuer_text)
        if not (
            ticker == "VJC" and (
                re.search(r"\bthai\s+$", issuer_text[:span.start()])
                or re.match(r"\s+thai(?: lan)?\b", issuer_text[span.end():])
            )
        )
    ]

    def inside_other_issuer(ticker: str, start: int, end: int) -> bool:
        return any(
            issuer != ticker and left <= start and end <= right
            and (left < start or end < right)
            for issuer, left, right in name_matches
        )

    def symbol_in_other_issuer(ticker: str, start: int, end: int) -> bool:
        return inside_other_issuer(ticker, len(_fold(question[:start])), len(_fold(question[:end])))

    hcm_city_mention = bool(
        re.search(
            r"(?:\b|(?<=\d))(?:tp|thanh pho)\s+(?:ho chi minh\b|hcm)|"
            r"\bho chi minh(?: city)?\b|\bhcm city\b|\btphcm\b",
            folded,
        )
    )
    hcm_securities_mention = bool(
        re.search(r"\b(?:hcm|hcmc) securities?\b|\bchung khoan hcmc?\b", folded)
    )
    standalone_hcm = re.search(r"(?<!tp )(?<!thanh pho )\bhcm\b(?! city)", folded)
    suppress_hcm = hcm_city_mention and not (hcm_securities_mention or standalone_hcm)
    tickers: list[str] = []
    currency_article = not user_query and has_vnd_currency_mention(question)

    def exclude_vnd(start: int, end: int) -> bool:
        return _is_vnd_currency_occurrence(question, start, end) or (
            currency_article and not _has_local_instrument_cue(question, start, end)
        )

    supplied = (context_ticker or "").strip().upper()
    preferred = _known_ticker(supplied)
    if not preferred and re.fullmatch(r"[A-Z][A-Z0-9]{2,5}", supplied):
        # A structured ticker field is a search constraint, even outside the
        # fixture universe. Retrieval still requires the symbol in the source.
        preferred = supplied
    preferred_mentions = (
        list(re.finditer(rf"(?<!\w){re.escape(preferred.casefold())}(?!\w)", issuer_text))
        if preferred else []
    )
    if preferred and (preferred != "HCM" or not suppress_hcm) and not (
        preferred_mentions
        and all(inside_other_issuer(preferred, *match.span()) for match in preferred_mentions)
    ):
        vnd_mentions = list(_VND_TOKEN.finditer(question))
        if preferred != "VND" or not (
            vnd_mentions
            and all(
                _is_vnd_currency_occurrence(question, match.start(), match.end())
                for match in vnd_mentions
            )
        ):
            tickers.append(preferred)

    ticker_pattern = r"(?<![A-Za-z0-9])[A-Z][A-Z0-9&]{1,5}(?![A-Za-z0-9])"
    # Users type symbols in either case. Article prose remains case-sensitive:
    # ordinary words such as "bid" and "gas" must not create issuer evidence.
    # Even in a query, ambiguous lowercase words need an instrument cue.
    flags = re.IGNORECASE if user_query else 0
    for match in re.finditer(ticker_pattern, question, flags):
        candidate = _known_ticker(match.group(0))
        if candidate == "CEO" and not (
            folded == "ceo" and user_query
            or re.search(r"\b(?:tap doan ceo|ceo group)\b", folded)
            or _VND_INSTRUMENT_PREFIX.search(_fold(question[:match.start()]))
            or _VND_INSTRUMENT_SUFFIX.match(_fold(question[match.end():]))
        ):
            continue
        if (
            candidate in AMBIGUOUS_TICKER_WORDS
            and not match.group(0).isupper()
            and not _is_explicit_vnd_instrument(question, match.start(), match.end())
        ):
            continue
        if candidate and symbol_in_other_issuer(candidate, *match.span()):
            continue
        if candidate == "HCM" and suppress_hcm:
            continue
        if candidate == "VND" and exclude_vnd(match.start(), match.end()):
            continue
        if candidate:
            tickers.append(candidate)

    # Support spaced ticker spellings without losing the original text offsets
    # needed to distinguish the VND instrument from a currency amount.
    for match in re.finditer(r"(?<![A-Za-z0-9])([A-Z](?:\s+[A-Z]){1,5})(?![A-Za-z0-9])", question):
        candidate = _known_ticker(re.sub(r"\s+", "", match.group(1)))
        if candidate and symbol_in_other_issuer(candidate, *match.span()):
            continue
        if candidate == "HCM" and suppress_hcm:
            continue
        if candidate == "VND" and exclude_vnd(match.start(1), match.end(1)):
            continue
        if candidate:
            tickers.append(candidate)

    # Resolve the named issuer before accepting its nested stock symbol.
    for ticker, start, end in name_matches:
        if (ticker != "HCM" or not suppress_hcm) and not inside_other_issuer(ticker, start, end):
            tickers.append(ticker)

    for match in _VND_TOKEN.finditer(question):
        if _is_explicit_vnd_instrument(
            question, match.start(), match.end()
        ) and not exclude_vnd(match.start(), match.end()):
            tickers.append("VND")

    topics: list[str] = []
    for canonical, aliases in _SECTOR_ALIASES.items():
        if any(
            re.search(rf"(?<![a-z0-9]){re.escape(_slug(alias))}(?![a-z0-9])", folded)
            for alias in aliases
        ):
            topics.append(canonical)
    for canonical, aliases in _TOPIC_ALIASES.items():
        if any(
            re.search(rf"(?<![a-z0-9]){re.escape(_slug(alias))}(?![a-z0-9])", folded)
            for alias in aliases
        ):
            topics.append(canonical)

    return list(dict.fromkeys(tickers)), list(dict.fromkeys(topics))


def resolve_tickers(
    text: str, context_ticker: str | None = None, *, user_query: bool = False,
) -> list[str]:
    """Resolve ticker context and recognized symbols or aliases in prose."""
    return _extract_entities(text, context_ticker, user_query=user_query)[0]


def news_search_focus(question: str, tickers=()):
    """Use server-owned issuer aliases, never a guessed company from a model."""
    from app.contexts.news.application.search_focus import build_search_focus
    from app.contexts.news.infrastructure.sources import NEWS_SOURCES

    groups = [source.subject_aliases for source in NEWS_SOURCES if source.subject_aliases]
    for ticker in tickers:
        groups.append((ticker, *(alias for alias, owner in _COMPANY_ALIASES.items()
                                if owner == ticker and alias != ticker.casefold())))
    return build_search_focus(question, tickers=tickers, subject_alias_groups=groups)


def query_news_focus(query, fallback_question: str = ""):
    """Reuse a single typed request focus across discovery and evidence checks."""
    from app.contexts.news.application.search_focus import SearchFocus

    focus = getattr(query, "search_focus", None)
    if focus is not None:
        return SearchFocus(**focus.model_dump())
    question = query if isinstance(query, str) else getattr(query, "question", fallback_question)
    return news_search_focus(question, getattr(query, "tickers", ()))


def _parse_date(raw: str) -> date | None:
    value = raw.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _subtract_months(value: date, months: int) -> date:
    month_index = value.year * 12 + value.month - 1 - months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


_RELATIVE_MONTHS = {
    "one": 1,
    "mot": 1,
    "two": 2,
    "hai": 2,
    "three": 3,
    "ba": 3,
    "four": 4,
    "bon": 4,
    "five": 5,
    "nam": 5,
    "six": 6,
    "sau": 6,
    "seven": 7,
    "bay": 7,
    "eight": 8,
    "tam": 8,
    "nine": 9,
    "chin": 9,
    "ten": 10,
    "muoi": 10,
    "eleven": 11,
    "muoi mot": 11,
    "twelve": 12,
    "muoi hai": 12,
}


def _historical_month_bounds(question: str, as_of: datetime) -> tuple[datetime, datetime] | None:
    """Resolve a point-in-time month reference such as “six months ago”."""
    folded = _slug(question)
    months = None
    if re.search(r"\b(?:half|nua) (?:a )?year (?:ago|before)\b|\bnua nam truoc\b", folded):
        months = 6
    else:
        number_words = "|".join(
            re.escape(value) for value in sorted(_RELATIVE_MONTHS, key=len, reverse=True)
        )
        match = re.search(
            rf"\b(?P<count>\d{{1,2}}|{number_words})\s+(?:months?|thang)\s+(?:ago|truoc)\b",
            folded,
        )
        if match:
            raw_count = match.group("count")
            months = int(raw_count) if raw_count.isdecimal() else _RELATIVE_MONTHS[raw_count]
    if months is None or not 1 <= months <= 120:
        return None

    local_day = as_of.astimezone(VIETNAM_TZ).date()
    center = _subtract_months(local_day, months)
    start_day = center - timedelta(days=15)
    end_day = center + timedelta(days=16)
    start = datetime.combine(start_day, time.min, tzinfo=VIETNAM_TZ).astimezone(UTC)
    end = datetime.combine(end_day, time.min, tzinfo=VIETNAM_TZ).astimezone(UTC)
    return start, min(end, as_of)


_NEWS_DATE = r"(?<!\d)(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{4}|\d{1,2}-\d{1,2}-\d{4})(?!\d)"
_COMPACT_NEWS_RANGE = re.compile(
    r"(?<![\d/-])(\d{1,2})(?:/(\d{1,2}))?\s*(?:den|toi|[-–—])\s*(?:ngay\s+)?"
    r"(\d{1,2})/(\d{1,2})/(\d{4})(?![\d/-])"
)


def _parsed_news_dates(question: str) -> list[date]:
    candidates = re.finditer(_NEWS_DATE, question)
    return [parsed for match in candidates if (parsed := _parse_date(match.group(1)))]


def news_knowledge_day(question: str) -> date | None:
    """Read an explicit historical knowledge cutoff independently of the article date."""
    matches = re.findall(r"\b(?:tinh (?:den|toi)|as of|as at) (?:ngay )?" + _NEWS_DATE,
                         _fold(question))
    if len(matches) != 1 or len(_parsed_news_dates(question)) != 1:
        return None
    return _parse_date(matches[0])


def news_knowledge_boundary(day: date, clock: datetime) -> datetime:
    next_day = datetime.combine(day + timedelta(days=1), time.min, tzinfo=VIETNAM_TZ)
    return min(clock, next_day.astimezone(UTC) - timedelta(microseconds=1))


def news_compact_date_range(question: str) -> tuple[date, date] | None:
    """Resolve a shared month/year in a Vietnamese publication or activity range."""
    if dividend_time_is_event_schedule(question) or news_knowledge_day(question):
        return None
    match = _COMPACT_NEWS_RANGE.search(_fold(question))
    if not match:
        return None
    first, first_month, last, last_month, year = match.groups()
    start = date(int(year), int(first_month or last_month), int(first))
    end = date(int(year), int(last_month), int(last))
    if end < start:
        raise ValueError("The requested news date range ends before it starts.")
    return start, end


def news_requested_day(question: str) -> date | None:
    if (dividend_time_is_event_schedule(question) or news_knowledge_day(question)
            or news_compact_date_range(question)):
        return None
    dates = _parsed_news_dates(question)
    return dates[0] if len(dates) == 1 else None


def news_relative_day(question: str, as_of: datetime) -> date | None:
    folded = _slug(question)
    today = bool(re.search(r"\b(?:today|hom nay|ngay nay|current day)\b", folded))
    yesterday = bool(re.search(r"\b(?:yesterday|hom qua)\b", folded))
    if today == yesterday:
        return None
    return as_of.astimezone(VIETNAM_TZ).date() - timedelta(days=int(yesterday))


def news_publication_month(question: str) -> tuple[date, date] | None:
    match = re.search(
        r"\b(?:(?:tin|bai(?: bao| viet)?)(?: [a-z0-9]+){0,4} trong kho|"
        r"(?:tin|bai(?: bao| viet)?) (?:dang|trong)|trong kho tin) "
        r"(?:(dau|giua|cuoi) )?thang (\d{1,2})[/-](20\d{2})\b",
        _fold(question),
    )
    # A digest can put an issuer or topic between "tin" and the month.
    # Do not infer a publication window from a business event's date.
    if match is None:
        text = _fold(question)
        if (
            re.search(r"\b(?:tom tat|tong hop|diem tin)\b", text)
            and re.search(r"\b(?:tin|bai bao)\b", text)
            and len(re.findall(r"\bthang \d{1,2}[/-]20\d{2}\b", text)) == 1
        ):
            match = re.search(
                r"\btrong (?:(dau|giua|cuoi) )?thang (\d{1,2})[/-](20\d{2})\b", text,
            )
    if match is None or not 1 <= (month := int(match[2])) <= 12:
        return None
    year = int(match[3])
    last = calendar.monthrange(year, month)[1]
    first, last = {"dau": (1, 10), "giua": (11, 20), "cuoi": (21, last)}.get(match[1], (1, last))
    return date(year, month, first), date(year, month, last)


def _date_bounds(
    question: str, period: str | None, as_of: datetime
) -> tuple[datetime, datetime, bool]:
    now_local = as_of.astimezone(VIETNAM_TZ)
    text = _fold(question)
    period_text = _fold(period or "")
    explicit = False

    historical_month = _historical_month_bounds(question, as_of)
    if historical_month:
        return historical_month[0], historical_month[1], True

    parsed_dates = (
        [] if dividend_time_is_event_schedule(question) or news_knowledge_day(question)
        else _parsed_news_dates(question)
    )
    date_range = news_compact_date_range(question)
    has_range_phrase = any(term in text for term in (" tu ", " den ", " to ", "between ", " from "))
    if date_range or (len(parsed_dates) >= 2 and has_range_phrase):
        start_day, end_day = date_range or parsed_dates[:2]
        if end_day < start_day:
            raise ValueError("The requested news date range ends before it starts.")
        start_local = datetime.combine(start_day, time.min, tzinfo=VIETNAM_TZ)
        end_local = datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=VIETNAM_TZ)
        return min(start_local.astimezone(UTC), as_of), min(end_local.astimezone(UTC), as_of), True
    if parsed_dates:
        start_local = datetime.combine(parsed_dates[0], time.min, tzinfo=VIETNAM_TZ)
        end_local = datetime.combine(
            parsed_dates[0] + timedelta(days=1), time.min, tzinfo=VIETNAM_TZ
        )
        return min(start_local.astimezone(UTC), as_of), min(end_local.astimezone(UTC), as_of), True
    if month := news_publication_month(question):
        start_day, last_day = month
        start = datetime.combine(start_day, time.min, tzinfo=VIETNAM_TZ).astimezone(UTC)
        end = datetime.combine(last_day + timedelta(days=1), time.min, tzinfo=VIETNAM_TZ).astimezone(UTC)
        return min(start, as_of), min(end, as_of), True

    temporal = f"{text} {period_text}"
    if relative_day := news_relative_day(temporal, as_of):
        start_local = datetime.combine(relative_day, time.min, tzinfo=VIETNAM_TZ)
        end_local = datetime.combine(relative_day + timedelta(days=1), time.min, tzinfo=VIETNAM_TZ)
        return start_local.astimezone(UTC), min(end_local.astimezone(UTC), as_of), True
    if any(term in temporal for term in ("this week", "tuan nay", "week to date")):
        monday = now_local.date() - timedelta(days=now_local.weekday())
        start_local = datetime.combine(monday, time.min, tzinfo=VIETNAM_TZ)
        return start_local.astimezone(UTC), as_of, True

    hours = news_rolling_hours(question) or news_rolling_hours(period or "")
    if hours:
        return as_of - timedelta(hours=hours), as_of, True

    days_match = re.search(r"(?<![\d/-])(\d{1,3})\s*(?:days?|ngay)\b", temporal)
    if days_match:
        days = int(days_match.group(1))
        if not 1 <= days <= 366:
            raise ValueError("News date windows must be between 1 and 366 days.")
        explicit = True
        return as_of - timedelta(days=days), as_of, explicit

    if any(term in temporal for term in ("last week", "past week", "tuan truoc", "tuan qua")):
        this_monday = now_local.date() - timedelta(days=now_local.weekday())
        previous_monday = this_monday - timedelta(days=7)
        start_local = datetime.combine(previous_monday, time.min, tzinfo=VIETNAM_TZ)
        end_local = datetime.combine(this_monday, time.min, tzinfo=VIETNAM_TZ)
        return start_local.astimezone(UTC), min(end_local.astimezone(UTC), as_of), True

    if not period_text and (reporting_quarter := news_saved_reporting_quarter(question)):
        start_local = datetime.combine(reporting_quarter[0], time.min, tzinfo=VIETNAM_TZ)
        return min(start_local.astimezone(UTC), as_of), as_of, True
    if (
        not period_text and len(quarters := mentioned_quarters(question)) == 1
        and _PUBLICATION_CUTOFF.search(_slug(question))
    ):
        quarter, year = quarters[0]
        start = datetime(year, quarter * 3 - 2, 1, tzinfo=VIETNAM_TZ)
        end = datetime(year + (quarter == 4), quarter * 3 % 12 + 1, 1, tzinfo=VIETNAM_TZ)
        return min(start.astimezone(UTC), as_of), min(end.astimezone(UTC), as_of), True
    if period_text:
        # Unknown explicit period values stay bounded to the default lane but are
        # marked explicit, so retrieval cannot widen a user-selected filter.
        return as_of - _DEFAULT_WINDOW, as_of, True
    return as_of - _DEFAULT_WINDOW, as_of, False


_ROLLING_NEWS_HOURS = re.compile(
    r"\b(?:(\d{1,4}) (?:gio qua|gio gan day)|(?:last|past) (\d{1,4}) hours?)\b"
)
_NEWS_PUBLICATION_FRAMING = re.compile(
    r"\b(?:dang (?:dung )?(?:ngay|hom nay|hom qua|trong)"
    r"(?! (?:ky|nhap))|theo ngay (?:cong bo|dang(?! (?:ky|nhap)))"
    r"|(?:published|posted) (?:on|between|today|yesterday))\b"
)
_NEWS_UPDATE_FRAMING = re.compile(
    r"\b(?:bai (?:bao |viet )?(?:moi |vua )?(?:cap nhat|dinh chinh)"
    r"|(?:duoc|vua) (?:cap nhat|dinh chinh)|(?:updated|revised) (?:on|today|yesterday))\b"
)


def news_rolling_hours(question: str) -> int | None:
    match = _ROLLING_NEWS_HOURS.search(_slug(question))
    if match is None:
        return None
    hours = int(match[1] or match[2])
    if not 1 <= hours <= 366 * 24:
        raise ValueError("News hour windows must be between 1 and 8784 hours.")
    return hours


def news_window_basis(question: str, *, explicit: bool) -> NewsWindowBasis:
    if not explicit:
        return "activity"
    folded = _slug(question)
    if _NEWS_PUBLICATION_FRAMING.search(folded) or news_publication_month(question):
        return "publication"
    if _NEWS_UPDATE_FRAMING.search(folded):
        return "update"
    return "publication" if news_rolling_hours(question) else "activity"


_SAVED_NEWS_PHRASES = (
    r"\b(?:da luu|duoc luu|trong kho(?: tin)?|kho tin|thu vien(?: tin)?|"
    r"saved(?: only)?|stored(?: only)?)\b"
)
_QUARTER_LABEL = re.compile(
    r"\bquy\s*([1-4]|iv|iii|ii|i)\s*(?:[/–-]\s*|nam\s+)?(20\d{2})\b"
)
_BUSINESS_METRIC = re.compile(
    r"\b(?:ban giao|tieu thu|san luong|ban duoc|doanh thu|loi nhuan|ket qua kinh doanh)\b"
)
_PUBLICATION_CUTOFF = re.compile(
    r"\b(?:tinh den|cho den|truoc ngay|den het|dang tai|xuat ban|phat hanh|"
    r"(?:dang|cong bo|cap nhat) (?:vao |trong )?(?:quy|thang|ngay)|"
    r"(?:bai bao|tin tuc|tin) (?:trong |cua )?quy)\b"
)


def mentioned_quarters(text: str) -> list[tuple[int, int]]:
    return [
        (int(label) if label.isdecimal() else ("i", "ii", "iii", "iv").index(label) + 1, int(year))
        for label, year in _QUARTER_LABEL.findall(_fold(text))
    ]


_SAVED_REPORTING_QUARTER = re.compile(
    r"\b(?:ket qua(?: kinh doanh)?|bao cao(?: tai chinh)?|bctc|doanh thu|loi nhuan)"
    r"\s+(?:cua\s+)?quy\s+([1-4]|iv|iii|ii|i)\s*(?:[/–-]\s*|nam\s+)?(20\d{2})\b"
)
_LIVE_NEWS_PHRASES = r"\b(?:live|moi nhat|cap nhat|latest|up to date|fresh)\b"
_NEWS_SOURCE_CONTEXT = re.compile(
    r"\b(?:tin|news|articles?|bai bao|bai viet|thu vien tin|"
    r"co (?:thong tin |cap nhat )?gi moi)\b"
)
_NEWS_SOURCE_BOUNDARY = re.compile(r"[.!?;…\r\n]+")
_SAVED_NEWS_ONLY = re.compile(
    r"\b(?:chi (?:doc|tra|xem|dung|su dung|tim trong)(?: (?:tin|cac bai|nguon))?"
    r" (?:kho(?: tin)?|(?:da )?luu)"
    r"|(?:doc|xem|dung|su dung|tra) (?:trong )?kho(?: tin)?(?: da luu)? thoi"
    r"|(?:khong(?: can)?|dung) (?:tim(?: kiem)?|tra(?: cuu)?|doc|dung|cap nhat|len)"
    r" (?:(?:them|tin(?: tuc)?(?: moi(?: nhat)?)?) )*(?:tren |tu )?(?:web|internet|online)"
    r"|(?:no|without) (?:a )?(?:web (?:search|lookup)|browsing))\b"
    r"|(?:^|\| )(?:(?:tach rieng) )?chi trong kho tin(?: da luu)?\b"
)
_EXPLICIT_WEB_NEWS = re.compile(
    r"\b(?:(?:tim(?: kiem)?|tra(?: cuu)?|doc|cap nhat)(?: them)?(?: (?:tin(?: tuc)?|bai bao))?"
    r" (?:tren |tu )?(?:web|internet|online)"
    r"|(?:tim(?: kiem)?|tra(?: cuu)?|doc|cap nhat)(?: them)? (?:tin(?: tuc)?|bai bao)"
    r"(?: [a-z0-9]+){0,10} (?:tren|tu) (?:web|internet|online)"
    r"|(?:tin(?: tuc)?|bai bao) (?:tren |tu )(?:web|internet|online)"
    r"|search (?:the )?(?:web|internet)|(?:web|online) news)\b"
)
_NEWS_FRESHNESS = re.compile(
    r"\b(?:tin(?: tuc| gi)? moi|co (?:thong tin |cap nhat )?gi moi|"
    r"hom nay|tuan nay|today|this week|(?:last|past) \d{1,3} days"
    r"|\d{1,3} ngay qua)\b"
)
_CITATION_PRESENTATION = re.compile(
    r"(^|[?!.;]\s*)(?:vui long )?(?:dan|kem|trich dan|cho biet|cho xem|neu) "
    r"(?:nguon(?: tin| bai bao)?|duong dan|lien ket)"
    r"(?: (?:va|kem) (?:ngay|thoi diem) (?:dang|cong bo))?"
    r"(?=\s*(?:[?!.;]|$))"
)
_NEWS_REQUEST_FRAMING = re.compile(
    r"^\s*(?:(?:vui long|lam on|hay)\s+)?"
    r"(?:(?:ban|anh|chi|em)(?:\s+oi)?(?:\s*[,;:]\s*|\s+))?"
    r"(?:"
    r"(?:cho|gui|dua|cung cap)\s+(?:toi|tui|minh|em|chung toi)(?:\s+(?:biet|xem))?"
    r"|(?:tim|liet ke|tom tat|cap nhat)(?:\s+giup)?\s+(?:toi|tui|minh|em)"
    r"|(?:toi|tui|minh)\s+(?:muon|can)\s+(?:biet|xem|tim|doc)"
    r")\s+(?=(?:(?:cac|nhung)\s+)?(?:tin|bai|thong tin|su kien|dien bien)\b)"
)


def _news_source_intent_text(question: str) -> str:
    # A question-ending "không?" must stay separate from the next instruction.
    return " | ".join(_slug(clause) for clause in _NEWS_SOURCE_BOUNDARY.split(question))


def infer_news_mode(question: str, *, assume_news: bool = False) -> str | None:
    """Recognize explicit news-source intent when the UI selector is automatic."""
    folded = _slug(question)
    if not assume_news and not _NEWS_SOURCE_CONTEXT.search(folded):
        return None
    source_text = _news_source_intent_text(question)
    if _SAVED_NEWS_ONLY.search(source_text):
        return "snapshot"
    # A reference to saved articles can be the comparison target of a live search.
    if _EXPLICIT_WEB_NEWS.search(source_text):
        return "live"
    # "Latest saved news" still asks to read the saved corpus.
    if re.search(_SAVED_NEWS_PHRASES, folded):
        return "snapshot"
    if news_research_intent(question).compare_previous:
        return None
    if _NEWS_FRESHNESS.search(folded) or re.search(_LIVE_NEWS_PHRASES, folded):
        return "live"
    return None


def saved_only_news_requested(question: str) -> bool:
    """An explicit restriction on external sources remains in force."""
    return bool(_SAVED_NEWS_ONLY.search(_news_source_intent_text(question)))


def explicit_web_news_requested(question: str) -> bool:
    """Recognize a direct web request apart from words about recency."""
    source_text = _news_source_intent_text(question)
    return bool(_EXPLICIT_WEB_NEWS.search(source_text) and not _SAVED_NEWS_ONLY.search(source_text))


def web_news_before_saved_restriction(question: str) -> tuple[str, ...]:
    """Keep separate explicit web requests that precede an archive restriction."""
    clauses = []
    for clause in _NEWS_SOURCE_BOUNDARY.split(question):
        if saved_only_news_requested(clause):
            break
        if explicit_web_news_requested(clause):
            clauses.append(clause)
    return tuple(clauses)


def news_saved_reporting_quarter(question: str) -> tuple[date, date] | None:
    """A reporting quarter may be discussed in a story published after it closes."""
    folded = _fold(question)
    slug = _slug(question)
    periods = mentioned_quarters(question)
    if (
        len(periods) != 1 or _PUBLICATION_CUTOFF.search(slug)
        or _NEWS_PUBLICATION_FRAMING.search(slug) or _NEWS_UPDATE_FRAMING.search(slug)
    ):
        return None
    saved = re.search(_SAVED_NEWS_PHRASES, slug) and _SAVED_REPORTING_QUARTER.search(folded)
    if not (_BUSINESS_METRIC.search(slug) or saved):
        return None
    quarter, year = periods[0]
    month = quarter * 3
    return date(year, month - 2, 1), date(year, month, calendar.monthrange(year, month)[1])


def resolve_news_mode(
    question: str,
    requested_mode: str | None = None,
    default_mode: str = "live",
    *,
    historical: bool = False,
) -> str:
    """Keep historical pins authoritative, then honor selector and source intent."""
    if historical or saved_only_news_requested(question):
        return "snapshot"
    mode = requested_mode or infer_news_mode(question) or default_mode
    if mode not in {"live", "snapshot"}:
        raise ValueError("mode must be 'live' or 'snapshot'.")
    return mode


def _search_intent_text(question: str) -> str:
    """Source and summary framing must not become required article vocabulary."""
    # Recipient/request words are not article topics. Keep this anchored to a
    # news request, so e.g. "bán cho tôi cổ phiếu" and "ngân hàng cho vay"
    # retain their substantive words. Strip accented polite particles before
    # folding: "ạ" must not turn an arbitrary trailing A into a stop word.
    expanded = re.sub(
        r"(?:\s+|[,;]\s*)(?:nhé|nhe|nhen|ạ)\s*[?!.]*\s*$", " ",
        question, flags=re.IGNORECASE,
    )
    expanded = _NEWS_REQUEST_FRAMING.sub("", news_research_search_text(expanded))
    # At the head of a news request, "những bài mới nhất của HPG" asks for
    # articles, not the word "bài" in their text. Do not strip "bài toán",
    # a substantive occurrence later in the question, or another constraint.
    expanded = re.sub(
        r"^\s*(?:(?:cac|nhung)\s+)?bai(?:\s+(?:bao|viet))?"
        r"(?=\s+(?:moi(?:\s+nhat)?|gan\s+day|ve|cua)\b)",
        " ", expanded,
    )
    # Match whole presentation instructions before punctuation is folded away.
    # A following topic/question remains intact; "nguồn vốn" and "ngày đăng
    # ký" are substantive phrases, not citation instructions.
    expanded = _CITATION_PRESENTATION.sub(r"\1", expanded)
    expanded = re.sub(
        r"\bco nguon va (?:ngay|thoi diem) (?:dang|cong bo)(?=\s*(?:[?!.;]|$))",
        " ",
        expanded,
    )
    expanded = _slug(expanded)
    expanded = re.sub(
        r"\b(?:chi (?:doc|dung)|doc) (?:cac )?(?:kho tin|thu vien(?: tin)?|tin(?: tuc)?)\b",
        " ",
        expanded,
    )
    expanded = re.sub(_SAVED_NEWS_PHRASES, " ", expanded)
    expanded = re.sub(_LIVE_NEWS_PHRASES, " ", expanded)
    expanded = _ROLLING_NEWS_HOURS.sub(" ", expanded)
    expanded = _NEWS_PUBLICATION_FRAMING.sub(" ", expanded)
    return re.sub(
        r"\b(?:dang chu y|diem noi bat|dieu can luu y|can theo doi|can luu y)\b",
        " ",
        re.sub(r"\b(?:(?:roi|sau do|va) )?(?:tom tat|summari[sz]e|summary)\b", " ", expanded),
    )


def _keywords(question: str, tickers: list[str], topics: list[str]) -> list[str]:
    known_company_tokens = {
        token
        for alias, ticker in _COMPANY_ALIASES.items()
        if ticker in tickers
        for token in alias.split()
    }
    expanded = _search_intent_text(question)
    # These stock/news framing phrases carry intent, not article relevance.
    expanded = re.sub(r"\b(?:tin tuc|co phieu)\b", " ", expanded)
    # Explicit dates and range connectors are handled by the temporal filter;
    # they should not become lexical requirements on the article text.
    expanded = re.sub(r"\b\d{1,4}\b", " ", expanded)
    expanded = re.sub(r"\b(?:from|to|between|until|since|last|past)\b", " ", expanded)
    if re.search(r"\bfpt telecom\b", expanded) and not re.search(
        r"\bfpt (?:corporation|corp)\b", expanded
    ):
        expanded = re.sub(r"\bfpt telecom\b", "telecom", expanded)
    words = [
        word
        for word in expanded.split()
        if len(word) > 1 and word not in _STOP_WORDS and word not in known_company_tokens
    ]
    for topic in topics:
        aliases = _SECTOR_ALIASES.get(topic, ()) + _TOPIC_ALIASES.get(topic, ())
        words.extend(word for alias in aliases for word in _slug(alias).split())
    return list(dict.fromkeys(words))


def plan_news_query(
    question: str,
    context_as_of: datetime | None = None,
    context_ticker: str | None = None,
    top_k: int = _MAX_TOP_K,
    snapshot_id: str | None = None,
    mode: str = "snapshot",
    period: str | None = None,
) -> NewsQuery:
    """Resolve entities and Vietnam-local date phrases into a bounded query."""
    as_of = context_as_of or datetime.now(UTC)
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("context_as_of must include a timezone.")
    as_of = as_of.astimezone(UTC)
    knowledge_day = news_knowledge_day(question)
    if knowledge_day:
        as_of = news_knowledge_boundary(knowledge_day, as_of)
    tickers, topics = _extract_entities(question, context_ticker, user_query=True)
    window_start, window_end, explicit_window = _date_bounds(question, period, as_of)
    keywords = _keywords(question, tickers, topics)
    normalized_mode = "snapshot" if knowledge_day else mode.casefold()
    if normalized_mode not in {"live", "snapshot"}:
        raise ValueError("mode must be 'live' or 'snapshot'.")
    focus = None
    if normalized_mode == "live" and len(tickers) == 1 and not explicit_window:
        scope = named_news_scope(question)
        if scope and scope.fiscal_year and has_only_dividend_fiscal_year(question, scope.fiscal_year):
            first_day = datetime(scope.fiscal_year, 1, 1, tzinfo=VIETNAM_TZ)
            window_start = min(first_day.astimezone(UTC), as_of)
            explicit_window = True
            focus = bind_scoped_event(
                news_search_focus(question, tickers), scope.label, fiscal_year=scope.fiscal_year,
            )
    return NewsQuery(
        question=question.strip(),
        tickers=tickers,
        topics=topics,
        keywords=keywords,
        source_ids=requested_media_sources(question),
        as_of=as_of,
        window_start=window_start,
        window_end=window_end,
        explicit_window=explicit_window,
        window_basis=news_window_basis(question, explicit=explicit_window),
        requested_day=news_requested_day(question),
        search_focus=NewsQueryFocus(**asdict(focus)) if focus else None,
        mode=normalized_mode,
        snapshot_id=snapshot_id,
        top_k=min(max(int(top_k), 1), max(8, 8 * (len(tickers) + len(topics))), 50),
        include_background=True,
    )


def _has_price_lookup(question: str) -> bool:
    # Vietnamese "giá" is a price cue; "đánh giá" and similar ordinary
    # compounds are not. No issuer is required: Market can ask for the ticker.
    folded = re.sub(
        r"\b(?:danh gia|chuyen gia|tham gia|quoc gia|gia dinh)\b", "", _slug(question)
    )
    return parse_price_request(folded).is_price_request


def requires_news(question: str) -> bool:
    """Return whether the question asks for news or an event-driven explanation."""
    if corporate_disclosure_requested(question):
        return True
    folded = _slug(question)
    focus = news_search_focus(question, resolve_tickers(question, user_query=True))
    if focus.verification and focus.subject_groups:
        return True
    if re.search(r"\bco (?:tin |thong tin |cap nhat )?gi moi\b", folded):
        return True
    if news_research_intent(question).mode != "latest":
        return True
    explicit_news = (
        "news",
        "tin tuc",
        "su kien",
        "announcement",
        "announced",
        "breaking",
        "article",
        "bao chi",
        "retraction",
        "retracted",
        "cancelled",
        "cancellation",
        "cong bo",
        "thong bao",
        "ke hoach",
        "dien bien",
        "co gi moi",
        "tin ve",
    )
    has_explicit_news = any(phrase in folded for phrase in explicit_news)
    if has_explicit_news:
        return True
    tickers, topics = _extract_entities(question, None, user_query=True)
    price_lookup = _has_price_lookup(question)
    # Vietnamese users often ask for a subject directly as “tin ngân hàng”,
    # “tin lãi suất”, or “tin FPT” without adding “tức”. Treat that as a News
    # request only when an issuer or known topic follows the news noun.
    if re.search(r"\btin\b", folded) and (tickers or topics or price_lookup):
        return True
    if price_lookup:
        return False
    if "cap nhat" in folded or infer_news_mode(question) is not None:
        return True
    temporal = (
        "latest",
        "recent",
        "today",
        "hom nay",
        "this week",
        "tuan nay",
        "current",
        "hien tai",
        "moi nhat",
    )
    has_temporal = any(phrase in folded for phrase in temporal)
    macro_topic = any(
        _slug(alias) in folded for aliases in _TOPIC_ALIASES.values() for alias in aliases
    )
    impact_intent = any(
        term in folded
        for term in ("impact", "affect", "effect", "anh huong", "tac dong", "policy", "chinh sach")
    )
    if macro_topic and (impact_intent or has_temporal or not requires_market(question)):
        return True
    return has_temporal and not requires_market(question)


def requires_market(question: str) -> bool:
    """Return whether the question asks for a numerical market-data answer."""
    folded = _slug(question)
    if infer_news_mode(question, assume_news=True) == "snapshot":
        folded = re.sub(
            r"\b(?:dinh gia (?:gia tri )?thuong hieu|gia tri thuong hieu|"
            r"thuong hieu (?:[a-z0-9]+ ){0,4}dinh gia)\b",
            "thuong hieu", folded,
        )
    if _has_price_lookup(folded):
        return True
    explicit_news = any(
        phrase in folded
        for phrase in (
            "news",
            "tin tuc",
            "su kien",
            "announcement",
            "bao chi",
            "cong bo",
            "thong bao",
        )
    )
    phrases = (
        "price",
        "stock price",
        "trading volume",
        "khoi luong",
        "technical",
        "phan tich ky thuat",
        "rsi",
        "macd",
        "sma",
        "moving average",
        "fundamental",
        "fundamentals",
        "valuation",
        "dinh gia",
        "eps",
        "roe",
        "market cap",
        "von hoa",
        "chart",
        "candle",
        "ohlc",
        "quote",
        "market data",
        "gia dong cua",
        "gia mo cua",
        "gia cao nhat",
    )
    if re.search(r"\bp [eb]\b", folded) or any(phrase in folded for phrase in phrases):
        return True
    if corporate_disclosure_requested(question):
        return False
    financial_metric = any(
        term in folded for term in ("revenue", "doanh thu", "profit", "loi nhuan")
    )
    asks_for_value = any(
        term in folded
        for term in (
            "how much",
            "bao nhieu",
            "numeric",
            "so voi",
            "quarter",
            "quy",
            "q1",
            "q2",
            "q3",
            "q4",
        )
    )
    return financial_metric and asks_for_value and not explicit_news
