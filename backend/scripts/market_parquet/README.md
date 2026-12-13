# Giá ngày SSI FCData V3

## Phạm vi

Chỉ dùng cho bản sao phát triển hoặc QA. Hai cờ API và collector mặc định tắt. Dữ liệu Parquet nằm trong schema market_ssi của PostgreSQL. Schema mới độc lập với giá trong phiên. Không dùng tài khoản quản trị hoặc cấu hình Docker đang phục vụ cho thử nghiệm.

* SSI_PARQUET_ENABLED bật tra giá ngày khi người dùng nêu rõ loại giá. Chỉ dùng một mã trong danh mục và một ngày hoặc phiên mới nhất. Câu hỏi không nêu loại giá đi theo luồng Market hiện có. Với truy vấn ngoài phạm vi, giữ bộ điều phối và ràng buộc truy cập.
* SSI_V3_ADJUSTED_HISTORY chỉ bật đồng thời trên worker và API sau khi kiểm chứng cơ sở giá và độ phủ toàn bộ snapshot dùng thử. Không bật trên kho còn lẫn nhãn cũ. Quy tắc nhận dạng dành cho SSI FCData V3, protocol v3, historical 1D. Không điều chỉnh OHLC lần nữa.
* Mã nguồn PriceBar cũ có thể lưu 3 chữ số thập phân có nghĩa sau dấu phẩy. Parquet giữ 4 chữ số. Mỗi tệp chứa cả lịch sử của một mã. SHA-256 xác định phiên bản. Thời điểm nạp là lúc kho ghi nhận tệp, không phải ngày giao dịch hay thời điểm SSI thay đổi dữ liệu.
* Truy vấn Parquet trả chứng cứ cho từng cột, kèm mã, ngày, giá trị, đơn vị, thời điểm nạp và cùng mã phiên bản. Có thể kiểm chứng bằng cách lọc market_ssi.ssi_daily theo sha256, ticker, session_date. Tra cứu có snapshot hoặc as_of không được chuyển sang bản Parquet mới nhất.

## API đọc kho SSI riêng

Khi kho Parquet tách khỏi cơ sở dữ liệu Chat, cấp riêng cho API biến bí mật `SSI_PARQUET_READ_DSN` (PostgreSQL với psycopg). Giữ `SSI_PARQUET_ENABLED=true`. Tài khoản này chỉ cần CONNECT vào kho SSI, USAGE trên schema market_ssi và SELECT trên ssi_daily_latest, ssi_files. API dùng giao dịch chỉ đọc. Khi kho riêng gián đoạn, API báo lỗi nguồn và không tự chuyển sang kho khác. Nếu bỏ trống biến này, API đọc schema market_ssi trong cơ sở dữ liệu hiện tại. Tài khoản nhập liệu dùng cấu hình riêng. Không cấp DSN đọc của API cho tác vụ tải dữ liệu.

Cờ `SSI_V3_ADJUSTED_HISTORY` độc lập với nguồn Parquet. Không đổi nhãn lịch sử của kho Chat chỉ vì đã nối được kho SSI riêng.

## Cài đặt QA

Từ thư mục gốc trên PowerShell, dùng Python 3.12 và Docker Linux. Trên Windows khi chạy trực tiếp Uvicorn với Psycopg bất đồng bộ, thêm tùy chọn `--loop asyncio:SelectorEventLoop`. API Docker Linux không cần tùy chọn này.

```powershell
uv sync --locked --project backend --extra dev --extra news
uv pip install --python backend/.venv/Scripts/python.exe -r backend/requirements-financial-pdf.txt
docker build -t astro-ssi-decoder:qa backend/scripts/market_parquet
Set-Location backend
$py = (Resolve-Path .venv/Scripts/python.exe).Path
$cfg = Read-Host 'Đường dẫn cấu hình riêng ngoài repo'
$env:DATABASE_URL = Read-Host 'SQLAlchemy URL của PostgreSQL QA biệt lập'
& $py -m alembic current
& $py -m alembic upgrade 0027_ssi_daily
```

