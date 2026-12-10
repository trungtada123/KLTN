"""Validate typed Financial publications against registered source structure.

The optional source projection reuses the frozen bundle's source-only metadata
resolver in an isolated process. It never constructs a retriever/model, changes
source artifacts, or reads saved answers. Monetary equality is not a binding
rule: labels, addresses, period, scope and units must establish the requested cell.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from calendar import monthrange
from collections import defaultdict
from collections.abc import Mapping
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from time import monotonic

from app.contexts.query.application.financial_metric_vocabulary import FINANCIAL_METRIC_ALIASES
from app.integrations.financial_exact_lookup import _COMMA_GROUPED_NUMBER, _amount
from app.integrations.financial_exact_lookup import _NUMBER as _SOURCE_INTEGER
from app.integrations.financial_interim_primary_rows import _canonical, recover_interim_rows
from app.integrations.financial_statement_continuation import continuation_unit_witness

_TABLE_ALIASES = {
    "cash_flow": ("cash flow", "luu chuyen tien te"),
    "income_statement": (
        "income statement", "ket qua hoat dong kinh doanh",
        "bao cao ket qua hoat dong rieng giua nien do",
        "bao cao ket qua hoat dong hop nhat giua nien do",
    ),
    "statement_of_financial_position": (
        "financial position", "can doi ke toan", "tinh hinh tai chinh",
    ),
    "currency_risk": ("currency risk", "rui ro tien te"),
    "notes": ("notes", "thuyet minh"),
}
_BALANCE_COLUMN_ROLES = {
    "so dau ky": "opening",
    "so du dau ky": "opening",
    "dau ky": "opening",
    "opening balance": "opening",
    "so cuoi ky": "closing",
    "so du cuoi ky": "closing",
    "cuoi ky": "closing",
    "closing balance": "closing",
}
_STATEMENT_PERIOD = re.compile(
    r"bao cao tai chinh giua nien do cho ky ke toan tu ngay "
    r"(\d{1,2}) (\d{1,2}) (\d{4}) den ngay (\d{1,2}) (\d{1,2}) (\d{4})"
)
_NUMBER = r"[+−-]?(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,]\d+)?"
_MONEY_OR_RATE = re.compile(
    rf"{_NUMBER}\s*(?:%|\b(?:vnd|vnđ|đồng|dong|usd|eur|triệu|trieu|tỷ|ty|million|billion)\b)"
    rf"|(?:[$€£₫]|\b(?:vnd|usd|eur)\b)\s*{_NUMBER}",
    re.IGNORECASE,
)
_CELL_AMOUNT = re.compile(r"\(?[+−-]?(?:\d{1,3}(?:\.\d{3})+|\d+)\)?")
_MONTH_COUNT = {
    "mot": 1, "hai": 2, "ba": 3, "bon": 4, "nam": 5, "sau": 6,
    "bay": 7, "tam": 8, "chin": 9, "muoi": 10, "muoi mot": 11, "muoi hai": 12,
}
_DURATION_HEADER = re.compile(r"ky ([a-z ]+|[0-9]{1,2}) thang ket thuc ngay")
_DURATION_END_HEADER = re.compile(
    r"(\d{1,2}) (\d{1,2}) (\d{4})(?: (vnd|trieu vnd|trieu dong|dong))?"
)
_NOTE_SECTION = re.compile(
    r"^\s*(?:[#*]+\s*)?(?:"
    r"(?:mục\s+)?((?:[IVXLCDM]+|\d{1,2})(?:\.\d{1,3})+)[.):]?"
    r"|mục\s+(\d{1,3})[.):]?|(\d{1,3})[.):]"
    r")\s+(?=[^\W\d_])",
    re.IGNORECASE,
)
_EXPLICIT_COLUMN_INTERVAL = re.compile(
    r"tu(?: ngay)? (\d{1,2}) (\d{1,2}) (\d{4}) (?:den|toi)(?: ngay)? (\d{1,2}) (\d{1,2}) (\d{4})"
)
_UNSTATED_UNIT = "MISSING_SOURCE_UNIT_OWNERSHIP"
_STATEMENT_FORM_UNIT = re.compile(r"mau (?:so |bieu )?b ?(0[23])a? dn don vi(?: tinh)? (.+)")
_ROW_ORDINAL = re.compile(r"^\d{1,2}\s+(?=[^\W\d_])")
_STATED_QUANTITY = re.compile(
    r"\b(?:balance|amount|profit|loss|revenue|value|earnings|income|cash|assets?|equity|"
    r"liabilities|ratio|số dư|giá trị|lợi nhuận|doanh thu|tài sản|nợ phải trả|tỷ lệ)\b"
    r"(?:\s+(?!(?:year|date|section|note|standard|policy|method|code|ias|ifrs|vas|"
    r"năm|ngày|mục|thuyết|chính|phương|chuẩn)\b)[^\W\d_]+){0,6}"
    rf"\s*(?:(?:is|was|equals|là|bằng)\s+|[:=]\s*){_NUMBER}(?!\d|[/.-]\d)",
    re.IGNORECASE,
)


def _quantity_text(text: object) -> str:
    """Discard dates and policy identifiers when classifying an amount claim."""
    value = str(text)
    value = re.sub(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{4})\b", "", value)
    value = re.sub(r"\b(?:19|20)\d{2}\b", "", value)
    return re.sub(
        r"\b(?:section|note|chapter|standard|ias|ifrs|vas|mục|thuyết minh|chuẩn mực)"
        r"\s*\d+(?:[.]\d+)*", "", value, flags=re.IGNORECASE,
    )


def _stated_financial_quantity(text: str) -> bool:
    for match in _STATED_QUANTITY.finditer(text):
        prefix = re.split(r"[.!?;\n]", text[:match.start()])[-1]
        # A metadata subject may precede the financial concept: "the year
        # of the revenue policy is 2025" still publishes a year, not revenue.
        if re.search(
            r"\b(?:year|date|section|note|standard|method|code|nam|ngay|muc)"
            r"\s+(?:of|for|cua)\b", fold(prefix),
        ):
            continue
        return True
    return False


def has_numeric_claim(public: Mapping, text: str | None = None) -> bool:
    """Classify published quantities, never use prose as a numeric input.

    A policy year/section/date is not an accounting amount. A typed claim value,
    a monetary/rate expression, or a quantity attached to an exact numeric-cell
    citation is. Citation quotes alone are source material, not published claims.
    """
    claims = [item for item in public.get("claims", []) if isinstance(item, Mapping)]
    if text is None and any(
        item.get("value") is not None or item.get("kind") in {"numeric", "amount", "ratio"}
        for item in claims
    ):
        return True
    texts = [text] if text is not None else [
        str(public.get("answer", "")),
        *(str(item.get("claim_text", "")) for item in public.get("citations", [])
          if isinstance(item, Mapping)),
        *(str(item.get("text", "")) for item in claims),
    ]
    if any(_MONEY_OR_RATE.search(value) or _stated_financial_quantity(value) for value in texts):
        return True
    numeric_citation = any(
        _CELL_AMOUNT.fullmatch(str(item.get("quote", "")).strip())
        for item in public.get("citations", []) if isinstance(item, Mapping)
    )
    return numeric_citation and any(
        re.search(r"\d", _quantity_text(value)) or _CELL_AMOUNT.fullmatch(value.strip())
        for value in texts
    )


def fold(value: object) -> str:
    raw = unicodedata.normalize("NFKD", str(value).casefold().replace("đ", "d"))
    return " ".join(re.findall(r"\w+", "".join(c for c in raw if not unicodedata.combining(c))))


def unit_name(value: object) -> str | None:
    name = fold(value)
    if name in {"vnd", "dong", "vn d", "dong viet nam"}:
        return "vnd"
    if name in {"million vnd", "million_vnd", "trieu vnd", "trieu dong"}:
        return "million_vnd"
    return None


def metric_names(value: object) -> set[str]:
    label = re.sub(r"<br\s*/?>", " ", str(value), flags=re.IGNORECASE)
    label = re.sub(r"\s*\([^)]*=.*\)$", "", label)
    # Printed section ordinals are presentation, never a smaller row concept.
    label = re.sub(r"^\s*(?:(?:[IVXLCDM]+|[A-Z]|\d+)\s*\.|[A-Z]\s*-)\s*", "", label)
    label = re.sub(r"\s*\(\*{1,3}\)\s*$", "", label)
    name = fold(label)
    # Normalize equivalent wording while preserving all account qualifiers.
    name = re.sub(r"^khoan (?=lo\b)", "", name)
    name = re.sub(r"^dau tu (?:nam )?giu den (?:ngay )?dao han\b", "dau tu nam giu den ngay dao han", name)
    name = re.sub(r"^chenh lech do (?=danh gia\b)", "chenh lech ", name)
    name = re.sub(r"^tien (?:va|cong) (?:cac khoan )?tuong duong tien\b", "tien va tuong duong tien", name)
    if name == "cash_and_cash_equivalents":
        name = "tien va tuong duong tien"
    if name in {"tong no", "tong no phai tra", "total_liabilities"}:
        name = "no phai tra"
    if name in {"no phai tra ngan han", "current_liabilities"}:
        name = "no ngan han"
    if name == "short_term_borrowings":
        name = "vay ngan han"
    name = re.sub(r"^(?:gia tri )?(?:hao mon|khau hao) luy ke\b", "hao mon luy ke", name)
    name = re.sub(r"^ln sau thue\b", "loi nhuan sau thue", name)
    name = re.sub(r"^dt thuan (?=(?:ve |tu )?ban hang va cung cap dich vu$)", "doanh thu thuan ", name)
    name = re.sub(r"^ln gop (?=ve ban hang va cung cap dich vu$)", "loi nhuan gop ", name)
    printed_name = name
    name = re.sub(
        r"^doanh thu thuan (?:ve|tu) ((?:ban hang va )?cung cap dich vu)$",
        r"doanh thu thuan \1",
        name,
    )
    if name == "doanh thu thuan dich vu":
        name = "doanh thu thuan cung cap dich vu"
    if name in {"gia von cung cap dich vu", "gia von dich vu cung cap"}:
        name = "gia von dich vu cung cap"
    names = {name, printed_name} - {""}
    if "_" in name:
        names.add(" ".join(name.split("_")))
    if names & {"tong tai san", "tong cong tai san", "total_assets"}:
        names.update({"tong tai san", "tong cong tai san", "total_assets"})
    for concept, aliases in FINANCIAL_METRIC_ALIASES.items():
        family = {fold(concept), *(fold(alias) for alias in aliases)}
        if names & family:
            names.update(family)
    return names


def table_matches(requested: str | None, row: Mapping) -> bool:
    if not requested:
        return True
    wanted, statement = fold(requested), fold(row.get("statement", ""))
    if wanted in {"cdkt", "bcdkt"}:
        wanted = fold("statement_of_financial_position")
    if statement == "income":
        statement = fold("income_statement")
    if statement and wanted == statement:
        return True
    heading = fold(row.get("heading", ""))
    for canonical, aliases in _TABLE_ALIASES.items():
        if wanted == fold(canonical) or wanted in aliases or any(a in wanted for a in aliases):
            return statement in {fold(canonical), *aliases} or any(a in heading for a in aliases)
    return wanted == fold(row.get("table_id", "")) or wanted in heading


def balance_column_role(column: str | None) -> str | None:
    return _BALANCE_COLUMN_ROLES.get(fold(column or ""))


def _column_matches(requested: str, row: Mapping) -> bool:
    role = balance_column_role(requested)
    if role and row.get("period_role"):
        return row["period_role"] == role
    labels = {
        fold(row.get("column", "")), fold(row.get("column_label", "")),
        *(fold(label) for label in row.get("column_labels", [])),
    }
    name = fold(requested)
    if name in labels:
        return True
    if row.get("period_status") not in {None, "VERIFIED"}:
        return False
    try:
        day = date.fromisoformat(row.get("day") or "")
    except (TypeError, ValueError):
        return False
    # The same verified date can be expressed as ISO or printed day/month/year.
    # Require the column itself to carry that date, not just the measure period.
    dates = {fold(day.isoformat())} | {
        f"{d} {m} {day.year}" for d in (day.day, f"{day.day:02d}") for m in (day.month, f"{day.month:02d}")
    }
    return name in dates and bool(labels & dates)


def printed_metric_names(value: object) -> set[str]:
    label = re.sub(r"<br\s*/?>", " ", str(value), flags=re.IGNORECASE)
    names = metric_names(label)
    # A parenthesized abbreviation can establish a local alias only when the
    # initials actually agree with the words that the PDF prints before it.
    if match := re.fullmatch(r'(.+?)\s*\(["“]?([A-ZĐ]{2,8})["”]?\)\s*', label):
        expanded, acronym = match.groups()
        folded = fold(expanded)
        words = folded.split()
        key = fold(acronym)
        for index in range(len(words) - len(key) + 1):
            initials = "".join(word[0] for word in words[index:index + len(key)])
            if initials == key:
                names.update(metric_names(expanded))
                names.add(" ".join([*words[:index], key, *words[index + len(key):]]))
                if words[index + len(key):] == ["viet", "nam"]:
                    names.add(" ".join([*words[:index], key]))
                    names.add(" ".join(words[:-2]))
    # The optional locative preposition retains the institution name and
    # leaves different relationships such as "của khách hàng" intact.
    names = {re.sub(r"\btien gui tai\b", "tien gui", name) for name in names}
    # NH identifies the lender in this label, while prefixes and other
    # qualifiers still distinguish different expense lines.
    aliases = {re.sub(r"\blai vay nh$", "lai vay ngan hang", name) for name in names}
    # Classification headings often put the group number before a dash. A
    # question may put that same group number after the description.
    if match := re.fullmatch(r"nh[oó]m\s+(\d+)\s*[-–—:]\s*(.+)", label.strip(), re.IGNORECASE):
        number, description = match.groups()
        aliases.add(f"{fold(description)} nhom {number}")
    return names | aliases


_ASSET_GROUP = re.compile(r"\b(?:tai san co dinh (?:huu hinh|vo hinh|thue tai chinh)|bat dong san dau tu)\b")
_ASSET_ACCUMULATED = re.compile(r"(?:gia tri )?(?:hao mon|khau hao) luy ke")
_CUSTOMER_LOAN_LABELS = {"cho vay khach hang", "du no cho vay khach hang", "du no khach hang"}
_CUSTOMER_LOAN_PROVISION = re.compile(r"du phong (?:rui ro )?(?:cho vay |du no )khach hang")
_GROSS_LOAN_LABELS = {
    "gross_customer_loans", "gross customer loans", "gross loans to customers",
    *(
        f"{label} {qualification}"
        for label in _CUSTOMER_LOAN_LABELS
        for qualification in ("gop", "truoc du phong", "truoc khi tru du phong")
    ),
}


def qualified_gross_customer_loans(value: object) -> bool:
    return bool(metric_names(value) & _GROSS_LOAN_LABELS)


def qualified_asset_metric(value: str) -> bool:
    label = fold(value)
    return bool(_ASSET_GROUP.search(label) and (_ASSET_ACCUMULATED.search(label) or "nguyen gia" in label))


def _asset_breakdown_parents(index, table, positions, metrics):
    """Bind an asset label to adjacent cost and accumulated-depreciation rows."""
    registry = index["registry"]

    def label_at(position):
        labels = [cell for cell in positions.get(position, []) if cell["id"] in metrics]
        if len(labels) != 1:
            return None
        cell = labels[0]
        registered = registry.get(cell["id"], {})
        address = registered.get("table") or {}
        if (
            registered.get("page") == table["page"] and registered.get("text") == cell["markdown"]
            and (address.get("table_id"), address.get("row"), address.get("col"))
            == (table["table_id"], position, cell["col"])
        ):
            return cell
        return None

    parents = {}
    for position in positions:
        parent = label_at(position)
        if not parent or not any(_ASSET_GROUP.fullmatch(name) for name in metric_names(parent["markdown"])):
            continue
        cost, accumulated = label_at(position + 1), label_at(position + 2)
        if (
            cost and accumulated and parent["col"] == cost["col"] == accumulated["col"]
            and fold(cost["markdown"]) == "nguyen gia"
            and _ASSET_ACCUMULATED.fullmatch(fold(accumulated["markdown"]))
        ):
            parents[cost["id"]] = parents[accumulated["id"]] = parent
    return parents


def _prove_gross_loan_rows(index, table, positions, metrics, rows) -> None:
    """Verify the numbered gross and provision children of a customer-loan total."""
    by_address = defaultdict(list)
    for row in rows:
        by_address[row["row"], row["col"]].append(row)

    def label_at(position):
        labels = [cell for cell in positions.get(position, ()) if cell["id"] in metrics]
        return labels[0] if len(labels) == 1 and _canonical(index, table, labels[0]) else None

    def ordinal(label):
        candidates = [
            cell for cell in positions[label["row"]]
            if cell["col"] == label["col"] - 1 and cell.get("colspan", 1) == 1
            and cell.get("rowspan", 1) == 1
        ]
        if len(candidates) == 1 and _canonical(index, table, candidates[0]):
            return candidates[0]
        return None

    for position, gross_col in by_address:
        gross = label_at(position)
        if not gross or fold(gross["markdown"]) not in _CUSTOMER_LOAN_LABELS:
            continue
        total, provision = label_at(position - 1), label_at(position + 1)
        if not (
            total and provision and total["col"] == gross["col"] == provision["col"] < gross_col
            and fold(total["markdown"]) == fold(gross["markdown"])
            and _CUSTOMER_LOAN_PROVISION.fullmatch(fold(provision["markdown"]))
        ):
            continue
        labels = [total, gross, provision]
        ordinals = [ordinal(label) for label in labels]
        if not all(ordinals):
            continue
        section, first, second = (fold(cell["markdown"]) for cell in ordinals)
        if not re.fullmatch(r"[ivxlcdm]+", section) or (first, second) != ("1", "2"):
            continue
        value_rows = [by_address.get((label["row"], gross_col), ()) for label in labels]
        if any(len(candidates) != 1 for candidates in value_rows):
            continue
        net_row, gross_row, provision_row = (candidates[0] for candidates in value_rows)
        triplet = (net_row, gross_row, provision_row)
        if not (gross_row.get("day") and gross_row.get("scope") and unit_name(gross_row.get("unit"))):
            continue
        if any(
            row.get("period_status") != "VERIFIED" or row.get("period_kind") != "instant"
            or row.get("scope") != gross_row["scope"] or row.get("unit") != gross_row["unit"]
            or row.get("day") != gross_row["day"] for row in triplet
        ):
            continue
        value_cells = [index["cells"].get(row["source_id"], (None, None))[1] for row in triplet]
        if any(
            not cell or not _canonical(index, table, cell)
            or (cell["row"], cell["col"], cell["markdown"]) != (row["row"], row["col"], row["quote"])
            for cell, row in zip(value_cells, triplet, strict=True)
        ):
            continue
        quotes = [cell["markdown"] for cell in value_cells]
        if any(not (_SOURCE_INTEGER.fullmatch(quote) or _COMMA_GROUPED_NUMBER.fullmatch(quote))
               for quote in quotes):
            continue
        net_value, gross_value, provision_value = (int(_amount(quote)) for quote in quotes)
        # Arithmetic only corroborates the source-proved structure and role.
        if not (0 <= net_value < gross_value and provision_value < 0
                and net_value == gross_value + provision_value):
            continue
        gross_row.update(
            loan_balance_basis="gross",
            loan_balance_source_ids=[cell["id"] for cell in (*labels, *ordinals, *value_cells)],
        )


def note_section_reference(heading: str) -> str | None:
    """Read a note reference at the start of its printed heading."""
    match = _NOTE_SECTION.match(heading)
    return next(value.upper() for value in match.groups() if value is not None) if match else None


def is_unstated_note_cell(row: Mapping) -> bool:
    """Accept a printed note value with a proved column, even without a unit."""
    return bool(
        row.get("source_kind") == "registered_source_cell"
        and row.get("section_ref") and row.get("section_source_id")
        and row.get("note_period_header_id") and row.get("period_status") == "VERIFIED"
        and row.get("unit") is None and row.get("unit_reason") == _UNSTATED_UNIT
    )


def row_matches(task, row: Mapping, *, printed_names: bool = False) -> bool:
    constraints, scope = task.constraints, task.time_scope
    # A comparison is a set of separately proved targets, never one arbitrary
    # matching row. Relative/rolling periods need resolution before cell proof.
    if scope.intervals or not (scope.date or scope.start and scope.end):
        return False
    if constraints.row_code and str(row.get("code")) != constraints.row_code:
        return False
    if section := getattr(constraints, "section_ref", None):
        if row.get("section_ref") != section or not row.get("section_source_id"):
            return False
    names_for = printed_metric_names if printed_names else metric_names
    labels = names_for(row.get("label", "")) | names_for(row.get("metric", ""))
    parents = names_for(row["parent_label"]) if row.get("parent_source_id") and row.get("parent_label") else ()
    if parents:
        labels |= {name for label in labels for parent in parents for name in (
            f"{label} {parent}", f"{label} cua {parent}", f"{parent} {label}",
        )}
    # A code-only request is valid, but neither a code nor an equal amount can
    # replace an explicitly named full metric (including compound row labels).
    if task.metrics:
        requested = task.metrics[0]
        code = fold(constraints.row_code) if constraints.row_code else None
        code_only = (
            len(task.metrics) == 1 and code and constraints.table
            and fold(task.metrics[0]) in {
                code, f"ma {code}", f"ma so {code}", f"code {code}", f"row code {code}",
            }
        )
        names = names_for(requested)
        if printed_names and code and re.fullmatch(r"1\d{2}", code) and constraints.table == (
            "statement_of_financial_position"
        ) and table_matches("statement_of_financial_position", row):
            # The explicit current-asset code also identifies the short-term
            # classification when the row prints only the instrument's name.
            labels |= {f"{label} ngan han" for label in names_for(row.get("label", ""))}
        if (
            "inventory" in names and not constraints.row_code
            and str(row.get("code")) == "141"
            and table_matches("statement_of_financial_position", row)
        ):
            # Row 141 is the gross component of line 140 on Vietnamese balance sheets.
            return False
        if names & {"inventory_net", "net_inventory", "hang ton kho sau du phong",
                    "hang ton kho sau khi tru du phong"}:
            printed = names_for(row.get("label", ""))
            if not table_matches("statement_of_financial_position", row) or not (
                printed & names
                or str(row.get("code") or row.get("row_code")) == "140" and "hang ton kho" in printed
            ):
                return False
            names |= printed
        if qualified_gross_customer_loans(requested):
            if not table_matches("statement_of_financial_position", row):
                return False
            if not (
                qualified_gross_customer_loans(row.get("label", ""))
                or row.get("loan_balance_basis") == "gross" and row.get("loan_balance_source_ids")
            ):
                return False
            names |= names_for(row.get("label", ""))
        if "financial_income" in names and (
            table_matches("cash_flow", row) or not names & names_for(row.get("label", ""))
        ):
            return False
        if "operating_cash_flow" in names and (
            not table_matches("cash_flow", row) or not names & names_for(row.get("label", ""))
        ):
            return False
        if (
            fold(requested) in {"doanh thu thuan", "doanh_thu_thuan", "net_revenue"}
            and str(row.get("code")) == "10" and table_matches("income_statement", row)
            and any(
                re.fullmatch(r"doanh thu thuan (?:ve |tu )?(?:ban hang va )?cung cap dich vu", label)
                for label in labels
            )
        ):
            names |= labels
        if "gross_profit" in names and table_matches("income_statement", row):
            names |= {
                label for label in printed_metric_names(row.get("label", ""))
                if re.fullmatch(r"loi nhuan gop ve (?:ban hang va )?cung cap dich vu", label)
            }
        if (
            "cost_of_goods_sold" in names and str(row.get("code")) == "11"
            and table_matches("income_statement", row) and "gia von dich vu cung cap" in labels
        ):
            names.add("gia von dich vu cung cap")
        if constraints.row_code and (
            constraints.table or row.get("source_kind") == "registered_split_cell"
        ):
            # "Dòng" can introduce a full label when table and line code are explicit.
            names |= names_for(re.sub(r"^\s*dòng\s+", "", requested, flags=re.IGNORECASE))
        if fold(requested).startswith("so tien "):
            names |= names_for(fold(requested).removeprefix("so "))
        if "tien gui khach hang" in names:
            names.add("tien gui cua khach hang")
        if (
            requested.strip().casefold() == "cash_flow.net_cash_flow"
            and constraints.table
            and table_matches(constraints.table, {"statement": "cash_flow"})
        ):
            names |= metric_names("Lưu chuyển tiền thuần trong kỳ")
        if len(task.metrics) != 1 or not (code_only or names & labels):
            return False
    elif not constraints.row_code:
        return False
    if not table_matches(constraints.table, row):
        return False
    if constraints.scope != "unspecified" and row.get("scope") != constraints.scope:
        return False
    if constraints.unit and (
        unit_name(constraints.unit) is None or unit_name(row.get("unit")) is None
    ):
        return False
    if scope.date and (
        row.get("day") != scope.date.isoformat()
        or row.get("duration_months") or row.get("period_kind") == "duration"
    ):
        return False
    if scope.start and scope.end:
        if row.get("period_start"):
            if (row.get("period_start"), row.get("day")) != (
                scope.start.isoformat(), scope.end.isoformat(),
            ):
                return False
        else:
            months = (
                (scope.end.year - scope.start.year) * 12 + scope.end.month - scope.start.month + 1
            )
            if (
                scope.start != date(scope.end.year, 1, 1)
                or row.get("day") != scope.end.isoformat()
                or row.get("duration_months") != months
            ):
                return False
    if constraints.column and not _column_matches(constraints.column, row):
        return False
    printed = " ".join([fold(row.get("label", "")), *parents])
    return all(fold(value) not in printed for value in constraints.exclude)


def preferred_candidates(task, rows, *, printed_names: bool = False) -> list[Mapping]:
    candidates = [row for row in rows if row_matches(task, row, printed_names=printed_names)]
    # An income-statement measure and its cash-flow reconciliation input are
    # distinct addresses. Prefer the primary role for unconstrained lookups.
    if not task.constraints.table and not task.constraints.row_code and len(task.metrics) == 1:
        names = metric_names(task.metrics[0])
        if names & set(FINANCIAL_METRIC_ALIASES):
            primary = [row for row in candidates if table_matches("income_statement", row)]
            if primary:
                return primary
    return candidates


def citation_matches(citation: Mapping, row: Mapping) -> bool:
    if citation.get("source_id") != row.get("source_id"):
        return False
    if citation.get("quote") != row.get("quote"):
        return False
    # The registered address is authoritative. Optional public coordinates must
    # agree as well; matching numbers in another row/column are not evidence.
    return all(
        citation.get(key) is None or citation[key] == row.get(key)
        for key in ("page", "table_id", "row", "col")
    )


def hold_publication(public: dict, reason: str) -> None:
    """Retract an unproved claim while retaining its genuine PDF candidates."""
    candidates = {
        item.get("source_id"): item
        for item in public.get("candidate_sources", []) if isinstance(item, dict)
    }
    for item in public.get("citations", []):
        if isinstance(item, dict) and type(item.get("page")) is int and item.get("quote"):
            candidates.setdefault(item.get("source_id"), {
                key: item[key] for key in ("source_id", "page", "quote") if key in item
            })
    public.update(
        status="review_required", citations=[],
        answer=(
            "Chưa xác minh được đúng ô nguồn, kỳ, phạm vi và đơn vị đã yêu cầu; "
            "cần đối chiếu PDF."
        ),
        publication_validation={"valid": False, "reason": reason},
    )
    public.pop("coverage", None)
    public.pop("answer_coverage", None)
    public.pop("claims", None)
    if candidates:
        public["candidate_sources"] = list(candidates.values())


def _pins_valid(snapshot: Mapping) -> bool:
    return all(
        hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest
        for path, digest in snapshot.get("input_pins", {}).items()
    ) and bool(snapshot.get("input_pins"))


@lru_cache(maxsize=16)
def _snapshot(bundle: str, manifest_hash: str, document_id: str) -> dict:
    # SourceDocument is deliberately isolated from the host's import namespace.
    # Its constructor reads the registered source JSON/PDF and existing metadata
    # rules only; no retriever/engine/model is instantiated by this entry point.
    from app.integrations.financial_reports import report_wait

    waiting = report_wait.get()
    timeout = min(20, waiting[0] - monotonic()) if waiting else 20
    if timeout <= 0 or waiting and waiting[1].is_set():
        raise ValueError("Financial source proof deadline exhausted")
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-m", __name__, bundle, document_id],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=timeout,
    )
    value = json.loads(completed.stdout)
    if value.get("manifest_hash") != manifest_hash or not _pins_valid(value):
        raise ValueError("Financial source registration drift")
    return value


def registered_source_rows(reports, document: Mapping) -> list[Mapping]:
    exact = getattr(reports, "_exact", None)
    if exact is None or not exact._registered() or not getattr(exact, "bundle", None):
        return []
    try:
        snapshot = _snapshot(str(exact.bundle), exact.manifest_hash, document["document_id"])
        if snapshot.get("sha256") != document.get("sha256") or not _pins_valid(snapshot):
            return []
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return []
    rows = source_rows_with_report_context(snapshot, exact.documents[document["document_id"]])
    if witness := snapshot.get("split_witness_pin"):
        try:
            digest = hashlib.sha256(Path(witness["path"]).read_bytes()).hexdigest()
            witness_valid = digest == witness["sha256"]
        except OSError:
            witness_valid = False
        if not witness_valid:
            rows = [row for row in rows if row.get("source_kind") != "registered_split_cell"]
    if reports.settings.financial_reports_targeted_retry:
        return [
            {**row, **row["table_presentation_unit"]}
            if row.get("table_presentation_unit") else row
            for row in rows
        ]
    return rows


def _note_heading(index: Mapping, table: Mapping, item: Mapping) -> dict:
    """Bind a note heading to its table through a registered heading or header cell."""
    registry = index["registry"]
    header_boundary = (item.get("period_revision_proof") or {}).get("header_band_end_row_exclusive")
    header_cells = {
        cell["id"]: cell for cell in table["cells"]
        if type(header_boundary) is int and cell["col"] == 0 and cell["row"] < header_boundary
    }
    sources = [(source_id, cell["markdown"]) for source_id, cell in header_cells.items()]
    sources.extend(
        (heading["proof"]["source_unit_id"], heading["proof"]["exact_quote"])
        for heading in item.get("headings", [])
    )
    anchors = []
    for source_id, text in sources:
        source = registry.get(source_id, {})
        if source.get("page") != table["page"] or not source.get("text", "").startswith(text):
            continue
        if (section := note_section_reference(text)) and not any(
            anchor["section_source_id"] == source_id for anchor in anchors
        ):
            anchors.append({
                "statement": "notes", "section_ref": section,
                "section_source_id": source_id, "heading": text.strip(),
            })
    for anchor in anchors:
        source_id = anchor["section_source_id"]
        cell = header_cells.get(source_id)
        if not cell or not table.get("cols") or cell.get("colspan") != table["cols"]:
            continue
        source = registry[source_id]
        address = source.get("table") or {}
        if (
            source.get("source_type") == "table_cell"
            and source.get("source_document_id") == index.get("source_document_id")
            and source["text"] == cell["markdown"]
            and (address.get("table_id"), address.get("row"), address.get("col"), address.get("colspan"))
            == (table["table_id"], cell["row"], cell["col"], cell["colspan"])
        ):
            # A caption printed across the table owns its section. Earlier
            # headings on the same page cannot override it.
            anchors = [candidate for candidate in anchors if candidate["section_source_id"] in header_cells]
            break
    return anchors[0] if len({anchor["section_ref"] for anchor in anchors}) == 1 else {}


def _note_period_header(index: Mapping, table: Mapping, cell: Mapping, period: Mapping) -> str | None:
    """Prove an explicit interval from a single column's own header."""
    if period.get("status") != "VERIFIED" or period.get("reason") != "EXPLICIT_SOURCE_INTERVAL":
        return None
    interval = period.get("value") or {}
    headers = []
    for witness in period.get("witnesses", []):
        if witness.get("kind") != "CANONICAL_COLUMN_HEADER":
            continue
        source_id = witness["source_unit_id"]
        record = index["registry"].get(source_id, {})
        address = record.get("table") or {}
        text = record.get("text", "")
        if (
            record.get("page") != table["page"] or text != witness["exact_quote"]
            or address.get("table_id") != table["table_id"] or address.get("col") != cell["col"]
            or address.get("colspan") != 1 or type(address.get("row")) is not int
            or address["row"] >= cell["row"]
        ):
            continue
        if match := _EXPLICIT_COLUMN_INTERVAL.fullmatch(fold(re.sub(r"<br\s*/?>", " ", text))):
            sd, sm, sy, ed, em, ey = map(int, match.groups())
            try:
                start, end = date(sy, sm, sd), date(ey, em, ed)
            except ValueError:
                continue
            if (start.isoformat(), end.isoformat()) == (
                interval.get("period_start"), interval.get("period_end"),
            ):
                headers.append(source_id)
    return headers[0] if len(headers) == 1 else None


