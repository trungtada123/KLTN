"""Bounded source-row descriptions after frozen atomic representation."""

from copy import deepcopy
from html.parser import HTMLParser
import re


RULE_VERSION = "source_row_description_v1"
_PREFIX = "Ch\u1ec9 ti\u00eau: "
_CODE = re.compile(r"(?:[IVXLCDM]+|\d+(?:\.\d+)*|[A-Za-z])[.)]?")
_NUMBER = re.compile(r"[+-]?\(?\d[\d\s.,]*\)?\s*%?")
_DATE = re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b")
_STRUCTURAL = {"tm", "vnd", "vn\u0111", "thuy\u1ebft minh", "thuyet minh",
               "m\u00e3 s\u1ed1", "ma so", "stt", "s\u1ed1 tt", "so tt"}


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append(" ")


def _text(value):
    parser = _VisibleText()
    parser.feed(str(value or ""))
    parser.close()
    return " ".join("".join(parser.parts).split())


def _description(value):
    return (bool(value) and not _CODE.fullmatch(value) and not _NUMBER.fullmatch(value)
            and not _DATE.search(value) and value.casefold() not in _STRUCTURAL
            and any(char.isalpha() for char in value))


def _cell_id(cell):
    return cell.get("id", cell.get("cell_id"))


def patch_structure_rows(rows, tables):
    """Deep-copy candidate sets and edit only source-proven code-only labels.

    Diagnostics include unresolved rows. Candidate identity, coordinates and all
    evidence fields other than row_label and the first selector line are kept.
    """
    table_rows = tables.get("tables", []) if isinstance(tables, dict) else tables
    by_table, source_ids = {}, set()
    for table in table_rows:
        table_id = table["table_id"]
        if table_id in by_table:
            raise ValueError("duplicate canonical table_id")
        matrix = table.get("matrix_anchor", [])
        if not isinstance(matrix, list) or any(not isinstance(row, list) for row in matrix):
            raise ValueError("canonical source matrix is malformed")
        cells, occupied = {}, set()
        for cell in table["cells"]:
            source_id = _cell_id(cell)
            if not isinstance(source_id, str) or not source_id or source_id in source_ids:
                raise ValueError("canonical cell ID is missing or duplicated")
            source_ids.add(source_id)
            row, col = cell.get("row"), cell.get("col")
            if (type(row) is not int or type(col) is not int or row < 0 or col < 0
                    or row >= len(matrix) or col >= len(matrix[row])):
                raise ValueError("canonical source coordinates are outside the matrix")
            rowspan, colspan = cell.get("rowspan", 1), cell.get("colspan", 1)
            if (type(rowspan) is not int or type(colspan) is not int
                    or rowspan < 1 or colspan < 1):
                raise ValueError("canonical source spans must be positive integers")
            if row + rowspan > len(matrix) or any(
                    col + colspan > len(matrix[r]) for r in range(row, row + rowspan)):
                raise ValueError("canonical source span is outside the matrix")
            for occupied_row in range(row, row + rowspan):
                for occupied_col in range(col, col + colspan):
                    position = (occupied_row, occupied_col)
                    if position in occupied:
                        raise ValueError("canonical source cell spans overlap")
                    occupied.add(position)
            cells[row, col] = cell
        by_table[table_id] = (table, cells)

    result, edits = deepcopy(rows), []
    for record in result:
        for candidate in record.get("candidates", []):
            if candidate.get("candidate_type") != "table_cell":
                continue
            table_id, row, col = (candidate.get(key) for key in ("table_id", "row", "col"))
            if table_id not in by_table or type(row) is not int or type(col) is not int:
                raise ValueError("candidate has no canonical source coordinates")
            table, cells = by_table[table_id]
            cell = cells.get((row, col))
            if cell is None or _cell_id(cell) != candidate.get("candidate_id"):
                raise ValueError("candidate_id disagrees with canonical source coordinates")
            old_label = candidate.get("row_label", "")
            if not isinstance(old_label, str) or not _CODE.fullmatch(old_label):
                continue
            old_selector = candidate.get("selector_text", "")
            edit = {"rule_version": RULE_VERSION, "candidate_id": candidate["candidate_id"],
                    "table_id": table_id, "row": row, "col": col,
                    "old_row_label": old_label, "new_row_label": old_label,
                    "old_selector_text": old_selector, "new_selector_text": old_selector,
                    "status": "SKIPPED"}
            matrix = table.get("matrix_anchor", [])
            if not 0 <= row < len(matrix) or not matrix[row]:
                raise ValueError("canonical source row is missing")
            source_row = matrix[row]
            code_cell = cells.get((row, 0))
            if code_cell is None or _text(source_row[0]) != old_label:
                edit["reason"] = "source_code_mismatch"
                edits.append(edit)
                continue
            if _text(code_cell.get("markdown")) != old_label:
                raise ValueError("canonical code cell disagrees with source row")
            descriptions = []
            for source_col in range(1, min(col, len(source_row))):
                label = _text(source_row[source_col])
                if not _description(label):
                    continue
                label_cell = cells.get((row, source_col))
                if label_cell is None or _text(label_cell.get("markdown")) != label:
                    raise ValueError("canonical description cell disagrees with source row")
                descriptions.append((source_col, label, label_cell))
            if len(descriptions) != 1:
                edit["reason"] = ("missing_source_description" if not descriptions
                                  else "ambiguous_source_descriptions")
                edits.append(edit)
                continue
            first_line, separator, remainder = old_selector.partition("\n")
            if first_line != _PREFIX + old_label:
                edit["reason"] = "selector_label_mismatch"
                edits.append(edit)
                continue
            description_col, label, label_cell = descriptions[0]
            new_selector = _PREFIX + label + separator + remainder
            candidate.update(row_label=label, selector_text=new_selector)
            edit.update(status="APPLIED", reason="unique_source_row_description",
                        new_row_label=label, new_selector_text=new_selector,
                        witness={"code_cell_id": _cell_id(code_cell),
                                 "code_exact_quote": code_cell["markdown"],
                                 "description_cell_id": _cell_id(label_cell),
                                 "description_exact_quote": label_cell["markdown"],
                                 "description_col": description_col})
            edits.append(edit)
    return result, edits
