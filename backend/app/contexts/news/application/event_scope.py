"""Recognize explicitly named News events without interpreting their outcomes."""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from app.contexts.news.application.search_focus import fold_text, literal_project_types

_PROJECT = re.compile(r"\b(?:dự án|du an|project)\s+([^.,;?!:\n]+)", re.IGNORECASE)
_NAME_TOKEN = re.compile(r"[\w]+(?:-[\w]+)*")
_NUMBERED_PROJECT = re.compile(r"\b((?:[A-ZÀ-ỸĐ][^\W\d_]+\s+){2,5}\d{1,2})\b")
_DIVIDEND_YEAR = re.compile(
    r"\bco tuc(?:(?: bang)? tien mat)? "
    r"(?:(?:cua (?:[a-z0-9]+ ){1,12}?)?(?:cho )?nam (?:tai chinh )?|"
    r"(?:(?!(?:bai|dang|trong|vao|cong|thong|nam|va|hoac)\b)[a-z0-9]+ ){1,6}"
    r"(?:cho )?nam (?:tai chinh )?|"
    r"tu nguon loi nhuan nam )?"
    r"(20\d{2})\b"
)
_ACTION_YEAR = re.compile(r"\b(?:trong nam|vao nam|ngay nao nam|dai hoi nam) (20\d{2})\b")
_DIVIDEND_YEAR_PAIR = re.compile(r"\b20\d{2} (?:va|voi|so voi) (?:nam )?(20\d{2})\b")
_CASH = re.compile(r"\b(?:co tuc(?: bang)? tien mat|bang tien mat)\b")
_DIVIDEND_FORM_CHOICE = re.compile(r"\b(?:tien(?: mat)? hay co phieu|co phieu hay tien(?: mat)?)\b")
_DIVIDEND_TOPIC = re.compile(r"\b(?:co tuc|dividends?)\b")
_DIVIDEND_REVISION_REQUEST = re.compile(
    r"\b(?:thay doi (?:gi|ra sao|the nao|tu|sang)|da thay doi|co (?:bi )?thay doi|"
    r"doi (?:ra sao|the nao|sang (?:gi|hinh thuc nao))|"
    r"doi (?:phuong an|hinh thuc|ty le)|sua (?:doi )?phuong an|"
    r"dieu chinh (?:phuong an|ra sao|the nao)|tu [^.;?!]{1,80} sang [^.;?!]{1,80}|"
    r"(?:what|how) [^.;?!]{0,35} chang(?:e|ed)|chang(?:e|ed) from)\b"
)
_INITIAL_DIVIDEND_PLAN = re.compile(r"\b(?:phuong an|de xuat) (?:ban dau|luc dau)\b")
_FINAL_DIVIDEND_PLAN = re.compile(r"\b(?:phuong an (?:cuoi|chot)|muc (?:cuoi cung|da chot))\b")
_DIVIDEND_AMOUNT = re.compile(
    r"\b(?:muc co tuc|ty le co tuc|co tuc(?: bang)? tien mat"
    r"(?: \w+){0,6} (?:bao nhieu|the nao|ra sao)|"
    r"(?:bao nhieu|muc nao) (?:dong|tren moi co phieu))\b"
)
_DIVIDEND_PAYMENT = re.compile(
    r"\b(?:ngay (?:du kien |thuc te )?(?:tra|thanh toan|chi tra)|"
    r"(?:tra|thanh toan|chi tra)(?: \w+){0,5} (?:ngay nao|khi nao|hom nao)|"
    r"lich (?:du kien )?(?:tra|thanh toan|chi tra))\b"
)
_PROJECT_PHASE = re.compile(r"\b(?:chuan bi|du kien|ke hoach|trien khai|cong bo)\b")
_PROJECT_OUTCOME = re.compile(r"\b(?:hoan thanh|van hanh|hoat dong|khanh thanh)\b")
_STAGES = re.compile(r"\b(?:roi|sau do|hai moc|cac moc|tung moc|dien bien|tien do|timeline)\b")
_MONTH_RANGE = re.compile(
    r"\btu thang (\d{1,2})(?: (20\d{2}))? (?:den|toi) thang (\d{1,2}) (20\d{2})\b"
)
_OTHER_TIME_SCOPE = re.compile(
    r"\b(?:(?:tu|den|toi|truoc|sau) (?:ngay |nam )?\d+|(?:ngay|thang|quy|tuan) \d+|"
    r"hom (?:nay|qua)|gan day|\d+ (?:gio|ngay|tuan|thang|nam) qua|"
    r"(?:tuan|thang|quy|nam) (?:nay|truoc)|(?:ngay|thang|nam) dang)\b"
)
_SAVED_PROJECT_SOURCE = re.compile(
    r"\b(?:theo|trong|dung|xem|doc|tra) (?:kho tin(?: da luu)?|(?:kho )?tin da luu|bai da luu)\b"
)
_PROJECT_PARTNER = re.compile(
    r"(?i:\b(?:với|cùng|with)\s+)(?P<name>[^\W\d_][\w-]*(?:\s+[A-Z][\w-]*)*)"
)
_PROJECT_INVESTMENT_ASK = re.compile(
    r"\b(?:dau tu|rot von|ro?t|von dau tu|kinh phi|investment|invest|funding)\b.{0,48}"
    r"\b(?:bao nhieu|may|how much)\b|\b(?:bao nhieu|how much)\b.{0,35}\b(?:von|dau tu|investment)\b"
)
_PROJECT_SERVICE_ASK = re.compile(
    r"\b(?:cung cap dich vu|mo dich vu|chay dich vu|cho thue|commercial services?|offer services?)\b"
    r".{0,48}\b(?:khi nao|luc nao|thang nao|thoi diem nao|ngay nao|when)\b"
    r"|\b(?:khi nao|luc nao|thang nao|thoi diem nao|ngay nao|when)\b.{0,48}"
    r"\b(?:cung cap dich vu|mo dich vu|chay dich vu|cho thue|offer services?)\b"
)
_PROJECT_ACTUAL_REVENUE_ASK = re.compile(
    r"\b(?:doanh thu (?:thuc te|da ghi nhan|da thu)|(?:thuc te|da) (?:thu|tao ra|ghi nhan) "
    r"(?:duoc )?doanh thu|actual revenues?|revenues? (?:actually )?(?:earned|recorded|generated))\b"
)
_OTHER_SAVED_EVENT = re.compile(r"\b(?:co tuc|phat hanh co phieu|thoai von|bo nhiem|tin moi nhat)\b")