def _note_comparison_scales(rows: list[dict], document_id: str) -> None:
    """Attest a paired, unstated scale only for two like periods on one note row."""
    grouped = defaultdict(list)
    for row in rows:
        if (
            row.get("section_source_id") and row.get("row_source_id")
            and row.get("period_status") == "VERIFIED" and row.get("note_period_header_id")
        ):
            identity = (row["table_id"], row["row"], row["row_source_id"], row["section_source_id"])
            grouped[identity].append(row)
    for identity, pair in grouped.items():
        if len(pair) != 2 or any(row.get("unit_reason") != _UNSTATED_UNIT for row in pair):
            continue
        left, right = pair
        if (
            left["col"] == right["col"] or left["day"] == right["day"]
            or left["note_period_header_id"] == right["note_period_header_id"]
            or not left.get("scope") or left["scope"] != right.get("scope")
            or left["note_comparison_header"] != right["note_comparison_header"]
            or (left["period_start"][5:], left["day"][5:])
            != (right["period_start"][5:], right["day"][5:])
        ):
            continue
        proof = ":".join(map(str, (document_id, *identity)))
        for row in pair:
            row["comparison_scale"] = proof


def source_rows_with_report_context(snapshot: Mapping, entry: Mapping) -> list[Mapping]:
    """Resolve an explicitly current note column, never an unlabeled value.

    This equivalence is available only when the registered source resolver found
    no conflicting/alternative period and independently verified the same cover
    period as the exact index. Explicit primary-table requirements still apply
    in ``row_matches``. No comparison of monetary amounts takes place.
    """
    report_period = snapshot.get("report_period") or {}
    cover = report_period.get("value") or {}
    cover_verified = (
        cover == (entry.get("report_period") or {}).get("value")
        and cover.get("kind") == "duration" and cover.get("start") and cover.get("end")
        and any(
            w.get("kind") == "CANONICAL_REPORT_COVER" and w.get("page") == 1
            and w.get("source_unit_id") and w.get("exact_quote")
            for w in report_period.get("witnesses", [])
        )
    )
    balance_periods = _balance_column_periods(
        snapshot["rows"], entry, cover if cover_verified else {},
    )
    rows = []
    for row in snapshot["rows"]:
        if (period := balance_periods.get(_column_address(row))) and (
            row.get("source_kind") == "registered_source_cell"
        ):
            day, role = period
            if row.get("period_kind") == "instant" and row.get("day") == day:
                row = {**row, "period_role": role}
            elif (
                row.get("period_status") == "UNRESOLVED"
                and row.get("period_reason") == "MISSING_SOURCE_PERIOD"
                and _printed_balance_roles(row) == {role}
            ):
                row = {
                    **row, "day": day, "period_role": role, "period_kind": "instant",
                    "period_status": "VERIFIED",
                    "period_equivalence": "balance_column_and_verified_report_cover",
                }
        if (
            cover_verified and row.get("period_status") == "UNRESOLVED"
            and row.get("period_reason") == "MISSING_SOURCE_PERIOD"
            and {fold(value) for value in row.get("column_labels", [])}
            & {"ky nay", "current period"}
        ):
            row = {
                **row, "period_start": cover["start"], "day": cover["end"],
                "period_kind": "duration",
                "period_equivalence": "canonical_current_column_and_registered_report_period",
            }
            if row.get("merged_value_source_id") and table_matches("income_statement", row):
                row["period_status"] = "VERIFIED"
        rows.append(row)
    return rows


