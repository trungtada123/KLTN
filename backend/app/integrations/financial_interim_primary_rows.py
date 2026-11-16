"""Verify monetary columns from their own statement and registered report notes."""

import re
from calendar import monthrange
from collections import defaultdict
from datetime import date

from app.integrations.financial_exact_lookup import _COMMA_GROUPED_NUMBER, _NUMBER, _box
from app.integrations.financial_report_selection import fold

_SCOPE = {"tong hop": "combined", "hop nhat": "consolidated", "rieng": "separate"}
_PRESENTATION = re.compile(
    r"\bbao cao tai chinh (tong hop|hop nhat|rieng) giua nien do "
    r"duoc trinh bay bang (dong viet nam|vnd|trieu dong|trieu vnd)\b"
)
_PERIOD_NOTE = re.compile(
    r"^ii ky ke toan don vi tien te su dung trong ke toan\b.*?"
    r"\btu ngay (\d{2}) (\d{2}) (20\d{2}) den ngay (\d{2}) (\d{2}) (20\d{2}) "
    r"la mot ky ke toan cua nam tai chinh (20\d{2})\b"
)
_BALANCE_TITLE = re.compile(
    r"(?:bao cao tinh hinh tai chinh|bang can doi ke toan) "
    r"tai ngay (\d{1,2}) thang (\d{1,2}) nam (20\d{2})"
)
_INCOME_TITLE = re.compile(r"(?:bao cao )?ket qua hoat dong kinh doanh (\d{1,2}) thang nam (20\d{2})")
_ROLE = {"so cuoi nam": "closing", "so cuoi ky": "closing",
         "so dau nam": "opening", "so dau ky": "opening"}
_CODE = re.compile(r"\d{2,4}[a-z]?")


def _plain(text):
    return " ".join(re.findall(r"\w+", fold(text)))


def _date(day, month, year):
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def _declarations(records):
    presentations, periods = [], []
    for record in records:
        text = _plain(record["text"])
        if (match := _PRESENTATION.search(text)) and text.startswith("iii chuan muc va che do ke toan"):
            scope, currency = match.groups()
            presentations.append((_SCOPE[scope], "million_vnd" if currency.startswith("trieu ") else "vnd", record))
        if match := _PERIOD_NOTE.match(text):
            start, end = _date(*match.group(1, 2, 3)), _date(*match.group(4, 5, 6))
            if (
                start and end and start.year == end.year == int(match[7])
                and (start.month, start.day) == (1, 1) and start < end
                and end.day == monthrange(end.year, end.month)[1]
            ):
                periods.append((start, end, record))
    if len(presentations) == len(periods) == 1:
        scope, unit, presentation = presentations[0]
        start, end, period = periods[0]
        if presentation["page"] == period["page"]:
            return scope, unit, start, end, presentation, period
    return None


def _canonical(index, table, cell):
    record = index["registry"].get(cell["id"], {})
    address = record.get("table") or {}
    grounding = record.get("grounding") or {}
    return (
        record.get("source_document_id") == index["source_document_id"]
        and record.get("source_type") == "table_cell"
        and record.get("page") == table["page"] and record.get("text") == cell["markdown"]
        and grounding.get("page") == table["page"]
        and (
            address.get("table_id"), address.get("row"), address.get("col"),
            address.get("rowspan", 1), address.get("colspan", 1),
        ) == (table["table_id"], cell["row"], cell["col"], cell.get("rowspan", 1), cell.get("colspan", 1))
        and _box(grounding.get("box"))
    )


def _local_title(records, table, pattern):
    position = table["grounding"]["range"]["start"]
    candidates = [
        (record, match) for record in records
        if 0 <= position - record["grounding"]["range"]["end"] <= 80
        and (match := pattern.fullmatch(_plain(record["text"])))
    ]
    return candidates[0] if len(candidates) == 1 else (None, None)


def _column(index, table, cell, start, end, kind, title, witnesses, role=None):
    return {
        "day": end.isoformat(), "period_start": start.isoformat() if start else None,
        "period_kind": kind, "period_status": "VERIFIED",
        "period_reason": "REGISTERED_INTERIM_STATEMENT_HEADERS",
        "period_source_ids": [title["source_unit_id"], *witnesses],
        "column_labels": [cell["markdown"]],
        "column_box": index["registry"][cell["id"]]["grounding"]["box"],
        **({"period_role": role} if role else {}),
    }


