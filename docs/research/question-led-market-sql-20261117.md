# Thay kiến trúc Market bằng Text-to-SQL theo câu hỏi

## Đối chiếu hiện trạng mới nhất

**Chưa nghiệm thu hoàn tất.** Các mục phía dưới là nhật ký theo thời gian; số
test và các mục “còn cần” ở các đoạn cũ không đại diện hiện trạng mới nhất.
Hợp đồng vận hành hiện hành nằm ở
[runbook Market Text-to-SQL](../runbooks/market-text-to-sql.md).

| Yêu cầu | Hiện trạng | Giới hạn cần giữ rõ |
|---|---|---|
| AI hiểu câu hỏi và schema để tự sinh SQL | Sáu bảng công khai, toàn bộ cột vật lý, kiểu, quan hệ, đơn vị và mẫu; không ép entity/metric/time slot cũ cho query | Sample không chứng minh toàn bộ nguồn đầy đủ |
| Truy vấn và tính toán theo yêu cầu | CTE/window/aggregate, nhiều cột, toàn thị trường, CROSS/LATERAL và thống kê; SQL do model sinh và rà lại | SQL chạy được chưa chứng minh luôn đúng ngữ nghĩa |
| Không có SQL mẫu thay thế | Trace giữ initial/reviewed/executed SQL; lỗi AST/PG có thể sửa được cho model sửa tối đa một lần trong savepoint | Provider lỗi được báo lỗi/partial, không gọi fallback mẫu là AI SQL |
| Market công khai, cô lập thông tin riêng | Cho đọc instruments, price_bars, quote_events, market_features, market_fundamentals, market_data_revisions và metadata nguồn | Không cho đọc tài khoản/danh mục/credentials/bảng hệ thống hoặc ghi dữ liệu |
| Nguồn theo đúng mốc | Giá/features theo snapshot; live observations nhận published revisions ngoài manifest tới cutoff; snapshot chọn rõ giữ bất biến | Không dùng giá phiên cũ làm giá hôm nay, không điền thiếu thành 0 |
| Bảng kết quả và tổng hợp có nguồn | Bảng nhiều cột, lineage, giả định, mốc nguồn; NULL/rỗng có evidence bắt buộc | Tổng hợp vẫn có thể timeout dù SQL đã chạy |
| Chạy trọn luồng ổn định | Có lượt model thật thành công và kiểm độc lập | Chưa có lượt matrix đầy đủ mới nhất đạt mọi ca |

Các receipt thành công tiêu biểu: `chat-20261117T124822130405.json` có model
review và sáu số đối chiếu snapshot API; matrix `125622065206` có formula,
followup, screen; `130451588384` có empty; `131710428897` có join;
`141339826475` có provenance. Các tên matrix đầy đủ mang tiền tố
`matrix-20261117T` và hậu tố `.json`, nằm ở `artifacts/qa/question-led-market/`.
Không ghép các lần chạy khác phiên bản thành một lượt nghiệm thu toàn bộ.

Matrix `20261117T141840378918` chỉ có followup đạt: join ghi nhận HTTP 503 hai
lần; empty/provenance đã chạy SQL nhưng tổng hợp timeout; còn lỗi planner ở
các ca khác. Đây là bằng chứng luồng thực tế chưa ổn định, không được bỏ qua.

XML backend mốc 14:18 UTC ghi 2.645 test, 34 skipped, không failure/error.
Lượt Verify đã ghi nhận: PostgreSQL chat 20, ETL 36, frontend 101, admin 6 và
hai build đạt. Browser report đạt 9/9, không lỗi JS; không dùng kết quả giao
diện để chứng minh công thức đúng. PostgreSQL dùng fixture kiểm được review,
repair, giới hạn, read-only, private canary và observation revisions; vẫn cần
nghiệm thu ngữ nghĩa bằng model thật trên bản cuối.

