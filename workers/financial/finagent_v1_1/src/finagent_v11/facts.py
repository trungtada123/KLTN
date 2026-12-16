"""Source-grounded table facts; v1.1 rules, not a historical reconstruction."""

from collections import Counter
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import calendar
import re
import unicodedata

from .models import Fact


def _fold(value):
    text = re.sub(r"<br\s*/?>", " ", str(value), flags=re.I).lower().replace("\u0111", "d")
    return " ".join("".join(c for c in unicodedata.normalize("NFD", text)
                            if unicodedata.category(c) != "Mn").split())


_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(20\d{2}|19\d{2})(?!\d)")
_WORD_DATE = re.compile(r"(?:ngay\s*)?(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(20\d{2}|19\d{2})")
_REFERENCE = {"thuyet minh", "tm", "ma so", "ma", "stt", "so thu tu", "trang", "note", "notes", "code"}
_EMPTY = {"", "-", ".", "--", "\u2014", "\u2013", "n/a", "na"}


def _dates(text):
    matches = list(_DATE.finditer(str(text))) + list(_WORD_DATE.finditer(_fold(text)))
    values = []
    for match in matches:
        try:
            value = date(int(match[3]), int(match[2]), int(match[1])).isoformat()
        except ValueError:
            continue
        if value not in values:
            values.append(value)
    return values


_UNIT_PATTERNS = (
        r"(?:Tri\u1ec7u|Ngh\u00ecn|Ng\u00e0n)\s+(?:VND|VN\u0110|\u0111\u1ed3ng)",
        r"(?:million|thousand)\s+(?:VND|USD)", r"c\u1ed5\s+phi\u1ebfu", r"shares", r"VND|VN\u0110|USD", r"\u0111\u1ed3ng", r"%",
)


def _unit(text):
    for pattern in _UNIT_PATTERNS:
        match = re.search(pattern, str(text), re.I)
        if match:
            return match[0]
    if "phan tram" in _fold(text):
        return "ph\u1ea7n tr\u0103m"
    return None


def _unit_state(text):
    units = [match[0] for match in re.finditer("|".join(_UNIT_PATTERNS), str(text), re.I)]
    unique = {_fold(unit) for unit in units}
    return (_unit(text) if len(unique) <= 1 else None), len(unique) > 1


def _declared_unit_state(text):
    units = []
    for line in re.sub(r"<br\s*/?>", "\n", str(text), flags=re.I).splitlines():
        unit = _unit(line)
        if unit and (_fold(line).strip(" :()") == _fold(unit)
                     or re.match(r"^(?:don vi tinh|don vi|unit(?: of measure)?|currency)\s*[:(]", _fold(line))):
            units.extend(match[0] for match in re.finditer("|".join(_UNIT_PATTERNS), line, re.I))
    unique = {_fold(unit) for unit in units}
    return (units[0] if len(unique) == 1 else None), len(unique) > 1


def _declared_unit(text):
    return _declared_unit_state(text)[0]


def _calendar_unit(text):
    match = re.fullmatch(r"(?:so\s+)?(thang|nam)", _fold(text))
    return {"thang": "th\u00e1ng", "nam": "n\u0103m"}[match[1]] if match else None


def _code(text):
    text = str(text or "").strip()
    return bool(re.fullmatch(r"(?:[IVXLCDM]+|\d+(?:\.\d+)*|[A-Za-z])[.)]?", text))


def _meaningful(text):
    text = str(text or "").strip()
    folded = _fold(text)
    if not text or _code(text) or folded in _REFERENCE or _dates(text):
        return False
    if re.fullmatch(r"[\d\s.,()%+-]+", text):
        return False
    if _unit(text) and not re.sub(r"(?:trieu|nghin|ngan|vnd|vnd|dong|co phieu|shares|%|\s)", "", folded):
        return False
    return any(c.isalpha() for c in text)


def _metric_label(text):
    label = str(text).strip()
    label = re.sub(r"^(?:[A-Z]|[IVXLCDM]+|\d+)\s*[.)]\s*", "", label)
    return re.sub(r"^[-\u2013\u2014]\s+", "", label).strip()


def _numeric(text, unit):
    """Accept an entire numeric cell, never numbers embedded in prose/code."""
    raw = str(text or "").strip()
    if raw.lower() in _EMPTY or _dates(raw):
        return None
    if not re.fullmatch(r"[+-]?\(?\d[\d\s.,]*\)?\s*%?", raw):
        return None
    negative = raw.startswith("(") and raw.rstrip(" %").endswith(")")
    if ("(" in raw or ")" in raw) and not negative:
        return None
    value = raw.strip("()% ").replace(" ", "").replace("\u00a0", "")
    if "." in value and "," in value:
        if re.fullmatch(r"[+-]?\d{1,3}(?:\.\d{3})+,\d+", value):
            value = value.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+\.\d+", value):
            value = value.replace(",", "")
        else:
            return None
    elif "," in value:
        if value.count(",") == 1:
            value = value.replace(",", ".")
        elif re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+", value):
            value = value.replace(",", "")
        else:
            return None
    elif "." in value:
        if re.fullmatch(r"[+-]?\d{1,3}(?:\.\d{3})+", value):
            if value.count(".") == 1 and (unit is None or unit == "%"):
                return None
            value = value.replace(".", "")
        elif value.count(".") != 1:
            return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    return str(-number if negative else number)


