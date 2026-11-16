# Runbook bot Telegram Astro Fi

Tài liệu này mô tả implementation hiện tại và các bước smoke test live. Preflight offline không cần token Telegram; không đưa token vào chat, log hoặc lệnh shell.

## Kết quả kiểm thử thực tế ngày 06/10/2026

Đây là quan sát từ lượt smoke test trước, không xác nhận capability hội thoại bền vững, follow-up qua restart, idempotency hoặc `/new` của luồng dùng chung hiện tại. Các bước phía dưới cần một lần kiểm thử live do người dùng chủ động gửi tin nhắn; preflight offline không thay thế được.

Bot `@astrotaichinh_bot` đã được khởi động ở chế độ worker với token do người dùng cấu hình cục bộ. `getMe`, `getWebhookInfo` và `getMyCommands` phản hồi thành công; không có webhook xung đột. Worker còn sống, vòng long polling trả HTTP 200 và đã xử lý hoàn tất 10 update trong lượt kiểm tra, không có update failed tại thời điểm kiểm tra. Telegram xác nhận `sendMessage` và `editMessageText` thành công.

Đã quan sát yêu cầu giá tới route SSI cache-only và câu hỏi qua SSE query thật. Trace news gần nhất có trạng thái success, câu trả lời 3.838 ký tự, 11 claims và 11 evidence occurrences; các số này không đồng nghĩa 11 bài báo độc lập. Kết quả giữ cảnh báo RSS Vietstock lỗi, loại bài không xác minh được thời gian công bố và ghi nhận tổng hợp theo quy tắc. Giá đã lưu có cảnh báo dữ liệu có thể cũ; những câu hỏi thị trường thiếu mã hoặc dữ liệu vẫn trả thiếu bằng chứng. Kiểm tra chỉ lưu metadata, không ghi token, chat ID, câu hỏi hoặc nội dung trả lời vào tài liệu này. Backend public qua `app.trungai.io.vn` phản hồi health HTTP 200.

## Cấu hình cục bộ

TELEGRAM_BOT_TOKEN là thông tin xác thực như mật khẩu. Nếu token từng bị dán vào chat, ticket, log hoặc commit, thu hồi tại @BotFather và dùng token mới. Không gửi token qua Telegram, terminal được ghi log, ảnh chụp hay frontend. .env tại repository root được Git ignore; không đặt token vào VITE_* hoặc .env.example.

Sau khi mock preflight đạt, thêm/cập nhật các biến sau trong .env cục bộ. Để rollout hẹp, điền chat ID riêng của người kiểm thử vào allowlist; để trống nghĩa là mọi chat riêng đều có thể dùng bot.

~~~dotenv
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=
TELEGRAM_RUNTIME_MODE=worker
TELEGRAM_WEB_URL=https://app.trungai.io.vn
TELEGRAM_ALLOWED_CHAT_IDS=
TELEGRAM_STATE_PATH=.runtime/telegram/state.sqlite3
TELEGRAM_CONCURRENCY=4
TELEGRAM_QUEUE_SIZE=64
TELEGRAM_POLL_TIMEOUT_SECONDS=25
TELEGRAM_QUERY_TIMEOUT_SECONDS=90
TELEGRAM_CONTEXT_TTL_SECONDS=1800 # legacy local context only; does not expire API conversation history
TELEGRAM_PER_CHAT_PER_MINUTE=5
TELEGRAM_REQUESTS_PER_MINUTE=30
TELEGRAM_REQUESTS_PER_DAY=500
~~~

Người dùng nhập token trực tiếp vào `.env` trên máy. `TELEGRAM_WEB_URL` là origin để tạo link `/chat`, `/asset/<ticker>`, `/portfolio` và truy vết công khai. Truy vết `aq_` và kết quả thuộc hội thoại cần capability của đúng hội thoại. Bot giữ capability ở máy chủ và không gửi trong URL. Chỉ gửi link truy vết có thể mở công khai. Với BCTC, nút **PDF nguồn** tải bản PDF đã đăng ký qua API có kiểm quyền, rồi gửi tệp trực tiếp vào cùng chat. Nội dung tin nhắn và chú thích tệp ghi trang cần xem. Đây là PDF gốc, chưa có lớp khoanh ô của trình xem PDF trên web.

## Khởi động và restart

Đảm bảo API trả `GET http://127.0.0.1:8000/api/v1/health` trước khi chạy worker. Nếu cần UI/link public, khởi động app cùng Cloudflare Tunnel; Telegram nhận update bằng outbound long polling nên tunnel không cần webhook endpoint. Với `TELEGRAM_RUNTIME_MODE=worker`, `scripts/start-finagent.ps1` gọi script Telegram ở chế độ automatic; có thể chạy trực tiếp:

