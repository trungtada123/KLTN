# Thu thập tự động toàn thị trường

Luồng mặc định: danh mục SSI → checkpoint từng mã → OHLCV đã kiểm tra →
PostgreSQL → chỉ báo → snapshot bất biến → API dùng chung → biểu đồ.
Báo giá realtime cập nhật riêng; không dùng báo giá đó để giả lập nến daily đã đóng.

## Cài đặt và chạy

Thực hiện trong PowerShell tại thư mục có README và `Setup.ps1`. Đây là luồng
chạy market độc lập; không cần gói BCTC, Gemini, Telegram hay domain công khai.

Nếu chưa có WSL, chạy `wsl --install -d Ubuntu` trong PowerShell quản trị, làm
theo yêu cầu khởi động lại của Windows, rồi mở Ubuntu một lần để hoàn tất cài
đặt. Cài Node.js 24 từ trang Node.js chính thức; cài pnpm bằng
`npm.cmd install --global pnpm@11.0.0`. Mở PowerShell mới và kiểm tra
`node --version`, `pnpm.cmd --version`, `wsl --list --verbose` trước Setup.
Setup kiểm phiên bản công cụ, chuẩn bị Python trong Ubuntu và cài backend từ lockfile.

Trên Windows, cài WSL Ubuntu, Node.js >=24 và pnpm 11. Chạy `Setup.ps1` ở
gốc repository. Lệnh cài dependency theo lockfile, giữ nguyên `.env` và cấu hình
máy đã có. Nếu chưa có `.env`, lệnh tạo database PostgreSQL riêng với mật khẩu
ngẫu nhiên, ghi vào `.env` local, không in mật khẩu ra log.

