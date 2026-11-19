# Kiểm tra ETL từ source sạch — 16/11/2026

Trạng thái: đang kiểm tra, chưa xác nhận hoàn tất toàn bộ mục tiêu.
Phạm vi: cổ phiếu được SSI xác nhận Stock trên HOSE/HNX/UPCOM.

## Bằng chứng chạy thật

Thư mục bằng chứng: `artifacts/qa/market-e2e-20261116/` (local, không commit dữ liệu nguồn).

| Ca kiểm tra | Kết quả | Bằng chứng |
|---|---|---|
| Source không có .env, venv, node_modules, machine.json hoặc DB | Setup tạo môi trường và DB riêng; Start migrate đến 0020 | staging.json; cấu hình checkout sạch |
| Start khi cổng của checkout khác đang dùng | Từ chối, giữ nguyên tiến trình checkout cũ | occupied-ports.json |
| Setup chạy lại sau khi đã nạp | Exit 0, giữ nguyên .env đang có | setup-repeat.json; setup-repeat.log |
| Chạy thiếu khóa SSI | waiting_configuration, không dùng fixture thay nguồn | missing-credentials.json |
| Nạp SSI vào DB rỗng | 1517 mã: 1462 ready, 55 no_data, 0 retry/pending; 251652 dòng | cold-receipt.json |
| Thời gian nạp lịch sử | 507.364393 giây, đo từ receipt DB | cold-receipt.json |
| Kiểm danh mục, manifest, hash và số dòng từng revision | Khớp nguồn SSI và dữ liệu đã lưu | resumed-acceptance.json |
| Stop/Start trên DB đã nạp | Cùng snapshot và số dòng | resumed-acceptance.json |
| Backup/restore và dừng đột ngột PostgreSQL riêng | API offline trả 503; tự phục hồi sau 13.689 giây từ lúc DB chạy lại, giữ snapshot/số dòng | database-outage-final.json |
| Browser biểu đồ/backtest | 23 kiểm tra đạt, cùng snapshot/hash và ngày giao dịch | browser-report.json |
| Lệnh Verify.ps1 theo tài liệu | Backend, PostgreSQL, hai frontend test/build đạt | ../portable-check/summary.json |
| Mất connection PostgreSQL đang giữ advisory lock | Owner thoát sau 2.276 giây; khởi động lại giữ snapshot và số dòng | lease-loss.json |
| Toàn bộ kiểm thử backend trên source không có .env | 2561 đạt, 14 bỏ qua, 0 lỗi | offline-final/backend.xml (bản sửa cuối) |
| SIGKILL collector, API tự khởi động lại | 20.07 giây; 3 REST discovery, không tải lại lịch sử; giữ snapshot | supervision.json |

Snapshot checkout sạch: `market-full-v3-8c78b54a466da1c2adb49906`.
Snapshot root có ID khác vì universe/revision chứa thông tin quan sát riêng của từng DB;
không yêu cầu hai lần lấy nguồn ở thời điểm khác nhau phải có cùng ID.

Một dòng OHLCV bị cách ly. Receipt là partial dù toàn danh mục đã được kiểm tra.
55 no_data có nghĩa nguồn không trả lịch sử hợp lệ trong khoảng yêu cầu, không
có nghĩa ETL đã chứng minh mã không giao dịch trong toàn bộ lịch sử thị trường.

Monitor RAM/CPU/latency đã mất đầu ra trước khi lưu file cuối; không có số đo đầy đủ
đáng tin cậy cho lượt này. Thời gian và số dòng ở trên được khôi phục trực tiếp từ DB,
không suy diễn thành thống kê RAM hoặc độ trễ API.

## Lỗi tái hiện và sửa

- Hủy collector khi metadata còn ghi (kể cả gửi hủy lặp): chờ discovery, checkpoint
  lỗi, receipt, heartbeat và prune hoàn tất thay vì bỏ thread đang commit. Hai ca
  tái hiện trước sửa thất bại, sau sửa đạt trên SQLite và PostgreSQL.
- Lỗi ghi checkpoint khiến gather thoát trong khi các job khác còn chạy: hủy và
  chờ tất cả job thuộc lượt trước khi trả về hoặc nhả quyền collector.
- Cảnh báo quarantine cũ còn nguyên sau khi nguồn sửa dòng trong overlap: chỉ xóa
  cảnh báo của ngày vừa thực sự lấy được dòng hợp lệ; giữ cảnh báo ngoài overlap.
- Receipt có thể hoàn tất trước publication: xuất snapshot và kết thúc receipt
  trong cùng transaction; thất bại publication phải để receipt failed.
- Giá đóng cửa sửa cùng ngày nhưng giảm khối lượng bị giữ bản cũ: projection lịch sử
  xét thời điểm quan sát; vẫn chặn tick realtime cũ hoặc có khối lượng lùi.
- HTTP 200 kèm code lỗi bị coi là nguồn rỗng: từ chối envelope lỗi để checkpoint retry.
  Danh mục dạng list trực tiếp vẫn được hỗ trợ và có kiểm thử hồi quy.

Các kiểm thử PostgreSQL dùng schema QA độc lập, có xóa schema QA sau chạy;
không reset DB thật. Ca SIGKILL giữa ETL kiểm tra tiếp tục từ các mã đã commit.

## Ma trận theo năm ưu tiên