def _column_address(row: Mapping) -> tuple:
    return row.get("page"), row.get("table_id"), row.get("scope"), row.get("col")


def _printed_balance_roles(row: Mapping) -> set[str]:
    return {
        role for label in row.get("column_labels", [])
        if (role := _BALANCE_COLUMN_ROLES.get(fold(label)))
    }


def _balance_column_periods(rows, entry, cover) -> dict[tuple, tuple[str, str]]:
    """Bind only unambiguous two-column balance tables to opening and closing dates."""
    tables = defaultdict(lambda: defaultdict(list))
    for row in rows:
        page, table, scope, col = _column_address(row)
        if (
            row.get("source_kind") == "registered_source_cell" and page and table
            and type(col) is int and table_matches("statement_of_financial_position", row)
        ):
            tables[page, table, scope][col].append(row)
    compact = {
        (_column_address(row), row["source_id"], row.get("day"))
        for row in entry.get("rows", []) if row.get("source_id")
    }
    start = date.fromisoformat(cover["start"]) if cover else None
    prior_close = (start - timedelta(days=1)).isoformat() if start else None
    periods = {}
    for address, columns in tables.items():
        if len(columns) != 2:
            continue
        roles = {
            col: set().union(*map(_printed_balance_roles, members))
            for col, members in columns.items()
        }
        days = {
            col: {row["day"] for row in members if row.get("day")}
            for col, members in columns.items()
        }
        if any(len(role) > 1 for role in roles.values()) or any(
            len(values) > 1 for values in days.values()
        ):
            continue
        if cover and {frozenset(role) for role in roles.values()} == {
            frozenset({"opening"}), frozenset({"closing"}),
        }:
            opening, closing = (next(col for col, role in roles.items() if role == {name})
                                for name in ("opening", "closing"))
            expected = {opening: cover["start"], closing: cover["end"]}
            if any(
                any(
                    not (
                        row.get("period_status") == "UNRESOLVED"
                        and row.get("period_reason") == "MISSING_SOURCE_PERIOD"
                        or row.get("period_kind") == "instant" and row.get("day") == expected[col]
                    )
                    for row in members
                )
                for col, members in columns.items()
            ):
                continue
            # The closing column must already be tied to the registered end
            # date. The current report cover alone cannot anchor a table.
            if not any(
                (_column_address(row), row["source_id"], cover["end"]) in compact
                for row in columns[closing]
            ):
                continue
            for col, role in ((opening, "opening"), (closing, "closing")):
                periods[(*address, col)] = expected[col], role
            continue
        if any(len(values) != 1 for values in days.values()) or any(
            row.get("period_kind") != "instant" or row.get("period_status") != "VERIFIED"
            or row.get("period_reason") != "EXPLICIT_SOURCE_INSTANT"
            for members in columns.values() for row in members
        ):
            continue
        (first, opening), (last, closing) = sorted(
            (next(iter(values)), col) for col, values in days.items()
        )
        if first == last or roles[opening] - {"opening"} or roles[closing] - {"closing"}:
            continue
        if cover:
            if last != cover["end"] or first not in {cover["start"], prior_close}:
                continue
        elif not all(
            (row.get("statement_period") or {}).get("start") == first
            and (row.get("statement_period") or {}).get("end") == last
            for members in columns.values() for row in members
        ):
            continue
        periods[(*address, opening)] = first, "opening"
        periods[(*address, closing)] = last, "closing"
    return periods


