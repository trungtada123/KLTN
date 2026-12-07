"""Index monetary columns whose quarter or year-to-date interval is printed."""

import re
from calendar import monthrange
from datetime import date

from app.integrations.financial_exact_lookup import ExactLookup, _box
from app.integrations.financial_interim_primary_rows import _canonical
from app.integrations.financial_report_selection import fold

_TITLE = re.compile(
    r"bao cao (ket qua (?:hoat dong )?kinh doanh|luu chuyen tien te)"
    r" (hop nhat|rieng|tong hop)(?: giua nien do)?(?: tiep theo)?"
)
_QUARTERS = {name: number for number, roman in enumerate(("i", "ii", "iii", "iv"), 1)
             for name in (roman, str(number))}
_QUARTER = re.compile(r"quy (i{1,3}|iv|[1-4]) (?:nam )?(20\d{2})")
_YTD = re.compile(r"(?:luy ke )?(\d{1,2}) thang (?:dau )?(?:nam )?(20\d{2})")
_SPAN = re.compile(r"\b(\d{2}) (\d{2}) (20\d{2}) den (\d{2}) (\d{2}) (20\d{2})\b")
_SCOPE = {"hop nhat": "consolidated", "rieng": "separate", "tong hop": "combined"}
_UNIT = {
    "vnd": "vnd", "dong viet nam": "vnd", "trieu vnd": "million_vnd", "trieu dong": "million_vnd",
}
_CODE = re.compile(r"\d{2,4}[a-z]?")


def _words(text):
    return " ".join(re.findall(r"[^\W_]+", fold(re.sub(r"<br\s*/?>", " ", text, flags=re.I))))


def _printed_interval(words):
    if match := _QUARTER.fullmatch(words):
        quarter, year = _QUARTERS[match[1]], int(match[2])
        month = 3 * quarter
        return date(year, month - 2, 1), date(year, month, monthrange(year, month)[1])
    if (match := _YTD.fullmatch(words)) and 1 <= (months := int(match[1])) <= 12:
        year = int(match[2])
        return date(year, 1, 1), date(year, months, monthrange(year, months)[1])
    return None


def _title_period(text):
    for line in text.splitlines()[1:]:
        words = _words(line)
        if interval := _printed_interval(words):
            return interval
        if match := _SPAN.search(words):
            d, m, y, end_d, end_m, end_y = map(int, match.groups())
            try:
                start, end = date(y, m, d), date(end_y, end_m, end_d)
            except ValueError:
                continue
            if start == date(end.year, 1, 1) and end.day == monthrange(end.year, end.month)[1]:
                return start, end
    return None


def _statement_title(table, records):
    box = table["grounding"]["box"]
    titles = []
    for record in records:
        heading = record["text"].splitlines()[0].strip("*#_ ")
        title = _TITLE.fullmatch(_words(heading))
        bounds = record["grounding"]["box"]
        if not title or not (0 <= box["ymin"] - bounds["ymax"] <= 0.16):
            continue
        if bounds["xmax"] <= box["xmin"] or bounds["xmin"] >= box["xmax"]:
            continue
        if interval := _title_period(record["text"]):
            kind = "cash_flow" if title[1] == "luu chuyen tien te" else "income"
            titles.append((record["source_unit_id"], heading, kind, _SCOPE[title[2]], interval))
    return titles[0] if len(titles) == 1 else None


def _dated_columns(headers, title_period):
    closing = title_period[1]
    by_col = {}
    for cell in headers:
        words = _words(cell["markdown"])
        for suffix, unit in _UNIT.items():
            period_text, sep, end = words.rpartition(" " + suffix)
            if not sep or end or not (interval := _printed_interval(period_text)):
                continue
            begin, stop = interval
            if (
                stop.year not in {closing.year, closing.year - 1} or stop.month != closing.month
                or cell.get("rowspan", 1) != 1 or cell.get("colspan", 1) != 1
            ):
                continue
            by_col.setdefault(cell["col"], []).append((cell, unit, begin, stop))
    columns = {col: found[0] for col, found in by_col.items() if len(found) == 1}
    # The same date range can appear twice (e.g. Q1 alongside YTD). A specific
    # column label can still distinguish the two; conflicting rows stay separate.
    if not any(stop == closing for _, _, _, stop in columns.values()):
        return {}
    return columns