def _scope_state(text):
    folded = _fold(text)
    separate = bool(re.search(r"\brieng\b|\bseparate\b|\bcong ty me\b", folded))
    consolidated = bool(re.search(r"\bhop nhat\b|\bconsolidated\b", folded))
    if separate != consolidated:
        return ("separate" if separate else "consolidated"), False
    return "unknown", separate and consolidated


def _scope(text):
    return _scope_state(text)[0]


def _basis(text):
    folded = _fold(text)
    gross = bool(re.search(r"\bnguyen gia\b|\btruoc (?:khi )?tru du phong\b|\bgross\b", folded))
    net = bool(re.search(r"\bgia tri con lai\b|\bsau (?:khi )?tru du phong\b|\bnet\b", folded))
    if gross != net:
        return "gross" if gross else "net"
    return "as_reported"


def _range_start(record):
    return (record.get("grounding") or {}).get("range", {}).get("start", -1)


def _document_context(registry, manifest):
    explicit = []
    for record in registry:
        if record.get("source_type") in {"text", "marginalia", "heading", "title"}:
            text = record.get("text") or ""
            if len(text) < 600 and _scope(text) != "unknown":
                explicit.append(_scope(text))
    scope = manifest.get("scope", manifest.get("document_scope", "unknown"))
    if scope not in {"separate", "consolidated"}:
        scope = next(iter(set(explicit))) if len(set(explicit)) == 1 else "unknown"
    return scope


def _table_context(table, registry):
    title = table.get("title") or table.get("caption") or ""
    start = _range_start(table)
    blocks = [r for r in registry if r.get("page") == table.get("page")
              and r.get("source_type") in {"text", "marginalia", "heading", "title"}
              and (_range_start(r) <= start or start < 0)]
    blocks.sort(key=_range_start)
    context = [r.get("text") or "" for r in blocks[-6:]]
    if not title:
        headings = [t for t in context if len(t.strip()) < 350 and any(
            phrase in _fold(t) for phrase in ("bao cao", "bang can doi", "thuyet minh", "statement", "balance sheet"))]
        title = headings[-1] if headings else ""
    return title, "\n".join(context + [title]), [r["source_unit_id"] for r in blocks[-6:]]


def _statement_kind(text):
    kinds = set()
    for line in str(text).splitlines():
        line = _fold(line).strip(" *#_")
        if re.match(r"^(?:bang can doi ke toan|bao cao tinh hinh tai chinh|balance sheet|statement of financial position)\b", line):
            kinds.add("instant")
        if re.match(r"^(?:bao cao ket qua hoat dong|bao cao luu chuyen tien|income statement|cash flow statement|statement of cash flows|statement of profit)\b", line):
            kinds.add("duration")
    return next(iter(kinds)) if len(kinds) == 1 else "unknown", len(kinds) > 1


def _quarter_context(text):
    quarters = set()
    for line in str(text).splitlines():
        line = _fold(line).strip(" *#_")
        match = re.fullmatch(r"quy\s+([1-4]|iv|iii|ii|i)\s+nam\s+(20\d{2}|19\d{2})", line)
        if match:
            q = int(match[1]) if match[1].isdigit() else {"i": 1, "ii": 2, "iii": 3, "iv": 4}[match[1]]
            quarters.add((q, int(match[2])))
    return next(iter(quarters)) if len(quarters) == 1 else None


def _relative_period(header, quarter):
    if quarter is None:
        return None
    folded = _fold(header)
    current, previous = "nam nay" in folded, "nam truoc" in folded
    if current == previous:
        return None
    cumulative = "luy ke tu dau nam" in folded
    quarterly = "quy nay" in folded and not cumulative
    if not cumulative and not quarterly:
        return None
    q, year = quarter
    year -= int(previous)
    end_month = q * 3
    end = date(year, end_month, calendar.monthrange(year, end_month)[1]).isoformat()
    start = date(year, 1 if cumulative else end_month - 2, 1).isoformat()
    return start, end


def _duration_state(text):
    folded = _fold(text)
    lengths = {months for months, pattern in (
        (3, r"\b(?:ba thang|3 thang|three months|quy ket thuc|quarter ended)\b"),
        (6, r"\b(?:sau thang|6 thang|six months)\b"),
        (9, r"\b(?:chin thang|9 thang|nine months)\b"),
        (12, r"\b(?:muoi hai thang|12 thang|twelve months|nam(?: tai chinh)? ket thuc|year ended)\b"),
    ) if re.search(pattern, folded)}
    return (next(iter(lengths)) if len(lengths) == 1 else None), len(lengths) > 1


