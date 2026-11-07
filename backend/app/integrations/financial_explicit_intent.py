"""Select standalone disclosure questions that already specify their own context."""

import re
from datetime import date

from app.integrations.financial_report_selection import COMPANY_ALIASES, fold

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


def explicit_disclosure(question: str, document: dict) -> tuple[str, str] | None:
    """Recognize only a complete report, issuer, date and disclosure request."""
    normalized = " ".join(fold(question).split())
    for form in _FORMS:
        if match := form.fullmatch(normalized):
            break
    else:
        return None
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
