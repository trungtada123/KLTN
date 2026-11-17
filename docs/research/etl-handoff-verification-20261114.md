# Kiểm chứng bàn giao ETL cổ phiếu — 14/11/2026

Phạm vi: toàn bộ mã `Stock` do SSI trả trên HOSE/HNX/UPCOM. Không lấy phái sinh,
trái phiếu, chứng quyền, quỹ/ETF hoặc chỉ số. Chỉ đo những gì có thể kiểm chứng
trong lượt thực hiện này; không suy diễn thành chạy dài ngày hoặc độ trễ SSI trong phiên.

## Đối chiếu mục tiêu

| Mục | Bằng chứng hoàn thành trong phạm vi kiểm tra |
|---|---|
| 1. Lịch sử → DB → API → biểu đồ → backtest | Cold load từ 0 dòng; kiểm toàn tập mã/revision/hash; Chrome dùng cùng manifest cho chart và backtest; kiểm cả cutoff và coverage. |
| 2. Thu thập tự động | Tự chạy khi API khởi động; discovery đủ mã Stock; rate limit/retry; thêm/bỏ mã; kill giữa lượt ETL rồi chỉ tải mã chưa commit; supervisor khôi phục tiến trình. |
| 3. Realtime và cuối phiên | Socket thật với nguồn kiểm soát → DB → API; token/reconnect/resubscribe; replay không trùng; bỏ giá đến muộn/sai; drain khi dừng; trước/sau đóng cửa và nguồn công bố nến chậm. SSI thật đã ACK; chưa đo tick trong phiên. |
| 4. Người mới nhận dự án | Bản nguồn không có .git, .env, machine.json, venv, node_modules hay DB cũ; Setup tạo mới môi trường/DB, Start migrate; thiếu khóa báo rõ; cả bộ Verify chạy bằng Python do Setup tạo. Dùng lại OS và cache tải gói. |

## Đo trên SSI thật và database rỗng

| Đại lượng | Kết quả |
|---|---:|
| Dòng giá ban đầu | 0 |
| Cổ phiếu được xác nhận | 1,517 |
| Có lịch sử / nguồn không có lịch sử trong phạm vi | 1,460 / 57 |
| Dòng nhận / hợp lệ / cách ly | 251,561 / 251,560 / 1 |
| Thời gian tải và ghi lịch sử | 507.166 giây |
| Đến khi công bố snapshot | 507.279 giây |
| RSS collector cao nhất trong mẫu mỗi 2 giây | 135.12 MiB |
| CPU time của collector | 76.29 giây CPU |
| Dung lượng database sau nạp | 272.47 MiB |
| API trạng thái: số mẫu HTTP 200 | 256 |
| API trạng thái p50 / p95 / max | 4.15 / 5.72 / 113.44 ms |

Đây là số đo trên máy thực hiện, không phải SLA. RSS là giá trị lớn nhất được
lấy mẫu, không phải tổng RAM của API/frontend/PostgreSQL. CPU time là của
collector; dung lượng DB gồm bảng và index. Không đo tốc độ tải dependency từ
Internet: cache gói đã có trên máy.

Một dòng BNW không hợp lệ được cách ly. Receipt là `partial` do có
dòng bị loại; snapshot chỉ chứa dữ liệu hợp lệ và công bố rõ cảnh báo. `ready`
không có nghĩa provider có đủ mọi phiên từng tồn tại.

Snapshot của bản cài mới: `market-full-v3-83d25b1dd611c557a766cdde`.
Hash: `83d25b1dd611c557a766cdde662207f912c5fb83e08eadd43ed9eebac9870a3a`. Snapshot này khác bản DB cũ vì là một lần
thu thập/quan sát độc lập; không đổi hash của snapshot cũ.

## Đo có kiểm soát qua socket, PostgreSQL và API

| Tình huống | Kết quả |
|---|---:|
| Frame đầu → đọc được ở API ASGI | 1034.84 ms |
| Ngắt socket → kết nối lại | 10.002 giây |
| Sau reconnect: frame mới → API | 1046.83 ms |
| Replay thêm dòng trùng | 0 |
| Burst 1517 mã, 3034 frame: p50 / p95 / max | 1442.67 / 1568.12 / 1569.26 ms |
| Số mã kiểm lại qua API phân trang | 1517 |
| Hàng chờ lớn nhất | 1517 mã |
| UI polling với phản hồi cache kiểm soát | 4953 ms |
| Kill collector thật → supervisor tạo lại | 19.58 giây |
| Request REST sau phục hồi | 3 — chỉ danh mục, không tải lại lịch sử |