def _statement_period_witness(index, item, table) -> dict:
    """Read the exact reporting span from this table's own registered page heading."""
    witnesses = []
    for heading in item.get("headings", []):
        proof = heading["proof"]
        source_id = proof["source_unit_id"]
        record = index["registry"].get(source_id, {})
        if record.get("page") != table["page"]:
            continue
        match = _STATEMENT_PERIOD.fullmatch(fold(record.get("text", "")))
        if not match or not record["text"].startswith(proof["exact_quote"]):
            continue
        sd, sm, sy, ed, em, ey = map(int, match.groups())
        try:
            start, end = date(sy, sm, sd), date(ey, em, ed)
        except ValueError:
            continue
        if start < end:
            witnesses.append({
                "source_id": source_id, "start": start.isoformat(), "end": end.isoformat(),
            })
    return witnesses[0] if len(witnesses) == 1 else {}


def _column_duration_period(index, table, cell, witnesses) -> dict:
    """Resolve an exact month-count and end date printed above the same column."""
    counts, ends = [], []
    for witness in witnesses:
        source_id = witness["source_unit_id"]
        record = index["registry"].get(source_id, {})
        address = record.get("table") or {}
        if (
            record.get("page") != table["page"]
            or address.get("table_id") != table["table_id"]
            or type(address.get("row")) is not int or address["row"] >= cell["row"]
            or type(address.get("col")) is not int
            or not address["col"] <= cell["col"] < address["col"] + address.get("colspan", 1)
        ):
            continue
        text = fold(record.get("text", "").replace("<br>", " "))
        if match := _DURATION_HEADER.fullmatch(text):
            value = int(match[1]) if match[1].isdigit() else _MONTH_COUNT.get(match[1], 0)
            counts.append((value, source_id, address["row"]))
        if address["col"] == cell["col"] and address.get("colspan") == 1:
            if match := _DURATION_END_HEADER.fullmatch(text):
                try:
                    end = date(int(match[3]), int(match[2]), int(match[1]))
                except ValueError:
                    return {}
                ends.append((end, source_id, address["row"]))
    if len(counts) != 1 or len(ends) != 1:
        return {}
    (months, count_id, count_row), (end, end_id, end_row) = counts[0], ends[0]
    if not 1 <= months <= 12 or end.day != monthrange(end.year, end.month)[1]:
        return {}
    if count_row >= end_row:
        return {}
    year, month = divmod(end.year * 12 + end.month - months, 12)
    if year < 1:
        return {}
    return {
        "day": end.isoformat(),
        "period_start": date(year, month + 1, 1).isoformat(),
        "period_kind": "duration",
        "period_status": "VERIFIED",
        "period_reason": "CANONICAL_MONTH_COUNT_AND_END_HEADERS",
        "period_source_ids": [count_id, end_id],
    }


