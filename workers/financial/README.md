# FinAgent trong Astro Fi

Đây là nguồn dựng bản demo R2. Mã nghiên cứu giữ nguyên tên module và nội dung từng byte. Mã Astro Fi điều phối và xác minh bản phát hành vẫn nằm trong [backend](../../backend/scripts/) và [scripts/financial-r2](../../scripts/financial-r2/).

## Mở thuật toán

| Công đoạn | Điểm bắt đầu |
|---|---|
| ETL, chọn PDF và chuẩn bị OCR | [Prefect](../../backend/scripts/prefect_financial_recurring.py), [LandingAI](../../backend/scripts/financial_source_preparation.py) |
| Đọc đầu ra OCR | [prepare_sources](finagent_v1_1/src/finagent_onboarding/prepare.py) |
| Dựng bảng và chia đoạn C1 | [reconstruct_upstream](finagent_final/src/finagent/chunking/__init__.py), [tables](finagent_final/src/finagent/chunking/tables.py), [C1](finagent_final/src/finagent/chunking/c1.py) |
| BGE-M3, FAISS, BM25, RRF | [hybrid](finagent_v1_1/src/finagent_v11/hybrid.py), [embedding](finagent_final/src/finagent/retrieval/embedding.py), [engine](finagent_final/src/finagent/retrieval/engine.py), [raw_loop](finagent_final/src/finagent/retrieval/raw_loop.py) |
| Tra ô và trích dẫn PDF | [ExactLookup](../../backend/app/integrations/financial_exact_lookup.py), [tác vụ Chat](../../backend/app/integrations/financial_query_tasks.py) |
| Khởi chạy worker | [runtime](../../infra/docker/financial/runtime.py), [revision](revision/revision_worker.py), [wrapper](../../backend/scripts/financial_catalog_worker.py) |

## Dựng và kiểm tra

Dùng [hướng dẫn cài đặt](../../docs/installation/AI_SETUP_GUIDE.md) từ thư mục gốc. Với PowerShell 7 và Docker Desktop, có thể kiểm tra riêng trước khi tạo dịch vụ.

```powershell
./scripts/financial-r2/Package-Demo.ps1 -Zip "$HOME/Downloads/AstroFi-Data-v2.zip" -DataDir "$HOME/AstroFi-Demo-Data"
./scripts/financial-r2/Package-Demo.ps1 -Action verify -DataDir "$HOME/AstroFi-Demo-Data"
```

Có thể thêm `-Python` kèm đường dẫn CPython 3.12 cho hai lệnh trên. Worker thật dùng CPython 3.11.14 riêng. Chạy `python -B workers/financial/test_package_demo.py` để kiểm tra nguồn mà không cần dữ liệu.

- [package_demo.py](package_demo.py) dùng danh sách file và SHA-256 trong [demo.lock.json](demo.lock.json). Bộ dựng chỉ đọc các tài nguyên đã liệt kê từ ZIP. Dữ liệu nặng và cache nằm ngoài Git.
- `build` lấy mã từ hai cây finagent, integration và các tệp phụ trợ. `release/bundle` dùng wrapper từ backend. `r2/integration` lưu năm tệp riêng của catalog cũ. Tệp nén phải khớp nguyên vẹn SHA-256 đã ghim trong [bootstrap](../../scripts/financial-r2/bootstrap.py).
- Giữ các script, notebook tham chiếu và test đi kèm vì manifest R2 ghim cả nội dung lưu trữ. Chúng không phải lệnh cài đặt. Không chạy trực tiếp build_bundle.py trong checkout. Tài liệu và đường dẫn lịch sử trong các bản xuất chỉ có giá trị tham khảo.
- Bản dữ liệu gốc mang mã 4684b96. Mã này không xác định commit ứng dụng. Lưu riêng git rev-parse HEAD và mã băm demo.lock.json mỗi lần triển khai.
- `demo.ps1` kiểm tra gói trước setup, start và check. Compose tùy chỉnh cần tự xác minh và gắn đúng ba thư mục build, release và worker. Không trỏ tới bản note4 cũ.
- Khi sửa mã đã ghim, bộ dựng sẽ dừng. Cần kiểm định bản phát hành mới và cập nhật các manifest tương ứng qua review. Không tự động thay hash, không dùng chung cache có quyền ghi giữa hai phiên bản.
- Để quay lui, dừng project thử rồi dùng lại checkout, cấu hình, image, dữ liệu và volume của project cũ đã xác minh. Không dùng down -v.