@dataclass(frozen=True, slots=True)
class NamedNewsScope:
    label: str
    project: str | None = None
    fiscal_year: int | None = None
    action_year: int | None = None
    evolution: bool = False


@dataclass(frozen=True, slots=True)
class ProjectHistory:
    project: str
    partner: str
    targets: tuple[str, ...]


def saved_project_history(question: str) -> ProjectHistory | None:
    """Bind related archival questions to one project and its literal named partner."""
    folded = fold_text(question)
    if not _SAVED_PROJECT_SOURCE.search(folded) or _OTHER_SAVED_EVENT.search(folded):
        return None
    targets = tuple(key for key, pattern in (
        ("project_planned_investment", _PROJECT_INVESTMENT_ASK),
        ("project_service_schedule", _PROJECT_SERVICE_ASK),
        ("project_actual_revenue", _PROJECT_ACTUAL_REVENUE_ASK),
    ) if pattern.search(folded))
    projects = literal_project_types(question)
    partners = {match["name"] for match in _PROJECT_PARTNER.finditer(question)
                if match["name"][0].isupper() and fold_text(match["name"]) not in {"viet nam", "vietnam"}}
    if len(projects) != 1 or len(partners) != 1 or len(targets) < 2:
        return None
    project, = projects
    partner, = partners
    return ProjectHistory(project, partner, targets)


def normalize_dividend_question(question: str) -> str:
    """Recover a missing initial C when the full cash-dividend phrase follows."""
    return re.sub(r"^\s*ổ tức(?= (?:bằng )?tiền mặt\b)", "cổ tức", question, flags=re.I)


def dividend_fiscal_years(text: str) -> set[int]:
    return {int(value) for value in _DIVIDEND_YEAR.findall(fold_text(text))}