def _merged_cell_lines(pdf, row: Mapping, label: Mapping, code: Mapping) -> list[dict]:
    """Split aligned label/code/value lines only when the PDF has each amount in order."""
    labels, codes, quotes = (
        [part.strip() for part in re.split(r"<br\s*/?>", value, flags=re.I)]
        for value in (row["label"], row["code"] or "", row["quote"])
    )
    if not 2 <= len(quotes) <= 6 or len(labels) != len(quotes) or len(codes) != len(quotes):
        return []
    if (
        any(not label for label in labels)
        or any(not re.fullmatch(r"\d{1,3}", code) for code in codes)
        or len(set(codes)) != len(codes)
        or any(not _CELL_AMOUNT.fullmatch(quote) for quote in quotes)
        or not row.get("box") or not row.get("table_box")
    ):
        return []
    page = pdf[row["page"] - 1]
    width, height = page.rect.width, page.rect.height
    box = row["box"]
    words = []
    for x0, y0, x1, y1, text, *_ in page.get_text("words"):
        center_x, center_y = (x0 + x1) / (2 * width), (y0 + y1) / (2 * height)
        if (box["xmin"] <= center_x <= box["xmax"] and box["ymin"] <= center_y <= box["ymax"]
                and _CELL_AMOUNT.fullmatch(text)):
            words.append((y0, text, {
                "xmin": x0 / width, "ymin": y0 / height,
                "xmax": x1 / width, "ymax": y1 / height,
            }))
    words.sort(key=lambda word: word[0])
    if [word[1] for word in words] != quotes or any(
        first[2]["ymax"] >= second[2]["ymin"]
        for first, second in zip(words, words[1:], strict=False)
    ):
        return []
    return [
        {
            **row, "source_id": f"{row['source_id']}-line-{index}",
            "merged_value_source_id": row["source_id"], "row_source_id": label["id"],
            "code_source_id": code["id"],
            "label": re.sub(r"^(?:-\s*)?trong đó:\s*", "", title, flags=re.I),
            "code": number, "quote": quote, "box": word[2],
        }
        for index, (title, number, quote, word) in enumerate(
            zip(labels, codes, quotes, words, strict=True), 1,
        )
    ]


