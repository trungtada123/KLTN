"""Route an unselected report using the registered company catalog only."""

import re
import unicodedata

from app.contexts.market.domain.popular_symbols import POPULAR_SYMBOLS

COMPANY_REQUIRED = "FINANCIAL_REPORT_DOCUMENT_CHOICE_REQUIRED"
COMPANY_NOT_REGISTERED = "FINANCIAL_REPORT_COMPANY_NOT_REGISTERED"
EDITION_REQUIRED = "FINANCIAL_REPORT_EDITION_CHOICE_REQUIRED"
EDITION_NOT_AVAILABLE = "FINANCIAL_REPORT_EDITION_NOT_AVAILABLE"
MULTI_COMPANY = "FINANCIAL_REPORT_MULTI_COMPANY"
MULTI_EDITION = "FINANCIAL_REPORT_MULTI_EDITION"

# Publisher names of the reports in the demo catalog. An alias never grants
# access to a PDF: it only matches a ticker already present in the catalog.
COMPANY_ALIASES = {
    "SAWACO": ("Tổng công ty cấp nước Sài Gòn", "Cấp nước Sài Gòn"),
    "ACB": (
        "Ngân hàng Thương mại Cổ phần Á Châu",
        "Ngân hàng TMCP Á Châu",
        "Ngân hàng Á Châu",
        "Á Châu",
    ),
    "HPG": ("Tập đoàn Hòa Phát", "Hòa Phát"),
}
# These symbols are also common currency/placename/provider words. Require an
# explicit ticker marker before treating them as an unregistered company.
MARKET_TICKER_HINTS = frozenset(POPULAR_SYMBOLS) - {"VND", "HCM", "SSI", "GAS"}
CLAUSES = re.compile(r"[,;!?\n]|(?<!\d)\.|\.(?!\d)")
NEGATIVE = re.compile(r"\b(?:khong|dung)\s+(?:lay|dung|chon|xem|hoi|dung den|phai)\b|\bloai tru\b")
FOLLOWUP = re.compile(
    r"^(?:(?:vay\s+)?con\s+|(?:o|theo|tai)\s+)?(?:cot\s+)?"
    r"(?:so dau ky|so cuoi ky|dau ky|cuoi ky|ky truoc|ky nay|cung ky(?: nam truoc)?|quy truoc|nam truoc)"
    r"(?:\s+(?:thi sao|la bao nhieu|bao nhieu)(?:\s+(?:dong|vnd))?)?[?.!]*$"
)
PERIOD = re.compile(
    r"\b(?:quy\s*(?P<quarter>iv|iii|ii|i|[1-4])|"
    r"(?P<months>6|sau|9|chin|12|muoi hai)\s+thang(?:\s+dau nam)?|"
    r"(?P<year_only>nam))\s*(?:[/.-]\s*|(?:nam\s+)?)\s*(?P<year>20\d\d)\b"
)
EDITION_PREFIX = r"\b(?:bctc|bao cao(?:\s+tai chinh)?)(?:\s+(?:rieng|hop nhat|cong ty me))?"
SCOPE = re.compile(r"\b(hop nhat|rieng|cong ty me)\b")
PERIOD_COMPARISON = re.compile(
    r"^(?:(?:so voi|va)\s+)?(?:"
    r"(?:cung|dau|cuoi|ky|quy|nam|thang|tai|ngay|so dau|so cuoi|so du|"
    r"loi nhuan|tong|doanh thu|thu nhap|chi phi)\b|\d)"
)


def fold(text: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
        if not unicodedata.combining(char)
    )


def _contains(text: str, phrase: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text))


def _period(match: re.Match) -> tuple[int, str, int]:
    year = int(match["year"])
    if quarter := match["quarter"]:
        value = {"i": 1, "ii": 2, "iii": 3, "iv": 4}.get(
            quarter, int(quarter) if quarter.isdigit() else 0
        )
        return year, "quarter", value
    if months := match["months"]:
        value = {"sau": 6, "chin": 9, "muoi hai": 12}.get(
            months, int(months) if months.isdigit() else 0
        )
        return year, "months", value
    return year, "annual", 12


def _scope_set(text: str, *, catalog: bool = False) -> set[str]:
    # "riêng quý 3" and "riêng cột USD" qualify a period/column. Only use
    # them as edition scope when "riêng" directly follows a report name.
    return {
        "consolidated" if m[1] == "hop nhat" else "separate"
        for m in SCOPE.finditer(text)
        if catalog
        or not (
            m[1] == "rieng"
            and re.match(r"\s+(?:quy|thang|nam|ky|cot|dong|phan|muc)\b", text[m.end() :])
            and not re.search(r"\b(?:bctc|bao cao(?: tai chinh)?)\s+$", text[: m.start()])
        )
    }


