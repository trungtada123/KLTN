# Kiểm chứng chat ngày 17/11/2026

Tài liệu này cập nhật trạng thái hiện hành, thay cho các mục còn chờ trong nhật
ký `chat-orchestrator-audit-20261116.md`. Portfolio chỉ được thảo luận.

Đã hoàn tất đợt rà soát và sửa luồng chat trong hợp đồng được hỗ trợ; bảng dưới
ghi bằng chứng cho từng yêu cầu. Không đồng nghĩa mọi câu hỏi tự do đều giải được.

## Lỗi người dùng phát hiện sau nghiệm thu

Trace `aq_933750e68e9d41ebb713b3e8e0a8c825`: “Giá của HPG hôm nay so với đầu
tháng đã biến động bao nhiêu rồi” trả partial trước SQL. Planner tạo return với
comparison gồm 01/11 và 17/11 nhưng `_window` chưa hỗ trợ comparison cho return,
gây `MarketSqlResultError: Unresolved time scope cannot execute SQL`. Ngày 01/11
là Chủ nhật; không được coi đầu tháng là yêu cầu giá đúng ngày lịch này.

Đã bổ sung return hai mốc ngày chính xác; chuẩn hóa câu so với đầu tháng hiện
tại thành calendar_period + baseline=interval_start. Chọn phiên đầu có dữ liệu
trong tháng, giữ chính xác ngày đích; thiếu giá đóng cửa ngày đích thì NO_DATA,
không tự lùi ngày. Date range/ngày viết rõ vẫn giữ mốc chính xác. Đây là so sánh
giá đóng cửa phiên đầu tháng, không phải return từ cuối tháng trước.

Đã sửa nhãn progress thất bại và mô tả evidence Market trên UI. Thêm regression
cho comparison, ngày đầu không có phiên, ngày đích thiếu, planner binding và
render hai giá đầu vào. Nhóm backend liên quan đạt 132 test trước bổ sung test
format; runtime/binding chạy lại đạt 58 sau bổ sung test format. Frontend 100
đạt và build đạt. Đây là kiểm theo phạm vi sửa, không thay kết quả full-suite cũ.

Receipt `live-reasoning-20261117T121114244767.json`: đúng câu hỏi qua HTTP/model
thật đạt, kiểm độc lập phần trăm và hai ngày đầu vào, có synthesis. Giá nguồn
HPG: 20.400 ngày 02/11 → 21.000 ngày 17/11, tăng 2,941176…%, hiển thị +2,94%.
Phản hồi cũ được giữ nguyên làm trace lỗi; hỏi lại tạo lượt với bản sửa hiện hành.

| Yêu cầu | Thực hiện và bằng chứng |
|---|---|
| Orchestrator phân loại và giao nhiệm vụ | Launcher bật router=ai, SQL engine=text_to_sql, synthesis=true. QueryPlan kiểm hợp đồng, thiếu trường thì làm rõ. `test_ai_query_runtime.py` kiểm HTTP/stream/history và quyền sở hữu. Legacy/shadow là cấu hình rollback chủ động. |
| Chạy song song theo dependency | `plan_execution.py` chạy DAG; mỗi task chỉ chờ dependency, có deadline và cancellation. `test_plan_execution.py` kiểm nhánh độc lập chậm, dependency và executor đổi task_id/service. |
| Market biết schema công khai | Prompt gồm cả năm bảng instruments, price_bars, quote_events, market_features, market_fundamentals và metric catalog: cột, kiểu, join, grain, đơn vị, phép tổng hợp và tham số. `test_market_sql_generation.py` kiểm độ đầy đủ. |
| Cô lập dữ liệu khỏi model SQL | Intent dựng từ trường typed; không chuyển prose câu hỏi, expression, nhãn, lịch sử, owner/document ID, credentials, private schema, dòng DB hay kết quả tác nhân khác. Test sentinel kiểm metadata và prose. Orchestrator/AI cuối vẫn nhận câu hỏi gốc theo nhiệm vụ. |
| SQL và phép tính được xác minh | AST/allowlist/lineage, projection server và transaction PostgreSQL read-only; đối chiếu input/aggregate. Return, SMA/RSI và subtraction tính từ nguồn. `test_market_agent_pipeline.py` kiểm SQL thật và chặn private_canary; gateway được kiểm soát trong integration test. |
| Snapshot không mất khi backfill | Tra bản full-market đã công bố trực tiếp từ DB, lọc as_of; không dựa vào con trỏ heartbeat. Không có bản phù hợp thì source_limited. Quote/fundamental là observations. Unit và PostgreSQL kiểm ready/backfilling. |
| Tổng hợp với câu hỏi gốc | Projector chỉ đưa evidence theo allowlist; kiểm ref/số liệu/ngày/đơn vị. Dành thời gian cho synthesis; lỗi thì giữ kết quả nhánh và cảnh báo. Tóm tắt thiếu một phần phải nói rõ. |
| Giải thích và UI | General không có quyền DB/history, không tạo claim thị trường. UI phân biệt giải thích với số liệu; SSE phản ánh General và synthesis thực chạy. Browser QA kiểm desktop/mobile và không còn chip chạy sau hoàn tất. |