def _table_presentation_unit(unit: Mapping, index: Mapping, table_id: str, heading: str) -> dict:
    """In a currency-risk table a bare currency header is a bucket, not a scale."""
    if (
        unit.get("reason") != "COLUMN_CURRENCY_ATTRIBUTE_AND_PRESENTATION_UNIT_NEED_REVIEW"
        or not table_matches("currency_risk", {"heading": heading})
    ):
        return {}
    declarations = set()
    currencies = set()
    for witness in unit.get("witnesses", []):
        kind = witness.get("kind")
        if kind not in {"TABLE_UNIT_DECLARATION", "COLUMN_UNIT"}:
            continue
        source_id, quote = witness.get("source_unit_id"), witness.get("exact_quote")
        registered = index["registry"].get(source_id, {})
        if (
            registered.get("text") != quote
            or (registered.get("table") or {}).get("table_id") != table_id
        ):
            return {}
        if kind == "TABLE_UNIT_DECLARATION":
            declaration = fold(quote)
            if not declaration.startswith("don vi ") or not (
                name := unit_name(declaration.removeprefix("don vi "))
            ):
                return {}
            declarations.add((name, source_id))
        else:
            currencies.add(str(quote).strip())
    if len(declarations) != 1 or len(currencies) != 1:
        return {}
    if not re.fullmatch(r"[A-Z]{3}", next(iter(currencies))):
        return {}
    name, source_id = next(iter(declarations))
    return {"unit": name, "unit_source_id": source_id}