def _formula_label(records, table, code, y):
    """Recover a detached label only when the visible row formula names its code."""
    left = table["grounding"]["box"]["xmin"]
    pattern = re.compile(rf"\$?[(\{{]\s*{re.escape(code)}\s*=")
    matches = {}
    for record in records:
        box = record["grounding"]["box"]
        if box["xmin"] >= left or not left - 0.04 <= box["xmax"] <= left + 0.02:
            continue
        if not box["ymin"] <= y <= box["ymax"]:
            continue
        for match in pattern.finditer(record["text"]):
            lines = record["text"][:match.start()].split("\n")
            label = lines[-1].strip()
            # A wrapped label may end in a single phrase such as “dịch vụ”.
            if len(lines) > 1 and _words(label) in {"dich vu", "cung cap dich vu"}:
                label = f"{lines[-2].strip()} {label}"
            if label and _words(label):
                matches.setdefault(_words(label), (label, record["source_unit_id"]))
    return next(iter(matches.values())) if len(matches) == 1 else None


def recover_dated_statement_rows(index):
    records_by_page = {}
    for record in index["registry"].values():
        ground = record.get("grounding") or {}
        if (
            record.get("source_type") == "text" and record.get("text", "").strip()
            and record.get("source_document_id") == index["source_document_id"]
            and ground.get("page") == record.get("page") and _box(ground.get("box"))
        ):
            records_by_page.setdefault(record["page"], []).append(record)
    for table in index["tables"].values():
        ground = table.get("grounding") or {}
        records = records_by_page.get(table["page"], [])
        if not _box(ground.get("box")) or not (title := _statement_title(table, records)):
            continue
        title_id, heading, statement, scope, interval = title
        context = index["contexts"].get(table["table_id"], {})
        if context.get("scope_conflict") or context.get("scope") not in {None, scope}:
            continue
        canonical = [cell for cell in table["cells"] if _canonical(index, table, cell)]
        headers = [cell for cell in canonical if cell["row"] < 2]
        columns = _dated_columns(headers, interval)
        code_headers = [cell for cell in headers if _words(cell["markdown"]) in
                        {"ma so", "ms", "ma so thuyet minh"}]
        if not columns or len(code_headers) != 1:
            continue
        code_header = code_headers[0]
        cells_by_row = {}
        for cell in canonical:
            cells_by_row.setdefault(cell["row"], []).append(cell)
        for row, cells in cells_by_row.items():
            codes = [
                c for c in cells if c["col"] == code_header["col"]
                and c["row"] > code_header["row"] and _CODE.fullmatch(c["markdown"].casefold())
            ]
            if len(codes) != 1:
                continue
            code_cell = codes[0]
            code = code_cell["markdown"].casefold()
            if statement == "income" and code in {"70", "71"}:
                continue  # Earnings per share are not monetary totals.
            labels = [(c["markdown"], c["id"]) for c in cells
                      if c["col"] < code_cell["col"] and _words(c["markdown"])]
            code_box = index["registry"][code_cell["id"]]["grounding"]["box"]
            y = (code_box["ymin"] + code_box["ymax"]) / 2
            label = labels[0] if len(labels) == 1 else None
            if not labels and statement == "income":
                label = _formula_label(records, table, code, y)
            if not label:
                continue
            for value in cells:
                spec = columns.get(value["col"])
                if not spec or value["row"] <= spec[0]["row"] or value["col"] <= code_cell["col"]:
                    continue
                header, unit, start, end = spec
                source = index["registry"][value["id"]]
                box = source["grounding"]["box"]
                header_box = index["registry"][header["id"]]["grounding"]["box"]
                if not (box["ymin"] <= y <= box["ymax"]) or any(
                    abs(box[edge] - header_box[edge]) > 0.035 for edge in ("xmin", "xmax")
                ):
                    continue
                record = {
                    "code": code, "label": label[0], "row_source_id": label[1],
                    "code_source_id": code_cell["id"], "scope": scope, "unit": unit,
                    "period_start": start.isoformat(), "day": end.isoformat(),
                    "period_kind": "duration", "period_status": "VERIFIED",
                    "period_source_ids": [title_id, header["id"]], "unit_source_id": header["id"],
                    "duration_months": end.month - start.month + 1,
                    "heading": heading, "statement": statement,
                    "column_label": header["markdown"], "source_id": value["id"],
                    "page": table["page"], "table_id": table["table_id"], "row": row,
                    "col": value["col"], "quote": source["text"],
                    "box": box, "table_box": ground["box"],
                }
                if ExactLookup._valid_cell(record):
                    yield record
