# Kiểm tra orchestrator và Agent Market — 16/11/2026

Đây là nhật ký theo thời gian, có các vấn đề đã được sửa ở lượt sau. Trạng thái
mới nhất: [kiểm chứng ngày 17/11](chat-orchestrator-verification-20261117.md).

Trạng thái: đang kiểm tra; chưa kết luận hoàn tất toàn bộ mục tiêu.

Luồng đã xác nhận trong source: ai_query_runtime gọi query_interpreter để tạo
QueryPlan; execute_query_plan chạy các tác vụ độc lập bằng asyncio.gather,
chờ phụ thuộc nếu cần; các executor market/news/financial trả kết quả có nguồn;
answer_synthesis nhận câu hỏi gốc và evidence đã tổng hợp để chọn nội dung trả lời.
Bước tổng hợp có kiểm chứng ref và fallback sang kết quả nhánh khi model lỗi.

Hai điểm lệch đã sửa:

- Prompt SQL chỉ có bảng/chỉ tiêu đang chọn. Nay cung cấp schema của instruments,
  price_bars, quote_events, market_features, market_fundamentals cùng mô tả toàn
  bộ chỉ tiêu công khai được catalog cho phép. Không gửi bảng credentials, users,
  portfolios, conversations, admin hoặc raw revision metadata.
- Prompt SQL từng gửi nguyên QueryTask, bao gồm document_id, unverified_hints,
  field_provenance và entity_id/mention. Nay chỉ gửi câu hỏi đã tách cho Market,
  ticker, operation, metric, thời gian và các tham số/constraint cần truy vấn;
  bỏ các ID nội bộ từ availability. Không gửi giá mẫu, dòng DB hay kết quả trước
  vào bước tạo SQL. user_id chỉ dùng quota nội bộ, không đi vào prompt.

Launcher chuẩn hiện bật QUERY_SYNTHESIS_ENABLED=true cùng router ai và
market_query_engine=text_to_sql. Không sửa .env. Launch check đã xác nhận ba
cấu hình này và migration hiện hành. Trước sửa synthesis mặc định false nên
không phải mọi lượt chat có bước AI cuối như ý tưởng.

Kiểm chứng bước đầu: 24 test SQL generation đạt; toàn backend offline 2562 đạt,
14 bỏ qua; nhóm runtime/generation/SQL AST 102 test đạt sau sửa launcher.
Bằng chứng ở artifacts/qa/chat-orchestrator-audit-20261116/offline/.
Các số trên là test với gateway kiểm soát, không tự chứng minh model thật luôn
sinh SQL đúng. Không có cam kết chính xác cho mọi câu hỏi bất kỳ.

Còn phải kiểm: SQL PostgreSQL thật với prompt mới; AI thật qua chat và final
synthesis; các đường recovery/fallback; giới hạn tính toán được QueryTask hỗ trợ;
kiểm rằng nội dung riêng không đi từ các nhánh khác vào model tạo SQL.
Câu hỏi người dùng tự nhập vẫn là đầu vào có chủ đích cho AI; việc loại metadata
riêng không có nghĩa tự động xóa mọi bí mật người dùng tự viết trong câu hỏi.


Kiểm AI thật qua HTTP chưa đạt: câu hỏi giá đóng cửa VGI trả partial trước
bước tạo SQL. Probe trực tiếp xác định lỗi `Market query scope exceeds its
immutable row budget`. Scope mặc định đang gom nhiều revision trên toàn kho
rồi cố tạo snapshot truy vấn, vượt ngân sách hàng dù chỉ hỏi một mã. Đây là
lỗi phạm vi dữ liệu hiện hành, chưa phải bằng chứng AI sinh SQL sai. Cần sửa
cách dùng snapshot full-market đã xuất bản cho truy vấn lịch sử mặc định và
kiểm rằng giá realtime không bị ghim nhầm vào snapshot lịch sử.


## Sửa và kiểm lại phạm vi dữ liệu

Lỗi vượt row budget đã được sửa: với bars/features không yêu cầu snapshot/as-of
riêng, autonomous mode dùng snapshot full-market mà collector đã công bố.
Không ghim quote_events vào snapshot lịch sử, không tự thay snapshot/as-of người
dùng đã chọn. Test trước sửa thất bại cho bars/features, sau sửa đạt cả ba nhánh
bars/features/realtime. VGI qua MarketTaskService thật đã trả complete.

Daily close mặc định nay thực thi candidate từ AI SQL thay vì luôn trả SQL mẫu;
reference SQL vẫn đọc nội bộ để kiểm số liệu và không gửi giá nguồn cho model.
Giữ đường typed SQL cho explicit recovery/source-limited và ghi rõ trace.
Một candidate AI thật cho VGI đã được kiểm AST, thực thi read-only và đối chiếu
nguồn thành công. HTTP chat VGI và HPG đều success, có synthesis và giá khớp API
lịch sử. Bằng chứng: live-cache.json; market-sql-*.json.

Đã thêm hai integration test PostgreSQL: candidate hợp lệ chạy qua transaction
read-only và snapshot collector; candidate đọc private_canary bị chặn trước khi
đọc dữ liệu. Prompt không chứa private canary hoặc owner ID. Test dùng schema
qa_chat_* riêng và chỉ xóa schema do test tạo. Chạy lại bằng host Python WSL:
`python scripts/qa/verify_chat_market_postgres.py`.

Orchestrator trước đó chia wave rồi chờ tất cả task trong wave, khiến phép tính
đã đủ operand phải chờ nhánh tin tức không liên quan. Ca tái hiện thất bại trước
sửa và đạt sau sửa. Scheduler nay chạy DAG: mỗi task chỉ chờ dependency của nó,
giữ deadline chung và thứ tự section theo plan, hủy/chờ task con khi request bị
hủy. Executor không được tự đổi task_id/service của section.

Còn đang kiểm matrix chat thật SMA10, return theo hai ngày, so sánh và quote+RSI.
Ca SMA đầu trả ai_query_planner_unavailable trước khi truy vấn, nên không được
đếm là kiểm chứng tính toán thành công. Cần phân biệt provider unavailable với
model SQL sai và vẫn lưu các phản hồi thất bại trong bằng chứng.
Phần general hiện trả lời điều hướng cố định và không có evidence để AI cuối
viết câu trả lời khái niệm; cần đánh giá thêm để đáp ứng đầy đủ luồng chat.


Matrix live lượt sau: SMA10, return theo hai ngày và so sánh HPG/FPT đều success,
đúng kết quả tính độc lập từ kho giá, có final synthesis và không có cảnh báo
fallback. Ca ghép quote+RSI chưa đạt do ai_query_planner_unavailable. Gọi riêng
planner với cùng câu hỏi và context công khai đã nhận HTTP 200, plan hợp lệ;
chưa đủ để kết luận nguyên nhân của lần lỗi qua HTTP chat. Không gộp ca đó vào
kết quả pass. Giữ tất cả lượt ở live-reasoning-*.json.

Backend hiện 2568 test đạt, 16 skip (2 skip mới là các ca PostgreSQL phải chạy
bằng runner riêng); 2/2 ca PostgreSQL SQL/private-canary đã chạy riêng và đạt.
Sau làm rõ metadata grain/unique_keys của schema logic, 79 kiểm thử liên quan
SQL generation, task service, DAG và daily close đã đạt.
