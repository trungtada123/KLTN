# Luồng chat, orchestrator và Agent Market

Nhánh Market đã đổi sang SQL theo câu hỏi ngày 17/11; hướng dẫn hiện hành tại
[Market Text-to-SQL](market-text-to-sql.md). Các đoạn dưới về slots một metric,
ẩn prose/sample và phép tính Python mô tả executor typed cũ còn để tương thích,
không còn là đường Market của chat chính. Luồng Orchestrator/News/BCTC/General
vẫn áp dụng; verifier claim typed cũ không kiểm được bảng nhiều cột mới.

Luồng chính khi chạy bằng `Start.ps1`:

```mermaid
flowchart LR
    Q[Câu hỏi trong hội thoại đã xác thực quyền sở hữu] --> O[AI orchestrator tạo QueryPlan]
    O --> D[Thực thi DAG, các nhánh độc lập chạy song song]
    D --> M[Market: schema công khai → AI SQL → kiểm định → PostgreSQL chỉ đọc]
    D --> N[News: nguồn tin và bằng chứng]
    D --> F[BCTC: tài liệu trong phạm vi được phép]
    D --> G[General: giải thích khái niệm]
    M --> E[Kết quả có kiểu, coverage và trạng thái từng nhánh]
    N --> E
    F --> E
    G --> E
    E --> A[AI cuối: câu hỏi gốc + kết quả đã tổng hợp]
    A --> R[Kiểm ref, số liệu, đơn vị và độ phủ → câu trả lời]
```

Task phụ thuộc chạy khi đủ kết quả của chính các dependency, không chờ một nhánh
không liên quan. Có deadline chung; một nhánh lỗi không xóa kết quả đúng từ nhánh
khác. Hệ thống dành một phần thời gian còn lại cho AI cuối. Thiếu slots thì làm
rõ đúng phần còn thiếu, không tự đoán dữ liệu.

## Cấu hình và khởi động

ETL/biểu đồ chạy được khi chưa có Gemini. Chat AI cần `LLM_ENABLED=true` và khóa
Gemini server hoặc credential pool hợp lệ theo cấu hình dự án. Không đưa khóa
vào frontend hay `VITE_*`. Luồng chat chuẩn dùng:

```dotenv
QUERY_ROUTER_MODE=ai
MARKET_QUERY_ENGINE=text_to_sql
QUERY_SYNTHESIS_ENABLED=true
```

`Start.ps1` áp dụng ba chế độ trên. Khi chạy API trực tiếp bằng uvicorn, phải kiểm
cấu hình `.env` của chính máy; các flag legacy/shadow vẫn tồn tại cho rollback
có chủ đích. Cấu hình mẫu và mặc định synthesis đã bật bước AI cuối.

Frontend tạo hội thoại và giữ X-Conversation-Key. Server kiểm quyền trước khi
đọc lịch sử/kết quả; key này không được đưa vào model. Không cần tài khoản SSI
Trading hoặc OTP để hỏi dữ liệu Market đã thu thập.

## Model SQL được biết gì?

Prompt SQL chỉ chứa ý định Market dựng lại từ các trường có cấu trúc: ticker, operation, chỉ tiêu,
phạm vi ngày/phiên, tham số tính toán và metadata availability cần thiết. Có từ
điển PostgreSQL cho cả năm bảng logic:

- instruments: mã, sàn, tên doanh nghiệp, ngành, tiền tệ và khóa nối.
- price_bars: thời gian/khung nến, OHLCV, giá trị giao dịch, adjustment_type.
- quote_events: thời điểm giao dịch, giá, khối lượng lũy kế và loại quan sát.
- market_features: SMA, RSI, MACD, signal, return_1d, volatility20 và thời gian.
- market_fundamentals: P/E, P/B, EPS, ROE, vốn hóa, dividend_yield và ngày dữ liệu.

Metadata gồm cột, kiểu dữ liệu, nullable, quan hệ nối, grain, ý nghĩa, đơn vị và
quy tắc tổng hợp của chỉ tiêu. Grain/unique keys mô tả các cột logic thực sự được
phép thấy, không yêu cầu model tự dedup revision. Có schema không có nghĩa có
đủ giá trị thực tế: NULL/thiếu phiên/thiếu chỉ tiêu được kiểm trong DB.

Không gửi vào model SQL: dòng DB hoặc giá mẫu/kết quả đã truy vấn, credentials,
URL DB, khóa API, danh mục cá nhân, lịch sử hội thoại đầy đủ, nội dung PDF riêng,
document_id, owner ID, field_provenance, unverified_hints hoặc ID bản dựng nội bộ.
Các kết quả News/BCTC/General không được nối vào prompt SQL. Không chuyển tiếp
văn bản câu hỏi, expression hay nhãn tự do cho model SQL. Câu hỏi gốc vẫn được
Orchestrator và AI tổng hợp sử dụng; ranh giới này chỉ áp dụng cho bước tạo SQL.

## SQL và tính toán được kiểm như thế nào?

AI trả một SELECT/CTE chỉ đọc. Server kiểm AST, bảng/cột/function được phép,
lineage, độ phức tạp và giới hạn số dòng; chặn bảng riêng, schema hệ thống,
file/network, writes và hàm có side effect. SQL được gắn vào projection do server
sở hữu: provider, universe, revisions, as-of, snapshot và adjustment đã được ghim
trước. Transaction PostgreSQL READ ONLY, có timeout và giới hạn kết quả.