def _primary_statement_headers(index, table, item, heading):
    """Recover a statement form's declaration and a two-line code label."""
    statement = {"heading": heading}
    form = ("02" if table_matches("income_statement", statement)
            else "03" if table_matches("cash_flow", statement) else None)
    boundary = (item.get("period_revision_proof") or {}).get("header_band_end_row_exclusive")
    if not form or type(boundary) is not int or not 2 <= boundary <= 4:
        return {}, {}
    headers = {
        (cell["row"], cell["col"]): cell for cell in table["cells"]
        if cell["row"] < boundary and _canonical(index, table, cell)
    }
    top_text = [cell for cell in table["cells"] if cell["row"] == 0 and cell["markdown"].strip()]
    declaration = {}
    if len(top_text) == 1:
        cell = top_text[0]
        quote = fold(re.sub(r"<br\s*/?>", " ", cell["markdown"], flags=re.I))
        if ((match := _STATEMENT_FORM_UNIT.fullmatch(quote)) and match[1] == form
                and (0, cell["col"]) in headers and (unit := unit_name(match[2]))):
            declaration = {"unit": unit, "unit_source_id": cell["id"]}
    split_codes = {}
    for (row, col), cell in headers.items():
        below = headers.get((row + 1, col))
        if (below and fold(cell["markdown"]) == "ma" and fold(below["markdown"]) == "so"
                and cell.get("colspan", 1) == below.get("colspan", 1) == 1):
            split_codes[col] = row + 1
    return declaration, split_codes


def _split_source_rows(source, reviewed_units):
    """Project verified split rows without replacing either original cell address."""
    index = source.index
    # Limit structural matching to potential continuation pages.
    pages = {
        index["tables"][tid]["page"] for tid, context in index["contexts"].items()
        if tid in index["tables"] and any(
            "tiep theo" in fold(title["text"])
            and table_matches("cash_flow", {"heading": title["text"]})
            for title in context.get("titles", [])
        )
    }
    tables = {tid: table for tid, table in index["tables"].items() if table["page"] in pages}
    if not tables:
        return []
    from finagent_table_input_recovery import (
        _numeric,
        _paired_context_index,
        recoveries,
    )
    from source_context_resolver_v1 import resolve_source_context
    from source_witness_period_catalog_v2 import _canonical, _column_headers, _period_with_headers

    scopes = {
        item["table_id"]: item["scope"]["value"]
        for item in source.metadata["candidates"].values()
        if item.get("table_id") and item.get("status") == "VERIFIED"
        and (item.get("scope") or {}).get("status") == "VERIFIED"
    }
    rows = []
    for pair in recoveries({**index, "tables": tables}, set(tables)):
        left_id, right_id = pair["left_table_id"], pair["right_table_id"]
        scope = scopes.get(left_id)
        if not scope or scopes.get(right_id, scope) != scope:
            continue
        unit = continuation_unit_witness(index, pair, reviewed_units)
        if not unit:
            continue
        heading = " ".join(title["text"] for title in index["contexts"][left_id]["titles"])
        if not table_matches("cash_flow", {"heading": heading}):
            continue
        right = tables[right_id]
        paired_index = _paired_context_index(index, pair)
        cells = _canonical(index, right)
        boundary = min(
            cell["row"] for cell in cells if cell["col"] > 0 and _numeric(cell["markdown"])
        )
        headers = _column_headers(cells, boundary)
        left_box, right_box = pair["table_boxes"]
        box = {
            "xmin": left_box["xmin"], "ymin": min(left_box["ymin"], right_box["ymin"]),
            "xmax": right_box["xmax"], "ymax": max(left_box["ymax"], right_box["ymax"]),
        }
        for link in pair["aligned_rows"]:
            label, *codes = [index["registry"][sid] for sid in link["label_source_ids"]]
            if len(codes) != 1 or not re.fullmatch(r"\d{1,3}", codes[0]["text"].strip()):
                continue
            code = codes[0]["text"].strip()
            if code in {"60", "70"}:
                # Cash at the start/end of a window is a point-in-time balance.
                continue
            for sid in link["value_source_ids"]:
                registry, (_, cell) = index["registry"][sid], index["cells"][sid]
                identity = dict(
                    candidate_id=sid, source_document_id=source.source_document_id,
                    table_id=right_id, page=pair["page"], row=cell["row"], col=cell["col"],
                    value=registry["text"],
                )
                period = _period_with_headers(identity, right, cell, paired_index, headers)
                native_unit = resolve_source_context(identity, paired_index)["unit"]
                if period["status"] != "VERIFIED" or not (
                    native_unit.get("reason") == "MISSING_SOURCE_UNIT_OWNERSHIP"
                    or native_unit.get("status") == "VERIFIED"
                    and native_unit.get("value") == unit["unit"]
                ):
                    continue
                value = period["value"]
                rows.append({
                    **unit, "source_id": sid, "quote": registry["text"], "label": label["text"],
                    "code": code, "scope": scope, "day": value["period_end"],
                    "period_start": value["period_start"], "period_kind": value["period_kind"],
                    "period_status": "VERIFIED", "period_reason": period["reason"],
                    "column_labels": [h["markdown"] for h in headers
                                      if h["col"] <= cell["col"] < h["col"] + h.get("colspan", 1)],
                    "heading": heading, "table_id": right_id, "page": pair["page"],
                    "row": cell["row"], "col": cell["col"], "source_kind": "registered_split_cell",
                    "box": registry["grounding"]["box"], "table_box": box,
                    "row_source_id": label["source_unit_id"],
                    "code_source_id": codes[0]["source_unit_id"],
                })
    return rows


def _cache_source_text_helpers() -> None:
    """Memoize pure source parsing only in the isolated snapshot subprocess."""
    # The pinned bundle supports both import paths. Patch the same functions
    # wherever the bundle loaded them, with one cache per original function.
    # Every source cell still goes through the original metadata resolver.
    cached = {}
    for name in ("source_metric_binding_v1", "source_context_resolver_v1"):
        for prefix in ("", "scripts."):
            module = sys.modules.get(prefix + name)
            if module is None:
                continue
            for attribute in ("visible", "fold", "_numeric"):
                if (original := getattr(module, attribute, None)) is None or hasattr(
                    original, "cache_info",
                ):
                    continue
                if original not in cached:
                    cached[original] = lru_cache(maxsize=8192)(original)
                setattr(module, attribute, cached[original])


