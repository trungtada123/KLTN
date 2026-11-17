# Nghiệm thu phần 1 và 2 — an toàn backtest và ETL thị trường

Đã hiện thực và kiểm tra trên worktree nhánh `phien-ban-moi` ngày 14/11/2026.

## Thay đổi đã hoàn tất

1. Bỏ ghép lịch theo thứ tự: chỉ giao timestamp thật; không có phiên chung trả 422.
2. Backtest live/database bắt buộc chọn snapshot; chặn fixture, kể cả yêu cầu
   fixture rõ ràng. UI hiển thị nguồn, snapshot, số phiên chung và giới hạn hồi cứu.
3. Chặn giá NaN/Infinity và volume không phải số nguyên không âm; không tự điền
   volume 0 khi nguồn thiếu trường. Loại dòng sai/mâu thuẫn/tương lai/ngoài phạm vi.
4. Bổ sung migration `0017_market_etl_runs` và receipt bền vững cho từng attempt
   collector lịch sử, kể cả lỗi xác thực của lượt đầu và lượt refresh định kỳ.
5. Ghi requested bounds, thời điểm, nguồn, số nhận/hợp lệ/loại/trùng/ghi mới,
   kết quả từng mã, mã lý do đã làm sạch, revision và snapshot.
6. Partial vẫn staged, không xuất snapshot complete; replay mới không sửa snapshot cũ.
7. API danh sách snapshot/lịch sử và biểu đồ chọn cùng snapshot/hash với backtest.
   Tập mã là những mã thực có bar trong snapshot, không lấy cả security master.
8. Không dùng nhầm snapshot phạm vi SQL nội bộ làm lịch sử ETL/backtest; không
   phụ thuộc universe fixture khi đọc snapshot SSI đã được pin.
9. Giữ ngày phiên Việt Nam trong biểu đồ/API/backtest, không hiển thị lệch sang
   ngày trước do timestamp UTC 17:00.

## Bằng chứng kiểm thử

| Gate | Kết quả | Artifact trên máy |
|---|---|---|
| Backend toàn bộ | **2439 pass, 13 skip, 0 fail** | `artifacts/qa/etl-release-final/backend.xml` |
| Frontend | **96 pass, 13 file** | `artifacts/qa/etl-release-final/frontend.log` |
| TypeScript + production build | Đạt, còn cảnh báo bundle lớn | `artifacts/qa/etl-release-final/build.log` |
| PostgreSQL schema test độc lập | **11 pass, 0 skip/fail/error** | `artifacts/qa/market-etl-postgres/tests.xml` |
| Chrome desktop/mobile | **14 kiểm tra đạt, 0 lỗi** | `artifacts/qa/market-etl-browser/report.json` |
| ETL SSI thật chạy lặp | ready, 5 mã, 1365 bar; lần sau 0 bar/feature mới | `artifacts/qa/market-etl-postgres/real-runs.json` |
| Lệnh Run.ps1 dành cho vận hành | ready, receipt complete | `artifacts/qa/market-etl-command/result.json` |

Snapshot pilot đang dùng:
`market-ssi-v3-788b858f1e1b9c6e277b0a83`.
Mỗi mã có **273 phiên**, từ **10/10/2025 đến 13/11/2026**, trong cửa sổ yêu cầu
400 ngày lịch. Thứ Bảy 14/11 không được tạo thêm phiên giả.
Chạy lại dữ liệu này giữ nguyên ID, không nhân bản bar/chỉ báo; vẫn tạo receipt mới.

Các test PostgreSQL chạy trong schema `qa_etl_*` riêng rồi dọn đúng schema đó:
repeat/idempotency; thiếu FPT; Infinity; mất toàn bộ mã; lỗi xác thực; lỗi xác
thực refresh định kỳ; giữ snapshot cũ sau revision mới và API/chart/backtest
cùng scope; thiếu volume; malformed row; duplicate mâu thuẫn; ngày tương lai.
Đây là injection có kiểm soát trên PostgreSQL, không giả rằng SSI thật đã hỏng.

Chrome kiểm đường dẫn history của đúng snapshot và hash, backtest cùng scope,
5 mã và ngày Việt Nam, nhãn hồi cứu, từ chối fixture/default trong live và không
tràn ngang ở viewport 390px cho cả market/backtest. Screenshot cùng thư mục artifact.

## Giới hạn giữ rõ

- 13 skip thuộc tài nguyên/thư viện R2 riêng như ở audit trước; không coi là pass.
- Receipt complete xác nhận phạm vi mã và hợp đồng nguồn/phân trang, không tự
  chứng minh đủ mọi phiên lịch sử của sở giao dịch.
- `available_at` là thời điểm quan sát được; chưa có lịch sử công bố/correction
  SSI để chứng minh historical PIT đầy đủ. Backtest ghi rõ mô phỏng hồi cứu.
- Chưa thực hiện bước 3 (báo cáo so sánh thực nghiệm), sửa Gemini/date clarification,
  tự động hóa lịch thu thập của máy hay mở rộng số mã/corpus.
- Các thay đổi local có sẵn được giữ; chưa commit/deploy public.

Ứng dụng vẫn chạy local với R2 bật. Cách vận hành và lệnh chạy lại:
[runbook thị trường](../runbooks/market-etl.md).