def _balance_columns(index, table, start, end, title, period):
    headers = [
        (cell, role) for cell in table["cells"] if cell["row"] <= 1
        and (role := _ROLE.get(_plain(cell["markdown"])))
        and cell.get("rowspan", 1) == cell.get("colspan", 1) == 1
        and _canonical(index, table, cell)
    ]
    if len(headers) != 2 or {role for _, role in headers} != {"opening", "closing"}:
        return {}
    return {
        cell["col"]: _column(
            index, table, cell, None, start if role == "opening" else end, "instant",
            title, [cell["id"], period["source_unit_id"]], role,
        ) for cell, role in headers
    }


def _income_columns(index, table, start, end, title):
    columns = {}
    headers = [cell for cell in table["cells"] if cell["row"] < 2 and _canonical(index, table, cell)]
    for group in headers:
        if group["row"] != 0 or group.get("colspan") != 2:
            continue
        label = _plain(group["markdown"])
        quarter = end.month // 3
        grouped = label == f"luy ke nam {end.year}"
        if not grouped and (end.month % 3 or label != f"quy {quarter} {end.year}"):
            continue
        roles = {
            (f"{end.month}t nam {role}" if grouped else f"nam {role}"): offset
            for role, offset in (("nay", 0), ("truoc", 1))
        }
        children = [
            (cell, roles[role]) for cell in headers
            if cell["row"] == 1 and group["col"] <= cell["col"] < group["col"] + 2
            and cell.get("colspan", 1) == 1 and (role := _plain(cell["markdown"])) in roles
        ]
        if len(children) != 2 or {offset for _, offset in children} != {0, 1}:
            continue
        for cell, offset in children:
            year = end.year - offset
            beginning = date(year, start.month if grouped else end.month - 2, 1)
            closing = date(year, end.month, monthrange(year, end.month)[1])
            column = _column(index, table, cell, beginning, closing, "duration", title, [group["id"], cell["id"]])
            column["column_labels"].insert(0, group["markdown"])
            columns[cell["col"]] = column
    return columns


def _continuation(previous, table, records):
    last = previous["table"]
    first_box, last_box = table["grounding"]["box"], last["grounding"]["box"]
    return (
        last["page"] + 1 == table["page"] and last["cols"] == table["cols"]
        and not records and last_box["ymax"] >= 0.75 and first_box["ymin"] <= 0.18
        and all(abs(first_box[edge] - last_box[edge]) <= 0.03 for edge in ("xmin", "xmax"))
    )


def recover_interim_rows(index, rows, candidates, resolve_source_context):
    """Attach independently printed periods, scope and unit to existing registered cells."""
    records_by_page = defaultdict(list)
    for record in index["registry"].values():
        grounding = record.get("grounding") or {}
        if (
            record.get("source_document_id") == index["source_document_id"]
            and record.get("source_type") == "text" and record.get("text")
            and grounding.get("page") == record.get("page") and _box(grounding.get("box"))
            and type((grounding.get("range") or {}).get("end")) is int
        ):
            records_by_page[record["page"]].append(record)
    declarations = _declarations(record for values in records_by_page.values() for record in values)
    if not declarations:
        return rows
    scope, unit, start, end, presentation, period = declarations
    tables_by_page = defaultdict(list)
    for table in index["tables"].values():
        tables_by_page[table["page"]].append(table)
    proofs, previous = {}, None
    for page, tables in sorted(tables_by_page.items()):
        if len(tables) != 1 or page >= period["page"]:
            previous = None
            continue
        table, = tables
        grounding = table.get("grounding") or {}
        if not _box(grounding.get("box")) or type((grounding.get("range") or {}).get("start")) is not int:
            previous = None
            continue
        records = records_by_page[page]
        if any("don vi tinh" in _plain(record["text"]) for record in records) or any(
            cell["row"] < 2 and "don vi tinh" in _plain(cell["markdown"]) for cell in table["cells"]
        ):
            previous = None
            continue
        title, match = _local_title(records, table, _BALANCE_TITLE)
        if title and _date(*match.groups()) == end:
            columns = _balance_columns(index, table, start, end, title, period)
            statement = "statement_of_financial_position"
        elif previous and _continuation(previous, table, records):
            columns, title, statement = previous["columns"], previous["title"], previous["statement"]
        else:
            title, match = _local_title(records, table, _INCOME_TITLE)
            columns = (_income_columns(index, table, start, end, title)
                       if match and (int(match[1]), int(match[2])) == (end.month, end.year) else {})
            statement = "income_statement"
        context = index["contexts"].get(table["table_id"], {})
        if not columns or context.get("scope_conflict") or context.get("scope") not in {None, scope}:
            previous = None
            continue
        previous = {"columns": columns, "title": title, "statement": statement, "table": table}
        proofs[table["table_id"]] = previous
        if statement != "statement_of_financial_position":
            previous = None
    return _attach_row_proofs(
        index, rows, proofs, scope, unit, presentation, candidates, resolve_source_context,
    )


