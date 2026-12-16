# FinAgent QA

Kiểm khu quản trị bằng PostgreSQL và trình duyệt thật trong schema riêng:
`backend/.venv/Scripts/python.exe scripts/qa/verify_admin_console.py`.
Kết quả ở `artifacts/qa/admin-console`; không dùng mật khẩu hay phiên admin thật.
Xem [hướng dẫn quản trị](../../docs/runbooks/admin-console.md).
Hai website/API được thử riêng trong phép kiểm này: public 5177/8014 và admin
5176/8013, cùng schema QA riêng. Bộ offline cũng kiểm hai frontend/build độc lập.

Kiểm giao diện responsive, sáng/tối, bàn phím và các thao tác đọc dữ liệu:
`node scripts/qa/check_workspace_ui.mjs`. Cần ứng dụng và Chrome như hướng dẫn
bên dưới. Ảnh và báo cáo lưu tại `artifacts/qa/workspace-ui`; xem
[ghi chú thiết kế](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/research/interface-ergonomics-20261114.md).

Các bộ test ghi bằng chứng dưới `artifacts/qa/` (Git bỏ qua). Không sửa `.env`,
không gửi Telegram, không tạo phiên Trading/OTP hay giao dịch. Bộ live/browser
chỉ xóa hội thoại do chính lượt test tạo bằng identity mới.

Chạy từ gốc repo trên Windows:

```powershell
# Unit/regression hiện có + audit logic mới, frontend test và production build
backend/.venv/Scripts/python.exe scripts/qa/run_offline.py

# Kiểm HTTP, quyền truy cập và validation; không gọi mô hình
backend/.venv/Scripts/python.exe scripts/qa/check_live.py

# Thêm 7 câu thực tế: dùng quota Gemini/SSI của cấu hình đang chạy
backend/.venv/Scripts/python.exe scripts/qa/check_live.py --queries

# Chrome headless: trang desktop/mobile, lọc mã, chuyển hướng URL cũ, chat và reload
# Cài dependency test vào thư mục runtime riêng, không sửa package của ứng dụng
npm.cmd install --prefix .runtime/qa-browser playwright --ignore-scripts --no-audit --no-fund
node scripts/qa/check_browser.mjs
```

Browser test cần Google Chrome được cài sẵn và gọi một câu SHS thật.
Live/browser yêu cầu app đang chạy ở `http://127.0.0.1:5173`; live hỗ trợ
`--base-url` và cả hai bộ Python hỗ trợ `--output`.

Exit code khác 0 nghĩa là có kiểm tra không đạt; **không đánh dấu xfail để che lỗi**.
`backend/tests/audit/test_financial_invariants.py` giữ regression về dữ liệu
hữu hạn và lịch giao dịch; các lỗi này đã được sửa trong phần hoàn thiện ETL.

Kiểm ETL/PostgreSQL và biểu đồ ghim snapshot:
[hướng dẫn ETL](../../docs/runbooks/market-etl.md).

Offline runner đặt mode fixture, tắt LLM/SSI/Telegram/financial và pool trong
tiến trình test, thêm `testserver` vào Host, dùng thư mục tạm riêng mỗi lượt.
Không suy diễn offline pass thành kiểm chứng dịch vụ bên ngoài.

`pytest.ini` gốc bật `asyncio_mode=auto` giống backend; test sitemap có ID ngắn
để payload 2 MB không làm `PYTEST_CURRENT_TEST` vượt giới hạn biến môi trường Windows.

Phạm vi chưa bao phủ: OTP/Trading thật, Telegram thật, domain public, tải đồng
thời lớn, khởi động lại toàn máy và toàn bộ kho báo cáo. Các câu live và trạng thái
mô hình có thể thay đổi theo quota/nguồn; xem response và warnings trong report.

Luồng toàn thị trường hiện chỉ lấy `Stock` trên HOSE/HNX/UPCOM:
[nghiệm thu cổ phiếu](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/research/stocks-market-acceptance-20261114.md).
Kiểm UI bằng `node scripts/qa/check_full_market_browser.mjs`; kiểm dữ liệu nguồn
bằng host Python WSL với `scripts/qa/verify_full_market.py`. Script này đọc dữ
liệu, đối chiếu toàn tập mã, manifest/hash và số dòng revision.

