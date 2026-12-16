"""Exact verified upstream section; namespace cục bộ không chia sẻ runtime state."""
SOURCE_LINEAGE = {'notebook': 'phase_1_2.ipynb', 'notebook_sha256': '18d28590612389c3200e047bf53b88f612290c98175f348067f720b1f517ea7f', 'cell_index': 2, 'cell_source_sha256': '0349130b8a9ecb6585554f8ebfd0fb198e5ed11e997a85f7a46fdfe4cee9ccfd', 'sha256': 'a29783221ef5f3787ee401d3b71a1d386cfc64f16736ad9f8a999b3317d7af80', 'source_bundle': 'phase9_9_reconstruction_audit/colab_runtime_regression/upstream_source_bundle.json', 'section': 'phase2', 'historical_ast_sha256': '39269bf7d84d8f1a9b589ea74c0ac7d13d72c67655797b3e9e3249ee77c8e090', 'historical_body_offset': 2, 'historical_body_nodes': 2, 'packaging': 'AST_EQUIVALENT_LEXICAL_NAMESPACE_PER_CALL'}

def reconstruct_tables(report_structure):
    structure = report_structure.get('structure', report_structure)
    reconstructed_tables = []

    def reconstruct_table(table_block, page_number=None):
        """
    Nhận một block type='table' của LandingAI.

    Trả về:
    - table_id
    - page
    - số rows / cols
    - matrix_expanded:
        rowspan / colspan được expand bằng cách lặp lại nội dung
    - matrix_anchor:
        chỉ giữ nội dung ở ô gốc, vùng span để None
    - cells:
        giữ nguyên thông tin cell để trace lại source
    """
        table_id = table_block.get('id')
        grounding = table_block.get('grounding') or {}
        if grounding.get('page') is not None:
            page_number = grounding['page']
        children = table_block.get('children') or []
        cells = [child for child in children if child.get('type') == 'table_cell']
        if not cells:
            return None
        max_row = 0
        max_col = 0
        for cell in cells:
            row = cell.get('row', 0)
            col = cell.get('col', 0)
            rowspan = cell.get('rowspan') or 1
            colspan = cell.get('colspan') or 1
            max_row = max(max_row, row + rowspan)
            max_col = max(max_col, col + colspan)
        n_rows = max_row
        n_cols = max_col
        matrix_expanded = [[None for _ in range(n_cols)] for _ in range(n_rows)]
        matrix_anchor = [[None for _ in range(n_cols)] for _ in range(n_rows)]
        normalized_cells = []
        for cell in cells:
            row = cell.get('row', 0)
            col = cell.get('col', 0)
            rowspan = cell.get('rowspan') or 1
            colspan = cell.get('colspan') or 1
            text = cell.get('markdown')
            if text is None:
                text = ''
            text = text.strip()
            matrix_anchor[row][col] = text
            for r in range(row, row + rowspan):
                for c in range(col, col + colspan):
                    matrix_expanded[r][c] = text
            normalized_cells.append({'id': cell.get('id'), 'row': row, 'col': col, 'rowspan': rowspan, 'colspan': colspan, 'markdown': text, 'grounding': cell.get('grounding')})
        return {'table_id': table_id, 'page': page_number, 'rows': n_rows, 'cols': n_cols, 'grounding': table_block.get('grounding'), 'markdown': table_block.get('markdown'), 'matrix_anchor': matrix_anchor, 'matrix_expanded': matrix_expanded, 'cells': normalized_cells}

    def walk_node(node, current_page=None):
        """
    Recursive walk để không phụ thuộc cứng vào độ sâu structure.
    """
        node_type = node.get('type')
        if node_type == 'page':
            grounding = node.get('grounding') or {}
            current_page = node.get('page') or grounding.get('page') or current_page
        if node_type == 'table':
            table = reconstruct_table(table_block=node, page_number=current_page)
            if table is not None:
                reconstructed_tables.append(table)
        for child in node.get('children') or []:
            walk_node(child, current_page=current_page)
    walk_node(structure)
    return {'total_tables': len(reconstructed_tables), 'tables': reconstructed_tables}