def _unset_cell(index, table, cell, peers, resolve):
    """Recover a value hidden by a note reference treated as a second row label."""
    labels = [other for other in peers if other["col"] == 0 and _canonical(index, table, other)]
    if len(labels) != 1 or not labels[0]["markdown"]:
        return None
    identity = {
        "candidate_id": cell["id"], "source_document_id": index["source_document_id"],
        "table_id": table["table_id"], "page": table["page"], "row": cell["row"],
        "col": cell["col"], "value": cell["markdown"],
    }
    state = resolve(identity, index)
    period, unit = state["period"], state["unit"]
    if unit["status"] == "CONTRADICTED":
        return None
    return {
        "source_id": cell["id"], "quote": cell["markdown"], "label": labels[0]["markdown"],
        "code": None, "scope": None, "unit": unit["value"] if unit["status"] == "VERIFIED" else None,
        "period_status": period["status"], "period_reason": period["reason"], "page": table["page"],
        "table_id": table["table_id"], "row": cell["row"], "col": cell["col"],
        "box": index["registry"][cell["id"]]["grounding"]["box"], "table_box": table["grounding"]["box"],
        "source_kind": "registered_source_cell",
    }


def _attach_row_proofs(index, rows, proofs, scope, unit, presentation, candidates, resolve):
    cells_by_row = defaultdict(list)
    cells_by_id = {}
    known = {row["source_id"] for row in rows}
    seen = set(known)
    for table_id in proofs:
        for cell in index["tables"][table_id]["cells"]:
            cells_by_row[table_id, cell["row"]].append(cell)
            cells_by_id[cell["id"]] = cell
    provisional = []
    for item in candidates:
        table_id = item.get("table_id")
        proof = proofs.get(table_id)
        if not proof or item.get("status") != "VERIFIED":
            continue
        table = proof["table"]
        for identity in item.get("numeric_source_ids", []):
            if identity in seen:
                continue
            cell = cells_by_id.get(identity)
            if not cell or cell["col"] not in proof["columns"] or not _canonical(index, table, cell):
                continue
            if row := _unset_cell(index, table, cell, cells_by_row[table_id, cell["row"]], resolve):
                seen.add(identity)
                provisional.append(row)
    replacements = {}
    for row in [*rows, *provisional]:
        table_id = row["table_id"]
        proof = proofs.get(table_id)
        column = proof["columns"].get(row["col"]) if proof else None
        value = cells_by_id.get(row["source_id"])
        if not (
            column and value and _canonical(index, proof["table"], value)
            and (_NUMBER.fullmatch(row["quote"]) or _COMMA_GROUPED_NUMBER.fullmatch(row["quote"]))
            and row["period_status"] == "UNRESOLVED"
            and row["period_reason"] in {"MISSING_SOURCE_PERIOD", "MISSING_UNIQUE_LOCAL_QUARTER_TITLE"}
            and row["scope"] in {None, scope} and row["unit"] in {None, unit}
            and all(abs(column["column_box"][edge] - row["box"][edge]) <= 0.035 for edge in ("xmin", "xmax"))
        ):
            continue
        peers = cells_by_row[table_id, row["row"]]
        code = [cell for cell in peers if cell["col"] == 1 and _CODE.fullmatch(cell["markdown"])
                and _canonical(index, proof["table"], cell)]
        label = [cell for cell in peers if cell["col"] == 0 and cell["markdown"] == row["label"]
                 and _canonical(index, proof["table"], cell)]
        if len(code) != 1 or len(label) != 1 or row["code"] not in {None, code[0]["markdown"]}:
            continue
        if proof["statement"] == "income_statement" and code[0]["markdown"] in {"70", "71"}:
            continue  # Earnings per share have their own presentation unit.
        replacements[row["source_id"]] = {
            **row, **{key: val for key, val in column.items() if key != "column_box"},
            "unit": unit, "scope": scope, "statement": proof["statement"],
            "unit_source_id": presentation["source_unit_id"], "unit_page": presentation["page"],
            "unit_quote": presentation["text"], "unit_box": presentation["grounding"]["box"],
            "heading": proof["title"]["text"].splitlines()[0], "code": code[0]["markdown"],
            "row_source_id": label[0]["id"], "code_source_id": code[0]["id"],
        }
    return [
        *[replacements.get(row["source_id"], row) for row in rows],
        *[row for identity, row in replacements.items() if identity not in known],
    ]
