# Thiết kế bot Telegram Astro Fi

Ngày rà soát: 06/10/2026. Đây là thiết kế và audit implementation cho bot hỏi đáp thị trường công khai. Tài liệu không xác nhận bot đã kết nối Telegram live.

## Ranh giới tích hợp

Giữ bot ở backend/app/integrations/telegram_bot.py: nhận tin nhắn, kiểm tra phạm vi, gọi API nội bộ rồi chuyển kết quả có nguồn sang Telegram. Bot chỉ hỏi dữ liệu thị trường/tin tức công khai. Không gọi SSI Trading, không lấy credential theo Telegram ID, không trả số dư/vị thế cá nhân, không nhận OTP hay SSI API key/secret. /portfolio chỉ mở trang web Astro Fi.

Khóa người dùng của bot được tạo từ chat riêng (`telegram:<chat_id>`) và gửi qua `X-User-ID` để gắn kết quả/ngữ cảnh; không nhận user ID trong tin nhắn và không dùng `demo-user` làm dự phòng. Header này là nhãn định danh cho pipeline, không phải xác thực người dùng. API hiện có fallback `demo-user` nếu thiếu header, nên adapter phải luôn gửi giá trị tự tạo từ update Telegram và bỏ update thiếu chat ID. Điều này giữ ranh giới tích hợp đã định trong [cấu trúc repository](../architecture/repository-structure.md).

| Tác vụ | API phù hợp | Hành vi cần giữ |
|---|---|---|
| /price, /quote | GET /api/v1/integrations/telegram/price/{ticker} | Đọc bản ghi giá SSI FCData đã lưu; không gọi provider, crawl, LLM hay fixture fallback. Nếu SSI capture tắt hoặc chưa có mã đó thì báo chưa có dữ liệu. |
| /ask, /compare, câu hỏi phân tích | POST /api/v1/query/stream | Dùng progress/result thật; giữ trạng thái thiếu bằng chứng và nguồn. |
| /refresh | Query API với options.force_refresh=true | Chỉ lệnh tường minh mới yêu cầu làm mới qua pipeline; vẫn dùng nguồn backend được cấu hình. |
| /history, /technical, /market, /top | Query API | Chỉ trả dữ liệu provider đang có; không dựng lịch sử, chỉ báo hay dữ liệu thị trường khi backend báo thiếu. |
| /news, /filings <mã> | Query/News pipeline khi bật | Chỉ gọi thông tin là công bố SSC khi kết quả thật sự có nguồn SSC; nếu thiếu bằng chứng thì nói rõ. |
| /portfolio | TELEGRAM_WEB_URL/portfolio | Chỉ dẫn sang web; không gửi account, số dư, vị thế, token hay OTP qua Telegram. |

Route giá riêng cho bot là `GET /api/v1/integrations/telegram/price/{ticker}`; route này chỉ đọc SSI quote đã persist, ghi trace kết quả công khai và không dùng giá mẫu khi thiếu dữ liệu. Nó khác `GET /api/v1/market/quotes`, vốn đọc provider Market đang cấu hình, và khác `GET /api/v1/market/ssi/quotes`, vốn cần phiên SSI cá nhân. `/price` và `/quote` đã gọi route cache-only này; giữ regression test để chúng không quay lại query pipeline. Xem [route Telegram price](../../backend/app/api/v1/telegram.py), [route Market](../../backend/app/api/v1/market.py) và [API query](../../backend/app/api/v1/query.py).

## HTTP client và poller

