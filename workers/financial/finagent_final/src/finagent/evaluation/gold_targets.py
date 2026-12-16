"""Exact Phase5 Gold-target schema adaptation, only used by post-lock evaluation."""
import re
from .raw import normalize_text

def normalize_numeric(text):
    """
    Chuẩn hóa numeric để match:

    349.658.628.491
    -> 349658628491

    -427.234.490.317
    -> -427234490317
    """
    if text is None:
        return None
    text = str(text).strip()
    if not text:
        return None
    if not re.search('\\d', text):
        return None
    negative = text.startswith('-') or (text.startswith('(') and text.endswith(')'))
    digits = re.sub('\\D', '', text)
    if not digits:
        return None
    if negative:
        return '-' + digits
    return digits

def clean_cell_value(value):
    if value is None:
        return ''
    return str(value).strip()

def find_gold_cell(table_id, row, col, cell_id=None, *, table_lookup, cell_lookup):
    """
    Ưu tiên cell_id.

    Nếu không có:
    fallback table_id + row + col.
    """
    if cell_id and cell_id in cell_lookup:
        item = cell_lookup[cell_id]
        return (item['cell'], item['table_id'])
    table = table_lookup.get(table_id)
    if table is None:
        return (None, None)
    for cell in table.get('cells') or []:
        if cell.get('row') == row and cell.get('col') == col:
            return (cell, table_id)
    return (None, table_id)

def get_row_label(table_id, row_index, table_lookup):
    """
    Lấy first non-empty value của row.

    Ví dụ:
    row 6 table-6
    -> Lợi nhuận sau thuế TNDN
    """
    table = table_lookup.get(table_id)
    if table is None:
        return None
    matrix = table.get('matrix_anchor') or []
    if not 0 <= row_index < len(matrix):
        return None
    row = matrix[row_index]
    for value in row:
        value = clean_cell_value(value)
        if value:
            return value
    return None

def build_evidence_target(evidence, *, table_lookup, cell_lookup):
    source_type = evidence.get('source_type')
    if source_type == 'table':
        table_id = evidence.get('table_id') or evidence.get('block_id')
        row = evidence.get('row')
        col = evidence.get('col')
        cell_id = evidence.get('cell_id')
        cell, resolved_table_id = find_gold_cell(table_id=table_id, row=row, col=col, cell_id=cell_id, table_lookup=table_lookup, cell_lookup=cell_lookup)
        if cell is None:
            raise ValueError(f'Không resolve được Gold cell: table={table_id}, row={row}, col={col}, cell_id={cell_id}')
        raw_value = (cell.get('markdown') or '').strip()
        row_label = get_row_label(resolved_table_id, row, table_lookup)
        return {'source_type': 'table', 'page': evidence.get('page'), 'table_id': resolved_table_id, 'row': row, 'col': col, 'cell_id': cell.get('id'), 'raw_value': raw_value, 'normalized_value': normalize_text(raw_value), 'numeric_value': normalize_numeric(raw_value), 'row_label': row_label, 'normalized_row_label': normalize_text(row_label) if row_label else None}
    elif source_type == 'text':
        quote = (evidence.get('quote') or '').strip()
        return {'source_type': 'text', 'page': evidence.get('page'), 'block_id': evidence.get('block_id'), 'quote': quote, 'normalized_quote': normalize_text(quote)}
    else:
        raise ValueError(f'Unknown evidence type: {source_type}')

def make_gold_targets(gold_rows, tables):
    table_lookup = {t["table_id"]:t for t in tables}
    cell_lookup = {c["id"]:{"table_id":t["table_id"],"cell":c} for t in tables for c in t.get("cells",[]) if c.get("id")}
    targets=[]
    for qa in gold_rows:
        evidence_targets=[build_evidence_target(e, table_lookup=table_lookup, cell_lookup=cell_lookup) for e in qa.get("evidence",[])]
        if not evidence_targets: raise ValueError("Gold has no evidence: " + str(qa.get("id")))
        targets.append({"qa_id":qa["id"],"category":qa.get("category"),"question":qa["question"],"answer_type":qa.get("answer_type"),"gold_answer":qa.get("gold_answer"),"evidence_targets":evidence_targets})
    return targets

