# Vận hành dữ liệu thật

News được bật bằng `NEWS_ENABLED=true`, `NEWS_MODE=live`. Chat tự điều phối câu
hỏi tin tức qua News Agent; worker RSS chạy nền 30 phút/lần. Câu trả lời dùng
nguồn đã đọc và lưu, gồm ngày đăng, URL và đoạn bằng chứng. Tin thiếu ngày hoặc
nguồn không truy cập được không được thay bằng nội dung mẫu.

## SSI FCData v3

SSI FCData v3 là cấu hình mặc định. Đặt `SSI_LIVE_ENABLED=true` và
`MARKET_DATA_MODE=live` để API từ chối fallback fixture. Token REST v3 dùng cặp
`SSI_FCDATA_API_KEY` và `SSI_FCDATA_API_SECRET`, gửi dưới dạng `apiKey` và
`apiSecret`. Hai giá trị này là đủ cho token dữ liệu thị trường; REST data không
cần OTP, ConsumerID/ConsumerSecret hay PublicKey. Nếu SSI cấp Client ID riêng
cho truy vấn tài khoản, cấu hình nó như định danh tài khoản, tách khỏi cặp token.

`PrivateKey` chỉ dành cho việc ký yêu cầu Trading có ghi lệnh; Astro Fi hiện chỉ
đọc dữ liệu và không đặt lệnh. `PublicKey` không thuộc payload token REST v3.
FCData v2 còn được hỗ trợ như chế độ tương thích cũ: chỉ chọn rõ
`SSI_FCDATA_PROTOCOL=v2` khi dùng đúng ConsumerID/ConsumerSecret của hợp đồng
v2; helper v3 không thu các trường này. Không trộn credential v2 và v3.

Lưu credential hệ thống trên máy chủ:

```powershell
powershell -ExecutionPolicy Bypass -File "T:\KLTN\KLTN\scripts\configure-ssi-local.ps1"
```

Với mặc định v3, helper yêu cầu API Key và API Secret; PrivateKey là tùy chọn
cho các yêu cầu Trading có ký lệnh. Helper ghi credential vào `.env` local đã
được Git bỏ qua. Không gửi key, token hoặc OTP vào chat/log.

Khởi động worker:

```powershell
powershell -ExecutionPolicy Bypass -File "T:\KLTN\KLTN\scripts\start-real-data.ps1"
```

Worker SSI v3 đọc OHLC lịch sử qua `/api/v3/data/ohlc` (mặc định 1000 ngày),
lưu revision và snapshot, rồi chờ OTP trước khi mở WebSocket realtime. Worker
đăng ký topic `DATA/trade.<symbol>` để nhận giao dịch đã khớp. Trạng thái chờ
OTP không có nghĩa là stream đang chạy. Hoàn tất phiên tại trang Connections
hiện có (`/connections`); OTP được gửi và xác thực qua phiên server ngắn hạn,
không đưa vào `.env` hay worker arguments. `DailyOhlc`, SignalR `X-TRADE` và
`X-QUOTE` thuộc nhánh FCData v2 legacy, không phải luồng v3.
Ngày sự kiện giữ giờ Việt Nam và chuyển UTC khi lưu; `available_at` là thời
điểm hệ thống thực sự nhận dữ liệu. Backfill hôm nay không chứng minh dữ liệu
đã có trong hệ thống tại thời điểm quá khứ.

API đã chạy cần khởi động lại sau khi thay khóa/cấu hình để tạo phiên browser
mới. Kiểm tra `/api/v1/connections/ssi/live-status`,
`/api/v1/market/ingestion-status` và trạng thái worker để phân biệt: chưa có
khóa, bị SSI từ chối, dữ liệu đã lưu, stream chưa có tick. Chỉ kết luận realtime
hoạt động sau khi có giao dịch thật đã nhận; ngoài giờ thị trường giữ rõ thời
điểm của giao dịch gần nhất.

Dashboard đọc quote SSI đã lưu và cập nhật mỗi 5 giây; nếu worker chưa có
stream tick, route REST giữ nhãn nguồn REST. Read-only portfolio và streaming
realtime dùng phiên Trading/Stream đã xác thực OTP qua Connections. Thiếu
fundamentals vẫn để unknown, không bổ sung số giả. News có thể hoạt động trong
khi SSI chờ credential hoặc OTP.

Nguồn hợp đồng: [SSI v3 auth-token](https://developers.ssi.com.vn/docs/api-reference/auth-token)
xác nhận cặp API Key/Secret; [SSI SDK overview](https://developers.ssi.com.vn/docs/sdk/overview)
phân biệt Data không cần OTP với Trading/Stream cần OTP. [SSI Python SDK services](https://developers.ssi.com.vn/docs/sdk/python/service-classes)
mô tả truy vấn OHLC và các topic stream; [Trading order API](https://developers.ssi.com.vn/docs/api-reference/trade-order-place)
mô tả chữ ký cho yêu cầu đặt lệnh. Xem thêm [SSI WebSocket FAQ](https://developers.ssi.com.vn/docs/faq/websocket).
