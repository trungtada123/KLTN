# Nghiệm thu luồng tự động toàn thị trường cổ phiếu — 14/11/2026

Đây là mốc nghiệm thu cơ bản. Phép thử cài mới, nạp từ DB rỗng, kill giữa ETL,
realtime qua socket/DB/API và các phép đo bổ sung nằm trong
[báo cáo bàn giao ETL](etl-handoff-verification-20261114.md).

Phạm vi đã chốt với người dùng: **chỉ cổ phiếu được SSI xác nhận
`stockType=Stock` trên HOSE/HNX/UPCOM**. Không thu thập phái sinh, trái phiếu,
chứng quyền, quỹ/ETF, chỉ số hoặc loại chưa xác định. Bản thử mở rộng loại tài
sản trước đó đã được loại khỏi phạm vi hoạt động; giữ dữ liệu cũ để bảo toàn
snapshot và lịch sử kiểm tra, không tiếp tục đồng bộ chúng.

## Kết quả dữ liệu thật

Đã gọi lại danh mục nguồn và đối chiếu bằng tập hợp mã, không suy ra đầy đủ từ
số lượng đơn thuần. Danh mục nguồn = membership snapshot = danh mục đang active;
tất cả đều có asset_type Stock. Kiểm hash manifest và số dòng từng revision.

| Chỉ tiêu | Kết quả |
|---|---:|
| Cổ phiếu do SSI xác nhận | 1.517 |
| HOSE / HNX / UPCOM | 409 / 299 / 809 |
| Mã có lịch sử hợp lệ trong 400 ngày lịch | 1.460 |
| Mã nguồn xác nhận không có lịch sử trong khoảng yêu cầu | 57 |
| Mã đang lỗi / chờ nạp | 0 / 0 |
| Dòng lịch sử hợp lệ đã ghim | 251.560 |
| Dòng nguồn bị cách ly | 1 |

Snapshot: `market-full-v3-8791d76e3ce94eacb38f777b`.
SHA-256: `8791d76e3ce94eacb38f777bbe334a88bc49a237c5b45f0533f484c13eae4bfc`.
Bằng chứng: `artifacts/qa/full-market/acceptance.json` và
`scripts/qa/verify_full_market.py`.

Một dòng BNW ngày 14/04/2026 có open cao hơn high. Hệ thống giữ nguyên dòng đó
trong vùng quality cách ly, không sửa giá, không đưa vào chỉ báo/backtest.
Biểu đồ và snapshot hiển thị cảnh báo thiếu phiên. `no_data` là trạng thái riêng,
không dùng để che lỗi nguồn hay dữ liệu sai.

## Tự động hóa và khôi phục

`Setup.ps1` cài dependency theo lockfile, giữ nguyên `.env` và machine.json đã
có; đã kiểm hash trước/sau chạy thật. Với checkout mới, có kiểm thử việc tạo
database riêng và không đưa mật khẩu ra đối số/log. Chưa coi đây là kiểm thử
trên mọi máy Windows hoặc một Windows vừa cài mới.

`Start.ps1` nâng schema tới `0019_quote_retention`, bật API/web và collector con.
Advisory lock chọn một collector trên mỗi database. Stop chỉ tác động nhóm
tiến trình do launcher xác minh. Đã kiểm khởi động lại nhiều lần giữ checkpoint.

Phép thử SIGKILL collector đang ready: supervisor tạo lại tiến trình sau
khoảng 19 giây; giữ nguyên snapshot, 251.560 dòng và coverage. Sau khôi phục chỉ
có 3 request danh mục, không tải lại lịch sử. Bằng chứng:
`artifacts/qa/full-market/supervision.json`. Có thêm kiểm thử đánh dấu receipt
gián đoạn, hoàn tất transaction đang ghi trước khi nhả quyền sở hữu, và giữ
snapshot cũ khi một mã lỗi ở lượt cập nhật tiếp theo.

Stream chỉ đăng ký nhóm mã cổ phiếu đã xác nhận, tối đa 100 mã/nhóm. 32 topic
trade/market bao phủ 1.517 mã, SSI đã ACK, không đăng ký index/derivative hoặc
toàn sàn kèm các loại tài sản khác. Token DATA không dùng OTP Trading.

Nguồn chính thức cho giao thức:
[subscribe market data](https://developers.ssi.com.vn/en/docs/api-reference/subscribeUnsubscribeMarketData),
[heartbeat](https://developers.ssi.com.vn/en/docs/api-reference/getHeartbeatStructure).
Ngày kiểm là thứ Bảy: ACK và liveness đã quan sát thật; tick giao dịch được
kiểm bằng frame mô phỏng, chưa có bằng chứng tick mới trong phiên giao dịch.
Không gắn nhãn realtime đang nhận giá khi chỉ mới kết nối.

## Kiểm thử

| Bộ kiểm | Kết quả / bằng chứng |
|---|---|
| Backend offline cô lập cấu hình | 2.478 pass, 13 skip; `artifacts/qa/stocks-only-final/backend.log` |
| Frontend | 96 pass; log cùng thư mục |
| Production build | Đạt; còn cảnh báo kích thước bundle |
| PostgreSQL schema riêng | 17 ca đạt; `artifacts/qa/market-etl-postgres/tests.xml` |
| Chrome toàn thị trường cổ phiếu | 20 kiểm tra đạt; `artifacts/qa/full-market-browser/report.json` |
| Chrome chart/backtest cùng snapshot pilot | 14 kiểm tra đạt; `artifacts/qa/market-etl-browser/report.json` |
| Ownership/lifecycle Linux | 5 ca đạt; `scripts/financial-r2/test_runtime_lifecycle.py` |
| Chat thật VGI và HPG | Đọc collector_cache; giá claim khớp close đã lưu; `artifacts/qa/full-market/chat.json` |

Các ca mới kiểm Stock-only tại discovery và persistence; loại mọi nhóm tài sản
khác; metadata thiếu không làm deactivate danh mục cũ; không giới hạn 50 mã;
checkpoint/idempotency; retry/cooldown/refresh token; lịch phiên; vùng cách ly;
giữ snapshot bất biến; giá mới nhất không bị sự kiện đến muộn ghi đè; universe
pin; nhận diện mã ngoài 500 phần tử đầu mà không gửi toàn danh mục vào prompt.

13 skip vẫn là skip, không phải pass. Bộ offline không chứng minh Gemini luôn
khả dụng, không kiểm Trading/OTP, gửi Telegram, mọi cấu hình máy, tải tick giờ
cao điểm hoặc mất điện toàn hệ điều hành. Giá lịch sử là dữ liệu quan sát hồi
cứu; chưa chứng minh PIT đầy đủ của mọi lần nguồn sửa giá trong quá khứ.

## Bàn giao

Đọc [runbook](../runbooks/full-market.md) và quickstart ở README.
Chạy `Setup.ps1`, cấu hình hai khóa SSI trong `.env`, rồi `Start.ps1`.
Trên máy đã provision R2 dùng `Start.ps1 -EnableFinancialReports` để giữ BCTC.
Mở <http://127.0.0.1:5173/market>; progress, coverage, cảnh báo và snapshot đều
đọc từ kho chung. Không cần bật collector riêng hay tải dữ liệu theo từng browser.
