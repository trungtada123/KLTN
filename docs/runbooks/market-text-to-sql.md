# Market Text-to-SQL hiện hành

Chat chính dùng SQL theo câu hỏi từ ngày 17/11/2026. Executor typed cũ còn để
tương thích/kiểm thử, không phải đường Market của chat chính. Không cam kết model
luôn đúng hoặc trả lời được câu hỏi thiếu dữ liệu trong nguồn.

## Thực thi

Orchestrator giao yêu cầu Market bằng ngôn ngữ tự nhiên. Market thuần giữ câu hỏi
gốc và diễn giải ngữ cảnh; mixed plan chỉ chuyển phần Market. Một task `query`
có thể chứa nhiều chỉ tiêu và lọc/xếp hạng toàn thị trường không cần một mã.

Model SQL nhận sáu bảng Market công khai (instruments, price_bars, quote_events,
market_features, market_fundamentals, market_data_revisions), đầy đủ cột/kiểu/join/
đơn vị, ý nghĩa chỉ tiêu và calendar_anchor. Hệ thống không truy vấn các dòng mẫu
trước khi sinh, rà soát hoặc sửa SQL. Không ép một metric, không chọn trước
ngày toán hạng và không bắt SQL chỉ lấy inputs cho Python. AI tự tạo SELECT/CTE,
join, window, aggregate và công thức; một lượt model rà lại candidate theo câu hỏi.
Các cột Market như available_at, provider và revision được cung cấp khi bảng có
cột đó. available_at/retrieved_at là thời điểm quan sát/khả dụng, không phải ngày
giao dịch. Các bảng tài khoản/danh mục/credentials và cấu hình bí mật không được
cung cấp. Slot metric/entity/time_scope cũ không còn chặn tác vụ query; điều kiện
được giữ trong câu hỏi tự nhiên và lời bổ sung thật của người dùng.

Server giữ ranh giới nguồn và quyền đọc: snapshot lịch sử, mốc live observations
riêng, AST/lineage, transaction read-only, timeout và row cap. CROSS JOIN scalar
aggregates và các hàm thống kê CORR/COVAR/PERCENTILE/REGR được hỗ trợ. Không cho
đọc tài khoản/danh mục/bảng riêng, schema hệ thống, file/network hoặc ghi dữ liệu.
LATERAL đọc dữ liệu cũng được hỗ trợ.
Hàm thuần đọc định dạng ngày (TO_CHAR), nối/cắt/độ dài chuỗi, STRING_AGG và
BOOL_AND/BOOL_OR cũng được hỗ trợ; đây là phép toán cho model tự kết hợp,
không phải bộ SQL dựng sẵn.
Quan sát live nhận revision đã published tại cutoff, kể cả revision ngoài manifest
giá lịch sử; snapshot được chọn rõ vẫn
giữ manifest bất biến. Dữ liệu nguồn revision công khai vẫn nối được với các
quan sát hiện tại; không chuyển sang nguồn tài khoản người dùng.

AST/lỗi truy vấn PG có thể sửa được sẽ cho model sửa tối đa một lần. Savepoint
rollback câu lỗi rồi chạy candidate mới trong cùng transaction read-only. Chỉ
mã lỗi và mô tả an toàn được gửi lại, không gửi exception thô hoặc tham số DB.
Kiểm cột AST có thể chỉ rõ tên cột thiếu/không rõ từ chính model query và schema
công khai, trước khi chèn projection vật lý, để model sửa CTE/join đúng chỗ.
Kết quả quá row/byte cap được báo giới hạn, không tự cắt bớt rồi báo hoàn tất.

UI hiển thị bảng nhiều cột từ SQL thực chạy, cùng giả định và mốc nguồn. AI cuối
nhận câu hỏi và evidence từ các ô SQL. Nhãn `read_only_sql_execution` chứng minh
truy vấn đã chạy, không tự chứng minh đúng mọi ý nghĩa nghiệp vụ. Summary có
ngân sách riêng; bảng đầy đủ vẫn được giữ và có thông báo khi summary chỉ một phần.

