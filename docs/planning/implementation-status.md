# Tiến độ hiện thực FinAgent

Cập nhật: 2026-09-05

## Milestone hiện tại

Repository đã hoàn thành nền tảng đầu tiên để ingest báo cáo tài chính từ SSC. Đây là ranh giới giữa P0a và P0b: PDF raw đã xác minh có thể đi vào FinAgent, nhưng lưu PostgreSQL, parse PDF có nghiệm thu, trích xuất bảng có cấu trúc và retrieval chưa được triển khai.

## Đã hoàn thành

| Hạng mục | Trạng thái | Bằng chứng |
|---|---|---|
| SSC HTTP adapter | Hoàn thành | `backend/app/contexts/ingestion/infrastructure/ssc/` chứa session adapter đã được chuyển vào project và benchmark. |
| Kiểm tra tính toàn vẹn PDF | Hoàn thành | Giữ các kiểm tra HTTP status, MIME, PDF header, EOF marker, byte length và SHA-256. |
| Lưu raw bất biến | Hoàn thành cho P0a | `FilesystemRawArtifactStore` lưu PDF theo content-addressed key `raw/financial/ssc/<sha256>.pdf`. |
| Import SSC manifest | Hoàn thành | Kiểm tra path trong workspace, định dạng PDF, kích thước và checksum trước khi lưu. |
| Ranh giới Financial | Hoàn thành | Artifact đã xác minh được map sang `SourceDocument` và `FinancialReport`, không đi thẳng vào evidence, snapshot hay backtest. |
| Khung parser PDF baseline | Đã tạo khung, chưa nghiệm thu | `PyMuPDFReportParser` đã có mã khung để lấy text theo từng trang, nhưng chưa được kiểm thử trên PDF thật và chưa trích xuất bảng có cấu trúc. |
| Regression test offline | Đã đạt | `pytest`: 5 test pass; `ruff`: pass ngày 2026-09-05. |

## Chưa hiện thực

| Hạng mục | Cổng dự kiến | Lý do |
|---|---|---|
| API/worker chạy SSC collection | P0b | Adapter đã có, nhưng orchestration cần ghi `ingestion_runs` và xử lý đúng `complete`/`partial`/`failed`. |
| PostgreSQL và Alembic persistence | P0b | Chưa có metadata database hoặc migration đầu tiên được review. |
| MinIO object store | P0b | P0a dùng filesystem port; MinIO sẽ thay implementation này trong profile `full`. |
| Financial tables, rows, columns, cells | P0b | Parser PyMuPDF hiện chỉ là baseline page text. |
| Qdrant, embeddings và retrieval | P1 | Cần parser output và evaluation data đã freeze. |
| Publish dataset snapshot | P0b | Cần data-quality gate và reference bất biến tới database/object store. |
| Dùng BCTC cho backtest | Chưa đủ policy | Artifact SSC chưa có `available_at` được xác minh, nên chưa thể làm input PIT chính. |

## Luồng dữ liệu hiện tại

```text
SSC adapter hoặc SSC manifest
-> kiểm tra PDF và SHA-256
-> filesystem artifact store theo content-addressed key
-> RawArtifact
-> SourceDocument và FinancialReport
-> (P0b kế tiếp) PyMuPDF parse text theo trang
```

Các liên kết sau cố ý chưa có trước P0b: financial facts, evidence spans, dataset snapshots, vector indexes và backtest inputs.

## Quy tắc vận hành SSC

- Giữ concurrency bằng một.
- Không lưu cookies, ViewState, ADF window IDs hoặc row keys.
- Dùng `require_complete=True` khi tuyên bố collection đầy đủ.
- `partial` vẫn là partial: PDF thành công có thể dùng cho nghiên cứu, nhưng không được publish complete snapshot.
- `failed` phải dừng việc enqueue parser phía sau.
- Không suy diễn `available_at` từ fiscal period hoặc `published_at`.

## Nhật ký kiểm thử

| Kiểm tra | Kết quả | Ngày |
|---|---|---|
| Unit tests | 5 passed | 2026-09-05 |
| Ruff | Passed | 2026-09-05 |
| SSC live benchmark trong research bundle | Conditional go: 47/49 PDF được xác minh; 2 attachment HPG rỗng tại nguồn | 2026-08-29 |
| Live smoke test từ repository này | Passed: discovery 15 bản ghi FPT ở trang đầu giới hạn và tải 1 PDF hợp lệ, 4,196,933 bytes | 2026-09-05 |

Smoke test ngày 2026-09-05 dùng `max_pages=1` và chỉ tải một báo cáo. PDF và manifest runtime đã được xóa, không được commit thành fixture hoặc published snapshot.

## Thứ tự triển khai tiếp theo

1. Thêm `ingestion_runs`, events và worker ghi đúng `complete`, `partial`, `failed`.
2. Thêm migration Alembic đầu tiên cho `source_documents` và `financial_reports`.
3. Lưu parse PyMuPDF theo kiểu append-only và thêm test page/unit/parser với fixture nhỏ có license.
4. Thêm MinIO trong profile `full`, sau đó tạo dataset manifest và snapshot bất biến.
