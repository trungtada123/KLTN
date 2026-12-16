"""Exact verified upstream section; namespace cục bộ không chia sẻ runtime state."""
SOURCE_LINEAGE = {'notebook': 'phase_4_c0_c3.ipynb', 'notebook_sha256': '2ebedac787a6ad878c0b6763a115cb81e9b46bde3a4842de7ad16d416f1bb11e', 'cell_index': 1, 'cell_source_sha256': '99d0fb7621b403d3739daa37d8047a778d6a64590ac0e94e9cc76d5c197db54e', 'sha256': 'c13b188154d3dc257c323c173dcbb642b3b0dc853144350a716059ddcd530df7', 'source_bundle': 'phase9_9_reconstruction_audit/colab_runtime_regression/upstream_source_bundle.json', 'section': 'c1', 'historical_ast_sha256': '197855d0631e072ecd123a0d4b15d7f379bce169e0b2e601118d543f4ca1101c', 'historical_body_offset': 2, 'historical_body_nodes': 8, 'packaging': 'AST_EQUIVALENT_LEXICAL_NAMESPACE_PER_CALL'}

def chunk_c1(report_structure, tokenizer=None):
    if tokenizer is None:
        import tiktoken
        tokenizer = tiktoken.get_encoding('cl100k_base')
    structure = report_structure.get('structure', report_structure)
    CHUNK_SIZE = 512
    OVERLAP_RATIO = 0.25
    OVERLAP_TOKENS = int(CHUNK_SIZE * OVERLAP_RATIO)

    def count_tokens(text: str) -> int:
        """
    Đếm token thực tế sau khi text đã được tạo.
    """
        return len(tokenizer.encode(text))

    def split_large_text_block(text: str, chunk_size: int=CHUNK_SIZE, overlap_tokens: int=OVERLAP_TOKENS):
        """
    Split một LandingAI text block lớn hơn chunk_size.

    Khác code cũ:
    ----------------
    KHÔNG:
        encode()
        → cắt raw token
        → decode()

    vì với Unicode / tiếng Việt có thể xảy ra:
        512 raw tokens
        → decode
        → encode lại
        → 513 tokens

    Cách mới:
    ----------
    - cắt theo Python character boundary
    - dùng tokenizer để tìm đoạn dài nhất <= chunk_size
    - overlap khoảng overlap_tokens
    - đảm bảo mọi output <= chunk_size
    - không làm mất dữ liệu
    """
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
            remaining = text[start:]
            if count_tokens(remaining.strip()) <= chunk_size:
                final_part = remaining.strip()
                if final_part:
                    parts.append(final_part)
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
                raise RuntimeError('Không thể tạo oversized text chunk.')
            part_token_count = count_tokens(part)
            assert part_token_count <= chunk_size, f'Split error: {part_token_count} > {chunk_size}'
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
                raise RuntimeError('Detected non-progress while splitting text.')
            start = next_start
        for i, part in enumerate(parts, start=1):
            n_tokens = count_tokens(part)
            assert n_tokens <= chunk_size, f'Part {i} = {n_tokens} tokens, vượt {chunk_size}'
        return parts

    def make_text_chunk(page_number, chunk_number, texts, block_ids, groundings):
        """
    Ghép nhiều LandingAI text block liên tiếp.
    """
        content = '\n\n'.join((text.strip() for text in texts if text.strip()))
        token_count = count_tokens(content)
        assert token_count <= CHUNK_SIZE, f'Buffered text chunk page={page_number} tokens={token_count}'
        return {'chunk_id': f'c1_p{page_number:03d}_text_{chunk_number:03d}', 'strategy': 'c1_element', 'source_type': 'text', 'page': page_number, 'source_block_ids': block_ids, 'source_groundings': groundings, 'split_from_large_block': False, 'split_part': None, 'token_count': token_count, 'content': content}

    def make_table_chunk(page_number, table_block):
        """
    C1:
        whole table = 1 chunk

    Table được phép >512 tokens.
    """
        table_id = table_block.get('id')
        content = (table_block.get('markdown') or '').strip()
        return {'chunk_id': f'c1_{table_id}' if table_id else f'c1_p{page_number:03d}_table', 'strategy': 'c1_element', 'source_type': 'table', 'page': page_number, 'block_id': table_id, 'grounding': table_block.get('grounding'), 'token_count': count_tokens(content), 'content': content}

    def process_page(page_node):
        """
    Duyệt page.children đúng reading order.

    TEXT:
        merge consecutive blocks <=512

    LARGE TEXT:
        split Unicode-safe

    TABLE:
        whole table

    OTHER:
        không index
        nhưng flush text buffer
    """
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
                    parts = split_large_text_block(text=text, chunk_size=CHUNK_SIZE, overlap_tokens=OVERLAP_TOKENS)
                    for part_index, part in enumerate(parts, start=1):
                        part_token_count = count_tokens(part)
                        assert part_token_count <= CHUNK_SIZE, f'Large block split lỗi: {block_id} part={part_index} tokens={part_token_count}'
                        chunk = {'chunk_id': f'c1_p{page_number:03d}_text_{text_chunk_number:03d}', 'strategy': 'c1_element', 'source_type': 'text', 'page': page_number, 'source_block_ids': [block_id], 'source_groundings': [grounding], 'split_from_large_block': True, 'split_part': part_index, 'token_count': part_token_count, 'content': part}
                        page_chunks.append(chunk)
                        text_chunk_number += 1
                    continue
                candidate_texts = text_buffer + [text]
                candidate_content = '\n\n'.join(candidate_texts)
                candidate_tokens = count_tokens(candidate_content)
                if candidate_tokens <= CHUNK_SIZE:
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
                table_chunk = make_table_chunk(page_number=page_number, table_block=block)
                if table_chunk['content']:
                    page_chunks.append(table_chunk)
            else:
                flush_text_buffer()
        flush_text_buffer()
        return page_chunks
    pages = [node for node in structure.get('children') or [] if node.get('type') == 'page']
    rows = []
    for page in pages:
        rows.extend(process_page(page))
    return rows

