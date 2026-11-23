"""Identify corporate events that are answered by disclosure evidence."""

import re

from app.contexts.news.application.evidence_coverage import disclosure_history_requested
from app.contexts.news.application.search_focus import fold_text

_DIVIDEND = re.compile(r"\b(?:co tuc|dividends?)\b")
_DIVIDEND_TERMS = re.compile(
    r"\b(?:chi tra|tra co tuc|chia|tam ung|chot quyen|chot danh sach|thanh toan|"
    r"huong quyen|moi co|dong moi co|dong co phieu|hinh thuc|phuong an|"
    r"giao dich|mua ban|nhan them|duoc bao nhieu|bao nhieu tien|dua ve tai khoan)\b"
)
_OWNERSHIP_TERMS = re.compile(
    r"\b(?:nam (?:giu|gian tiep|truc tiep|bao nhieu|hon|gan)|"
    r"(?<!chu )so huu|kiem soat)\b"
)
_OWNERSHIP_UNIT = re.compile(
    r"\b(?:bao nhieu phan tram|ty le so huu|von dieu le|nam giu gian tiep|nam gian tiep|"
    r"so huu gian tiep|chao mua cong khai|(?:nam(?: giu)?|so huu) bao nhieu co phan)\b"
)
_EQUITY_TRANSACTION = re.compile(
    r"\b(?:thoai von|thau tom|chao mua|sap nhap|mua (?:lai )?co phan|"
    r"chuyen nhuong (?:co phan|co phieu|phan von)|ban (?:xong |het )?(?:phan )?von|"
    r"chuyen giao quyen so huu)\b"
)
_LEADERSHIP = re.compile(
    r"\b(?:bo nhiem|mien nhiem|tu nhiem|thay nguoi dieu hanh|doi nguoi dieu hanh|"
    r"quyen tong giam doc|quyen giam doc|giao dieu hanh|bau chu tich)\b"
)
_PLAN = re.compile(r"\b(?:ke hoach|muc tieu)\b")
_BOARD_DECISION = re.compile(r"\b(?:nghi quyet|dieu chinh|thong qua)\b")
_REPORT = re.compile(
    r"\b(?:bctc|bao cao (?:tai chinh|hop nhat|rieng|cong ty me)|"
    r"bang can doi ke toan|thuyet minh|financial statements?|balance sheet)\b"
)
_PUBLICATION_DATE = re.compile(
    r"\b(?:bai dang|dang (?:dung )?(?:ngay|thang|vao)|ngay dang(?! ky)|"
    r"(?:da luu|trong kho) (?:ngay|thang)|published|posted)\b"
)
_SCHEDULE = re.compile(
    r"\b(?:hen tra co tuc|tra co tuc (?:vao|ngay|cuoi|giua|dau)|"
    r"chi tra co tuc (?:vao|ngay|cuoi|giua|dau)|du kien (?:tra|chi tra)|"
    r"ngay thanh toan|lich thanh toan|ngay chot quyen|ngay dang ky cuoi cung)\b"
)
_CALENDAR_MENTION = re.compile(
    r"\b(?:\d{1,2} \d{1,2} \d{4}|\d{4} \d{1,2} \d{1,2}|"
    r"(?:cuoi |giua |dau )?thang \d{1,2}(?: \d{4})?)\b"
)


def corporate_disclosure_requested(question: str) -> bool:
    """Recognize a concrete disclosure question without changing a report request."""
    words = fold_text(question)
    if _REPORT.search(words):
        return False
    return bool(
        _DIVIDEND.search(words) and _DIVIDEND_TERMS.search(words)
        or _OWNERSHIP_TERMS.search(words) and (_OWNERSHIP_UNIT.search(words) or "%" in question)
        or _EQUITY_TRANSACTION.search(words)
        or _LEADERSHIP.search(words)
        or _PLAN.search(words) and _BOARD_DECISION.search(words)
        or disclosure_history_requested(question)
    )


def dividend_time_is_event_schedule(question: str) -> bool:
    """Keep a named dividend payment/record date distinct from article publication."""
    words = fold_text(question)
    return bool(
        _DIVIDEND.search(words) and _SCHEDULE.search(words) and _CALENDAR_MENTION.search(words)
        and not _PUBLICATION_DATE.search(words)
    )