def _build_snapshot(bundle: Path, document_id: str) -> dict:
    """Read source artifacts using the bundle's existing, unchanged proof rules."""
    sys.path.insert(0, str(bundle))
    from integration.portability import activate_bundle

    root = activate_bundle(bundle)
    from types import SimpleNamespace

    from finagent_pilot.retrieval import SourceDocument, source_helpers
    from finagent_pilot_clarify.understanding import make_context
    from source_context_resolver_v1 import resolve_source_context

    source_helpers(root)
    _cache_source_text_helpers()
    source = SourceDocument(root, document_id)
    index, rows = source.index, []
    merged_candidates = []
    for item in source.metadata["candidates"].values():
        table = index["tables"].get(item.get("table_id"))
        if not table or item.get("status") != "VERIFIED":
            continue
        scope = item.get("scope") or {}
        scope_value = scope.get("value") if scope.get("status") == "VERIFIED" else None
        metrics = {m["proof"]["source_unit_id"] for m in item.get("metrics", [])}
        headers = (item.get("period_revision_proof") or {}).get("columns", [])
        # Keep the first period record for a column, as in the source catalog.
        headers_by_col = {header.get("col"): header for header in reversed(headers)}
        rows_by_position, code_header_rows = defaultdict(list), {}
        for cell in table["cells"]:
            rows_by_position[cell["row"]].append(cell)
            if fold(cell["markdown"]) in {"ma so", "code"}:
                col, position = cell["col"], cell["row"]
                code_header_rows[col] = min(position, code_header_rows.get(col, position))
        heading = " ".join(dict.fromkeys(
            h["proof"]["exact_quote"] for h in item.get("headings", [])
        ))
        statement_unit, split_codes = _primary_statement_headers(index, table, item, heading)
        for col, position in split_codes.items():
            code_header_rows.setdefault(col, position)
        note_heading = _note_heading(index, table, item)
        asset_parents = (
            _asset_breakdown_parents(index, table, rows_by_position, metrics)
            if table_matches("statement_of_financial_position", {"heading": heading}) else {}
        )
        statement_period = _statement_period_witness(index, item, table)
        table_start = len(rows)
        for sid in item.get("numeric_source_ids", []):
            table_id, cell = index["cells"][sid]
            if table_id != table["table_id"]:
                continue
            labels = [
                other for other in rows_by_position[cell["row"]]
                if other["id"] in metrics and other["col"] < cell["col"]
            ]
            if len(labels) != 1:
                continue
            registry = index["registry"][sid]
            identity = dict(
                candidate_id=sid, source_document_id=source.source_document_id,
                table_id=table_id, page=table["page"], row=cell["row"], col=cell["col"],
                value=cell["markdown"],
            )
            state = resolve_source_context(identity, index)
            period, unit = state["period"], state["unit"]
            period_value = period.get("value") if period.get("status") == "VERIFIED" else {}
            period_value = period_value or {}
            column = headers_by_col.get(cell["col"], {})
            witnesses = column.get("header_witnesses", [])
            column_labels = [w["exact_quote"] for w in witnesses]
            # Only canonical column witnesses are admitted; public/model source
            # addresses and the answer text are never used to construct a row.
            if any(
                index["registry"].get(w["source_unit_id"], {}).get("text") != w["exact_quote"]
                for w in witnesses
            ):
                continue
            code_cells = [
                c for c in rows_by_position[cell["row"]]
                if code_header_rows.get(c["col"], cell["row"]) < cell["row"]
            ]
            label = labels[0]["markdown"]
            if (len(code_cells) == 1 and code_cells[0]["col"] in split_codes
                    and re.fullmatch(r"\d{2,3}", code_cells[0]["markdown"].strip())
                    and _canonical(index, table, code_cells[0])
                    and _canonical(index, table, labels[0])):
                label = _ROW_ORDINAL.sub("", label)
            row = dict(
                source_id=sid, quote=registry["text"], label=label,
                code=code_cells[0]["markdown"] if len(code_cells) == 1 else None, scope=scope_value,
                unit=unit.get("value") if unit.get("status") == "VERIFIED" else None,
                day=period_value.get("period_end"), period_start=period_value.get("period_start"),
                period_kind=period_value.get("period_kind"),
                period_status=period["status"], period_reason=period.get("reason"),
                column_labels=column_labels,
                **({"statement_period": statement_period} if statement_period else {}),
                heading=heading, table_id=table_id, page=table["page"],
                row=cell["row"], col=cell["col"], source_kind="registered_source_cell",
                box=(registry.get("grounding") or {}).get("box"),
                table_box=(index["registry"][table_id].get("grounding") or {}).get("box"),
                table_presentation_unit=_table_presentation_unit(unit, index, table_id, heading),
            )
            if (statement_unit and unit.get("reason") == _UNSTATED_UNIT
                    and row["period_status"] == "VERIFIED" and row["period_kind"] == "duration"):
                row.update(statement_unit)
            if note_heading and index["registry"][labels[0]["id"]]["text"] == row["label"]:
                row.update(note_heading, row_source_id=labels[0]["id"], unit_reason=unit.get("reason"))
                if header_id := _note_period_header(index, table, cell, period):
                    row.update(
                        note_period_header_id=header_id, period_source_ids=[header_id],
                        note_comparison_header=[
                            witness["exact_quote"] for witness in witnesses
                            if witness["source_unit_id"] != header_id
                        ],
                    )
                unit_sources = [
                    witness["source_unit_id"] for witness in unit.get("witnesses", [])
                    if witness.get("kind") in {"TABLE_UNIT_DECLARATION", "COLUMN_UNIT"}
                    and index["registry"].get(witness["source_unit_id"], {}).get("text")
                    == witness.get("exact_quote")
                ]
                if row["unit"] and unit_sources:
                    row.update(unit_source_id=unit_sources[0], unit_source_ids=unit_sources)
            if parent := asset_parents.get(labels[0]["id"]):
                row.update(parent_label=parent["markdown"], parent_source_id=parent["id"])
            if (
                row["period_status"] == "UNRESOLVED"
                and row["period_reason"] == "DURATION_START_NOT_SOURCE_WITNESSED"
            ):
                row.update(_column_duration_period(index, table, cell, witnesses))
            rows.append(row)
            if "<br" in row["quote"].lower() and len(code_cells) == 1:
                code_cell = code_cells[0]
                if (
                    index["registry"][labels[0]["id"]]["text"] == row["label"]
                    and index["registry"][code_cell["id"]]["text"] == row["code"]
                ):
                    merged_candidates.append((row, labels[0], code_cell))
        if table_matches("statement_of_financial_position", {"heading": heading}):
            _prove_gross_loan_rows(index, table, rows_by_position, metrics, rows[table_start:])
    _note_comparison_scales(rows, document_id)
    rows = recover_interim_rows(index, rows, source.metadata["candidates"].values(), resolve_source_context)
    if merged_candidates:
        import pymupdf

        with pymupdf.open(source.document_pdf_path) as pdf:
            for row, label, code in merged_candidates:
                rows.extend(_merged_cell_lines(pdf, row, label, code))
    witness_file = (
        Path(__file__).resolve().parents[3] / "data/manifests/financial-unit-witnesses.json"
    )
    reviewed, split_witness_pin = [], None
    try:
        witness_bytes = witness_file.read_bytes()
        records = json.loads(witness_bytes)
        if isinstance(records, dict):
            reviewed = records.get(source.document_pdf_sha256, [])
        if not isinstance(reviewed, list) or any(not isinstance(item, dict) for item in reviewed):
            reviewed = []
    except (OSError, ValueError):
        reviewed = []
    if reviewed:
        split_witness_pin = {
            "path": str(witness_file), "sha256": hashlib.sha256(witness_bytes).hexdigest(),
        }
    try:
        split_rows = _split_source_rows(source, reviewed)
    except (ImportError, OSError, KeyError, TypeError, ValueError) as error:
        # An optional reconstruction must leave the canonical source catalog usable.
        print(f"Split-table source recovery unavailable: {type(error).__name__}", file=sys.stderr)
        split_rows = []
    existing_ids = {row["source_id"] for row in rows}
    rows.extend(row for row in split_rows if row["source_id"] not in existing_ids)
    return dict(
        sha256=source.document_pdf_sha256, manifest_hash=source.registration_sha256,
        input_pins={**source.input_pins, str(source.registration_path): source.registration_sha256},
        split_witness_pin=split_witness_pin,
        report_period=make_context(SimpleNamespace(
            document=source, document_id=document_id, source_document_id=source.source_document_id,
        ))["report_period"],
        rows=rows,
    )


if __name__ == "__main__":
    print(json.dumps(_build_snapshot(Path(sys.argv[1]).resolve(), sys.argv[2]), ensure_ascii=False))