Khi cấu hình `GEMINI_MARKET_FALLBACK_MODEL`, bước hiểu câu hỏi Thị trường rõ
ràng, sinh SQL, rà SQL và sửa SQL có thể thử một model khác nếu model chính
gặp lỗi dịch vụ tạm thời. Bước rà dùng lại bản SQL ban đầu. Trace SQL ghi
model và trạng thái của từng lần gọi theo bước. Trace cũng giữ
`sql_origin=model`, `initial_sql`, `raw_sql`, `model_review`, SQL thực thi và lineage.
Nếu SQL đã đáp ứng yêu cầu, model rà chỉ cần trả quyết định chấp nhận. Nếu còn
lỗi, model phải trả truy vấn sửa đầy đủ. Khi cả hai model chưa rà được, lượt hỏi
chung dừng trước bước thực thi và chỉ rõ bước đã gián đoạn.
Lỗi AI có reason riêng `market_ai_unavailable` hoặc `market_ai_rate_limited`;
không đánh đồng với thiếu dữ liệu thị trường hoặc lỗi snapshot.
Thiếu dữ liệu không được điền 0 hoặc thay giá phiên cũ thành hôm nay.
NULL/kết quả rỗng có evidence bắt buộc ở bước tổng hợp. Với lượt chỉ hỏi Thị
trường đã chạy SQL thành công và có dòng kết quả, lỗi ở AI cuối giữ kết quả và
hiện lưu ý phần diễn giải chưa hoàn tất. Trace timeout giữ phase
của đúng lượt, không lấy trace từ một request khác.

Ngân sách mặc định: cả lượt 90 giây (`GEMINI_POOL_TURN_TIMEOUT_SECONDS`), request
model 24 giây, kết nối tối đa 5 giây và mỗi SQL 5 giây. Mốc ngày dùng giờ Việt Nam.
Tổng hợp cuối dùng cùng cấu hình ngân sách request model (không còn cắt cứng
8 giây) và không vượt deadline toàn lượt. Runtime dành tối đa 30% thời gian còn
lại, không quá một request, cho bước này khi câu Market có thêm nhánh khác.
Tiến độ hiển thị riêng bước sinh/rà/thực thi/sửa SQL. Chẩn đoán provider chỉ giữ
mã HTTP và loại lỗi transport, không giữ nội dung response nhạy cảm.

## Tái lập kiểm tra

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Verify.ps1
. .\scripts\financial-r2\Common.ps1
$chatContext = Get-MainR2Context
wsl.exe -d $chatContext.Distro -u root --cd $chatContext.LinuxRepo --exec $chatContext.Python "$($chatContext.LinuxRepo)/scripts/qa/check_question_led_chat.py"
node scripts/qa/check_question_led_chat_browser.mjs
# Matrix câu HPG đầu tháng, công thức mới, followup, toàn thị trường, join, thiếu ngày và nguồn:
wsl.exe -d $chatContext.Distro -u root --cd $chatContext.LinuxRepo --exec $chatContext.Python "$($chatContext.LinuxRepo)/scripts/qa/check_question_led_matrix.py"
```

HTTP check gọi model thật, kiểm một query nhiều chỉ tiêu và AI cuối, đối chiếu
sáu giá trị với API cùng snapshot. Browser check cần Playwright/Chrome của môi
trường QA (`.runtime/qa-browser`), không phải dependency chạy ứng dụng. Script chỉ
xóa hội thoại QA do nó tạo. Receipt: `artifacts/qa/question-led-market/`.
HTTP/matrix receipt phân biệt `sql_verified` (đã đối chiếu kết quả nguồn độc
lập) và `verified` (cả chat/tổng hợp đạt). SQL đúng nhưng tổng hợp lỗi vẫn khiến
script thoát khác 0; không coi partial là nghiệm thu thành công.

Probe độc lập: `probe_question_led_market_sql.py --question "..."`, có tùy chọn
`--calendar-anchor` cho ca thiếu ngày kiểm soát. `verify_question_led_examples.py`
đối chiếu các ví dụ đã chụp với API snapshot, không thay HTTP/browser check.

Các script reasoning typed cũ kiểm claim một metric, không phù hợp verifier bảng
SQL mới. Xem [nhật ký triển khai](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/research/question-led-market-sql-20261117.md)
cho ca lỗi và phần còn đang nghiệm thu.

Đối chiếu lại công thức/followup từ receipt đã lưu, không gọi model mới:

```powershell
wsl.exe -d $chatContext.Distro -u root --cd $chatContext.LinuxRepo --exec $chatContext.Python "$($chatContext.LinuxRepo)/scripts/qa/verify_question_led_examples.py" --matrix artifacts/qa/question-led-market/matrix-20261117T145150997722.json
```

Lệnh lưu receipt kiểm độc lập riêng và giữ nguyên lịch sử lượt chạy ban đầu.