**Với bản tải mới, chạy Setup trước, không copy `.env.example` thành `.env`
trước bước này.** Nếu đã có `.env`, Setup giữ nguyên và không tự thay database;
hãy kiểm tra `DATABASE_URL` của chính bạn. `machine.json` được tạo từ đường dẫn
checkout hiện tại, không cần chép đường dẫn Python/WSL từ máy tác giả.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1
# Mở .env bằng trình soạn thảo và điền hai khóa SSI; không đưa khóa lên Git.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start.ps1 -DisableFinancialReports
# Sau khi dùng xong:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Stop.ps1
```

Cấu hình `SSI_FCDATA_API_KEY`, `SSI_FCDATA_API_SECRET`, `SSI_FCDATA_PROTOCOL=v3`,
`MARKET_DATA_MODE=live`, `SSI_LIVE_ENABLED=true`, `MARKET_AUTO_ENABLED=true`.
Database phải là PostgreSQL. Sau đó chạy `Start.ps1`; mở
<http://127.0.0.1:5173/market>. Không cần chờ tải hết lịch sử để mở ứng dụng.
`Stop.ps1` dừng các tiến trình web/API được launcher ghi nhận và collector con;
database và dữ liệu vẫn giữ. Khởi động lại tiếp tục từ checkpoint.

Hai khóa là cặp API Key / API Secret cấp cho Market DATA tại cổng SSI của bạn;
không nhập OTP Trading để chạy collector. Sau khi sửa `.env`, dừng và chạy lại
ứng dụng để cả API và collector cùng nhận cấu hình mới.

Lần đầu, `backfilling` với số mã tăng dần là bình thường. Biểu đồ ghim snapshot
chỉ mở được khi đã công bố tập lịch sử tương ứng.
Thời gian phụ thuộc số mã, số trang dữ liệu và hạn mức SSI. Web hiển thị tiến độ
trong lúc nạp. Lần chạy đầu với kho cũ sẽ đối chiếu lại mốc đầu lịch sử.

Nếu dùng PostgreSQL tự quản, tự bật dịch vụ trước Start. Start chỉ tự bật
PostgreSQL mà Setup đã đánh dấu quản lý. Có thể dùng database từ xa bằng
`DATABASE_URL`; schema được nâng bằng Alembic, không reset dữ liệu.

`Start.ps1` mặc định bật BCTC. Chuẩn bị gói tài sản R2 và worker theo
[hướng dẫn financial-r2](../../scripts/financial-r2/README.md). Dùng
`-DisableFinancialReports` để chạy riêng Thị trường. News search/ingestion
có quy trình riêng ở runbook news.

## Theo dõi và phục hồi

Sau khi cài backend, bạn có thể kiểm tra cấu hình SSI từ thư mục `backend`. Lệnh đầu kiểm cách đọc `.env` ở gốc repo. Lệnh sau gọi SSI v3 để kiểm tra xác thực và chỉ in kết quả chẩn đoán.

```powershell
uv run --locked python scripts/check_ssi_env.py
uv run --locked python scripts/check_ssi_auth.py
```

| Hiện tượng | Cách xử lý |
|---|---|
| `waiting_configuration` | Kiểm hai khóa SSI và các biến live/v3; Stop rồi Start sau khi sửa `.env`. |
| `retry` / lỗi 401, 403 | Kiểm khóa còn hiệu lực và quyền Market DATA. Không coi lỗi quyền là không có dữ liệu. |
| HTTP 429 | Collector tự chờ theo hạn mức; có thể hạ `MARKET_REQUEST_RATE`, rồi khởi động lại. |
| `connected_idle` | Kết nối đã ACK nhưng chưa có frame giá mới trong 30 giây; xem thời điểm nhận gần nhất. |
| API chưa kết nối được PostgreSQL | Kiểm dịch vụ database, host/port và `DATABASE_URL`; giữ nguyên dữ liệu, không reset DB để chữa lỗi cấu hình. |
| Cổng 8000/5173 bị chiếm | Dừng bản cũ bằng Stop của đúng checkout; nếu là ứng dụng khác, kiểm tra PID trước khi tự đóng nó. Launcher không giết ứng dụng khác. |
| Mất mạng / collector thoát | Collector tự thử lại, API giám sát tiến trình con. Theo dõi heartbeat và khóa leader; dữ liệu đã ghi vẫn giữ. |

- `/api/v1/market/full/status`: heartbeat, khóa leader, tiến độ và trạng thái stream; chi tiết lỗi nằm ở admin.
- `/api/v1/market/full/instruments?offset=0&limit=50`: phân trang toàn danh mục.
- `/api/v1/market/full/history/HPG`: lịch sử và chỉ báo đã lưu, không gọi SSI từ browser.
- Receipt từng lượt, lỗi từng mã và thao tác thử lại: dùng website quản trị riêng theo [hướng dẫn admin](admin-console.md). API người dùng không cung cấp `/api/v1/market/etl-runs`.
- `.runtime/market-full.log`: log collector, không chứa token.

`ready` là lịch sử hợp lệ đã nạp; `no_data` là nguồn xác nhận không có lịch sử
trong khoảng yêu cầu; `retry` là lỗi chưa giải quyết, không được coi là không có
dữ liệu. Các mã lỗi không ngăn mã khác tiếp tục nạp. Snapshot toàn danh mục chỉ
được xuất khi tất cả mã ready hoặc no_data. Snapshot cũ giữ nguyên khi nguồn sửa giá.

Dòng OHLCV sai được cách ly nguyên bản trong quality của checkpoint/receipt;
chỉ dòng hợp lệ được ghi vào kho giá. Nếu còn dữ liệu hợp lệ, mã có thể ready
nhưng hiển thị số dòng bị loại; receipt là partial và manifest ghim trạng thái
chất lượng cùng hash vùng cách ly. Không gọi đây là đủ mọi phiên từ nguồn.
Nếu tất cả dòng đều sai, mã vẫn retry, không được biến thành no_data.

Lịch sử nến ngày bắt đầu từ `MARKET_HISTORY_START` (mặc định 01/01/2022). Mã niêm yết
sau ngày này bắt đầu từ phiên có dữ liệu của SSI. Mỗi mã lưu ngày đã kiểm đến.
Khi khởi động lại, collector đọc từ mốc đã kiểm, lùi thêm 7 ngày để bù các phiên
bị bỏ lỡ và nhận điều chỉnh. Mặc định đối soát toàn khoảng mỗi 7 ngày. Cấu hình
REST mặc định là 3 request/giây với tối đa 4 tác vụ đồng thời.

Sau 15:15 giờ Việt Nam, bộ thu xét phiên vừa đóng. Index Summary của SSI xác nhận
ngày có phiên. Ngày nghỉ giữ dữ liệu của phiên có giá gần nhất và không tạo nến
mới. Nếu VN-Index đã có phiên mà SSI chưa trả nến của phiên đó, bộ thu giữ bản
đã công bố và tiếp tục đối chiếu. Cửa sổ đối chiếu mặc định là 240 phút, giãn cách
60 phút, cấu hình bằng `MARKET_CLOSE_GRACE_MINUTES` và `MARKET_CLOSE_RECHECK_MINUTES`.
Quan sát `target_history_end` và `history_end` trong API trạng thái để phân biệt
ngày hệ thống đang xét với ngày đã được SSI xác nhận có phiên.

Trong phiên, WebSocket nhận giao dịch mới, còn Web làm mới bảng giá mỗi 60 giây.
Khi kết nối lại trong phiên, worker bù giá đóng cửa theo nến 1 phút đã hoàn tất
của ngày đó qua REST và lưu kênh riêng. Lượt bù chạy theo hạn mức, nên khi có
nhiều mã sẽ cần hơn một phút. Lịch sử nhiều ngày bị gián đoạn được bù bằng nến
ngày. Phần bù trong phiên không dựng lại từng giao dịch đã mất hoặc các nến
phút của những ngày trước. Khi SSI có nến ngày, giá đóng cửa chính thức ưu tiên
hơn giá trong phiên của cùng ngày.
Điều chỉnh các biến `MARKET_*` trong `.env.example` theo hạn mức tài khoản.
HTTP 429 dùng cooldown chung; lỗi có retry/backoff. Không tạo collector theo
mỗi người xem: API giám sát tiến trình con, PostgreSQL advisory lock chọn một leader.

## Nguồn và phạm vi

Danh mục đọc ba sàn HOSE/HNX/UPCOM. Collector ưu tiên `stockType=Stock`. Khi SSI
để trống trường này, collector dùng thông tin niêm yết kết hợp mã ngành ICB
của doanh nghiệp, đồng thời loại các mã có dấu hiệu quỹ, ETF, chứng quyền hoặc
có ngày đáo hạn. Manifest ghi rõ căn cứ phân loại. Mã thiếu căn cứ giữ nguyên
trạng thái chưa xác định. Bộ thu dùng VN-Index để xác nhận phiên, không lưu
chỉ số vào danh mục cổ phiếu.
Khi danh sách một sàn còn mã chưa phân loại, `discovery_state=limited` cho
biết bộ thu đang đối chiếu danh sách cổ phiếu đã công bố với dữ liệu cùng sàn.
Ưu tiên masterdata của phiên đã đóng. Nếu SSI xác nhận phiên đó chưa có
masterdata, dùng quan sát danh sách sàn hiện tại. Giá từng mã đủ căn cứ vẫn
được thu. Danh sách và snapshot thống kê toàn thị trường giữ mốc công bố cũ
cho tới khi xác minh lại được phân loại. Giữa các chu kỳ thu, worker kiểm lại
khi đã qua 5 phút hoặc tới mốc cấu hình nếu mốc đó ngắn hơn.
Không đồng nghĩa mọi mã đều có giao dịch hoặc dữ liệu lịch sử. Mã thiếu dữ liệu
giữ trạng thái rõ ràng; không bù 0, không dùng fixture thay dữ liệu thật.

Stream dùng token FCData, không yêu cầu OTP Trading. Subscribe nhóm mã cổ phiếu
đã xác nhận, tối đa 100 mã/nhóm, bao phủ toàn danh mục; không subscribe cả sàn
để nhận thêm loại tài sản ngoài phạm vi.
server heartbeat được trả lời và kết nối nhàn rỗi được kiểm tra riêng. Giá được
gộp tối đa một quan sát/mã/giây, không phải kho lưu mọi tick của sàn. Báo giá
không gắn revision được giữ 7 ngày; lịch sử đã ghim snapshot vẫn giữ.
Các snapshot/revision bất biến không tự xóa, vì vậy database có thể tăng theo
thời gian. Theo dõi dung lượng và sao lưu PostgreSQL theo nhu cầu lưu nghiên cứu;
không coi retention báo giá là giới hạn dung lượng cho toàn database.

Khi dừng bình thường, hàng chờ giá được xả và transaction đang ghi được hoàn tất.
Sự kiện và bảng giá mới nhất commit cùng transaction. Mất điện/kill cưỡng bức
vẫn có thể mất dữ liệu chưa ghi; reconnect không đồng nghĩa provider bù đủ mọi
tick. Vì vậy đây là kho báo giá lấy mẫu, không phải nhật ký mọi giao dịch của sàn.

Phiên daily chỉ đóng sau 15:15 giờ Việt Nam, bỏ cuối tuần. Ngày lễ, đình chỉ và
mã mới theo dữ liệu nguồn. Snapshot thể hiện lịch sử đã quan sát tại thời điểm
thu thập. Dùng ngày giao dịch và thời điểm quan sát khi đối chiếu một bản giá.

## Kiểm tra lại

Chat tra toàn danh mục ở phía server, chỉ gửi metadata mã liên quan vào prompt.
Trong chế độ tự động, câu hỏi đọc kho chung; yêu cầu refresh được đưa về
checkpoint collector thay vì tạo bộ tải SSI theo từng câu hỏi. Phạm vi đang chạy
chỉ gồm cổ phiếu. Snapshot toàn thị trường có universe pin dùng được cho replay SQL.

Kiểm thử khôi phục tiến trình trên máy Linux/WSL: chạy host Python của
`machine.json` với `scripts/qa/verify_market_supervision.py --exercise-restart`.
Lệnh chỉ dừng đột ngột collector của đúng checkout khi đang ready, rồi kiểm
supervisor tự tạo lại tiến trình mà không tải lại lịch sử. Không chạy phép thử
này khi đang cần nhận đủ tick giao dịch.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Verify.ps1
```

