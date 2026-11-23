"""Route an unselected report using the registered company catalog only."""

import re
import unicodedata
from calendar import monthrange
from datetime import date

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
    "TCB": ("Techcombank", "Ngân hàng TMCP Kỹ Thương Việt Nam"),
}
# These symbols are also common currency/placename/provider words. Require an
# explicit ticker marker before treating them as an unregistered company.
MARKET_TICKER_HINTS = frozenset(POPULAR_SYMBOLS) - {"VND", "HCM", "SSI", "GAS"}
CLAUSES = re.compile(r"[,;!?\n]|(?<!\d)\.|\.(?!\d)")
NEGATIVE = re.compile(r"\b(?:khong|dung)\s+(?:lay|dung|chon|xem|hoi|dung den|phai)\b|\bloai tru\b")
FOLLOWUP = re.compile(
    r"^(?:(?:vay\s+)?con\s+|(?:o|theo|tai)\s+)?(?:cot\s+)?"
    r"(?:so dau ky|so cuoi ky|dau ky|cuoi ky|ky truoc|ky nay|"
    r"cung ky(?: nam truoc)?|quy truoc|nam truoc)"
    r"(?:\s+(?:thi sao|la bao nhieu|bao nhieu)(?:\s+(?:dong|vnd))?)?[?.!]*$"
)
_ASSURANCE = (
    r"(?:(?:da(?:\s+duoc)?|duoc|chua)\s+)?(?:soat xet|kiem toan)"
)
_ASSURANCE_TERM = re.compile(rf"\b{_ASSURANCE}\b")
_PERIOD_BASE = (
    r"(?:quy\s*|q\s*(?=[1-4]))(?P<quarter>iv|iii|ii|i|[1-4])|"
    r"(?P<months>6|sau|9|chin|12|muoi hai)\s+thang(?:\s+dau nam)?"
)
_PERIOD_YEAR = r"\s*(?:[/.-]\s*|(?:nam\s+)?)\s*(?P<year>20\d\d)\b"
PERIOD = re.compile(rf"\b(?:{_PERIOD_BASE}|(?P<year_only>nam)){_PERIOD_YEAR}")
_EDITION_PERIOD = re.compile(
    rf"\b(?:{_PERIOD_BASE}|(?P<half_year>ban nien|giua nien do|nua dau(?: nam)?)|"
    rf"(?P<year_only>(?:ca\s+)?nam))"
    r"(?:\s+(?:rieng|hop nhat|cong ty me|tong hop))?"
    rf"(?:\s+\(?{_ASSURANCE}\)?)?{_PERIOD_YEAR}"
)
EDITION_PREFIX = (
    r"\b(?:ban|bctc|thuyet minh|(?:thuyet minh\s+)?bao cao"
    r"(?:\s+(?:(?:tinh hinh )?tai chinh|luu chuyen tien te))?)"
    r"(?:\s+(?:rieng|hop nhat|cong ty me|tong hop))?"
)
SCOPE = re.compile(r"\b(hop nhat|rieng|cong ty me|tong hop)\b")
ANY_EDITION = re.compile(r"(?:(?:ky|bao cao|ban) )?(?:nao cung duoc|moi nhat)|tuy ban")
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


def edition_period(match: re.Match) -> tuple[int, str, int]:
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
    if match.groupdict().get("half_year"):
        return year, "months", 6
    return year, "annual", 12


def report_period_label_dates(label: str) -> tuple[date, date] | None:
    """Read explicit calendar bounds from a complete period option label."""
    match = _EDITION_PERIOD.fullmatch(" ".join(fold(label).strip(" .?!").split()))
    return _edition_dates(*edition_period(match)) if match else None


def _edition_dates(year: int, kind: str, length: int) -> tuple[date, date]:
    first = (length - 1) * 3 + 1 if kind == "quarter" else 1
    last = length * 3 if kind == "quarter" else length
    return date(year, first, 1), date(year, last, monthrange(year, last)[1])


def _assurance_terms(text: str) -> set[tuple[str, bool]]:
    return {
        ("review" if match[0].endswith("soat xet") else "audit", not match[0].startswith("chua "))
        for match in _ASSURANCE_TERM.finditer(text)
    }