Ngân sách hiện hành: cả lượt 90 giây, model request 24 giây, kết nối tối đa 5
giây, SQL 5 giây. HTTP client đã bỏ cắt ngầm ở 12 giây. Các giới hạn này không
khắc phục được HTTP 503 từ provider; chẩn đoán chỉ giữ status/loại transport.
Nguồn fundamental/P-E không có dòng trong lần kiểm tra đã ghi nhận: trả NULL
là giữ đúng dữ liệu thiếu, không phải đã chứng minh phân tích P/E có dữ liệu.

Việc còn lại là nghiệm thu toàn matrix trên bản cuối, phân biệt lỗi model/SQL/
dữ liệu/tổng hợp và cập nhật receipt. Không kết luận mọi câu hỏi đều trả lời
được khi schema/nguồn không có thông tin tương ứng. Goal vẫn active.

Sau cập nhật trên, receipt `chat-20261117T144043120046.json` cho thấy SQL đã
hoàn tất hai dòng nhưng tổng hợp timeout. Đã bỏ giới hạn cứng 8 giây ở tổng
hợp, dùng cấu hình request (24 giây mặc định), vẫn tuân thủ deadline toàn lượt;
46 test synthesis/runtime đạt, gồm hai ca kiểm ngân sách còn lại. Backend đã
nạp lại. Receipt `chat-20261117T144256243099.json` lỗi HTTP 503 hai lần ngay lúc
sinh SQL, nên không dùng lượt này để kết luận bản sửa tổng hợp có hiệu quả.

Matrix `20261117T144342090056`: screen và empty đạt cả đối chiếu SQL và tổng
hợp cuối trên bản timeout mới; formula lỗi planner. Verifier mới ghi `sql_verified`
riêng, nhưng chỉ `verified=true` nếu cả chat và tổng hợp đạt, không hạ chuẩn
nghiệm thu. Kiểm screen cũng phát hiện metadata đơn vị model ghi
`instrument.currency * shares` cho close × volume: số đúng nhưng đơn vị sai
thứ nguyên. Đã bổ sung chỉ dẫn phân tích đơn vị vào prompt; thay đổi prompt này
cần nghiệm thu riêng, không dùng receipt trước sửa làm bằng chứng đã khắc phục.
Lượt thử prompt mới `matrix-20261117T144712063222.json` bị planner timeout trước
khi tới Market, nên lỗi đơn vị vẫn chưa có bằng chứng model thật đã khắc phục.

Probe trực tiếp sau đó `20261117T144801581524.json` đã sinh/rà/thực thi SQL
thành công: close × volume có đơn vị tiền tệ, kèm cột currency lấy từ
instruments (VND ở năm dòng kết quả). Đây là bằng chứng cho câu probe này,
không chứng minh mọi biểu thức tính đơn vị đều đúng và không thay nghiệm thu chat.

Rà AST phát hiện các hàm thuần đọc TO_CHAR, CONCAT, SUBSTRING, LENGTH,
BOOL_AND/BOOL_OR và STRING_AGG còn bị từ chối. Đã mở đúng các loại hàm SQLGlot
tương ứng, vẫn kiểm nguồn/lineage và chặn hàm nguy hiểm lồng bên trong. Nhóm
AST/generation đạt 67 test; runner PostgreSQL mới đạt 21 ca, gồm thực thi nhóm
tháng, nối mã có thứ tự, độ dài và hai aggregate boolean qua MarketTaskService.

Probe `20261117T144925123149.json` và `20261117T144959550917.json` chạy SQL
nhưng không trả cột độ dài mã: model hiểu cụm “độ dài mã HPG bằng LENGTH” thành
điều kiện lọc. Chỉ dẫn sinh/review đã được làm rõ rằng giá trị được yêu cầu
hiển thị phải nằm trong SELECT; riêng việc đổi prompt chưa chứng minh hết lỗi.
Với câu hỏi nói rõ bốn cột và cột độ dài phải xuất hiện, probe
`20261117T145041220542.json` trả đúng tháng 2026-11, 12 phiên, boolean true và
độ dài 3. `formatted-summary-independent-verification.json` đối chiếu với API
cùng snapshot và chiều dài chuỗi đầu vào, đạt. Không đánh đồng ca đã làm rõ
câu hỏi này với việc hai câu trước đã được trả đầy đủ.