Giữ httpx.AsyncClient: dự án đã có HTTPX, Bot API là HTTP/JSON và bot cần một nhóm method nhỏ. Dùng một client có vòng đời rõ, timeout/backoff giới hạn và adapter kiểm tra response ok. Chỉ cân nhắc aiogram nếu thêm nhiều loại update, callback/router hoặc FSM. Aiogram có dispatcher/router và polling, nhưng không tự giải quyết hàng đợi bền, singleton hay exactly-once. Tài liệu: [HTTPX async](https://www.python-httpx.org/async/) và [aiogram dispatcher](https://docs.aiogram.dev/en/latest/dispatcher/).

Một token chỉ có một poller. Giữ runtime embedded để tương thích, nhưng triển khai ổn định nên dùng worker riêng qua `scripts/start-telegram.ps1`. Khóa hệ điều hành cạnh file state tránh hai process cùng host polling đồng thời; khóa file trên từng máy không phối hợp giữa nhiều host. Quotas cũng nằm trong RAM của worker, reset khi restart và không chia sẻ giữa nhiều máy. Vì vậy triển khai một worker cho mỗi token, kể cả khi API có nhiều Uvicorn worker hoặc nhiều host.

getUpdates và webhook loại trừ lẫn nhau. Bản hiện tại chỉ dùng long polling outbound qua HTTPS; Cloudflare Tunnel phục vụ Astro Fi web và không cần webhook route. Webhook chưa được triển khai; muốn thêm sau này cần HTTPS, kiểm tra `X-Telegram-Bot-Api-Secret-Token`, hàng đợi/idempotency, cấu hình deploy và kiểm thử chuyển chế độ. Tham chiếu: [Bot API getUpdates/setWebhook](https://core.telegram.org/bots/api#getupdates), [FAQ về polling và webhook](https://core.telegram.org/bots/faq#how-do-i-get-updates).

## Bền vững, chống lặp và QoS

Lưu `update_id` có ràng buộc duy nhất và ghi update vào SQLite trước khi gửi offset để Telegram xác nhận. Worker chỉ claim tối đa `TELEGRAM_CONCURRENCY` việc cùng lúc (mặc định 4); `TELEGRAM_QUEUE_SIZE=64` giới hạn hàng đợi thường. Hai slot dự trữ cho lệnh điều khiển như `/cancel`, `/new`, `/reset` và nút tạo câu hỏi mới; worker xử lý điều khiển đang chờ trước câu hỏi. `/cancel`, `/new` và nút câu hỏi mới hủy truy vấn đang chạy, đồng thời đánh dấu câu hỏi cùng chat đã nhận trước đó trong queue là cancelled theo thời điểm tạo record. Nếu intake FIFO đã chạm QueueFull, update điều khiển mới vẫn có thể phải chờ; poller backpressure khoảng một giây rồi thử lại, không xác nhận offset của update chưa lưu. Telegram chỉ giữ update tối đa 24 giờ. Xem quy tắc offset trong [Bot API](https://core.telegram.org/bots/api#getupdates).

update_id giúp chống xử lý lặp ở ứng dụng, nhưng không đảm bảo exactly-once cho câu trả lời: Telegram có thể nhận sendMessage trong khi response bị mất trước khi bot ghi trạng thái hoàn tất. Chính sách hiện tại đánh dấu update đang xử lý là failed sau crash và không tự chạy lại query/gửi tin mơ hồ; payload bị scrub khi kết thúc. Mặc định: tối đa 5 lượt/chat/phút, 4 việc đang xử lý, 64 việc chờ, query timeout 90 giây. Giới hạn 30 lượt/phút và 500/ngày là budget trong RAM của worker, reset khi restart; chúng không phải quota bền vững hay quota dùng chung nhiều process/máy. FAQ Telegram khuyến nghị tránh gửi quá một tin/chat/giây và nêu khoảng 30 tin/giây cho broadcast; tuân thủ retry_after khi nhận 429.

Watchlist được lưu qua restart; `/watch clear` xóa danh sách. Watchlist không phát cảnh báo giá hay tin tự động. State nằm trong file `.runtime/telegram/state-<bot_id>.sqlite3`, với file `.lock` và `.status.json` cùng tên gốc để namespace từng bot. Payload update bị xóa ngay khi update hoàn tất, lỗi hoặc bị ngắt; tombstone trạng thái và update ID được giữ tối đa 30 ngày để khử lặp rồi prune định kỳ mỗi giờ. Không ghi câu hỏi, update JSON, token hoặc Telegram request URL vào log.

## Pipeline dùng chung và ngữ cảnh hội thoại

Câu hỏi văn bản được gửi nguyên văn tới `POST /api/v1/query/stream` cùng `conversation_id`, `client_turn_id` và `X-Conversation-Key`. Telegram hiển thị cùng result, status, warnings, nguồn và progress SSE như web; adapter không nối câu hỏi với câu trả lời cũ và không chèn văn xuôi của bot vào prompt. Backend chỉ dùng tối đa sáu lượt trước đủ điều kiện để phân giải follow-up có cấu trúc. `/price` tiếp tục đọc SSI capture qua route cache-only, còn `/portfolio` chỉ mở trang web.

Bot tạo một capability ngẫu nhiên riêng cho mỗi chat riêng, lưu capability cùng `conversation_id` trong SQLite state cục bộ để có thể tiếp tục sau khi worker restart. Backend chỉ lưu hash capability làm quyền sở hữu; API không dựa vào `X-User-ID` để cấp quyền. Vì capability là bí mật có thể mở lịch sử hội thoại, bảo vệ file SQLite như credential và không sao chép nội dung file vào ticket/log. ID lượt gửi được tạo xác định từ bot, chat, conversation và Telegram `update_id`, nên xử lý lại cùng update dùng cùng idempotency key. Bot không thử lại query sau lỗi stream không rõ kết quả để tránh chạy/lưu một lượt hai lần.

Backend lưu câu hỏi và kết quả của các lượt trong database lịch sử hội thoại; không có TTL Telegram riêng. `/new` và alias `/reset` hủy công việc cũ, yêu cầu API xóa conversation, rồi xóa capability và binding cục bộ. Nếu API chưa xóa được phiên cũ, bot báo lỗi và giữ binding để người dùng có thể thử lại. Xóa conversation không nhất thiết thu hồi các trace/evidence link công khai đã tạo trước đó; các link này là bearer link và có thể còn hoạt động theo retention của trace store. Watchlist độc lập và không bị `/new` xóa.

## Riêng tư, bằng chứng và tiến độ

Chỉ xử lý chat.type=private; mặc định bỏ qua group/channel. TELEGRAM_ALLOWED_CHAT_IDS là allowlist tùy chọn; để trống nghĩa là mọi chat riêng có thể mở bot, nên phải có quota và từ chối lạm dụng. Privacy Mode giảm các tin group Telegram chuyển đến bot nhưng không thay kiểm tra private-only trong ứng dụng. Bot API chính thức không hỗ trợ Secret Chats, nên Telegram DM không phải nơi nhập credential hay OTP. Token bot là mật khẩu và bắt buộc nằm trong path của HTTPS Bot API request; logger, exception handler, proxy và telemetry phải lọc URL/path, không log exception đầy đủ chứa request URL. Tham chiếu: [privacy mode](https://core.telegram.org/bots/features#privacy-mode), [Bot API authorization](https://core.telegram.org/bots/api#authorizing-your-bot), [token security](https://core.telegram.org/bots/tutorial#obtain-your-bot-token), [Secret Chats trong Bot API](https://core.telegram.org/api/bots/ids#secret-chats).

Trước khi ghi update hoặc gọi query, nhận diện trường credential rõ như apiKey, apiSecret, ConsumerSecret, privateKey, accessToken, refreshToken, OTP/TOTP hoặc mã xác minh trong ngữ cảnh đăng nhập. Từ chối mà không lặp lại giá trị. Không chặn câu hỏi tài chính bình thường chỉ vì có số hoặc mã cổ phiếu. Từ chối yêu cầu số dư/vị thế cá nhân trước khi gửi backend; không ánh xạ Telegram chat vào demo user hoặc credential profile.

Tiến độ của phân tích lấy từ `POST /api/v1/query/stream`: chỉ chuyển tiếp stage, nhãn và warning công khai phát từ backend. SSE comment heartbeat chỉ giữ kết nối mở, không tạo bước tiến độ hiển thị. Không tạo phần trăm, token-by-token answer hoặc animation giả. Result giữ status partial/error và cảnh báo fallback LLM thay vì trình bày chúng như câu trả lời hoàn tất. `/price` là đọc capture và không có tiến độ phân tích. Telegram có thể nhận tối đa bốn tin cho một câu trả lời dài; status/warnings và nút mở evidence được giữ rõ, còn trang evidence hiển thị toàn bộ câu trả lời. Tham chiếu: [SSE của chat web](../chat-interface.md) và [Bot API](https://core.telegram.org/bots/api).

Evidence trace link chỉ dành cho nghiên cứu thị trường/tin tức công khai. Route `/api/v1/traces/{trace_id}` và `/api/v1/evidence/{trace_id}` không kiểm tra user ID; ai có URL đều đọc được, nên URL là bearer link chứ không phải quyền truy cập. Trace ID query hiện là UUID ngẫu nhiên 128 bit; route giá cache dùng token ngẫu nhiên 96 bit. Dù ID khó đoán hơn, không gắn trace của câu hỏi riêng tư hoặc portfolio cá nhân. Link web chung lấy từ `TELEGRAM_WEB_URL`, không nhúng token/session. Trang `/evidence/{trace_id}` hiển thị câu trả lời đầy đủ cùng claims, nguồn và cảnh báo.

Bot chỉ xử lý chat riêng và tin nhắn văn bản; update group/channel, ảnh/voice và loại nội dung không hỗ trợ bị bỏ qua hoặc được hướng dẫn dùng văn bản. Lệnh `/fundamental` chưa có trong parser; lệnh slash chưa hỗ trợ trả hướng dẫn, không được mô tả như tính năng đang hoạt động. Chưa triển khai webhook, truy vấn danh mục/số dư SSI Trading, hay cảnh báo nền từ watchlist. `/portfolio` chỉ mở web; `/watch` lưu danh sách để tra cứu thủ công.

## Cổng chấp nhận trước live test

- Mock/offline không truy cập mạng; kiểm tra update trùng, crash/replay, queue đầy, timeout/cancel SSE, idempotency, capability tách theo chat, `/new`, 429/backoff và logger không lộ token/capability.
- Một token chỉ có một poller; binding Telegram và watchlist tách theo chat và sống qua restart. Backend history chỉ được xóa khi `/new` hoặc `/reset` thành công.
- `/price` chỉ đọc SSI quote đã persist qua route cache-only; không gọi provider hay thay giá mẫu, và báo rõ nếu thiếu capture. `/refresh` mới gọi query pipeline với `force_refresh=true`.
- Từ chối group, allowlist sai, SSI credential/OTP và portfolio cá nhân; vẫn nhận câu hỏi thị trường bình thường.
- Progress gắn với sequence/stage/state từ SSE; hủy đóng query backend; kết quả giữ nguồn/bằng chứng và trạng thái dữ liệu.
- Chỉ bắt đầu smoke test live sau khi người dùng tự nhập token vào .env và yêu cầu chạy live test.