def _requested_editions(positive, aliases):
    names = [re.escape(fold(alias)) for alias in sorted(aliases)]
    company = rf"(?:\s+(?:cua\s+)?(?:{'|'.join(names)}))?" if names else ""
    prefix = re.compile(EDITION_PREFIX + company + rf"(?:\s+{_ASSURANCE})?\s*$")
    suffix = re.compile(rf"^{company}\s*\(?{_ASSURANCE}\b")
    interim_close = re.compile(
        EDITION_PREFIX + rf"\s+(?:ban nien|giua nien do){company}"
        r"\s+(?:tai |den |ket thuc )?(?:ngay )?30[/.-]0?6[/.-](?P<year>20\d{2})\b"
    )
    versions, assurance, scopes = set(), set(), set()
    for clause in positive:
        if interim := interim_close.search(clause):
            versions.add((int(interim["year"]), "months", 6))
            scopes |= _scope_set(interim[0], catalog=True)
        for match in _EDITION_PERIOD.finditer(clause):
            leading = prefix.search(clause[:match.start()])
            if leading is None:
                continue
            versions.add(edition_period(match))
            assurance |= _assurance_terms(leading[0] + " " + match[0])
            if trailing := suffix.match(clause[match.end():]):
                assurance |= _assurance_terms(trailing[0])
            scopes |= _scope_set(leading[0] + " " + match[0], catalog=True)
    return versions, assurance, scopes


def _matches_edition(document, versions, assurance) -> bool:
    label = fold(document.get("period") or "")
    periods = {edition_period(match) for match in _EDITION_PERIOD.finditer(label)}
    return versions <= periods and assurance <= _assurance_terms(label)


def _nine_month_equivalent(document, versions, assurance) -> bool:
    """Accept a verified September close across the two names of the same filing."""
    if len(versions) != 1 or assurance:
        return False
    year, kind, length = next(iter(versions))
    alternative = {("months", 9): ("quarter", 3), ("quarter", 3): ("months", 9)}.get(
        (kind, length),
    )
    return bool(
        alternative and _closing_date(document) == date(year, 9, 30)
        and _matches_edition(document, {(year, *alternative)}, set())
    )


def _explicit_report_edition(documents, question):
    clauses = CLAUSES.split(question)
    positive = [NEGATIVE.split(fold(clause), maxsplit=1)[0].strip() for clause in clauses]
    positive_original = "\n".join(clause[:stop.start()] if (stop := NEGATIVE.search(fold(clause)))
                                   else clause for clause in clauses)
    known = {doc["ticker"] for doc in documents if doc.get("ticker")}
    if len(known) != 1 or _unregistered_ticker(positive_original, known):
        return None
    text = " ".join(positive)
    if any(
        ticker not in known and any(_contains(text, fold(alias)) for alias in (ticker, *aliases))
        for ticker, aliases in COMPANY_ALIASES.items()
    ):
        return None
    ticker = next(iter(known))
    aliases = {ticker, *COMPANY_ALIASES.get(ticker, ())}
    aliases.update(
        doc["company_name"] for doc in documents if isinstance(doc.get("company_name"), str)
    )
    versions, assurance, scopes = _requested_editions(positive, aliases)
    if len(versions) != 1 or len(assurance) > 1 or len(scopes) > 1:
        return None
    return versions, assurance, scopes


def describe_requested_report_edition(documents: list[dict], question: str) -> str | None:
    """Describe the edition independently of whether the catalog has it."""
    edition = _explicit_report_edition(documents, question)
    if edition is None:
        return None
    versions, assurance, _ = edition
    year, kind, length = next(iter(versions))
    period = (
        f"quý {length} năm {year}" if kind == "quarter"
        else f"bán niên năm {year}" if kind == "months" and length == 6
        else f"{length} tháng năm {year}" if kind == "months"
        else f"năm {year}"
    )
    if assurance:
        method, positive = next(iter(assurance))
        action = "soát xét" if method == "review" else "kiểm toán"
        period += f" {'đã' if positive else 'chưa'} {action}"
    return period


def filter_requested_report_editions(documents: list[dict], question: str) -> list[dict] | None:
    """Limit an already company-scoped catalog to a single explicit report edition."""
    edition = _explicit_report_edition(documents, question)
    if edition is None:
        return None
    versions, assurance, scopes = edition
    candidates = [
        doc for doc in documents if not scopes
        or _scope_set(fold(doc.get("period") or ""), catalog=True) == scopes
    ]
    return [doc for doc in candidates if _matches_edition(doc, versions, assurance)] or [
        doc for doc in candidates if _nine_month_equivalent(doc, versions, assurance)
    ]


def current_report_documents(documents: list[dict], *, pinned_id: str | None = None) -> list[dict]:
    """Remove proven predecessors from default search, retaining explicit source access."""
    by_sha = {doc["sha256"]: doc for doc in documents if doc.get("sha256")}
    superseded = set()
    for doc in documents:
        previous = by_sha.get(doc.get("replaces_sha256"))
        if (
            previous and doc["document_id"] != previous["document_id"]
            and doc.get("provenance") == previous.get("provenance") == "cafef"
            and doc.get("status") == previous.get("status") == "ready"
            and all(doc.get(key) and doc[key] == previous.get(key)
                    for key in ("ticker", "period", "period_end"))
        ):
            superseded.add(previous["document_id"])
    return [doc for doc in documents if (
        doc["document_id"] == pinned_id or doc["document_id"] not in superseded
    )]