Matrix bảy ca `20261117T145150997722` hoàn tất: formula, screen, empty đạt;
followup bị verifier chọn nhầm COUNT(expression) làm AVG(expression) vì chúng
cùng lineage. Verifier đã phân biệt output COUNT; đối chiếu lại receipt gốc
qua `verify_question_led_examples.py --matrix ...` xác nhận cả formula và
followup khớp snapshot và có synthesis. Receipt ban đầu được giữ nguyên,
receipt `matrix-20261117T145150997722-independent-verification.json` ghi kết
quả đối chiếu lại. Không coi lỗi verifier là lỗi tính toán của model.

Trong cùng matrix, month_change lỗi thật: CTE chỉ SELECT id/currency nhưng
outer query đọc ticker. Model repair chỉ nhận lỗi cột chung nên sửa nhầm sang
CAST. Đã bổ sung chẩn đoán tên cột thiếu/ambiguous được trích có giới hạn từ
SQLGlot trên cây model và schema công khai trước khi chèn projection vật lý.
93 test AST/generation đạt; 22 ca PostgreSQL đạt, có ca CTE thiếu cột chuyển
đúng tên cột sang model repair và không gửi tên schema vật lý. Join nhận HTTP
503 hai lần khi sinh SQL, provenance lỗi planner; matrix chưa đạt toàn bộ.

Từ điển prompt đã bổ sung ý nghĩa cho mọi cột của sáu bảng, kể cả trường nhận
diện, thời gian, phân ngành, currency, trạng thái và revision; các chỉ tiêu
có thêm unit/nullable semantics ngay tại cột. Metadata hiện tại không được
miêu tả thành lịch sử phân ngành/tên công ty. Kiểm tra đảm bảo mọi cột công
khai có meaning, không hạn chế model chỉ dùng các metric đã định danh.

Verify tổng mốc 14:54 UTC: backend 2.658 test, 36 skipped, không failure/error;
PostgreSQL ETL 36 và chat 22 đạt, frontend/admin tests và hai build đạt. Backend
đã nạp lại dictionary/chẩn đoán mới sau khi matrix trên kết thúc; đang nghiệm
thu lại câu hỏi HPG, không dùng kết quả matrix cũ để xác nhận bản sửa này.

Lượt `matrix-20261117T145858945059.json` sau nạp lại bị HTTP 503 hai lần ngay
ở generating_sql, chưa tới chỗ kiểm CTE. Service đã tách reason
`market_ai_unavailable`/`market_ai_rate_limited` khỏi lỗi scope/SQL chung, thông
báo rõ bước AI chưa hoàn tất thay vì quy lỗi cho nguồn giá. 72 test
MarketTaskService/runtime và 22 ca PostgreSQL đạt; không đưa provider body thô
vào response. Provider vẫn là trở ngại cho nghiệm thu model thật trên bản cuối.

Lượt cuối `matrix-20261117T150103799121.json` dừng vì
`ai_query_planner_unavailable`, chưa thực thi Market SQL. Lỗi dịch vụ AI/provider
đã lặp qua nhiều lượt mục tiêu; các kiểm tra độc lập có thể thực hiện đã đạt,
nhưng không chứng minh toàn luồng cuối ổn định. Trạng thái bàn giao: **blocked
ở nghiệm thu model thật**, không phải complete. Backend đang chạy bản mới.
Khi provider ổn định, chạy trước `--case month_change` để kiểm đúng câu hỏi gốc
và bản sửa CTE, rồi chạy toàn matrix/verifier hiện hành. Không xóa receipt lỗi,
không thay model SQL bằng truy vấn mẫu và không dùng tổng số unit test để kết
luận mọi câu hỏi đều trả lời đúng.

## Nhật ký triển khai trước các cập nhật trên