| Ưu tiên | Đã chứng minh | Phần chưa đủ bằng chứng |
|---|---|---|
| 1. Lịch sử → PG → API → biểu đồ → backtest | Cold load thật, cùng manifest/hash trên browser, snapshot bất biến, cảnh báo dữ liệu thiếu | Không chứng minh provider đủ mọi phiên hoặc lịch sử PIT của mọi bản sửa |
| 2. Tự động toàn bộ mã | Danh mục thật 1517 Stock, rate/retry, checkpoint, crash giữa ETL và tiếp tục; test PostgreSQL cuối 36/36 | Chưa đo soak dài nhiều ngày với nguồn thật |
| 3. Realtime/cuối phiên | Socket thật có reconnect/replay; kiểm chuyển cutoff; API phân biệt connected_idle; không lấy phiên chưa đóng | Chưa đo giá SSI thật trong phiên giao dịch |
| 4. Máy khác | Checkout không có cấu hình/dependency/DB; Setup, thiếu khóa, cổng chiếm, migrate, Stop/Start; docs backup và admin đã sửa | Chưa thử máy vật lý/OS thứ hai hoặc khởi động lại toàn Windows |
| 5. Thực nghiệm | Receipt cold load, recovery, PostgreSQL crash, backup restore, controlled socket/burst, browser, test/build | Thiếu latency SSI trong phiên và tốc độ tăng DB dài ngày |

Kích thước DB sau cold load: 285.890.239 byte (~272,65 MiB), trong đó
price_bars ~130,88 MiB và market_features ~127,13 MiB. Đây là số đo một thời
điểm (`capacity.json`), không phải tốc độ tăng hàng tháng.

Controlled socket: nhận → API khoảng 1,03 giây; reconnect 10,00 giây;
frame phát lại không thêm hàng; frame sai phạm vi/đến muộn bị bỏ qua.
Controlled burst 1517 mã/3034 frame: API xác minh đủ 1517 mã, hàng chờ tối đa
1517 mã; send → API p95 khoảng 1,53 giây. Các số này thuộc máy phát cục bộ và
PostgreSQL thật, **không phải độ trễ SSI hoặc độ trễ sàn**.
Bằng chứng: `controlled-socket.json`, `controlled-burst.json`.

Lệnh Verify.ps1 đã đạt 96 test frontend, 6 test admin và cả hai production build.
Sau sửa projection historical_close, đã chạy lại backend: 2561 đạt/14 skip,
PostgreSQL 36/36 đạt, browser 23/23 đạt. Skip gồm các ca phụ thuộc môi trường;
SQLite skip không được dùng thay cho ca PostgreSQL đã chạy riêng.

## Phần còn phải xác minh

- Độ trễ nhận giá trong phiên giao dịch thật; hiện chỉ connected_idle ngoài phiên.
- Rà soát bản sửa cuối; hướng dẫn đã bổ sung quy trình backup/restore và chẩn đoán admin riêng.
- Hai lượt thử ban đầu ở root bị ảnh hưởng bởi .env hoặc biến môi trường thử nghiệm.
  Lượt source sạch cuối dùng PYTHONPATH trỏ rõ tới backend của checkout sạch;
  toàn bộ test đạt. Không sửa test để che lỗi cấu hình thử nghiệm.
- Đo tốc độ tăng dung lượng trong thời gian dài; đã kiểm backup/restore trên DB riêng.

Môi trường đã kiểm là Windows với WSL Ubuntu trên cùng máy, DB mới độc lập;
không phải một máy vật lý hoặc hệ điều hành hoàn toàn mới.


## Phép đo đang chờ phiên thật

Đã thêm `scripts/qa/Measure-Live.ps1` và `measure_live_market.py`, có 11 kiểm thử
để loại replay cũ, ngoài giờ, cuối tuần và timestamp tương lai khỏi bằng chứng
nhận giao dịch live. Wrapper đã chạy thật ngoài phiên: không có giao dịch mới,
không lỗi DB. Đây là ca kiểm âm, không phải nghiệm thu live.

Bộ đo đọc DB đang chạy tại máy kiểm tra, chờ tối đa 13 giờ từ khoảng 20:44
ngày 16/11, rồi lấy 10 phút sau giao dịch mới đầu tiên đủ điều kiện.
Kết quả lưu dần trong `live-session-verified.json`; metadata tiến trình ở
`live-session-process.json`. Chỉ tính hoàn tất phần này khi outcome và các mẫu
thực sự chứng minh đã nhận/ghi giao dịch mới. Không suy diễn từ trạng thái
waiting hoặc connected_idle. Không gọi polling visibility là độ trễ từ sàn.


Đã chạy kiểm tra công cụ soak với 4 mẫu trong 6 giây, 0 lỗi DB/API
(`soak-smoke.json`), rồi bắt đầu lượt theo dõi 24 giờ riêng tại
`soak-24h.json` và `soak-24h.jsonl`. Lượt này đang chạy, chưa phải bằng chứng đã
hoàn tất 24 giờ. Kết thúc dự kiến tối 17/11 nếu máy và tiến trình giữ hoạt động;
cần kiểm dữ liệu thật sau phiên ngày 17/11. Metadata tiến trình ở
`soak-process.json`. Công cụ `Measure-Soak.ps1` cho phép tái lập phép đo trên máy
người nhận, không cần venv Windows hoặc tạo collector mới.


Lượt soak dùng database đang vận hành của checkout gốc, còn `capacity.json`
đo database cold-load riêng. Không so trực tiếp hai kích thước để kết luận tốc
độ tăng. Database gốc có cả dữ liệu các mô-đun khác; `database_growth_bytes`
trong soak là thay đổi tổng DB, chưa tách riêng tăng trưởng ETL. Cần đối chiếu
bảng price_bars/market_features/quote_events và hoạt động đồng thời khi viết
báo cáo. Chưa có kết luận về tăng trưởng cho đến khi đủ thời gian đo.