def _duration_months(text):
    return _duration_state(text)[0]


def _duration_descriptor(text):
    folded = _fold(text).strip(" *#_")
    months, conflict = _duration_state(folded)
    return bool((months or conflict) and re.match(
        r"^(?:cho ky|ky|nam(?: tai chinh)?|quy|for the|for a|for three|for six|for nine|for twelve|for year)\b",
        folded) and re.search(r"\b(?:ket thuc|ended)\b", folded))


def _duration_heading_state(text):
    periods, conflict = set(), False
    for line in str(text).splitlines():
        if _duration_descriptor(line):
            months, line_conflict = _duration_state(line)
            conflict |= line_conflict
            if months:
                periods.add(months)
    return (next(iter(periods)) if len(periods) == 1 and not conflict else None), conflict or len(periods) > 1


def _duration_heading(text):
    return _duration_heading_state(text)[0]


def _duration_start(period_end, months):
    if not period_end or not months:
        return None
    end = date.fromisoformat(period_end)
    if end.day != calendar.monthrange(end.year, end.month)[1]:
        return None
    # An explicit N-month interval ending at month-end begins at a month boundary.
    first_month = end.year * 12 + end.month - months
    return date(first_month // 12, first_month % 12 + 1, 1).isoformat()


def _unique_witness(candidates):
    values = {value for value, _ in candidates}
    witness_ids = tuple(dict.fromkeys(unit_id for _, unit_id in candidates))
    if len(values) != 1:
        return None, witness_ids, len(values) > 1
    value = next(iter(values))
    return value, witness_ids, False


def _caption_period_state(text):
    """Only an explicit statement/date caption supplies a reporting date."""
    lines = [line.strip(" *#_") for line in str(text).splitlines()]
    eligible = [line for line in lines if re.match(
        r"^(?:tai ngay|den ngay|as at|cho ky|ky|for the|for six|for nine|for year)\b", _fold(line))]
    # Captions may wrap the date onto the following line, but legal prose is not a caption.
    if not eligible:
        return None, None, False
    if eligible:
        date_lines = []
        for index, line in enumerate(lines):
            if line not in eligible:
                continue
            date_lines.append(line)
            if not _dates(line) and index + 1 < len(lines) and re.match(
                    r"^(?:ngay\s+)?\d", _fold(lines[index + 1])):
                date_lines.append(lines[index + 1])
        dates = _dates(" ".join(date_lines))
    if len(dates) != 1:
        return None, None, len(dates) > 1
    duration_states = [_duration_state(line) for line in eligible]
    duration_lengths = {months for months, _ in duration_states if months}
    if any(conflict for _, conflict in duration_states) or len(duration_lengths) > 1:
        return None, None, True
    months = _duration_heading("\n".join(eligible))
    return dates[0], months, False


def _caption_period(text):
    return _caption_period_state(text)[:2]


def _document_metadata(registry):
    current, calendar_ids, units, comparison = [], [], [], {"instant": [], "duration": []}
    quarters = []
    for record in registry:
        if record.get("source_type") not in {"text", "marginalia", "heading", "title"}:
            continue
        text = record.get("text") or ""
        unit_id = record["source_unit_id"]
        folded = _fold(text)
        if len(text) < 650 and re.search(
                r"bao cao tai chinh|bang can doi ke toan|bao cao ket qua hoat dong|bao cao luu chuyen tien",
                folded):
            end, months = _caption_period(text)
            if end:
                current.append((end, unit_id))
        quarter = _quarter_context(text) if len(text) < 650 else None
        if quarter:
            quarters.append((quarter, unit_id))
        # The accounting calendar is evidence, not a default from the computer's date.
        if re.search(r"ky ke toan nam.{0,180}(?:01/01|1/1|0?1 thang 0?1).{0,100}(?:31/12|31 thang 12)", folded):
            calendar_ids.append(unit_id)
        # Accounting currency alone is not a report presentation-unit declaration.
        for sentence in re.findall(
                r"B\u00e1o c\u00e1o t\u00e0i ch\u00ednh.{0,260}?tr\u00ecnh b\u00e0y b\u1eb1ng.{0,260}?(?=\.\s|$)",
                text, re.I | re.S):
            declared = _unit(sentence)
            quoted_units = [_unit(value) for value in re.findall(r"[\u201c\"(]([^\u201d\")]+)[\u201d\")]", sentence)]
            quoted_scaled = [value for value in quoted_units if value and re.search(r"trieu|nghin|ngan|million|thousand", _fold(value))]
            if len({_fold(value) for value in quoted_scaled}) == 1:
                declared = quoted_scaled[0]
            currencies = {_fold(value) for value in re.findall(r"\b(?:VND|VN\u0110|USD)\b", sentence, re.I)}
            if declared and len(currencies) <= 1:
                units.append((declared, unit_id))
        for sentence in re.findall(
                r"so lieu so sanh.{0,1000}?(?:da duoc kiem toan|da duoc soat xet)\.", folded):
            dates = _dates(sentence)
            if len(dates) != 1:
                continue
            if "bang can doi ke toan" in sentence:
                kind = "instant"
            elif "bao cao ket qua hoat dong" in sentence or "bao cao luu chuyen tien" in sentence:
                kind = "duration"
            else:
                continue
            comparison[kind].append(((dates[0], _duration_months(sentence),
                                      "thuyet minh tuong ung" in sentence, _scope(sentence)), unit_id))
    end, end_ids, end_conflict = _unique_witness(current)
    unit, unit_ids, unit_conflict = _unique_witness(units)
    quarter, quarter_ids, quarter_conflict = _unique_witness(quarters)
    return {
        "current_end": end, "current_ids": end_ids, "current_conflict": end_conflict,
        "calendar_ids": tuple(calendar_ids), "unit": unit, "unit_ids": unit_ids,
        "unit_conflict": unit_conflict, "quarter": quarter, "quarter_ids": quarter_ids,
        "quarter_conflict": quarter_conflict,
        "comparative": {kind: _unique_witness(values) for kind, values in comparison.items()},
    }


def _relative_statement_period(header, context, doc_metadata):
    folded = _fold(header)
    current = bool(re.search(r"\b(?:so cuoi ky|ky nay)\b", folded))
    previous = bool(re.search(r"\b(?:so dau ky|ky truoc)\b", folded))
    if current == previous:
        return None
    kind = "instant" if re.search(r"\bso (?:cuoi|dau) ky\b", folded) else "duration"
    local_end, local_months, local_conflict = _caption_period_state(context)
    if local_conflict:
        return None
    # A stock note needs its own dated caption, not only the report's global year.
    if kind == "instant" and not local_end:
        return None
    end = local_end or doc_metadata["current_end"]
    ids = list(doc_metadata["current_ids"]) if not local_end else []
    if current:
        if not end:
            return None
        months = local_months
    else:
        comparison, comparison_ids, conflict = doc_metadata["comparative"][kind]
        if conflict or not comparison:
            return None
        end, months, notes_included, comparison_scope = comparison
        local_kind, _ = _statement_kind(context)
        if (comparison_scope != "unknown" and _scope(context) != comparison_scope
                or local_kind != kind and (not notes_included or not local_end)):
            return None
        ids.extend(comparison_ids)
    start = None
    if kind == "duration":
        if not months:
            return None
        end_date = date.fromisoformat(end)
        if (not doc_metadata["calendar_ids"] or end_date.month != months
                or end_date.day != calendar.monthrange(end_date.year, end_date.month)[1]):
            return None
        start = date(end_date.year, 1, 1).isoformat()
        ids.extend(doc_metadata["calendar_ids"])
    return start, end, kind, tuple(dict.fromkeys(ids))


def _point_date_header(header):
    if len(_dates(header)) != 1:
        return False
    folded = _fold(header)
    return not any(phrase in folded for phrase in (
        "ket thuc", "ended", "trong ky", "luy ke", "quy nay", "thang", "tu ngay", "from"))


def _quarter_interval(quarter, cumulative=False):
    q, year = quarter
    end_month = q * 3
    return (date(year, 1 if cumulative else end_month - 2, 1).isoformat(),
            date(year, end_month, calendar.monthrange(year, end_month)[1]).isoformat())


def _tables(value):
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        raise ValueError("tables must be a reconstructed table object or list")
    result = value.get("tables")
    if isinstance(result, list):
        return result
    if "table_id" in value:
        return [value]
    raise ValueError("missing reconstructed tables list")


def ingest_document(tables: dict | list, source_registry: list[dict], document_manifest: dict) -> dict:
    """Decode numeric cells without changing canonical sources or inventing metadata."""
    doc_id = document_manifest.get("source_document_id")
    if not isinstance(doc_id, str) or not doc_id:
        raise ValueError("missing canonical source_document_id")
    pdf_sha = (document_manifest.get("pdf") or {}).get("sha256")
    if pdf_sha and doc_id.startswith("doc_") and not pdf_sha.startswith(doc_id[4:]):
        raise ValueError("document identity does not match manifest PDF hash")
    registry = {}
    for record in source_registry:
        unit_id = record.get("source_unit_id")
        if not unit_id or unit_id in registry:
            raise ValueError("missing or duplicate canonical source_unit_id")
        if record.get("source_document_id") != doc_id:
            raise ValueError("source registry document identity drift")
        registry[unit_id] = record
    doc_scope = _document_context(source_registry, document_manifest)
    doc_metadata = _document_metadata(source_registry)
    facts, diagnostics, metadata_derivations = [], Counter(), []
    used_cells, seen_tables = set(), set()
    for table in _tables(tables):
        table_id, page = table.get("table_id"), table.get("page")
        if not table_id or table_id in seen_tables or not isinstance(page, int) or page < 1:
            raise ValueError("duplicate/missing table identity or invalid canonical page")
        seen_tables.add(table_id)
        matrix = table.get("matrix_anchor", table.get("matrix", table.get("matrix_expanded")))
        if not isinstance(matrix, list):
            raise ValueError("missing reconstructed table matrix")
        cells = table.get("cells")
        if not isinstance(cells, list):
            raise ValueError("missing canonical reconstructed cells")
        canonical = {}
        for cell in cells:
            cell_id = cell.get("id", cell.get("cell_id"))
            r, c = cell.get("row"), cell.get("col")
            if not cell_id or cell_id in used_cells or (r, c) in canonical:
                raise ValueError("duplicate/missing canonical cell identity or coordinate")
            used_cells.add(cell_id)
            record = registry.get(cell_id)
            loc = (record or {}).get("table") or {}
            raw = cell.get("markdown", cell.get("text", ""))
            if (record is None or record.get("source_type") != "table_cell"
                    or record.get("cell_id") != cell_id or record.get("page") != page
                    or record.get("block_id") != table_id or loc.get("table_id") != table_id
                    or loc.get("row") != r or loc.get("col") != c or record.get("text") != raw):
                raise ValueError("canonical registry cell text/identity/coordinate drift")
            if not isinstance(r, int) or not isinstance(c, int) or r < 0 or c < 0:
                raise ValueError("invalid canonical cell coordinate")
            if r >= len(matrix) or c >= len(matrix[r]) or str(matrix[r][c] or "") != str(raw or ""):
                raise ValueError("reconstructed matrix/canonical cell mismatch")
            if cell.get("grounding") and cell.get("grounding") != record.get("grounding"):
                raise ValueError("canonical grounding drift")
            canonical[r, c] = (cell, record)
        title, context, table_context_ids = _table_context(table, source_registry)
        _, _, local_caption_conflict = _caption_period_state(context)
        statement_kind, statement_conflict = _statement_kind(context)
        quarter_context = _quarter_context(context)
        quarter_witness_ids = ()
        if quarter_context is None and statement_kind == "duration" and not doc_metadata["quarter_conflict"]:
            quarter_context = doc_metadata["quarter"]
            quarter_witness_ids = doc_metadata["quarter_ids"]
        local_scope, local_scope_conflict = _scope_state(context)
        scope = ("unknown" if local_scope_conflict else
                 local_scope if local_scope != "unknown" else doc_scope)
        context_unit, context_unit_conflict = _declared_unit_state(context)
        unit_context_ids = []
        if context_unit is None and not context_unit_conflict and doc_metadata["unit_conflict"]:
            unit_context_ids.extend(doc_metadata["unit_ids"])
        if context_unit is None and not context_unit_conflict and not doc_metadata["unit_conflict"]:
            context_unit = doc_metadata["unit"]
            unit_context_ids.extend(doc_metadata["unit_ids"])
        expanded = table.get("matrix_expanded", matrix)
        columns, column_ids, reference_cols, sections, section_ids = {}, {}, set(), [], []
        point_section_active, point_section_end, point_section_conflict = False, None, False
        point_section_ids = []
        scope_ids = [r["source_unit_id"] for r in source_registry
                     if r.get("source_type") in {"text", "marginalia", "heading", "title"}
                     and scope != "unknown" and _scope(r.get("text") or "") == scope
                     and len(r.get("text") or "") < 600]
        if local_scope_conflict:
            scope_ids = table_context_ids
        def context_cell_id(row_index, col):
            if (row_index, col) in canonical:
                return canonical[row_index, col][1]["source_unit_id"]
            for (r, c), (cell, record) in canonical.items():
                if r == row_index and c <= col < c + cell.get("colspan", 1):
                    return record["source_unit_id"]
            return None
        for row_index, row in enumerate(matrix):
            displayed = expanded[row_index] if row_index < len(expanded) else row
            row_text = " ".join(str(v or "") for v in displayed)
            dates_in_row = bool(_dates(row_text))
            labels = [(c, str(v).strip()) for c, v in enumerate(row) if _meaningful(v)]
            metric_col, raw_metric = labels[0] if labels else (None, "")
            metric = _metric_label(raw_metric)
            numeric_after_label = []
            for c, raw in enumerate(row):
                if metric_col is not None and c > metric_col:
                    value = _numeric(raw, _unit(raw) or _unit(" ".join(columns.get(c, []))) or context_unit)
                    if value is not None and c not in reference_cols:
                        numeric_after_label.append((c, value))
            unit_only_header = (not numeric_after_label and any(_unit(v) for v in displayed)
                                and all(_fold(v) in {"chi tieu", "khoan muc", "gia tri", "don vi", "unit", "amount"}
                                        or _fold(v).startswith("don vi tinh") for _, v in labels))
            relative_header = not numeric_after_label and any(re.search(
                r"\b(?:so cuoi ky|so dau ky|ky nay|ky truoc|nam nay|nam truoc|quy nay|luy ke tu dau nam)\b",
                _fold(v)) for v in displayed)
            quarter_header = not numeric_after_label and any(_quarter_context(v) for v in displayed)
            duration_header = not numeric_after_label and any(_duration_descriptor(v) for v in displayed)
            nonempty = list(dict.fromkeys(str(v or "").strip() for v in displayed if str(v or "").strip()))
            point_section_header = (not numeric_after_label and len(nonempty) == 1
                                    and re.match(r"^(?:tai ngay|as at)\b", _fold(nonempty[0])))
            if point_section_header:
                section_dates = _dates(nonempty[0])
                point_section_active = True
                point_section_end = section_dates[0] if len(section_dates) == 1 else None
                point_section_conflict = len(section_dates) > 1
                point_section_ids = list(dict.fromkeys(
                    context_cell_id(row_index, c) for c, raw in enumerate(row) if str(raw or "").strip()))
                # A new subtable caption clears prior column dates, including missing-year captions.
                columns = {c: [v for v in path if not _dates(v) and not _quarter_context(v)]
                           for c, path in columns.items()}
                diagnostics["point_subtable_caption_rows"] += 1
                continue
            if not numeric_after_label:
                declarations = [(c, *_declared_unit_state(v)) for c, v in enumerate(row)
                                if re.match(r"^(?:don vi tinh|don vi|unit|currency)\b", _fold(v))]
                declarations = [(c, unit, conflict) for c, unit, conflict in declarations if unit is not None or conflict]
                declared_values = {_fold(unit) for _, unit, _ in declarations if unit is not None}
                if any(conflict for _, _, conflict in declarations) or len(declared_values) > 1:
                    context_unit, context_unit_conflict = None, True
                    unit_context_ids = [context_cell_id(row_index, c) for c, _, _ in declarations]
                elif len(declared_values) == 1:
                    # A table-wide declaration need not occupy every numeric column.
                    context_unit = declarations[0][1]
                    context_unit_conflict = False
                    unit_context_ids = [context_cell_id(row_index, c) for c, _, _ in declarations]
            if dates_in_row or unit_only_header or relative_header or quarter_header or duration_header or (not numeric_after_label and len(labels) > 1):
                for c, raw in enumerate(displayed):
                    text = str(raw or "").strip()
                    if not text:
                        continue
                    if _fold(text) in _REFERENCE:
                        reference_cols.add(c)
                        continue
                    if _dates(text) or _quarter_context(text):
                        columns[c] = [v for v in columns.get(c, [])
                                      if not _dates(v) and not _quarter_context(v)
                                      and (not _duration_descriptor(text) or not _duration_descriptor(v))] + [text]
                    elif _duration_descriptor(text):
                        columns[c] = [v for v in columns.get(c, []) if not _duration_descriptor(v)] + [text]
                    elif _unit(text) or _calendar_unit(text) or _meaningful(text):
                        columns[c] = columns.get(c, []) + [text]
                    context_id = context_cell_id(row_index, c)
                    if context_id:
                        column_ids[c] = column_ids.get(c, []) + [context_id]
                diagnostics["header_rows"] += 1
                continue
            if not numeric_after_label:
                if metric and not _unit(metric) and not any(p in _fold(metric) for p in
                    ("tai ngay", "ket thuc", "nam nay", "nam truoc", "ky nay", "ky truoc")):
                    sections = [metric]
                    section_id = context_cell_id(row_index, metric_col)
                    section_ids = [section_id] if section_id else []
                diagnostics["non_numeric_rows"] += 1
                continue
            for c, value in numeric_after_label:
                if (row_index, c) not in canonical:
                    diagnostics["non_anchor_numeric_cells_skipped"] += 1
                    continue
                cell, record = canonical[row_index, c]
                path = tuple(dict.fromkeys(columns.get(c, [])))
                header = " ".join(path)
                periods = _dates(header)
                risk = []
                if not periods and local_caption_conflict:
                    risk.append("conflict_source_reporting_period")
                if re.search(r"<br\s*/?>", raw_metric, re.I):
                    risk.append("ambiguous_multiline_metric")
                header_fold = _fold(header)
                explicit_range = len(periods) == 2 and bool(re.search(r"\btu\b.*\bden\b|\bfrom\b.*\bto\b", header_fold))
                period_end = periods[-1] if len(periods) == 1 or explicit_range else None
                column_quarter = _quarter_context("\n".join(path)) if not periods else None
                quarter_period = _quarter_interval(column_quarter, "luy ke tu dau nam" in header_fold) if column_quarter else None
                relative = _relative_period(header, quarter_context) if not periods and statement_kind == "duration" else None
                statement_relative = _relative_statement_period(header, context, doc_metadata) if not periods else None
                relative_context_ids = []
                if quarter_period:
                    period_end = quarter_period[1]
                if not periods and not quarter_period and point_section_active:
                    period_end = point_section_end
                    relative_context_ids.extend(point_section_ids)
                if relative:
                    period_end = relative[1]
                    relative_context_ids.extend(quarter_witness_ids)
                if statement_relative:
                    period_end = statement_relative[1]
                    relative_context_ids.extend(statement_relative[3])
                metric_fold = _fold(raw_metric)
                point_row = any(p in metric_fold for p in (
                    "tai thoi diem", "tai ngay", "as at", "at the end of the period", "at the beginning of the period"))
                if ("tien" in metric_fold and re.search(r"\b(?:dau ky|cuoi ky)\b", metric_fold)
                        and "trong ky" not in metric_fold and not re.search(r"\btien (?:thu|chi)\b", metric_fold)):
                    point_row = True
                beginning_stock = point_row and any(p in metric_fold for p in (
                    "dau ky", "beginning of the period", "beginning of period"))
                if beginning_stock:
                    # A period-end column does not state the exact date of a beginning stock.
                    period_end = None
                    risk.append("ambiguous_stock_date")
                if period_end is None:
                    risk.append("ambiguous_period" if point_section_conflict and not periods else
                                "unknown_period" if not periods or beginning_stock else "ambiguous_period")
                column_unit, column_unit_conflict = _unit_state(header)
                calendar_units = [_calendar_unit(v) for v in path if _calendar_unit(v)]
                if column_unit is None and not column_unit_conflict and len(set(calendar_units)) == 1:
                    column_unit = calendar_units[0]
                inline_unit = _unit(record["text"])
                unit = inline_unit or (None if column_unit_conflict else column_unit or context_unit)
                if column_unit_conflict:
                    risk.append("conflict_column_unit")
                if inline_unit and column_unit and _fold(inline_unit) != _fold(column_unit):
                    risk.append("conflict_inline_column_unit")
                if unit is None:
                    risk.append("unknown_unit")
                    if context_unit_conflict or doc_metadata["unit_conflict"]:
                        risk.append("conflict_declared_unit")
                if scope == "unknown":
                    risk.append("unknown_scope")
                if local_scope_conflict:
                    risk.append("conflict_scope")
                kind = "instant" if point_row or any(p in _fold(header + " " + row_text) for p in
                    ("tai ngay", "as at", "at date")) else statement_kind
                if statement_conflict:
                    risk.append("conflict_statement_period_kind")
                # A document-wide reporting period must not override an instant balance-sheet column.
                period_start = None if point_row else (periods[0] if explicit_range else
                    quarter_period[0] if quarter_period else relative[0] if relative else None)
                if statement_relative and not point_row:
                    period_start, _, kind, _ = statement_relative
                duration_months, duration_conflict = _duration_heading_state("\n".join(path))
                if duration_months is None and not duration_conflict and statement_kind == "duration":
                    duration_months, duration_conflict = _duration_heading_state(context)
                if duration_conflict:
                    risk.append("conflict_duration_length")
                if point_row:
                    kind = "instant"
                elif explicit_range:
                    kind = "duration"
                elif quarter_period:
                    kind = "duration"
                elif point_section_active and not periods:
                    kind = "instant"
                elif relative:
                    kind = "duration"
                elif statement_relative:
                    kind = statement_relative[2]
                elif duration_conflict and kind != "instant":
                    kind = "duration"
                elif duration_months is not None and kind != "instant":
                    kind = "duration"
                    period_start = _duration_start(period_end, duration_months)
                elif kind == "unknown" and not statement_conflict and _point_date_header(header):
                    kind = "instant"
                if kind == "unknown":
                    risk.append("unknown_period_kind")
                if kind == "duration" and period_start is None:
                    risk.append("unknown_period_start")
                basis = _basis(" ".join([metric, *sections, header]))
                metric_path = tuple(dict.fromkeys([*sections, metric]))
                metric_id = context_cell_id(row_index, metric_col)
                context_ids = tuple(dict.fromkeys([
                    *table_context_ids, *scope_ids, *unit_context_ids, *relative_context_ids,
                    *section_ids, *column_ids.get(c, []),
                    *([metric_id] if metric_id else [])]))
                facts.append(Fact(
                    fact_id=doc_id + ":" + record["source_unit_id"], source_document_id=doc_id,
                    source_unit_id=record["source_unit_id"], table_id=table_id, block_id=record["block_id"],
                    page=page, row=row_index, col=c, value=value, raw_value=record["text"], metric=metric,
                    metric_path=metric_path, column_path=path, period_end=period_end, period_start=period_start,
                    period_kind=kind, unit=unit, scope=scope, basis=basis, sign_convention="as_reported",
                    table_title=title, source_quote=record["text"], grounding=deepcopy(record.get("grounding") or {}),
                    risk_flags=tuple(risk), context_source_ids=context_ids))
                metadata_derivations.append({
                    "fact_id": doc_id + ":" + record["source_unit_id"],
                    "source_unit_id": record["source_unit_id"],
                    "rule_version": "source_local_duration_scope_completeness_v11_7",
                    "period_end": {
                        "value": period_end,
                        "rule": ("UNKNOWN" if period_end is None else
                                 "EXPLICIT_COLUMN_DATE" if periods else
                                 "EXPLICIT_QUARTER_COLUMN" if quarter_period else
                                 "SOURCE_CAPTION_COMPARATIVE_DISCLOSURE" if statement_relative else
                                 "EXPLICIT_QUARTER_RELATIVE_HEADER" if relative else
                                 "EXPLICIT_POINT_SUBTABLE_CAPTION" if point_section_active else "UNKNOWN"),
                        "witness_ids": list(dict.fromkeys([
                            *column_ids.get(c, []), *relative_context_ids,
                            *([] if periods else table_context_ids)])),
                    },
                    "period_kind": {
                        "value": kind,
                        "rule": ("POINT_STOCK_ROW" if point_row else
                                 "EXPLICIT_INTERVAL_COLUMN" if explicit_range else
                                 "EXPLICIT_QUARTER_COLUMN" if quarter_period else
                                 "EXPLICIT_POINT_SUBTABLE_CAPTION" if point_section_active and not periods else
                                 "SOURCE_CAPTION_COMPARATIVE_DISCLOSURE" if statement_relative else
                                 "EXPLICIT_QUARTER_RELATIVE_HEADER" if relative else
                                 "CONFLICTING_DURATION_HEADER" if duration_conflict else
                                 "EXPLICIT_DURATION_HEADER" if duration_months else
                                 "EXPLICIT_STATEMENT_CAPTION" if statement_kind != "unknown" else
                                 "CALENDAR_POINT_DATE_COLUMN" if kind == "instant" else "UNKNOWN"),
                        "witness_ids": list(dict.fromkeys([
                            *column_ids.get(c, []), *relative_context_ids, *table_context_ids,
                            *([metric_id] if point_row and metric_id else [])])),
                    },
                    "unit": {"value": unit, "rule": (
                        "INLINE_UNIT" if inline_unit else "CONFLICTING_COLUMN_UNIT" if column_unit_conflict else
                        "COLUMN_UNIT" if column_unit else
                        "CONFLICTING_DECLARED_UNIT" if context_unit_conflict or doc_metadata["unit_conflict"] else
                        "DECLARED_PRESENTATION_UNIT" if context_unit else "UNKNOWN"),
                        "witness_ids": (list(dict.fromkeys([record["source_unit_id"],
                                            *(column_ids.get(c, []) if "conflict_inline_column_unit" in risk or column_unit_conflict else [])])) if inline_unit else
                                        list(column_ids.get(c, [])) if column_unit or column_unit_conflict else
                                        list(unit_context_ids or table_context_ids) if context_unit or context_unit_conflict else
                                        list(doc_metadata["unit_ids"]) if doc_metadata["unit_conflict"] else [])},
                    "period_start": {"value": period_start,
                                     "rule": ("UNKNOWN" if period_start is None else
                                              "EXPLICIT_INTERVAL_COLUMN" if explicit_range else
                                              "EXPLICIT_QUARTER_COLUMN" if quarter_period else
                                              "EXPLICIT_QUARTER_RELATIVE_HEADER" if relative else
                                              "SOURCE_CAPTION_COMPARATIVE_DISCLOSURE" if statement_relative else
                                              "EXPLICIT_MONTH_DURATION_AT_MONTH_END" if duration_months else "UNKNOWN"),
                                     "witness_ids": list(dict.fromkeys([
                                         *column_ids.get(c, []), *relative_context_ids, *table_context_ids]))},
                    "scope": {"value": scope, "witness_ids": scope_ids},
                    "risk_flags": risk,
                })
                diagnostics["facts"] += 1
                diagnostics.update("risk:" + flag for flag in risk)
        diagnostics["tables"] += 1
    return {"facts": facts, "metadata_derivations": metadata_derivations, "diagnostics": {
        "classification": "NEW_V11_TYPED_FACT_RULES_NOT_HISTORICAL_SOURCE", "source_document_id": doc_id,
        "fact_rule_version": "typed_fact_v11_7_duration_scope_completeness",
        "period_rule_version": "source_local_duration_scope_completeness_v11_7",
        "registry_records_verified": len(registry), "canonical_cells_verified": len(used_cells),
        "document_scope": doc_scope, "counts": dict(sorted(diagnostics.items()))}}