Trạng thái: đã nối vào nhánh chat chính, đang kiểm nghiệm thêm. Mục tiêu mới của người
dùng là AI đọc câu hỏi tự nhiên + hiểu schema/dữ liệu Market để tự sinh SQL lấy
và tính dữ liệu; không ép thành một metric hay chọn trước operands bằng code.
Market công khai được phép làm sample. Tài khoản, danh mục, khóa và bảng nội bộ
không được đưa vào model SQL. Không triển khai đề xuất Portfolio.

## Phần đã có

- `market_query_generation.py`: nhận câu hỏi tự nhiên nguyên nghĩa, cả năm bảng
  công khai, metric semantics, joins, kiểu, đơn vị và tối đa ba sample mỗi bảng.
  Model tự chọn SQL, nhiều cột kết quả và mô tả từng cột. Không gọi requested_metric,
  không đưa observation_dates_by_ticker, không bắt model chỉ lấy inputs cho Python.
- Sample được lọc bằng schema công khai; owner ID không vào prompt. SQLAlchemy
  metadata được tái sử dụng qua `_public_catalog(catalog)` không cần chọn metric.
- `market_query_execution.py`: transaction read-only, schema allowlist, SQL AST,
  lineage, timeout và cap. Chạy đúng candidate của model, không source-reference
  selector hay SQL mẫu thay thế khi lỗi. Nhãn `read_only_sql_execution` chỉ chứng
  minh truy vấn đã chạy, không tự khẳng định đúng ngữ nghĩa mọi câu hỏi.
- Cho phép CROSS JOIN trong executor mới vì ghép các aggregate một dòng là hợp
  lệ; executor cũ giữ mặc định từ chối. Timeout và row cap vẫn áp dụng.

## Bằng chứng

- Unit generation cũ+mới: 30 đạt; AST+generation cũ+mới: 82 đạt.
- PostgreSQL runner: 10 đạt, gồm nhiều cột/toàn thị trường/CROSS JOIN aggregate
  và private_canary bị chặn; gateway kiểm soát, không thay cho bằng chứng model thật.
- Model thật: câu HPG/FPT, ba chỉ tiêu trong năm phiên, model tự sinh CTE với
  ROW_NUMBER partition từng mã rồi AVG/MAX/SUM. SQL chạy, số khớp API cùng snapshot.
- Model thật: câu HPG đầu tháng, model tự tính phần trăm trong SQL và trả hai ngày,
  hai giá. Số khớp API snapshot: 20.400 → 21.000 và 2,941176…%.
- Receipt trong `artifacts/qa/question-led-market/`. `independent-verification.json`
  do `verify_question_led_examples.py` đối chiếu tính độc lập qua snapshot API.

Ca lỗi được giữ: schema Pydantic `$defs` không tương thích responseSchema của
gateway gây HTTP 400; đã đổi sang inline schema phù hợp và vẫn validate Pydantic
cục bộ. Ca CROSS JOIN trước sửa bị AST cũ chặn. Không tính ca lỗi là pass.

## Phần chưa hoàn tất / việc tiếp theo

1. Đã nối executor vào MarketTaskService và router chính: operation=query, Market
   thuần được gộp thành một yêu cầu với câu hỏi gốc; mixed plan chỉ chuyển diễn
   giải Market. Có unit test không chuyển private financial prose sang Market.
   Còn kiểm hội thoại followup thật và các kiểu yêu cầu rộng hơn.
2. Đã tách mốc snapshot lịch sử và live observations, model tự chọn ticker/date
   bằng SQL. Cần rà thêm observation revision nằm ngoài manifest lịch sử.
3. Đã nối bảng nhiều cột vào UI, trace, evidence và AI cuối. Evidence giữ row
   context và ticker qua lineage thay vì phụ thuộc tên alias. Không biến nhãn
   `SQL đã chạy` thành tuyên bố `đã kiểm đúng ngữ nghĩa` một cách tự động.