def requested_edition_dates(document: dict, question: str) -> tuple[date, date] | None:
    """Calendar bounds of the edition explicitly named in the question."""
    edition = _explicit_report_edition([document], question)
    if edition is None:
        return None
    versions, assurance, scopes = edition
    label = fold(document.get("period") or "")
    if not (
        _matches_edition(document, versions, assurance)
        or _nine_month_equivalent(document, versions, assurance)
    ) or (
        scopes and _scope_set(label, catalog=True) != scopes
    ):
        return None
    start, end = _edition_dates(*next(iter(versions)))
    return (start, end) if end == _closing_date(document) else None


def _scope_set(text: str, *, catalog: bool = False) -> set[str]:
    # "riêng quý 3" and "riêng cột USD" qualify a period/column. Only use
    # them as edition scope when "riêng" directly follows a report name.
    return {
        {"hop nhat": "consolidated", "tong hop": "combined"}.get(m[1], "separate")
        for m in SCOPE.finditer(text)
        if catalog
        or (
            (m[1] != "tong hop" or re.search(
                r"\b(?:bctc|bao cao(?: (?:tinh hinh )?tai chinh)?|ban)\s+$", text[:m.start()],
            ))
            and not (
                m[1] == "rieng"
                and re.match(r"\s+(?:quy|thang|nam|ky|cot|dong|phan|muc)\b", text[m.end():])
                and not re.search(r"\b(?:bctc|bao cao(?: tai chinh)?)\s+$", text[:m.start()])
            )
        )
    }


def has_requested_scope(question: str, *, scope: str | None = None) -> bool:
    scopes = {
        item
        for clause in CLAUSES.split(question)
        for item in _scope_set(NEGATIVE.split(fold(clause), maxsplit=1)[0])
    }
    return bool(scopes) if scope is None else scopes == {scope}


def catalog_report_scope(label: str, registered_scope: str | None = None) -> str | None:
    """Use the registered scope or an unambiguous edition label for display."""
    scopes = _scope_set(fold(label), catalog=True)
    if isinstance(registered_scope, str) and registered_scope in {"separate", "consolidated", "combined"}:
        # Mixed or conflicting metadata should not look like a confirmed edition.
        return registered_scope if not scopes or scopes == {registered_scope} else None
    return next(iter(scopes)) if len(scopes) == 1 else None


def _closing_date(document: dict) -> date | None:
    value = document.get("period_end")
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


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
    documents: list[dict], question: str, prior_document: str | None, *,
    report_end: date | None = None, prefer_latest: bool = False,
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
    candidates = current_report_documents(candidates)

    requested_scopes = _scope_set(affirm)
    excluded_scopes = _scope_set(excluded)
    if len(requested_scopes) > 1:
        return None, False, MULTI_EDITION
    # Only date words attached directly to 'BCTC/báo cáo' select an edition.
    # Other dates can be a comparative column inside the selected PDF.
    versions, assurance, _ = _requested_editions(
        positive, {alias for ticker in matches for alias in aliases[ticker]},
    )
    if len(versions) > 1 or len(assurance) > 1:
        return None, False, MULTI_EDITION
    scoped = []
    for doc in candidates:
        period_text = fold(doc.get("period") or "")
        doc_scopes = _scope_set(period_text, catalog=True)
        if requested_scopes and doc_scopes != requested_scopes:
            continue
        if doc_scopes & excluded_scopes:
            continue
        scoped.append(doc)
    if report_end is not None:
        scoped = [doc for doc in scoped if _closing_date(doc) == report_end]
    eligible = [doc for doc in scoped if _matches_edition(doc, versions, assurance)] or [
        doc for doc in scoped if _nine_month_equivalent(doc, versions, assurance)
    ]
    if not eligible:
        return None, False, EDITION_NOT_AVAILABLE
    if prefer_latest and len(eligible) > 1:
        closing_dates = [(doc, _closing_date(doc)) for doc in eligible]
        if all(day is not None for _, day in closing_dates):
            latest = max(day for _, day in closing_dates if day is not None)
            eligible = [doc for doc, day in closing_dates if day == latest]
            annual = [
                doc for doc in eligible
                if any(edition_period(m)[1] == "annual" for m in
                       _EDITION_PERIOD.finditer(fold(doc.get("period") or "")))
            ]
            if annual:
                eligible = annual
    if len(eligible) != 1:
        return None, False, EDITION_REQUIRED
    document_id = eligible[0]["document_id"]
    return document_id, inherit and document_id == prior_document, None
