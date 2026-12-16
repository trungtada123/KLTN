# Upstream Exact Reconstruction

Boundary mặc định là `report_structure.json` đã lưu. Không gọi LandingAI để làm mới DEV hoặc ACB. API adapter riêng tại `io/parser.py` chỉ hoạt động khi được gọi tường minh và có secret trong environment; chưa có API call trong regression này.

## Lineage

- `tables.py`: Phase 2, `phase_1_2.ipynb`, cell index 2, exact `reconstruct_table` và `walk_node`.
- `c1.py`: Phase 4, `phase_4_c0_c3.ipynb`, cell index 1, constants và 5 functions tạo C1 element-aware.
- `c3.py`: Phase 4, cùng notebook, cell index 3; constants, header logic và deterministic row/text producers. `HEADER_ROW_OVERRIDES={}` được giữ nguyên; C3 chỉ hỗ trợ contextual infrastructure, không thay thế raw C1 retrieval.
- `provenance/registry.py`: Phase 8.2, `phase_8.ipynb`, cell index 2, canonical registry functions/loops/assertions.
- `provenance/c1.py`: Phase 8.3, cell index 3, source ownership, grounding fallback và provenance functions/loops.
- `provenance/manifest.py`: Phase 8.2, exact coverage functions, counts và document manifest expression. PDF/file paths là runtime metadata; document identity vẫn dùng SHA-256 PDF bytes.

Nguồn 5 inference-supporting sections là `phase9_9_reconstruction_audit/colab_runtime_regression/upstream_source_bundle.json`, đã đối chiếu notebook hash, cell hash và mọi fragment. Mỗi module pin `SOURCE_LINEAGE`: location, historical section hash, AST hash và phạm vi AST trong public wrapper.

Các historical functions/loops được chuyển vào lexical namespace riêng cho từng lần gọi. Chỉ formatting thay đổi bằng AST round-trip; test yêu cầu AST nguyên vẹn. Không execute nguyên notebook, không dùng mutable global state giữa các document, không đọc expected artifact để tạo prediction.

## Regression

`tests/test_upstream.py` tạo toàn bộ output DEV trước khi mở expected upstream artifacts. Sau đó so full payload, ID, order và content của 51 tables, 137 C1 chunks, C3 contextual rows, 256 blocks, 3500 cells, 3756 registry records và 137 provenance records. Full document manifest cũng khớp historical metadata sau khi tách relocation paths. Tests không đọc ACB Gold.

`reconstruct_upstream(report_structure, pdf_sha256, tokenizer=None)` trả schema tương thích verified 9.9C gate: `tables`, `c1_rows`, `c3_rows`, `blocks`, `table_cells`, `source_registry`, `provenance`, `source_document_id`, `report_structure`, `manifest`. `manifest` ở composition là identity-only như gate; `build_document_manifest(...)` tạo full metadata khi caller cần persist.

`tokenizer=None` chọn exact `cl100k_base`; caller phải cấu hình `.runtime_cache` trước lần load tokenizer. Tokenizer injection chỉ phục vụ deterministic tests và dùng cùng tokenizer frozen trong execution thật.