4. Đã thêm một lượt model rà candidate theo câu hỏi trước khi thực thi, giữ cả
   initial_sql và raw_sql đã review. PostgreSQL test chứng minh candidate đầu sai
   công thức được sửa bằng candidate của model, không phải SQL mẫu. Còn cần vòng
   sửa có giới hạn khi DB/AST báo lỗi. Provider lỗi đã kiểm không trả fallback.
5. Ca thiếu ngày đích đã thử với câu hỏi nguyên văn và calendar_anchor 18/11 trong
   snapshot chỉ có dữ liệu tới 17/11. Model sau review lọc đúng ngày 18, trả rỗng,
   không dùng giá 17/11. Có hai receipt và kiểm độc lập API snapshot. Anchor nay
   luôn chuyển sang Asia/Ho_Chi_Minh; có unit kiểm ranh giới ngày UTC.
6. Kiểm HTTP và browser thật: câu đa chỉ tiêu, lọc/xếp hạng toàn thị trường, công
   thức SQL mới, join, thiếu dữ liệu/ngày lễ, lỗi nguồn và cô lập bảng riêng. Cập
   nhật runbook, rồi đối chiếu toàn bộ mục tiêu. Không cam kết mọi câu hỏi bất kỳ
   luôn giải được khi nguồn hoặc schema không có dữ liệu tương ứng.

## Kiểm luồng chat chính

`chat-20261117T123730309058.json`: HTTP thật đạt, một task query, SQL nguồn model,
bảng hai mã/ba chỉ tiêu, AI cuối tổng hợp đủ sáu số; sáu phép đối chiếu độc lập
với API snapshot đều đạt. Lượt trước đó `chat-20261117T123410445333.json` bị reject
synthesis vì model chọn compare của hợp đồng cũ; đã sửa chỉ dẫn để tổng hợp kết
quả SQL theo ref, không làm thêm phép tính ngoài SQL. Ca lỗi vẫn được giữ.

Runtime/binding/synthesis/MarketTaskService: 112 unit đạt. PostgreSQL: 11 đạt,
gồm test đi qua MarketTaskService mới không có entity và có nhiều metric.
Frontend: 101 đạt và build đạt. Browser nhánh Market mới: 8 kiểm tra đạt,
ảnh desktop/mobile và report trong `artifacts/qa/question-led-market/browser/`.
Sau chỉnh trình bày số/đơn vị, đang chạy lại browser và Verify tổng; không dùng
kết quả cũ làm bằng chứng cho các phần chưa kiểm.

Lượt Verify tổng tiếp theo đạt: backend 2.598 pass / 26 skip, PostgreSQL ETL 36,
chat PostgreSQL 12, frontend 101, admin 6 và hai build. Sau thêm hàm thống kê,
runner chat PostgreSQL riêng đạt 13. Nhóm AST/generation/display chạy lại đạt 93
sau đổi timezone. Browser chạy lại trên bản có model review đạt 9/9, không lỗi JS.
Receipt HTTP `chat-20261117T123730309058.json` và lượt mới hơn phải được phân biệt:
lượt mới có assert model_review.performed=true và sáu phép đối chiếu nguồn.
Các ảnh mobile/desktop mới đã cập nhật bảng gọn và giữ giá trị gốc trong tooltip.

## Phần cần tiếp tục ngay

- Thực nghiệm chat toàn thị trường không ticker, công thức không thuộc metric
  catalog, join fundamental/price, followup và dữ liệu thiếu; không chỉ dùng ca
  HPG/FPT để suy ra mọi năng lực đã được chứng minh.
- Thêm model repair theo lỗi AST/DB có giới hạn và test không thay bằng SQL mẫu.
- Rà observation revisions ngoài snapshot lịch sử; bổ sung quan sát nguồn để
  model biết phạm vi dữ liệu mà không bị chọn sẵn toán hạng.
- Đồng bộ lại các verifier và tài liệu claim typed cũ. Runbook Market mới là
  `docs/runbooks/market-text-to-sql.md`; runbook chat cũ có ghi chú phiên bản.
- Audit toàn bộ mục tiêu trước khi đánh dấu hoàn tất; trạng thái hiện vẫn active.