Người cài bằng Setup ở gốc dùng lệnh không phụ thuộc venv Windows:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Verify.ps1
```

Lệnh dùng Python được ghi trong machine.json, kiểm backend offline, PostgreSQL
schema riêng, frontend test và build. Không chạy thêm `--real` để tải pilot
nếu đang nghiệm thu cold load. Kiểm browser riêng khi app đang chạy và snapshot đã ready:
`node scripts/qa/check_full_market_browser.mjs`.

Đo mới có kiểm soát: các ca trong `test_market_stream_pipeline.py` dùng WebSocket
cục bộ thật và DB/API thật; số đo JSON được xuất khi chạy bộ PostgreSQL.
`check_market_refresh_browser.mjs` chỉ thay một phản hồi API trong browser test,
kiểm DB giữ nguyên. Không gọi đây là độ trễ SSI. Tổng hợp bằng
`compile_etl_handoff.py` sau khi đủ các receipt của lượt cài mới; xem
[báo cáo bàn giao](../../docs/research/etl-handoff-verification-20261114.md).


Kiểm tra crash PostgreSQL riêng và backup/restore (WSL/Linux, root):
`verify_market_database_outage.py --checkout <source-sạch-trong-.runtime> --output <file-trong-artifacts/qa>`.
Script chỉ đọc DB của checkout thử nghiệm, dump sang cụm PostgreSQL mới trong
`/tmp/finagent-qa-outage-*`, chạy API ở cổng riêng rồi dừng đột ngột cụm đó.
Không dừng dịch vụ PostgreSQL dùng chung. Kết thúc script dừng tiến trình của nó
và xóa đúng thư mục tạm do nó tạo. Cần disk trống đủ cho một backup và DB restore.
Dùng host Python đã được Setup tạo. Không chạy trên checkout chưa nạp xong lịch sử.

`verify_market_lease_loss.py --checkout <source-sạch-trong-.runtime> --output <file-trong-artifacts/qa>`
kiểm việc mất connection giữ advisory lock. Script từ chối khi DB đang có leader;
chỉ terminate connection của collector được tạo riêng trong phép thử.


Đo realtime SSI đang chạy mà không khởi động thêm collector:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Measure-Live.ps1 -DurationSeconds 120
```

Có thể thêm `-WaitForTradeSeconds 3600` để chờ giao dịch mới tối đa một giờ
trước khi bắt đầu đo. Cần giữ ứng dụng/collector đang chạy. File JSON được lưu
dần tại `artifacts/qa/live-market/`; dừng lệnh không làm mất các mẫu đã lưu.
`outcome=observed_live_trades` cần có dòng mới với thời điểm giao dịch còn mới
(tối đa 60 giây) trong giờ phiên ngày thường; replay giá cũ không được coi là
bằng chứng live. Không nhận giá thì ghi rõ `no_fresh_live_trades_observed`.
Khung giờ chỉ là bộ lọc nghiệm thu, không thay thế lịch nghỉ chính thức của sàn.

`visibility_delay_upper_bound_ms` đo từ thời điểm collector nhận đến khi phép
đọc DB nhìn thấy, bao gồm độ trễ polling 2 giây. Không dùng nó làm độ trễ sàn
hoặc độ trễ mạng SSI. Giới hạn 50.000 mẫu độ trễ đầu tiên, tổng số dòng vẫn được
đếm; 60 mẫu trạng thái cuối được giữ trong JSON. Các thống kê queue → DB của
collector có thể là cực đại từ lúc collector khởi động, không chỉ cửa sổ đo.


Theo dõi liên tục qua các phiên (mặc định 24 giờ, chỉ đọc DB/API đang chạy):

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Measure-Soak.ps1 -DurationSeconds 86400
```

Giữ ứng dụng và terminal của phép đo hoạt động. JSON lưu tổng hợp sau mỗi mẫu;
file `.jsonl` cùng tên giữ tất cả mẫu theo thời gian. Dữ liệu ở
`artifacts/qa/market-soak/` gồm heartbeat, PID, trạng thái stream, cutoff lịch sử,
snapshot, số mã, kích thước DB, RSS/CPU của collector và thời gian đọc status API.
Sampling mỗi 60 giây có thể bỏ qua sự cố ngắn hơn khoảng đó; RSS là đỉnh được
lấy mẫu, không phải đỉnh tuyệt đối. CPU là độ tăng bộ đếm giữa các lần đọc của
từng PID, không bao gồm phần trước mẫu đầu tiên. Nếu DB lỗi, xem số lỗi và dòng
nhật ký, không coi số đo DB cũ là kích thước mới. API snapshot và DB snapshot
được ghi riêng để đối chiếu; có thể khác tạm thời nếu chu kỳ publish xảy ra giữa
hai lần đọc. `outcome=finished` chỉ nghĩa đã đủ thời gian theo dõi, không tự
khẳng định hệ thống đạt. Kiểm toàn bộ mẫu, sự cố, chuyển snapshot cuối phiên và
đối chiếu nguồn trước khi kết luận. Một lượt 24 giờ không chứng minh vận hành
ổn định vô thời hạn hoặc tốc độ tăng dữ liệu cố định hàng tháng.