Chỉ thực hiện trên bản sao có danh mục thật, market_symbol_sync, universe, revision và snapshot đầy đủ. Cấu hình mẫu không chứa khóa. Dừng nếu sai đích, snapshot chưa công bố hoặc chưa có sao lưu. Tách tài khoản migration khỏi API và worker. API cần USAGE schema và SELECT trên ssi_daily_latest, ssi_files. Worker cần đọc snapshot và dữ liệu giá, tạo bảng tạm, đọc và INSERT bảng ssi_files, ssi_daily, ssi_checks. Không cấp API quyền ghi các bảng này. Cơ chế đổi nhãn yêu cầu tài khoản bảo trì riêng.

Sao chép settings.example.txt ra ngoài Git và đặt SSI_PARQUET_ENABLED=true trong bản cấu hình thử. Đặt riêng biến môi trường tương ứng cho API. Đặt SSI_PARQUET_DB trùng tên database kết thúc bằng _qa hoặc _dev. DSN worker dùng postgresql, SQLAlchemy dùng postgresql+psycopg. Lấy snapshot đã công bố từ kho đích. Đặt cache riêng theo kho, ngoài repo và chỉ cho tài khoản chạy tác vụ truy cập. Chỉ tiến trình tải cần bí mật SSI. Không chia sẻ tệp cấu hình, XML, token, cache hay dữ liệu. Không dùng cùng khóa trên nhiều máy thiếu bộ điều phối hạn mức chung.

## Nạp, kiểm kê và phục hồi

```powershell
& $py -m scripts.market_parquet.ingest $cfg --symbols FPT HPG VNM
& $py -m scripts.market_parquet.ingest $cfg --symbols FPT HPG VNM --apply
& $py -m scripts.market_parquet.universe $cfg --limit 3
& $py -m scripts.market_parquet.consume $cfg
& $py -m scripts.market_parquet.coverage $cfg
& $py -m scripts.market_parquet.audit_review $cfg
```

Cả hai lượt pilot đều có thể gọi SSI. Lượt đầu dùng cache preview riêng và hoàn tác giao dịch. Lượt --apply dùng tệp hiện hành và kiểm lại từ đầu. Đọc worker.log và import.log trong cache. Khi chưa cấp hạn mức toàn kho, giữ danh sách SSI_PARQUET_SYMBOLS. Để lấy toàn bộ cổ phiếu đang hoạt động, chỉ sau khi kiểm hạn mức, bỏ danh sách và đặt SSI_PARQUET_FULL_SYNC=true. Mỗi lần chạy quét mã tới hạn, mặc định tối đa 100 mã. Bộ tải và trình nhập chỉ chạy một tiến trình mỗi loại. Tắt bộ tải ba mã cũ. Hàng đợi và thời điểm thử lại được ghi trong SQLite. Khóa và hạn mức dùng chung theo API key trên cùng tài khoản máy. Một mã cần hai yêu cầu tệp và có thể cần thêm xác thực.

Tệp trùng SHA hiện hành được bỏ qua. Tệp mới qua bộ đọc Docker chỉ đọc, không có mạng, 1 CPU, RAM 768 MiB. Kiểm cả 8 giá, đúng mã, pidkey, ngày Việt Nam, độ chính xác và biên giá. So OHLC điều chỉnh với snapshot theo phiên, ngưỡng 0,001 đồng. Không suy đoán nguyên nhân khi khác giá. Không công bố nếu thiếu phiên cũ, lùi ngày, quay về hash bị thay thế hoặc ngày cuối không kiểm chứng được. Giữ tệp gốc theo SHA, lý do trong .review và các dòng loại trong CSV. Lỗi hạ tầng giữ việc chờ xử lý. Không xóa queue.db, không đổi đuôi tệp cách ly.

Sau khi kiểm phiếu audit, tạo bản CSV riêng chỉ gồm hàng đã duyệt, giữ nguyên tiêu đề và mọi giá trị. Với revision_difference cần kiểm thời điểm, dữ liệu nguồn và thay đổi của SSI trước khi duyệt. Không tự duyệt từ chênh lệch. Chỉ nạp phần hợp lệ. Các lần chạy ghi riêng biên nhận. Nếu hash đổi, phải kiểm lại phiếu.