Lịch sử/chỉ báo mặc định tra trực tiếp snapshot full-market đã xuất bản trong DB,
kể cả khi heartbeat của collector tạm mất con trỏ lúc backfill; không sao chép
mọi revision thành snapshot mới cho mỗi câu hỏi. Snapshot/as-of được chọn rõ
vẫn được tôn trọng. Realtime và fundamentals không bị coi là snapshot giá bất
biến; không bịa cơ sở revision cho các quan sát không có revision. Khi chưa có
snapshot đã công bố phù hợp mốc as-of, trả source_limited thay vì gom mọi revision.

SQL aggregate có thể tính avg/sum/min/max theo hợp đồng. Return, SMA/RSI có kỳ
và phép trừ dùng đúng các dòng SQL đầu vào rồi tính bằng Decimal ở ứng dụng,
đối chiếu với source reference. Không coi câu SQL chạy được là đủ chứng minh
câu trả lời đúng. Giá đóng cửa thông thường đi qua AI SQL; các đường recovery,
nguồn thiếu và phép tính đặc thù có typed SQL, được ghi rõ trong trace.

Các giới hạn hiện hành: tối đa 4 task/plan, 8 entity/task, một chỉ tiêu cho mỗi
Market task SQL; nhiều chỉ tiêu phải tách task. Chỉ khung daily đã catalogued và
các loại quan sát có trong kho được hỗ trợ; không tự biến daily thành giá phút.
Không hứa sinh SQL đúng cho mọi phép tính tự do ngoài hợp đồng task. Không đủ
khả năng/nguồn thì làm rõ hoặc trả source_limited, không bịa cột hay số liệu.

## AI cuối và lỗi nguồn

AI cuối nhận câu hỏi gốc và các fact/đoạn kết quả được chiếu theo allowlist.
Số liệu, ngày, đơn vị và nguồn được điền từ ref đã kiểm; model không tự viết giá
mới. General chỉ giải thích khái niệm, không cấp claim số liệu thị trường.
Giải thích được phân biệt với dữ liệu SQL. Nội dung BCTC chỉ xử lý sau kiểm quyền
ở nhánh BCTC; không chuyển nội dung đó sang AI tạo SQL.

Nếu tóm tắt bị giới hạn số fact (ví dụ lịch sử dài), phải nói rõ tóm tắt chỉ là
một phần và giữ toàn bộ kết quả nhánh/bảng/chuỗi ở dưới. Nếu final AI lỗi hoặc
không đủ thời gian, giữ kết quả nhánh đã kiểm và ghi warning, không đánh dấu
rằng đã có synthesis thành công. HTTP 503/timeout/quota của provider không được
biến thành kết quả đúng hoặc thông tin thiếu dữ liệu thị trường.

## Kiểm tra lại

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Verify.ps1
```

Lệnh kiểm offline backend, ETL/PostgreSQL, SQL/private-canary trong schema riêng,
frontend/admin test và build. Các ca schema QA chỉ xóa dữ liệu do chính test tạo.

Với app đã chạy, dùng host Python WSL mà Setup đã ghi để kiểm có gọi AI thật:

```powershell
. .\scripts\financial-r2\Common.ps1
$chatContext = Get-MainR2Context
wsl.exe -d $chatContext.Distro -u root --cd "$($chatContext.LinuxRepo)/backend" --exec $chatContext.Python "$($chatContext.LinuxRepo)/scripts/qa/check_full_market_chat.py" --require-synthesis --output artifacts/qa/chat-live-cache.json
# Chạy matrix khi quota còn đủ; mặc định gọi đủ các case:
wsl.exe -d $chatContext.Distro -u root --cd "$($chatContext.LinuxRepo)/backend" --exec $chatContext.Python "$($chatContext.LinuxRepo)/scripts/qa/check_market_reasoning_chat.py"
```

Các script tạo và xóa đúng hội thoại QA của chúng, lưu cả ca lỗi, đối chiếu kết
quả với kho giá. Chúng không thay thế kiểm thử bảo mật hoặc chứng minh model
luôn chính xác. Provider có thể 503/hết quota; kiểm response/warnings và từng
lượt bằng chứng, không chỉ nhìn exit code của lượt thử lại.

Hai script mặc định gọi API ở 8000, không yêu cầu venv Windows hoặc frontend
đang mở. Có thể đổi `--base-url` để kiểm thêm proxy frontend. Matrix hỗ trợ
`--case sma10`, `return`, `compare`, `parallel_indicators`, `concept`, `greeting`;
lặp `--case` để chọn nhiều ca. Chừa quota giữa các lượt và giữ cả bằng chứng
thất bại. Các file matrix có timestamp riêng để tránh ghi đè lượt trước.

`--case month_to_date` kiểm câu “Giá của HPG hôm nay so với đầu tháng đã biến
động bao nhiêu rồi”: so giá đóng cửa phiên đầu có dữ liệu trong tháng với giá
đóng cửa đúng hôm nay, đồng thời kiểm cả ngày đầu vào. Chỉ chạy ca này khi nguồn
đã có giá đóng cửa hôm nay. Đây không phải return so với giá cuối tháng trước.