def _unregistered_ticker(question: str, known: set[str]) -> bool:
    candidates = set(re.findall(r"\b[A-Z][A-Z0-9]{2,5}\b", question)) & MARKET_TICKER_HINTS
    explicit = re.findall(
        r"\b(?:ma co phieu|ma chung khoan|ticker)\s+([a-z0-9]{2,6})\b", fold(question)
    )
    # A clarification reply can be a bare lowercase stock symbol.
    candidates.update(
        line.strip(" .?!").upper()
        for line in question.splitlines()
        if line.strip(" .?!").upper() in MARKET_TICKER_HINTS
    )
    return bool((candidates | {x.upper() for x in explicit}) - known)


def select_report(
    documents: list[dict], question: str, prior_document: str | None
) -> tuple[str | None, bool, str | None]:
    """Return (document ID, inherit prior context, reason code). Never calls a model."""
    positive, negative = [], []
    positive_original = []
    for original in CLAUSES.split(question):
        clause = fold(original)
        stop = NEGATIVE.search(clause)
        # The original is used for detecting upper-case tokens only; stop
        # before a negative clause so excluded company names do not route.
        positive_original.append(original[: stop.start()] if stop else original)
        positive.append(" ".join((clause[: stop.start()] if stop else clause).split()))
        if stop:
            negative.append(clause[stop.start() :])
    affirm = " ".join(filter(None, positive))
    excluded = " ".join(negative)
    documents = [d for d in documents if d.get("status") == "ready" and d.get("document_id")]
    known = {d["ticker"] for d in documents if d.get("ticker")}
    aliases = {ticker: {ticker, *COMPANY_ALIASES.get(ticker, ())} for ticker in known}
    for doc in documents:
        if doc.get("ticker") in aliases and isinstance(doc.get("company_name"), str):
            if name := doc["company_name"].strip():
                aliases[doc["ticker"]].add(name)
    matches = {
        ticker
        for ticker in known
        if any(
            _contains(affirm, fold(alias)) for alias in aliases[ticker]
        )
    }
    excluded_company = any(
        _contains(excluded, fold(alias))
        for ticker in known
        for alias in aliases[ticker]
    )
    if len(matches) > 1:
        return None, False, MULTI_COMPANY
    unregistered = _unregistered_ticker("\n".join(positive_original), known)
    if unregistered and not matches:
        return None, False, COMPANY_NOT_REGISTERED
    if unregistered:
        return None, False, MULTI_COMPANY
    # In an explicit comparison with a non-period right side, auto cannot
    # establish that only one company was requested.
    compared = re.split(r"\b(?:so voi|doi chieu voi|so sanh voi)\s+", affirm)
    if len(compared) > 1 and any(not PERIOD_COMPARISON.match(side) for side in compared[1:]):
        return None, False, MULTI_COMPANY

    inherit = bool(prior_document and FOLLOWUP.fullmatch(affirm) and not excluded_company)
    if matches:
        candidates = [d for d in documents if d["ticker"] in matches]
    elif inherit:
        candidates = [d for d in documents if d["document_id"] == prior_document]
    else:
        return None, False, COMPANY_REQUIRED

    requested_scopes = _scope_set(affirm)
    excluded_scopes = _scope_set(excluded)
    if len(requested_scopes) > 1:
        return None, False, MULTI_EDITION
    # Only date words attached directly to 'BCTC/báo cáo' select an edition.
    # Other dates can be a comparative column inside the selected PDF.
    names = [
        re.escape(fold(alias))
        for ticker in matches
        for alias in sorted(aliases[ticker])
    ]
    company = rf"(?:\s+(?:cua\s+)?(?:{'|'.join(names)}))?" if names else ""
    edition_prefix = re.compile(EDITION_PREFIX + company + r"\s*$")
    versions = {
        _period(m)
        for clause in positive
        for m in PERIOD.finditer(clause)
        if edition_prefix.search(clause[: m.start()])
    }
    if len(versions) > 1:
        return None, False, MULTI_EDITION
    eligible = []
    for doc in candidates:
        period_text = fold(doc.get("period") or "")
        doc_scopes = _scope_set(period_text, catalog=True)
        doc_periods = {_period(m) for m in PERIOD.finditer(period_text)}
        if requested_scopes and doc_scopes != requested_scopes:
            continue
        if doc_scopes & excluded_scopes or versions and not versions <= doc_periods:
            continue
        eligible.append(doc)
    if not eligible:
        return None, False, EDITION_NOT_AVAILABLE
    if len(eligible) != 1:
        return None, False, EDITION_REQUIRED
    document_id = eligible[0]["document_id"]
    return document_id, inherit and document_id == prior_document, None