Lệnh dùng đúng host Python được Setup ghi trong `machine.json`, không yêu cầu
venv Windows. Backend chạy cấu hình offline riêng; bộ PostgreSQL tạo schema
test ngẫu nhiên rồi chỉ xóa schema đó. Các bước frontend chạy bằng pnpm trên
Windows. Kết quả nằm trong `artifacts/qa/portable-check` và
`artifacts/qa/market-etl-postgres`. Lệnh không bật Trading hoặc Telegram.

Kiểm thử SQLite không thay thế kiểm thử PostgreSQL và kiểm tra khởi động thật.
Ngày nghỉ chỉ kiểm được ACK/liveness của stream; không gọi đó là nghiệm thu
tick đang giao dịch. Thông tin vận hành được trình bày theo quan sát thực tế.

Kết quả cài mới, cold load, chuyển phiên và các phép đo giới hạn thời gian:
[báo cáo bàn giao ETL](../research/etl-handoff-verification-20261114.md).


## Sao lưu và chuyển dữ liệu sang máy khác

Source và `.env` không chứa dữ liệu PostgreSQL. Khi chuyển máy, có hai lựa chọn:
chạy Setup và nạp lại từ SSI, hoặc khôi phục bản sao PostgreSQL để giữ snapshot
nghiên cứu cũ. Nạp lại ở thời điểm khác không bảo đảm có cùng snapshot ID hoặc
cùng bản sửa giá từ nguồn.