~~~powershell
& .\scripts\start-telegram.ps1
~~~

Một token chỉ có một tiến trình poller. `TELEGRAM_RUNTIME_MODE=embedded` giữ tương thích với FastAPI lifespan và khóa singleton trên cùng host; worker riêng là cấu hình khuyến nghị. File lock phối hợp process trên cùng host; nếu có nhiều máy, chỉ chạy một worker replica cho token. Không chạy embedded và worker cùng lúc.

Settings được đọc khi process khởi động. Từ thư mục repository, dùng các switch sau để kiểm tra, restart hoặc dừng worker script-managed:

~~~powershell
& .\scripts\start-telegram.ps1 -CheckOnly
& .\scripts\start-telegram.ps1 -Restart
& .\scripts\start-telegram.ps1 -StopOnly
~~~

Với worktree thử, có thể chọn Python và tệp cấu hình riêng. Ví dụ đường dẫn dưới đây là mẫu, cần thay bằng đường dẫn thực tế trên máy. Lệnh kiểm không gọi Telegram.

~~~powershell
& .\scripts\start-telegram.ps1 -CheckOnly -PythonPath 'C:\venvs\astrofi\Scripts\python.exe' -EnvFile 'D:\astrofi-local\telegram-test.env'
~~~

Tệp cấu hình thử cần có `API_PORT`, `TELEGRAM_STATE_PATH` và `TELEGRAM_WEB_URL` đúng môi trường thử. Một token chỉ chạy một poller, kể cả khi hai worktree dùng hai tệp trạng thái khác nhau. Trước khi chuyển worker, dừng worker đang giữ token.

`-Restart` và `-StopOnly` chỉ dừng PID có executable và command line khớp worker Telegram của script; chúng giữ nguyên state. `-CheckOnly` dùng Python trong `backend\.venv`, báo trạng thái cấu hình dạng boolean và không gọi Telegram. Nếu dùng embedded mode, restart API để nạp cấu hình. State được namespace theo bot ID tại `.runtime/telegram/state-<bot_id>.sqlite3`, kèm `.runtime/telegram/state-<bot_id>.lock` và `.runtime/telegram/state-<bot_id>.status.json`; status file lưu trạng thái và thời điểm cập nhật để kiểm tra worker. Giữ SQLite qua restart để bảo toàn cursor, capability hội thoại, conversation ID, watchlist và các tombstone queue; xóa file sẽ reset các dữ liệu cục bộ đó. Payload câu hỏi bị scrub khỏi queue Telegram khi update terminal, nhưng backend giữ lịch sử câu hỏi/kết quả trong database hội thoại cho đến khi xóa conversation. Capability là quyền truy cập lịch sử đó: bảo vệ file state cục bộ như credential, không chia sẻ/copy file và không ghi nội dung của nó vào log. `/new` hoặc `/reset` xóa conversation ở backend rồi binding cục bộ; trace/evidence link công khai đã tạo trước đó có thể còn hoạt động. `TELEGRAM_CONTEXT_TTL_SECONDS` không giới hạn lịch sử API. Giới hạn lượt hỏi nằm trong RAM worker và reset khi restart.

## Preflight không cần token Telegram

Chạy mock/offline trong một PowerShell mới. Các biến dưới đây chỉ override cấu hình trong process kiểm thử này; chúng không sửa `.env` và tắt live integrations để không dùng nhầm cấu hình cục bộ:

~~~powershell
Set-Location .\backend
$env:ALLOWED_HOSTS = "localhost,127.0.0.1,testserver"
$env:MARKET_DATA_MODE = "fixture"
$env:PORTFOLIO_DATA_MODE = "fixture"
$env:CREDENTIAL_STORAGE_MODE = "memory"
$env:QUERY_TRACE_MODE = "fixture"
$env:LLM_ENABLED = "false"
$env:SSI_LIVE_ENABLED = "false"
$env:TELEGRAM_ENABLED = "false"
& .\.venv\Scripts\python.exe -m pytest tests/unit -k "telegram or query_stream"
~~~

Preflight cần xác nhận private-only/allowlist, identity `telegram:<chat_id>`, `/price` tới route cache-only còn `/refresh` dùng query pipeline, shared SSE progress/result/error/cancel, API conversation capability tách theo chat, client turn ID ổn định theo `update_id`, `/new` xóa binding/history, update replay, payload scrub sau terminal state, priority và QueueFull/backpressure, timeout/backoff, cùng logger không chứa token/URL/capability. Có thể kiểm tra cấu hình cục bộ mà không gọi Telegram bằng:

~~~powershell
& .\scripts\start-telegram.ps1 -CheckOnly
~~~

`-CheckOnly` không thay thế mock tests, không xác nhận token với Telegram và không thực hiện network call tới Bot API. Dùng Python trong venv backend; không cần cài `uv` nếu môi trường dự án đã sẵn sàng.

## Live smoke test sau khi người dùng thêm token

1. Người dùng thêm token mới vào .env cục bộ; không dán token vào tin nhắn.
2. Kiểm tra API health và readiness. GET /api/v1/ready phải nêu profile fixture/database/live và snapshot; không che lỗi readiness bằng fixture.
3. Khởi động duy nhất một worker bằng `scripts/start-telegram.ps1`. Nếu đã chạy worker và vừa đổi cấu hình, dùng `scripts/start-telegram.ps1 -Restart`; không khởi động embedded và worker riêng cùng token. Script nhận diện tiến trình bằng PID, executable và command line. Log chỉ cho biết trạng thái cấu hình, worker/poller, queue depth và loại lỗi; không in token, URL/path Telegram, nội dung tin nhắn hay HTTP exception đầy đủ.
4. Trong chat riêng Telegram gửi `/start`, `/status` rồi `/price FPT`. Đối chiếu với `GET /api/v1/integrations/telegram/price/FPT`. Route này chỉ đọc SSI quote đã persist và trả thời điểm/channel. Nếu capture bật nhưng chưa có quote cho mã, bot báo thiếu bằng chứng; nếu SSI capture bị tắt hoặc kho quote lỗi, bot trả thông báo an toàn thay vì dữ liệu thay thế. Xác nhận `/price` không gọi query pipeline, crawl hay force refresh.
5. Gửi `/new`, rồi hỏi một câu công khai có mã rõ, ví dụ “Tin FPT gần đây có ảnh hưởng gì?”. Xác nhận status, nguồn và cảnh báo đến từ cùng result SSE với web; progress phải là stage/event thật. Khởi động lại duy nhất worker Telegram, sau đó hỏi follow-up như “Còn VCB?” để xác nhận capability và conversation ID còn hợp lệ. Gửi `/new` lần nữa rồi hỏi “Còn mã đó?”; câu hỏi mới không được thừa hưởng mã từ phiên đã xóa, mà phải được coi là câu hỏi độc lập hoặc thiếu mã. `/new` xóa history conversation nhưng trace/evidence URL đã phát hành có thể vẫn mở được.
6. Gửi câu hỏi cần câu trả lời dài. Với truy vết công khai, bot giữ tối đa bốn tin và dẫn phần còn lại qua nút bằng chứng. Với kết quả thuộc hội thoại chưa có link truy cập được trên điện thoại, bot chia tin và giữ phần nguồn trong chat. Nếu SSE báo partial hoặc LLM fallback, phản hồi phải nói rõ trạng thái đó.
7. Khi một truy vấn đang chạy, gửi `/cancel`; xác nhận stream bị hủy và các câu hỏi cùng chat còn pending trước lệnh cancel được đánh dấu cancelled. Khi queue intake bão hòa, lệnh điều khiển vẫn có thể phải chờ update trước đó được lưu. Kiểm tra `/price FPT` vẫn đọc SSI cache-only; `/portfolio` chỉ mở web.
8. Gửi `/watch FPT`, `/watch`, restart worker rồi `/watch` lại. Danh sách thuộc riêng chat và được giữ qua restart; watchlist không phát cảnh báo tự động. Không thử song song một lần polling khác hoặc dùng `getUpdates` ngoài worker đang sở hữu token.
9. Nếu polling conflict hoặc phát hiện webhook, không tự xóa webhook hay pending update. Adapter hiện không triển khai webhook và sẽ không polling khi Telegram đang có webhook URL; xác định process/chế độ nhận update trước khi vận hành thủ công.
10. Gửi câu BCTC PMS đã chấm trước. Kiểm ngày **21/10/1999**, tên báo cáo hợp nhất quý III/2026 và **trang 3**. Bấm **PDF nguồn**, tải và mở tệp trên điện thoại. Thử câu công khai có chữ “số dư” về FPT, rồi hỏi tiếp đổi kỳ. Nguồn của hai kỳ phải được giữ. Khởi động lại worker và kiểm nút nguồn cũ còn dùng được trong hạn lưu. Nút từ chat khác không được trả PDF.
11. Gửi `/news saved FPT`, kiểm mã, nguồn, thời gian và link bài. Gửi mã chưa có tin rồi thử khi API kho tin gián đoạn. Thông báo thiếu bài và lỗi dịch vụ phải khác nhau. `/news FPT` vẫn dùng luồng hỏi đáp Tin tức chung.
12. Gửi `/chart FPT 3m`. Nút mở `/asset/FPT?range=3m` phải hiển thị đúng mã, nến và khối lượng ở kỳ 3M. Thử `/history FPT 1y`, `/compare FPT VCB` rồi đối chiếu nguồn và phiên với web. `/start` và `/menu` phải có sáu nút chức năng thành hai cột, menu con có **Quay lại**, mở menu không xóa hội thoại. Kiểm danh sách lệnh khi gõ `/`.

