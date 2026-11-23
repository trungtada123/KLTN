"""Calculate outstanding contributions from pinned subsidiary disclosures."""

import json
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date

from app.integrations.financial_explicit_intent import report_calendar_matches
from app.integrations.financial_narrative_source import _passage_box, _registry
from app.integrations.financial_report_selection import fold

_OPEN_CONTRIBUTION = re.compile(
    r"\b(?:chua (?:gop|nop) du|(?:von|tien)\s+(?:con\s+)?chua\s+(?:gop|nop)|"
    r"con\s+(?:phai\s+)?(?:gop|nop)\b|"
    r"con\s+(?:thieu|lai)\s+bao\s+nhieu\b|"
    r"bao nhieu(?: tien| von)? (?:con )?(?:phai|chua) (?:gop|nop))\b"
)
_SUBSIDIARY = re.compile(r"\b(?:cong ty con|cac don vi thanh vien)\b")
_GROUP_WIDE = re.compile(r"\b(?:gian tiep|ca nhom|toan tap doan|bao gom cong ty lien ket)\b")
_MONTH_END = re.compile(r"\b(?:cuoi|het) thang (\d{1,2})(?:\s*/\s*|\s+nam\s+)(20\d{2})\b")
_ROSTER_HEADING = re.compile(r"(?:cac |danh sach )?cong ty con truc tiep\s*:?")
_ROSTER_REF = re.compile(r"(?P<name>.+?)\s*\((?P<ref>[ivxlcdm]{1,8})\)")
_NOTE = re.compile(r"(?im)^[\t ]*(?:0[\t ]+)?\(([ivxlcdm]{1,8})\)[\t ]*")
_DATE = r"(\d{1,2})(?:\s+thang\s+|/)(\d{1,2})(?:\s+nam\s+|/)(20\d{2})"
_INTEGER = r"(?:0|[1-9]\d{0,2}(?:(?:\.\d{3})+|(?:,\d{3})+)|[1-9]\d{0,14})"
_MONEY = rf"({_INTEGER})\s+(?:vnd|dong)\b"
_DECISION = re.compile(
    rf"^ngay\s+{_DATE}\s*,?.{{0,100}}?\b"
    r"(?:da\s+)?(?:thong qua|phe duyet)\s+(?:nghi quyet|quyet dinh)\s+"
    rf".{{0,90}}?\b(tang von gop(?: them)?|thu hoi von gop)\s+{_MONEY}\s+(?:vao|cho|tai)\s+"
)
_PAYMENT = re.compile(
    rf"\b(?:tai|tinh den|den)\s+ngay\s+{_DATE}\s*,?\s+"
    rf"(?:cong ty(?: me)?\s+)?da\s+(gop|thu hoi)\s+(?:(du)\s+so von tren|{_MONEY})"
)


@dataclass(frozen=True, slots=True)
class Contribution:
    company: str
    approved: int
    paid: int
    withdrawal: bool
    source_id: str
    page: int
    quote: str
    box: dict

    @property
    def remaining(self) -> int:
        return 0 if self.withdrawal else self.approved - self.paid


@dataclass(frozen=True, slots=True)
class ContributionDisclosure:
    date: date
    entries: tuple[Contribution, ...]
    complete: bool


def is_capital_contribution_request(question: str) -> bool:
    """Recognize this limited disclosure-backed calculation."""
    normalized = " ".join(fold(question).split())
    return bool(
        _SUBSIDIARY.search(normalized) and _OPEN_CONTRIBUTION.search(normalized)
        and not _GROUP_WIDE.search(normalized)
    )


def _normalized(text: str) -> str:
    return " ".join(fold(re.sub(r"<br\s*/?>", " ", text, flags=re.I)).split())


def _grounding_offset(unit: dict, key: str) -> int | None:
    value = ((unit.get("grounding") or {}).get("range") or {}).get(key)
    return value if type(value) is int else None


def _find_roster(units: list[dict]) -> tuple[dict, dict[str, str], bool] | None:
    headings = [
        unit for unit in units if unit["source_type"] == "text"
        and _ROSTER_HEADING.fullmatch(_normalized(unit["text"]))
        and _grounding_offset(unit, "end") is not None
    ]
    tables = [
        table for table in units if table["source_type"] == "table"
        and (table_start := _grounding_offset(table, "start")) is not None
        and any(heading["page"] == table["page"] and 0 <= table_start - _grounding_offset(heading, "end") <= 16
                for heading in headings)
    ]
    if len(tables) != 1:
        return None
    table = tables[0]
    name_cells = [
        unit for unit in units if unit["source_type"] == "table_cell" and unit["page"] == table["page"]
        and (unit.get("table") or {}).get("table_id") == table["source_unit_id"]
        and unit["table"].get("row") == 0 and _normalized(unit["text"]) == "ten cong ty"
    ]
    if len(name_cells) != 1:
        return None
    column = name_cells[0]["table"].get("col")
    cells = [
        cell for cell in units if cell["source_type"] == "table_cell" and cell["page"] == table["page"]
        and (cell.get("table") or {}).get("table_id") == table["source_unit_id"]
        and cell["table"].get("col") == column and type(cell["table"].get("row")) is int
        and cell["table"]["row"] > 0
    ]
    row_numbers = sorted(cell["table"]["row"] for cell in cells)
    complete = row_numbers == list(range(1, len(re.findall(r"<tr\b", table["text"], re.I))))
    roster = {}
    seen = set()
    for cell in cells:
        item = _ROSTER_REF.fullmatch(_normalized(cell["text"]))
        if not item:
            complete = False
            continue
        ref = item["ref"]
        if ref in seen:
            complete = False
            roster.pop(ref, None)
            continue
        seen.add(ref)
        roster[ref] = item["name"]
    return (table, roster, complete) if roster else None