```powershell
$approved = Read-Host 'Đường dẫn CSV đã duyệt'
& $py -m scripts.market_parquet.recover_sessions $cfg --approval $approved
& $py -m scripts.market_parquet.recover_sessions $cfg --approval $approved --apply
& $py -m scripts.market_parquet.coverage $cfg
```

## Đổi nhãn có kiểm soát và quay lui

Dừng hai lịch, collector, API thử và bảo đảm không còn người ghi. Sao lưu PostgreSQL cùng cache. Dùng snapshot, database và phiếu của chính môi trường này. Phiếu basis phải đủ từng revision và chỉ chọn hàng eligible=True. Không dùng phiếu audit thay phiếu basis. Công cụ từ chối nếu một revision được nhiều snapshot dùng chung hoặc đã ghim SQL. Không đổi kiểu giá trên snapshot chưa có chứng cứ.

```powershell
& $py -m scripts.market_parquet.basis $cfg
$rows = Read-Host 'Phiếu basis đã đối soát'
& $py -m scripts.market_parquet.basis $cfg --apply $rows
& $py -m scripts.market_parquet.basis $cfg
```

Khi quay lui, tắt Parquet, khôi phục bản API và snapshot đã kiểm. Xem trước bằng `python -m scripts.market_parquet.basis CONFIG --rollback`, duyệt CSV mới, chạy lại với `--rollback --apply CSV`. So số dòng, nhãn và tổng kiểm OHLC trước khi mở lại. Nếu revision đã bị ghim sau chuyển đổi, dùng bản sao lưu riêng để giữ replay. Không xóa dữ liệu kiểm toán. Alembic chỉ cho hạ schema rỗng. Dữ liệu mới do collector tạo dưới cờ adjusted có phiên bản riêng.

## Lịch Windows và kiểm thử

Trở về gốc repo. Cài đặt mặc định chỉ xem trước. Chỉ thêm -Apply sau khi kiểm đích, không tạo lịch nếu đã có lịch tương đương. Tài khoản tương tác cần quyền chạy Docker. Hai lịch theo UTC+7 kiểm hàng đợi mỗi 30 và 5 phút, bao gồm mốc 08:15, 18:15 và 08:16, 18:16. Khi đã thành công, mã đến hạn vào mốc 18:15 ngày làm việc tiếp theo, chưa lọc nghỉ lễ. Lỗi thiếu tệp chờ 72 giờ, cách ly chờ 24 giờ. Lịch kiểm hàng đợi không đồng nghĩa gọi lại SSI mỗi 5 phút.

```powershell
Set-Location ..
./scripts/Register-SsiTasks.ps1 -Venv backend/.venv -Config $cfg -Prefix AstroFi-SSI-QA
./scripts/Set-SsiWindowless.ps1 -MarketDir backend/scripts/market_parquet -ImportTask AstroFi-SSI-QA-Import -DownloadTask AstroFi-SSI-QA-Parquet
```

Lệnh thứ hai dành riêng hai lịch đã có, kiểm lối vào và venv trước. Nếu Import cũ không có đối số cấu hình, đặt SSI_PARQUET_CONFIG ở cấp tài khoản người chạy. XML sao lưu ở LocalAppData, chỉ khôi phục action cũ từ đúng bản đã lưu. Linux dùng scheduler hiện có, cùng các module và cấu hình riêng, không dùng pythonw.

Chạy từ backend với SSI_PARQUET_TEST_DSN trỏ kho kiểm thử đã migration, FINAGENT_ETL_TEST_DATABASE_URL trỏ PostgreSQL thử trống riêng. Chạy `python -m pytest tests/unit tests/integration`. Dữ liệu mô phỏng trong test giao dịch luôn rollback. Kiểm câu hỏi bằng hội thoại mới, đọc sự kiện cuối SSE và lịch sử sau khởi động lại. Ví dụ “Giá gốc và giá điều chỉnh của FPT ngày 09/09/2026 là bao nhiêu?”, “Giá mở cửa chưa điều chỉnh của HPG ngày 25/06/2025 là bao nhiêu?”, “Giá điều chỉnh VNM phiên gần nhất?”. Câu không nêu loại giá phải dùng đường cũ. Không thay ngày khi kho thiếu phiên.
