"""Select standalone disclosure questions that already specify their own context."""

import re
from calendar import monthrange
from datetime import date

from app.integrations.financial_report_selection import COMPANY_ALIASES, MARKET_TICKER_HINTS, fold

_REPORT = r"(?:thuyet minh )?(?:bao cao tai chinh|bctc) (?P<scope>rieng|hop nhat|cong ty me)"
_ISSUER = r"(?: cua)? (?P<issuer>[^,]+?)"
_DAY = r"(?P<day>\d{1,2}/\d{1,2}/20\d{2})"
_QUESTION = r", (?P<question>[^?!.;]+)\??(?:\.?)"
_CITATION = r"(?: dan (?:doan thuyet minh|doan nguon|nguon)[?.!]?)?"
_FORMS = (
    re.compile(rf"tai(?: ngay)? {_DAY}, (?:theo|trong) {_REPORT}{_ISSUER}{_QUESTION}{_CITATION}"),
    re.compile(rf"(?:theo|trong) {_REPORT}{_ISSUER} tai(?: ngay)? {_DAY}{_QUESTION}{_CITATION}"),
)
_NARRATIVE = re.compile(
    r"\b(?:vi sao|tai sao|co cong bo|co trinh bay|"
    r"chinh sach ke toan|nguyen tac nao|co so lap bao cao|ghi nhan theo)\b"
)
_TOPIC = re.compile(r"\b(?:cong cu tai chinh|hang ton kho|co so lap bao cao)\b")
_UNRESOLVED_REFERENCE = re.compile(
    r"\b(?:khoan|muc|chi tieu|phan|thong tin|chinh sach|gia tri) (?:nay|do|tren)\b"
    r"|\b(?:cong cu tai chinh|hang ton kho|co so lap bao cao) (?:nay|do|tren)\b"
    r"|\b(?:nhu tren|vua hoi|vua noi)\b"
)
_UNCERTAIN = re.compile(
    r"\d|\b(?:ky nay|ky truoc|ky nao|cung ky|nam truoc|quy truoc|gan nhat|"
    r"bao nhieu|so sanh|chenh lech|tinh|tong cong|tang truong|"
    r"loi nhuan|doanh thu|tien gui|dong tien|no phai tra|tong tai san)\b"
)
_SCOPES = {"rieng": "separate", "cong ty me": "separate", "hop nhat": "consolidated"}
_POLICY = re.compile(r"\b(?:chinh sach|nguyen tac|phuong phap|co so|dinh nghia)\b")
_DEFINITION = re.compile(r"\b(?:gom nhung gi|bao gom nhung gi|la nhung gi|la gi|duoc hieu)\b")
_REQUEST = re.compile(
    r"\b(?:nao|nhu the nao|la gi|neu gi|vi sao|tai sao|trinh bay|giai thich|mo ta|cho biet)\b"
)
_DISCLOSURE_TOPIC = re.compile(
    r"\b(?:cong cu tai chinh|hang ton kho|co so lap bao cao|khau hao|tai san co dinh|"
    r"tien va (?:cac khoan )?tuong duong tien|cac khoan tuong duong tien|"
    r"gia tri hop ly|bat dong san dau tu|quyen su dung dat|"
    r"(?:cac )?khoan muc tien te co goc ngoai te|nghiep vu bang ngoai te)\b"
)
_QUANTITATIVE = re.compile(
    r"\b(?:bao nhieu|so du|so tien|so luong|so lieu|ty le|ty trong|ty suat|"
    r"tang|giam|thay doi|so sanh|so voi|doi chieu|chenh lech|tru|cong hai|tinh|"
    r"loi nhuan|lai rong|lai gop|lai truoc thue|lai sau thue|doanh so|"
    r"doanh thu|dong tien|no phai tra|tong tai san|phan tram|"
    r"gia co phieu|tin tuc)\b|%|\bgia tri\b(?! hop ly)"
)
_CONTEXT_REFERENCE = re.compile(
    r"\b(?:chi tieu|khoan|muc|chinh sach|phuong phap|nguyen tac|co so|dinh nghia|phan|"
    r"thong tin|gia tri|bao cao|cong ty|khau hao|tien)(?: [a-z]+){0,4} (?:nay|do|tren|ay)\b"
    r"|\b(?:nhu tren|nhu truoc|vua hoi|vua noi|da hoi|tiep tuc|tuong tu|"
    r"ky nay|ky truoc|cung ky|nam truoc|quy truoc|thang truoc|nam nay|quy nay|thang nay|"
    r"dau ky|cuoi ky|gan nhat|moi nhat|hien tai|hom nay)\b|^(?:vay |con |the )"
)
_NEGATED_POLICY = re.compile(
    r"\b(?:khong|dung|bo qua) (?:hoi |noi ve |can )?"
    r"(?:chinh sach|nguyen tac|phuong phap|co so|dinh nghia|giai thich)\b"
)
_SOURCE_SUFFIX = re.compile(
    r"[?!.] (?:vui long )?(?:dan (?:doan thuyet minh|doan nguon|o nguon|nguon)|"
    r"trich dan nguon|kem nguon|cho xem o nguon|cho biet nguon)[?.!]?$"
)
_NUMBER_NAMES = {
    "mot": 1, "nhat": 1, "hai": 2, "ba": 3, "tu": 4, "bon": 4,
    "nam": 5, "sau": 6, "bay": 7, "tam": 8, "chin": 9,
    "muoi": 10, "muoi mot": 11, "muoi hai": 12,
    "i": 1, "ii": 2, "iii": 3, "iv": 4,
}
_FACE_VALUE_SUBJECT = r"(?:menh gia)\s+(?:cua\s+|moi\s+)?(?P<instrument>co phieu|trai phieu)\b"
_FACE_VALUE_REQUEST = re.compile(_FACE_VALUE_SUBJECT)
_FACE_VALUE_LINE = re.compile(
    rf"[“\"*\s-]*{_FACE_VALUE_SUBJECT}(?:\s+dang luu hanh)?\s*(?:la\s+|:\s*)"
    r"(?:\d{1,3}(?:\.\d{3})+|\d{1,3}(?:,\d{3})+|\d+)[ \t]+(?:dong|vnd)"
    r"(?:\s*/\s*(?P<denominator>co phieu|trai phieu))?[.”\"*\s]*"
)
_FACE_VALUE_CALCULATION = re.compile(
    r"\b(?:so sanh|so voi|chenh lech|tinh|tang|giam|tong menh gia|nhan|chia|tru)\b"
)
_CALENDAR_FORMS = (
    ("iso", re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")),
    ("day", re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b")),
    ("day", re.compile(r"\b(?:ngay )?(\d{1,2}) thang (\d{1,2}) (?:nam )?(\d{4})\b")),
    ("quarter", re.compile(
        r"\b(?:quy|q)\s*(iv|iii|ii|i|[1-4]|mot|nhat|hai|ba|tu|bon)"
        r"(?:\s*[/.-]\s*|\s+(?:nam )?)(\d{4})\b"
    )),
    ("half", re.compile(r"\bnua (dau|cuoi)(?: nam)? (\d{4})\b")),
    ("duration", re.compile(
        r"\b(12|11|10|[1-9]|muoi hai|muoi mot|muoi|mot|hai|ba|bon|tu|nam|sau|bay|tam|chin)"
        r" thang(?: dau(?: nam)?)?(?:\s*[/.-]\s*|\s+(?:nam )?)(\d{4})\b"
    )),
    ("month", re.compile(
        r"\bthang (12|11|10|[1-9]|muoi hai|muoi mot|muoi|mot|hai|ba|bon|tu|nam|sau|bay|tam|chin)"
        r"(?:\s*[/.-]\s*|\s+(?:nam )?)(\d{4})\b"
    )),
    ("year", re.compile(r"\b(?:nam )?(\d{4})\b")),
)


def disclosure_subjects(question: str) -> frozenset[str]:
    """Return literal disclosure topics, without choosing a report or period."""
    text = " ".join(fold(question).split())
    return frozenset(match[0] for match in _DISCLOSURE_TOPIC.finditer(text))


def reported_face_value_subject(question: str) -> str | None:
    """Identify a request for a printed security denomination."""
    text = " ".join(fold(question).split())
    match = _FACE_VALUE_REQUEST.search(text)
    if match is None or _FACE_VALUE_CALCULATION.search(text):
        return None
    return match["instrument"]


def matches_reported_face_value_line(line: str, subject: str) -> bool:
    """Allow a complete source line with its own unit and the requested security."""
    match = _FACE_VALUE_LINE.fullmatch(fold(line))
    return bool(match and match["instrument"] == subject and match["denominator"] in {None, subject})


def _source_period(source_context: dict | None) -> tuple[date, date, str] | None:
    if not isinstance(source_context, dict):
        return None
    scope = source_context.get("scope")
    period = source_context.get("report_period")
    if not isinstance(scope, str) or scope not in {"separate", "consolidated"}:
        return None
    if not isinstance(period, dict):
        return None
    value = period.get("value")
    witnesses = period.get("witnesses")
    if not isinstance(value, dict) or not isinstance(witnesses, list):
        return None
    if not any(
        isinstance(witness, dict) and witness.get("kind") == "CANONICAL_REPORT_COVER"
        and witness.get("page") == 1
        and witness.get("source_unit_id") and witness.get("exact_quote")
        for witness in witnesses
    ):
        return None
    try:
        start, end = date.fromisoformat(value["start"]), date.fromisoformat(value["end"])
    except (KeyError, TypeError, ValueError):
        return None
    return (start, end, scope) if start <= end else None


def _calendar_text(text: str, start: date, end: date) -> str | None:
    """Consume only explicit calendar mentions equivalent to this source report."""
    for kind, pattern in _CALENDAR_FORMS:
        for match in pattern.finditer(text):
            try:
                if kind in {"iso", "day"}:
                    parts = [int(part) for part in match.groups()]
                    requested = date(*parts) if kind == "iso" else date(*reversed(parts))
                    if requested != end:
                        return None
                elif kind == "year":
                    if int(match[1]) != end.year:
                        return None
                else:
                    year = int(match[2])
                    if kind == "half":
                        first, last = (1, 6) if match[1] == "dau" else (7, 12)
                    else:
                        number = int(match[1]) if match[1].isdigit() else _NUMBER_NAMES[match[1]]
                        first = (number - 1) * 3 + 1 if kind == "quarter" else number
                        last = first + 2 if kind == "quarter" else number
                    period_start = date(year, 1 if kind == "duration" else first, 1)
                    period_end = date(year, last, monthrange(year, last)[1])
                    if (period_start, period_end) != (start, end):
                        return None
            except (KeyError, TypeError, ValueError):
                return None
        text = pattern.sub(" ", text)
    if re.search(r"\d|\b(?:nam|quy|thang|ngay|nua)\b", text):
        return None
    return " ".join(text.split())


def report_calendar_matches(question: str, report_period: dict) -> bool:
    """Check any explicit calendar references against a registered report interval."""
    try:
        start, end = (date.fromisoformat(report_period[key]) for key in ("start", "end"))
    except (KeyError, ValueError, TypeError):
        return False
    return start <= end and _calendar_text(" ".join(fold(question).split()), start, end) is not None


def _context_disclosure(question: str, document: dict, source_context: dict | None):
    if not (period := _source_period(source_context)) or not document.get("ticker"):
        return None
    start, end, scope = period
    text = " ".join(fold(question).split())
    requested_scopes = {_SCOPES[match[0]] for match in re.finditer(
        r"\b(?:rieng|hop nhat|cong ty me)\b", text,
    )}
    if requested_scopes and requested_scopes != {scope}:
        return None
    # The caller has selected one registered document; an explicit other issuer
    # or an unresolved history reference still needs normal interpretation.
    for ticker, aliases in COMPANY_ALIASES.items():
        if ticker != document["ticker"] and any(
            re.search(r"\b" + re.escape(fold(alias)) + r"\b", text)
            for alias in (ticker, *aliases)
        ):
            return None
    tickers = set(re.findall(r"\b[A-Z][A-Z0-9]{2,5}\b", question)) & MARKET_TICKER_HINTS
    if tickers - {document["ticker"]}:
        return None
    if (_CONTEXT_REFERENCE.search(text) or _UNRESOLVED_REFERENCE.search(text)
            or _NEGATED_POLICY.search(text)):
        return None
    prompt = _SOURCE_SUFFIX.sub("", text).strip(" ?!.")
    calendar_text = _calendar_text(prompt, start, end)
    if calendar_text is None or re.search(r"[?!.;]", calendar_text):
        return None
    if _QUANTITATIVE.search(calendar_text) or not _DISCLOSURE_TOPIC.search(calendar_text):
        return None
    clear_policy = _POLICY.search(calendar_text) and _REQUEST.search(calendar_text)
    clear_definition = (
        _DEFINITION.search(calendar_text)
        and re.search(r"\b(?:thuyet minh|bao cao|bctc)\b", calendar_text)
    )
    clear_disclosure = _NARRATIVE.search(calendar_text)
    if not (clear_policy or clear_definition or clear_disclosure):
        return None
    # This date identifies the cover-backed source document only. It does not
    # add a numeric period, alter the original question, or supply answer data.
    return end.isoformat(), scope


def explicit_disclosure(
    question: str, document: dict, *, source_context: dict | None = None,
) -> tuple[str, str] | None:
    """Recognize literal disclosures, optionally with a verified source report context.

    The contextual result identifies the selected document's cover period and
    scope, never a numeric operand period. Callers must preserve the original
    question and independently verify the report pin and supported report end.
    """
    normalized = " ".join(fold(question).split())
    for form in _FORMS:
        if match := form.fullmatch(normalized):
            break
    else:
        return _context_disclosure(question, document, source_context)
    ticker = document.get("ticker")
    aliases = (ticker, document.get("company_name"), *COMPANY_ALIASES.get(ticker, ()))
    if match["issuer"] not in {" ".join(fold(name).split()) for name in aliases if name}:
        return None
    prompt = match["question"]
    if (
        not _NARRATIVE.search(prompt) or not _TOPIC.search(prompt)
        or _UNCERTAIN.search(prompt) or _UNRESOLVED_REFERENCE.search(prompt)
    ):
        return None
    day, month, year = map(int, match["day"].split("/"))
    try:
        return date(year, month, day).isoformat(), _SCOPES[match["scope"]]
    except ValueError:
        return None