def asks_dividend_form_choice(text: str) -> bool:
    return bool(_DIVIDEND_FORM_CHOICE.search(fold_text(text)))


def asks_dividend_revision(question: str) -> bool:
    text = fold_text(normalize_dividend_question(question))
    return bool(_DIVIDEND_TOPIC.search(text) and (
        _DIVIDEND_REVISION_REQUEST.search(text)
        or (_INITIAL_DIVIDEND_PLAN.search(text) and _FINAL_DIVIDEND_PLAN.search(text))
        or re.search(
            r"\b(?:ban dau|luc dau)\b.{0,65}\bnghi quyet\b.{0,35}\b(?:quyet dinh|thong qua)\b",
            text,
        )
    ))


def has_only_dividend_fiscal_year(question: str, year: int) -> bool:
    """Check whether the year appears only as the requested dividend's fiscal year."""
    folded = fold_text(normalize_dividend_question(question))
    matches = list(_DIVIDEND_YEAR.finditer(folded))
    if len(matches) != 1 or int(matches[0][1]) != year:
        return False
    match = matches[0]
    remaining = folded[:match.start(1)] + folded[match.end(1):]
    return not (
        _ACTION_YEAR.search(folded)
        or re.search(r"\b20\d{2}\b", remaining)
        or _OTHER_TIME_SCOPE.search(remaining)
    )


def named_news_scope(question: str) -> NamedNewsScope | None:
    """Keep a named project or dividend program and distinct calendar bounds."""
    question = normalize_dividend_question(question)
    folded = fold_text(question)
    years = {int(value) for value in _ACTION_YEAR.findall(folded)}
    action_year = next(iter(years)) if len(years) == 1 else None
    dividends = dividend_fiscal_years(question)
    if len(dividends) == 1 and _DIVIDEND_YEAR_PAIR.search(folded):
        return None
    if len(dividends) == 1:
        fiscal_year = next(iter(dividends))
        revision = asks_dividend_revision(question)
        cash_only = _CASH.search(folded) and not (asks_dividend_form_choice(folded) or revision)
        return NamedNewsScope(
            label=f"cổ tức{' tiền mặt' if cash_only else ''} năm {fiscal_year}",
            fiscal_year=fiscal_year,
            action_year=action_year,
            evolution=revision or bool(
                (_DIVIDEND_AMOUNT.search(folded) or re.search(r"\b(?:la )?bao nhieu\b", folded))
                and _DIVIDEND_PAYMENT.search(folded)
            ),
        )
    projects = {}
    for match in _PROJECT.finditer(question):
        tokens = []
        for token in _NAME_TOKEN.findall(match[1]):
            if token[0].isupper() or (tokens and token.isdigit() and len(token) <= 3):
                tokens.append(token)
            else:
                break
        if 2 <= len(tokens) <= 8:
            project = " ".join(tokens)
            projects[fold_text(project)] = project
    if not projects and _PROJECT_OUTCOME.search(folded) and (
        _PROJECT.search(question) or _PROJECT_PHASE.search(folded) or _STAGES.search(folded)
    ):
        for match in _NUMBERED_PROJECT.finditer(question):
            project = match[1]
            projects[fold_text(project)] = project
    if len(projects) != 1:
        return None
    project = next(iter(projects.values()))
    return NamedNewsScope(
        label=project,
        project=project,
        action_year=action_year,
        evolution=bool(
            _PROJECT_OUTCOME.search(folded)
            and (_PROJECT_PHASE.search(folded) or _STAGES.search(folded))
        ),
    )


def named_news_month_range(question: str) -> tuple[date, date] | None:
    match = _MONTH_RANGE.search(fold_text(question))
    if not match:
        return None
    start_month, end_month, end_year = int(match[1]), int(match[3]), int(match[4])
    start_year = int(match[2]) if match[2] else end_year
    if 1 <= start_month <= 12 and 1 <= end_month <= 12:
        start = date(start_year, start_month, 1)
        end = date(end_year, end_month, monthrange(end_year, end_month)[1])
        if start <= end:
            return start, end
    return None
