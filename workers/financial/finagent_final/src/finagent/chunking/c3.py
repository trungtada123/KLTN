"""Exact verified upstream section; namespace cục bộ không chia sẻ runtime state."""
import html
import re
SOURCE_LINEAGE = {'notebook': 'phase_4_c0_c3.ipynb', 'notebook_sha256': '2ebedac787a6ad878c0b6763a115cb81e9b46bde3a4842de7ad16d416f1bb11e', 'cell_index': 3, 'cell_source_sha256': '1e9cf3cca032012ae1b3b0b78cd7f6102e0175c585c799fd7a3f5082feb5a368', 'sha256': '6edabe91b2f5f61a68c389c15a04f4fe0e3b1055b810df89422b7fd302d02451', 'source_bundle': 'phase9_9_reconstruction_audit/colab_runtime_regression/upstream_source_bundle.json', 'section': 'c3', 'historical_ast_sha256': '185afb23094bf343791cf91e66b7a11c92c2623dd48e137667c62faaeb2bf660', 'historical_body_offset': 4, 'historical_body_nodes': 21, 'packaging': 'AST_EQUIVALENT_LEXICAL_NAMESPACE_PER_CALL'}

def chunk_c3(report_structure, tables, tokenizer=None):
    if tokenizer is None:
        import tiktoken
        tokenizer = tiktoken.get_encoding('cl100k_base')
    structure = report_structure.get('structure', report_structure)
    table_rows = tables.get('tables', []) if isinstance(tables, dict) else tables
    table_lookup = {table['table_id']: table for table in table_rows}
    CHUNK_SIZE = 512
    OVERLAP_RATIO = 0.25
    OVERLAP_TOKENS = int(CHUNK_SIZE * OVERLAP_RATIO)

    def count_tokens(text: str) -> int:
        return len(tokenizer.encode(text))

    def clean_text(value):
        """
    Clean markdown/html nhẹ để retrieval dễ đọc.

    KHÔNG thay đổi ý nghĩa dữ liệu.
    """
        if value is None:
            return ''
        text = str(value)
        text = re.sub('<br\\s*/?>', ' ', text, flags=re.IGNORECASE)
        text = re.sub('<[^>]+>', '', text)
        text = html.unescape(text)
        text = re.sub('\\s+', ' ', text)
        return text.strip()

    def looks_like_financial_value(value):
        """
    Dùng để hỗ trợ phát hiện data row.

    Ví dụ:
      349.658.628.491
      -427.234.490.317
      35,57
      100
      (123.456)

    Date kiểu 30/09/2025 sẽ KHÔNG được xem là
    financial numeric value.
    """
        text = clean_text(value)
        if not text:
            return False
        if '/' in text:
            return False
        if text in {'-', '–', '—'}:
            return False
        normalized = text.replace(' ', '')
        return bool(re.fullmatch('\\(?[-+]?\\d[\\d.,]*\\)?%?', normalized))
    HEADER_KEYWORDS = ['chỉ tiêu', 'mã số', 'thuyết minh', 'tm', 'năm nay', 'năm trước', 'quý này', 'quý trước', 'kỳ này', 'kỳ trước', 'lũy kế', 'đơn vị tính', 'tại ngày', 'số cuối kỳ', 'số đầu kỳ', '30/09/2025', '01/01/2025']

    def looks_headerish(text):
        text = clean_text(text).lower()
        return any((keyword in text for keyword in HEADER_KEYWORDS))

    def detect_header_rows(table):
        """
    Xác định các header row đầu bảng.

    Đây là deterministic structural heuristic.

    Logic:
    - đi từ row đầu xuống
    - các row đầu chưa giống data row -> header
    - gặp row có:
          label ở cột đầu
          + ít nhất 1 numeric value
      thì coi đó là data row đầu tiên

    Ví dụ table-6:
        row0 -> header
        row1 -> header
        row2 -> data

    => header_rows = [0, 1]
    """
        anchor = table.get('matrix_anchor') or []
        header_rows = []
        for row_index, row in enumerate(anchor):
            cleaned = [clean_text(value) for value in row]
            if not any(cleaned):
                header_rows.append(row_index)
                continue
            first_col = cleaned[0] if cleaned else ''
            numeric_count = sum((1 for value in cleaned[1:] if looks_like_financial_value(value)))
            whole_row_text = ' '.join((value for value in cleaned if value))
            is_headerish = looks_headerish(whole_row_text)
            is_data_row = bool(first_col) and numeric_count >= 1 and (not is_headerish)
            if is_data_row:
                break
            header_rows.append(row_index)
        return header_rows
    HEADER_ROW_OVERRIDES = {}

    def get_header_rows(table):
        table_id = table.get('table_id')
        if table_id in HEADER_ROW_OVERRIDES:
            return HEADER_ROW_OVERRIDES[table_id]
        return detect_header_rows(table)

    def build_header_path(table, header_rows, col_index):
        """
    matrix_expanded dùng để lấy hierarchical header.

    Ví dụ:

       row0 col3 = Quý này
       row1 col3 = Năm nay

    => Quý này > Năm nay
    """
        expanded = table.get('matrix_expanded') or []
        headers = []
        for row_index in header_rows:
            if row_index >= len(expanded):
                continue
            row = expanded[row_index]
            if col_index >= len(row):
                continue
            value = clean_text(row[col_index])
            if not value:
                continue
            if headers and headers[-1] == value:
                continue
            headers.append(value)
        return ' > '.join(headers)

    def get_row_cells(table, row_index):
        cells = table.get('cells') or []
        row_cells = [cell for cell in cells if cell.get('row') == row_index]
        row_cells.sort(key=lambda cell: cell.get('col') if cell.get('col') is not None else -1)
        return row_cells

    def build_raw_row_content(row_values):
        values = [clean_text(value) for value in row_values]
        while values and (not values[-1]):
            values.pop()
        if not values:
            return ''
        return ' | '.join(values)

    def build_contextual_row_content(table, row_index, header_rows):
        """
    CORE C3.

    Anchor matrix:
        lấy row data thực tế.

    Expanded matrix:
        lấy header của từng column.

    Example:
        Lợi nhuận sau thuế TNDN

        Mã số: 60
        Quý này > Năm nay: ...
        Quý này > Năm trước: ...
        Lũy kế > Năm nay: ...
        Lũy kế > Năm trước: ...
    """
        anchor = table.get('matrix_anchor') or []
        if row_index >= len(anchor):
            return ''
        row = anchor[row_index]
        cleaned = [clean_text(value) for value in row]
        if not any(cleaned):
            return ''
        if row_index in header_rows:
            return build_raw_row_content(row)
        label_col = None
        for col_index, value in enumerate(cleaned):
            if value:
                label_col = col_index
                break
        if label_col is None:
            return ''
        label = cleaned[label_col]
        lines = [label]
        for col_index, value in enumerate(cleaned):
            if col_index == label_col:
                continue
            if not value:
                continue
            header_path = build_header_path(table=table, header_rows=header_rows, col_index=col_index)
            if header_path:
                line = f'{header_path}: {value}'
            else:
                line = value
            lines.append(line)
        return '\n'.join(lines)

    def make_table_row_chunks(table, fallback_page=None):
        table_id = table.get('table_id')
        page_number = table.get('page') or fallback_page
        anchor = table.get('matrix_anchor') or []
        header_rows = get_header_rows(table)
        row_chunks = []
        for row_index, row in enumerate(anchor):
            content = build_contextual_row_content(table=table, row_index=row_index, header_rows=header_rows)
            if not content:
                continue
            row_cells = get_row_cells(table, row_index)
            cell_ids = [cell.get('id') for cell in row_cells if cell.get('id')]
            cell_refs = []
            for cell in row_cells:
                cell_refs.append({'cell_id': cell.get('id'), 'row': cell.get('row'), 'col': cell.get('col'), 'rowspan': cell.get('rowspan') or 1, 'colspan': cell.get('colspan') or 1, 'grounding': cell.get('grounding')})
            chunk = {'chunk_id': f'c3_{table_id}_row_{row_index:03d}', 'strategy': 'c3_row_header', 'source_type': 'table_row', 'page': page_number, 'block_id': table_id, 'table_id': table_id, 'row': row_index, 'detected_header_rows': header_rows, 'is_header_row': row_index in header_rows, 'cell_ids': cell_ids, 'cell_refs': cell_refs, 'token_count': count_tokens(content), 'content': content}
            row_chunks.append(chunk)
        return row_chunks

    def split_large_text_block(text: str, chunk_size: int=CHUNK_SIZE, overlap_tokens: int=OVERLAP_TOKENS):
        text = text.strip()
        if not text:
            return []
        if count_tokens(text) <= chunk_size:
            return [text]
        parts = []
        text_length = len(text)
        start = 0
        while start < text_length:
            while start < text_length and text[start].isspace():
                start += 1
            if start >= text_length:
                break
            remaining = text[start:].strip()
            if count_tokens(remaining) <= chunk_size:
                if remaining:
                    parts.append(remaining)
                break
            low = start + 1
            high = text_length
            best_end = start + 1
            while low <= high:
                mid = (low + high) // 2
                candidate = text[start:mid].strip()
                candidate_tokens = count_tokens(candidate)
                if candidate_tokens <= chunk_size:
                    best_end = mid
                    low = mid + 1
                else:
                    high = mid - 1
            part = text[start:best_end].strip()
            if not part:
                raise RuntimeError('Không thể split oversized text.')
            assert count_tokens(part) <= chunk_size
            parts.append(part)
            overlap_low = start + 1
            overlap_high = best_end
            next_start = best_end
            while overlap_low <= overlap_high:
                mid = (overlap_low + overlap_high) // 2
                overlap_text = text[mid:best_end].strip()
                overlap_count = count_tokens(overlap_text)
                if overlap_count <= overlap_tokens:
                    next_start = mid
                    overlap_high = mid - 1
                else:
                    overlap_low = mid + 1
            if next_start <= start:
                next_start = best_end
            if next_start >= best_end:
                next_start = best_end
            if next_start <= start:
                raise RuntimeError('Non-progress while splitting.')
            start = next_start
        for part in parts:
            assert count_tokens(part) <= chunk_size
        return parts

    def make_text_chunk(page_number, chunk_number, texts, block_ids, groundings):
        content = '\n\n'.join((text.strip() for text in texts if text.strip()))
        token_count = count_tokens(content)
        assert token_count <= CHUNK_SIZE
        return {'chunk_id': f'c3_p{page_number:03d}_text_{chunk_number:03d}', 'strategy': 'c3_row_header', 'source_type': 'text', 'page': page_number, 'source_block_ids': block_ids, 'source_groundings': groundings, 'split_from_large_block': False, 'split_part': None, 'token_count': token_count, 'content': content}
    missing_table_ids = []

    def process_page(page_node):
        page_number = page_node.get('page') or (page_node.get('grounding') or {}).get('page')
        children = page_node.get('children') or []
        page_chunks = []
        text_buffer = []
        block_id_buffer = []
        grounding_buffer = []
        text_chunk_number = 1

        def flush_text_buffer():
            nonlocal text_buffer
            nonlocal block_id_buffer
            nonlocal grounding_buffer
            nonlocal text_chunk_number
            if not text_buffer:
                return
            chunk = make_text_chunk(page_number=page_number, chunk_number=text_chunk_number, texts=text_buffer, block_ids=block_id_buffer, groundings=grounding_buffer)
            if chunk['content']:
                page_chunks.append(chunk)
                text_chunk_number += 1
            text_buffer = []
            block_id_buffer = []
            grounding_buffer = []
        for block in children:
            block_type = block.get('type')
            if block_type == 'text':
                text = (block.get('markdown') or '').strip()
                if not text:
                    continue
                block_id = block.get('id')
                grounding = block.get('grounding')
                block_tokens = count_tokens(text)
                if block_tokens > CHUNK_SIZE:
                    flush_text_buffer()
                    parts = split_large_text_block(text)
                    for part_index, part in enumerate(parts, start=1):
                        token_count = count_tokens(part)
                        assert token_count <= CHUNK_SIZE
                        page_chunks.append({'chunk_id': f'c3_p{page_number:03d}_text_{text_chunk_number:03d}', 'strategy': 'c3_row_header', 'source_type': 'text', 'page': page_number, 'source_block_ids': [block_id], 'source_groundings': [grounding], 'split_from_large_block': True, 'split_part': part_index, 'token_count': token_count, 'content': part})
                        text_chunk_number += 1
                    continue
                candidate_texts = text_buffer + [text]
                candidate = '\n\n'.join(candidate_texts)
                if count_tokens(candidate) <= CHUNK_SIZE:
                    text_buffer.append(text)
                    block_id_buffer.append(block_id)
                    grounding_buffer.append(grounding)
                else:
                    flush_text_buffer()
                    text_buffer.append(text)
                    block_id_buffer.append(block_id)
                    grounding_buffer.append(grounding)
            elif block_type == 'table':
                flush_text_buffer()
                table_id = block.get('id')
                table = table_lookup.get(table_id)
                if table is None:
                    missing_table_ids.append(table_id)
                    continue
                page_chunks.extend(make_table_row_chunks(table=table, fallback_page=page_number))
            else:
                flush_text_buffer()
        flush_text_buffer()
        return page_chunks
    missing_table_ids = sorted(set((table_id for table_id in missing_table_ids if table_id is not None)))
    pages = [node for node in structure.get('children') or [] if node.get('type') == 'page']
    rows = []
    for page in pages:
        rows.extend(process_page(page))
    return rows