Trong Ubuntu/WSL, dùng `pg_dump` cùng major version PostgreSQL đang chạy
(Setup hiện cài công cụ PostgreSQL tương ứng). Các giá trị HOST, PORT, USER,
DATABASE lấy từ cấu hình DB của chính máy; nhập mật khẩu khi được hỏi, không
đặt mật khẩu vào command line. Thay các placeholder trước khi chạy:

```bash
mkdir -p /mnt/t/Downloads/KhoaLuan/backups
pg_dump -h HOST -p PORT -U USER -W -Fc --no-owner --no-acl \
  -f /mnt/t/Downloads/KhoaLuan/backups/market-YYYYMMDD.dump DATABASE
```

`pg_dump` lấy bản sao nhất quán khi hệ thống còn hoạt động. Nếu cần ghi nhận
đúng tập dữ liệu tại thời điểm nghiệm thu, Stop ứng dụng trước khi sao lưu.
Giữ file backup ngoài thư mục public và lưu thêm bản sao trên ổ khác. Backup
chứa toàn bộ dữ liệu của DB, gồm cả dữ liệu người dùng nếu dùng chung DB.

Trên máy đích: cài công cụ, tạo **database mới còn rỗng** và user có quyền ghi.
Không Start ứng dụng trước bước restore. Chạy trong WSL, thay placeholder:

```bash
pg_restore -h HOST -p PORT -U USER -W -d NEW_EMPTY_DATABASE \
  --no-owner --no-acl --single-transaction --exit-on-error \
  /path/to/market-YYYYMMDD.dump
```

Trỏ DATABASE_URL của máy đích tới database vừa khôi phục, chạy Setup để tạo cấu
hình máy mới, rồi Start để nâng migration nếu cần. Không chép `machine.json`
của máy cũ. Đối chiếu snapshot ID, hash, số dòng, số mã ready/no_data ở admin;
checkpoint giúp collector tiếp tục từ trạng thái đã sao lưu. Các thay đổi sau
thời điểm backup cần được nguồn cung cấp lại; backup không giữ giá chưa kịp ghi.