Nguồn frame trong phép đo socket là server cục bộ mô phỏng định dạng SSI; socket,
database và các route FastAPI là thật. API dùng ASGI transport trong phép đo
controlled. Phép đo browser là riêng, thay một phản hồi cache trong phiên browser
test rồi kiểm DB không đổi; không ghi giá mô phỏng vào kho. Không gọi các số này
là độ trễ thị trường của SSI hoặc lấy tổng hai phép đo làm số đo end-to-end thật.

## Các lỗi đã được sửa và kiểm chứng

- Event và latest quote commit cùng transaction; lỗi projection không để archive commit riêng.
- Dừng bình thường xả hàng chờ và chờ transaction đang ghi; lỗi DB giữ lại giá mới nhất để thử lại.
- Replay không thêm dòng trùng; frame đến muộn không đè giá mới, kể cả khi một lượt ghi thất bại.
- Liên kết receipt đang chạy được ghi bền vững cùng transaction tạo run, tránh mất dấu nếu kill trước heartbeat.
- Kill giữa lượt nạp: mã đã commit giữ nguyên, chỉ mã còn lại được tải; run bị gián đoạn không giữ nhãn running.
- Sau 30 giây không có frame mới, badge về connected_idle; heartbeat không được coi là tick.
- Trước 15:15 không lấy phiên đang mở. Sau đóng cửa có recheck giới hạn để bắt nến công bố chậm; snapshot cũ bất biến.
- Discovery thiếu một sàn không xóa danh mục; thêm mã tự xếp hàng, mã rời danh mục vẫn còn trong snapshot lịch sử.
- Recheck toàn bộ trả rỗng bất thường giữ revision đã xác minh, ghi history_disappeared và thử lại thay vì xóa lịch sử còn trong phạm vi.
- Retention kiểm bằng dữ liệu già hóa: xóa qua nhiều batch, giữ quote đã ghim revision và quote còn mới.

## Kiểm thử và cài mới

Backend offline: **2491 pass, 14 skip**.
PostgreSQL riêng: **29 ca đạt**, không failure/error.
Chrome trên bản cài mới: **23 kiểm tra đạt**. Frontend có 96 test
và production build đạt. Còn cảnh báo bundle lớn và cảnh báo thư viện TestClient.
Các skip không được tính là pass; ca process-crash bị skip trên Windows/SQLite
đã được chạy thật trong bộ Linux/PostgreSQL.

Bản cài mới dùng venv, runtime home, dependency tree và database khác bản gốc.
Chỉ cung cấp lại hai khóa SSI như đầu vào của người dùng. Không dùng lại Gemini,
tài sản R2 hoặc DB đã nạp. Setup chạy lại giữ nguyên .env và machine.json.
Không có Windows/Ubuntu mới cài từ đầu hoặc máy vật lý thứ hai trong phép thử này.

## Chạy lại và bằng chứng

Người mới dùng [runbook](../runbooks/full-market.md): `Setup.ps1`, cấu hình hai
khóa SSI, rồi `Start.ps1`. Dùng `scripts/qa/Verify.ps1` để kiểm backend offline,
PostgreSQL schema riêng, frontend test và build bằng chính môi trường được Setup tạo.
Chrome là bước riêng theo `scripts/qa/README.md`.

Bằng chứng nằm trong `artifacts/qa/etl-handoff`: `cold-load.json`,
`clean-isolation.json`, `missing-credentials.json`, `setup-idempotency.json`,
`clean-supervision.json`, `clean-browser.json`, `controlled-socket-postgresql.json`,
`controlled-burst-postgresql.json`, `browser-refresh.json`, `portable-check.json`,
`offline/` và bản tổng hợp `acceptance.json`. `staging.json` lưu hash từng tệp
nguồn của bản bàn giao, bao gồm thay đổi chưa commit; không đóng gói .env hay dữ liệu máy.

Không có nghiệm thu nhiều ngày, mất điện hệ điều hành, mọi cấu hình máy hoặc
độ trễ tick SSI trong phiên. Giới hạn này không bị thay bằng kết quả mô phỏng.