Không dùng SSI key/secret, OTP, tài khoản hay dữ liệu portfolio thật khi smoke test. Có thể kiểm tra bộ lọc bằng chuỗi giả rõ ràng như `apiSecret=TEST-ONLY-NOT-A-REAL-KEY`; phản hồi từ chối không được nhắc lại chuỗi đó. Câu hỏi giá bình thường có số vẫn phải được nhận. Bot chưa hỗ trợ group, webhook, voice/ảnh, `/fundamental`, truy vấn portfolio qua Telegram hoặc cảnh báo tự động; `/portfolio` chỉ mở trang web, `/watch` chỉ lưu danh sách.

## Theo dõi và xử lý sự cố

| Dấu hiệu | Kiểm tra / xử lý |
|---|---|
| Worker không lên | Kiểm tra TELEGRAM_ENABLED, trạng thái token configured dạng boolean, API port, quyền ghi thư mục state và TELEGRAM_RUNTIME_MODE. Không in .env ra terminal. |
| Telegram báo xung đột polling | Tìm process poller khác hoặc webhook cũ. Chỉ một poller được chạy; nếu chuyển chế độ, xem pending update trước khi deleteWebhook/đổi offset. |
| Hàng đợi tăng/đầy | Kiểm tra API health/ready, timeout, provider và concurrency; không tăng quá 4 chỉ để che backend chậm. Telegram chỉ lưu update tối đa 24 giờ. |
| HTTP 429 | Tôn trọng `retry_after` và giảm tần suất cập nhật tin tiến độ. FAQ khuyến nghị không gửi quá một tin/chat/giây và khoảng 30 tin/giây khi broadcast. |
| /price chưa mới | Hiển thị đúng thời điểm/channel của capture SSI đã lưu. Nếu capture bật nhưng mã chưa có quote, endpoint trả insufficient evidence; nếu capture tắt hoặc kho lỗi, bot báo lỗi an toàn. Không xem `/api/v1/market/quotes` là cùng nguồn. `/price` không gọi query pipeline; dùng `/refresh` khi cần query pipeline. |
| Lệnh `/cancel` chậm | Lệnh điều khiển được xử lý ưu tiên sau khi update vào queue, nhưng intake FIFO có thể bị chặn bởi QueueFull. Xác nhận worker/API tiến triển; poller chờ ngắn rồi thử lưu lại update chưa xác nhận. |
| `/new` báo chưa xóa phiên | Giữ nguyên state và thử lại khi API/database hội thoại hoạt động. Bot chỉ quên capability sau khi API xác nhận xóa conversation; không xóa SQLite thủ công để vượt qua lỗi này. |
| Link bằng chứng không mở | Kiểm tra TELEGRAM_WEB_URL và quyền của trace. Bot không phát URL `aq_` cần capability. BCTC dùng nút PDF trực tiếp trong chat. |
| Nút PDF hết hạn hoặc lỗi | Kiểm API BCTC, thời hạn lưu trạng thái, phiên bản lượt hỏi và SHA-256. Hỏi lại để tạo nguồn mới khi lượt cũ không còn hợp lệ. Tệp lớn hơn 45 MiB chưa được bot gửi. |

Tham chiếu: [Telegram Bot API](https://core.telegram.org/bots/api), [FAQ](https://core.telegram.org/bots/faq), [hướng dẫn token](https://core.telegram.org/bots/tutorial#obtain-your-bot-token), [privacy mode](https://core.telegram.org/bots/features#privacy-mode), [SSE của Astro Fi](../chat-interface.md) và [runbook SSI Market](ssi-market-portfolio.md).