Lưu backup định kỳ theo mức mất dữ liệu có thể chấp nhận, và luôn trước khi
nâng phiên bản hoặc chuyển máy. Kiểm tra thử restore vào DB riêng; file tồn tại
hoặc lệnh dump thành công chưa đủ chứng minh khôi phục được. Ca nghiệm thu
16/11 đã dump/restore DB mới nạp, crash riêng PostgreSQL và kiểm lại cùng
snapshot/251.652 dòng. Đây không phải kiểm tra khôi phục toàn bộ hệ điều hành.

Theo dõi dung lượng bằng truy vấn trong công cụ quản trị PostgreSQL:

```sql
SELECT pg_size_pretty(pg_database_size(current_database()));
SELECT relname, pg_size_pretty(pg_total_relation_size(relid)) AS total_size
FROM pg_catalog.pg_statio_user_tables
ORDER BY pg_total_relation_size(relid) DESC LIMIT 10;
```

Ghi số đo định kỳ cùng số snapshot/revision để dự báo dung lượng theo dữ liệu
thực tế. Không tự xóa các revision đang được snapshot hoặc kết quả nghiên cứu
tham chiếu; retention báo giá 7 ngày không xóa lịch sử snapshot.


Đo realtime SSI đang chạy mà không khởi động thêm collector:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Measure-Live.ps1 -DurationSeconds 120
```

Có thể thêm `-WaitForTradeSeconds 3600` để chờ giao dịch mới tối đa một giờ
trước khi bắt đầu đo. Cần giữ ứng dụng/collector đang chạy. File JSON được lưu
dần tại `artifacts/qa/live-market/`; dừng lệnh không làm mất các mẫu đã lưu.
`outcome=observed_live_trades` cần có dòng mới với thời điểm giao dịch còn mới
(tối đa 60 giây) trong giờ phiên ngày thường; replay giá cũ không được coi là
bằng chứng live. Không nhận giá thì ghi rõ `no_fresh_live_trades_observed`.
Khung giờ chỉ là bộ lọc nghiệm thu, không thay thế lịch nghỉ chính thức của sàn.

`visibility_delay_upper_bound_ms` đo từ thời điểm collector nhận đến khi phép
đọc DB nhìn thấy, bao gồm độ trễ polling 2 giây. Không dùng nó làm độ trễ sàn
hoặc độ trễ mạng SSI. Giới hạn 50.000 mẫu độ trễ đầu tiên, tổng số dòng vẫn được
đếm; 60 mẫu trạng thái cuối được giữ trong JSON. Các thống kê queue → DB của
collector có thể là cực đại từ lúc collector khởi động, không chỉ cửa sổ đo.


Theo dõi liên tục qua các phiên (mặc định 24 giờ, chỉ đọc DB/API đang chạy):

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Measure-Soak.ps1 -DurationSeconds 86400
```

Giữ ứng dụng và terminal của phép đo hoạt động. JSON lưu tổng hợp sau mỗi mẫu;
file `.jsonl` cùng tên giữ tất cả mẫu theo thời gian. Dữ liệu ở
`artifacts/qa/market-soak/` gồm heartbeat, PID, trạng thái stream, cutoff lịch sử,
snapshot, số mã, kích thước DB, RSS/CPU của collector và thời gian đọc status API.
Sampling mỗi 60 giây có thể bỏ qua sự cố ngắn hơn khoảng đó; RSS là đỉnh được
lấy mẫu, không phải đỉnh tuyệt đối. CPU là độ tăng bộ đếm giữa các lần đọc của
từng PID, không bao gồm phần trước mẫu đầu tiên. Nếu DB lỗi, xem số lỗi và dòng
nhật ký, không coi số đo DB cũ là kích thước mới. API snapshot và DB snapshot
được ghi riêng để đối chiếu; có thể khác tạm thời nếu chu kỳ publish xảy ra giữa
hai lần đọc. `outcome=finished` chỉ nghĩa đã đủ thời gian theo dõi, không tự
khẳng định hệ thống đạt. Kiểm toàn bộ mẫu, sự cố, chuyển snapshot cuối phiên và
đối chiếu nguồn trước khi kết luận. Một lượt 24 giờ không chứng minh vận hành
ổn định vô thời hạn hoặc tốc độ tăng dữ liệu cố định hàng tháng.