def _document_dates(question: str, start: date, closing: date) -> bool:
    def month_end(match):
        month, year = map(int, match.groups())
        return date(year, month, monthrange(year, month)[1]).isoformat()

    return report_calendar_matches(
        _MONTH_END.sub(month_end, fold(question)),
        {"start": start.isoformat(), "end": closing.isoformat()},
    )


def _money(value: str) -> int:
    return int(value.replace(".", "").replace(",", ""))


def _as_date(parts: tuple[str, ...]) -> date | None:
    day, month, year = map(int, parts)
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_entry(unit: dict, left: int, right: int, company: str, closing: date) -> Contribution | None:
    original = unit["text"][left:right]
    # Keep offsets into the registered text while collapsing OCR line breaks.
    letters = [(offset, item) for offset, char in enumerate(original) for item in fold(char)]
    unfolded_spacing = "".join(character for _, character in letters)
    matches = list(re.finditer(r"\s+|\S", unfolded_spacing))
    positions = [letters[match.start()][0] for match in matches]
    normalized = "".join(" " if match[0].isspace() else match[0] for match in matches)
    decision = _DECISION.match(normalized)
    if not decision or not (approved_on := _as_date(decision.groups()[:3])) or approved_on > closing:
        return None
    company_end = decision.end() + len(company)
    if (
        normalized[decision.end():company_end] != company
        or not re.match(r"\s*[.,;]", normalized[company_end:])
    ):
        return None
    withdrawal = decision[4] == "thu hoi von gop"
    # The same resolution can mention multiple payments. A single as-of
    # statement is required to avoid choosing or double-counting an amount.
    payments = list(_PAYMENT.finditer(normalized, company_end))
    if len(payments) != 1:
        return None
    [payment] = payments
    if _as_date(payment.groups()[:3]) != closing or (payment[4] == "thu hoi") != withdrawal:
        return None
    approved = _money(decision[5])
    paid = approved if payment[5] else _money(payment[6])
    if not 0 <= paid <= approved < 10**15:
        return None
    company_name = original[positions[decision.end()]:positions[company_end]].strip()
    finish = left + positions[payment.end() - 1] + 1
    box = _passage_box(unit, left, finish)
    if not box:
        return None
    return Contribution(
        " ".join(company_name.split()), approved, paid, withdrawal,
        unit["source_unit_id"], unit["page"], unit["text"][left:finish], box,
    )


def find_registered_capital_contributions(
    exact, document: dict, question: str, *, start: date, closing: date,
) -> ContributionDisclosure | None:
    """Calculate only when each input has a source and a date; require a roster to total."""
    if not is_capital_contribution_request(question):
        return None
    try:
        if not _document_dates(question, start, closing):
            return None
        registered = _registry(exact, document)
        if registered is None:
            return None
        document_id, rows = registered
        units = [
            unit for raw in rows if (unit := json.loads(raw)).get("source_document_id") == document_id
            and type(unit.get("page")) is int and unit["page"] > 0
            and isinstance(unit.get("text"), str) and isinstance(unit.get("source_unit_id"), str)
            and unit.get("source_type") in {"text", "table", "table_cell"}
        ]
        found = _find_roster(units)
        if not found:
            return None
        table, roster, complete = found
        table_end = _grounding_offset(table, "end")
        if table_end is None:
            return None
        notes: dict[str, list[Contribution | None]] = {ref: [] for ref in roster}
        for unit in units:
            if not (
                unit["source_type"] == "text" and table["page"] <= unit["page"] <= table["page"] + 2
                and (offset := _grounding_offset(unit, "start")) is not None and offset >= table_end
            ):
                continue
            markers = list(_NOTE.finditer(unit["text"]))
            for index, marker in enumerate(markers):
                ref = marker[1].lower()
                if ref in roster:
                    end = markers[index + 1].start() if index + 1 < len(markers) else len(unit["text"])
                    end = min(end, marker.end() + 900)
                    notes[ref].append(_parse_entry(unit, marker.end(), end, roster[ref], closing))
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None
    entries = tuple(values[0] for values in notes.values() if len(values) == 1 and values[0] is not None)
    if not entries:
        return None
    return ContributionDisclosure(closing, entries, complete and len(entries) == len(roster))