## Thay đổi chính

Đã bổ sung catalog đầy đủ và ngăn prose riêng tư đi vào prompt SQL. Daily close
mặc định nay chạy candidate AI qua kiểm SQL, thay vì luôn dùng SQL mẫu. Recovery
đặc thù vẫn có trace. Fundamentals không sao chép revision lịch sử không liên quan.

Đã thay scheduler wave bằng DAG, thêm General thực, bật synthesis và dành deadline
cho bước cuối. UI General có phần riêng; không hiển thị placeholder thiếu News.

Đã sửa lỗi gom mọi revision vượt row budget bằng snapshot công bố. Sửa tiếp ca
heartbeat mất con trỏ khi cập nhật ngày mới: publication trong DB là nguồn xác định
snapshot. Renderer báo rõ collector đang cập nhật và đang dùng snapshot đã công bố.

## Evidence model thật

Thư mục `artifacts/qa/chat-orchestrator-audit-20261116/`:

- `live-cache.json`: close VGI/HPG khớp lịch sử, có synthesis.
- `live-reasoning-143936.json`: SMA10, return hai ngày và so sánh HPG/FPT đạt.
- `live-reasoning-144936.json`: khái niệm và lời chào đạt.
- `live-reasoning-20261116T152031994029.json`: close + RSI14 đạt.
- `live-reasoning-20261117T114909822882.json`: thất bại do snapshot khi backfill;
  giữ làm bằng chứng lỗi, không tính pass.
- `live-reasoning-20261117T115821996529.json`: sau sửa snapshot, close + RSI14
  và giải thích SMA đều verified qua HTTP thật, có synthesis.
- `live-reasoning-20261117T120139660027.json`: API đã nạp bản sửa cuối, close +
  RSI14 tiếp tục verified, cả hai task complete, có synthesis và không warnings.
- `browser/report.json`, `desktop.png`, `mobile.png`: browser QA.

Sau khi nạp bản sửa cuối, browser QA chạy lại đạt 8/8, không lỗi JavaScript:
stream, General, synthesis, chip trạng thái, desktop và mobile đều được kiểm.

Provider có các lượt 503/timeout được giữ trong receipt; không tính chúng là pass.
Script chỉ xóa hội thoại QA do chính nó tạo. Không suy ra model luôn đúng từ các ca đạt.

## Tái lập và giới hạn

[Runbook chat](../runbooks/chat-orchestrator.md) ghi cấu hình, flow, ranh giới prompt,
SQL và lệnh kiểm. `scripts/qa/Verify.ps1` chạy offline backend, PostgreSQL ETL/chat,
frontend/admin test và build. Summary/JUnit trong `artifacts/qa/portable-check/`,
`market-etl-postgres/`, `chat-market-postgres/` phải được đọc theo lượt mới nhất.

Sau thay đổi ngày 17/11, runtime + MarketTaskService đạt 65 test. Lượt Verify
hoàn tất lúc khoảng 19:01: backend 2.584 đạt / 19 skip (0 lỗi), PostgreSQL ETL
36 đạt, PostgreSQL chat 6 đạt, frontend 99 đạt và admin 6 đạt; cả hai build đạt.
Các ca PostgreSQL bị skip ở runner offline đã được runner riêng thực thi.

Giới hạn: 4 task/plan, 8 entity/task, một metric mỗi Market task. Các yêu cầu ngoài
hợp đồng cần làm rõ hoặc báo giới hạn. RSI động dùng simple-mean gain/loss, không
phải Wilder. Không điền dữ liệu thiếu thành 0; không hứa đúng mọi câu hỏi tự do.
Phạm vi cổ phiếu không mở sang phái sinh. Kiểm thử không bảo đảm bảo mật tuyệt đối.
