# Astro Fi

[FinAgent — mã nguồn, thuật toán và cách dựng gói BCTC](workers/financial/README.md)

[Mục lục tài liệu](docs/README.md) · [Chạy bản demo tích hợp trên Windows](docs/installation/AI_SETUP_GUIDE.md)

## Dự án làm gì

Astro Fi là hệ thống hỏi đáp về chứng khoán Việt Nam. Chat dùng dữ liệu giá SSI, tin đã lưu hoặc tìm trên web, và báo cáo tài chính để trả lời kèm nguồn. Người dùng có thể kiểm tra phiên giao dịch, mở bài báo gốc hoặc xem đúng trang PDF. Web và Telegram hỗ trợ xem danh mục SSI Cash sau khi người dùng liên kết tài khoản và xác thực.

## Kiến trúc tổng thể

Web và Telegram gửi câu hỏi đến API. Bộ điều phối chọn một hoặc nhiều nhánh xử lý, sau đó tổng hợp kết quả kèm nguồn để người dùng kiểm tra.

[![Luồng hỏi đáp Astro Fi qua ba nhánh Tin tức, Báo cáo tài chính và Thị trường](docs/architecture/system-architecture.png)](docs/architecture/system-architecture.png)

[Mở sơ đồ ở kích thước gốc (4.100 × 2.450)](docs/architecture/system-architecture.png)

- **Tin tức** mặc định tìm trong kho bài báo. [Bản demo](scripts/demo.ps1) bật tìm kiếm kết hợp từ khóa và vector. Ở chế độ Live, hệ thống có thể tìm thêm tin khi cần.
- **Báo cáo tài chính** dùng FAISS và BM25 để tìm đoạn thuyết minh. Nhãn *Qdrant (Proposed)* trong hình chỉ phương án mở rộng. [Chế độ đối chiếu](scripts/financial-r2/README.md) so sánh kết quả Qdrant với FAISS.
- **Thị trường** kiểm tra câu lệnh SQL trước khi truy vấn PostgreSQL ở chế độ chỉ đọc. Nhóm có thể bật [dữ liệu giá gốc và giá điều chỉnh từ SSI Parquet](backend/scripts/market_parquet/README.md) khi đã chuẩn bị dữ liệu.

Admin theo dõi tiến độ nạp dữ liệu, lịch chạy và lỗi của từng nhánh.

Các bước dưới đây dùng PowerShell trên Windows. Chạy lệnh từ thư mục chứa `README.md`.

## Mục lục

1. [Chuẩn bị trước khi chạy](#1-chuẩn-bị-trước-khi-chạy)
2. [Tạo cấu hình lần đầu](#2-tạo-cấu-hình-lần-đầu)
3. [Khởi động và kiểm tra hệ thống](#3-khởi-động-và-kiểm-tra-hệ-thống)
4. [Vận hành ba luồng ETL](#4-vận-hành-ba-luồng-etl)
5. [Sử dụng Web, danh mục và Telegram](#5-sử-dụng-web-danh-mục-và-telegram)
6. [Mở Web trên điện thoại qua HTTPS](#6-mở-web-trên-điện-thoại-qua-https)
7. [Xử lý và nạp báo cáo tài chính mới](#7-xử-lý-và-nạp-báo-cáo-tài-chính-mới)
8. [Dừng, chạy lại và xử lý lỗi](#8-dừng-chạy-lại-và-xử-lý-lỗi)
9. [Chạy bằng Windows và WSL](#9-chạy-bằng-windows-và-wsl)
10. [Cấu trúc và kiểm thử](#10-cấu-trúc-và-kiểm-thử)

## 1. Chuẩn bị trước khi chạy

### 1.1. Công cụ và mã nguồn

Cài **Git for Windows** và **Docker Desktop**. Mở Docker Desktop, dùng **Linux containers** với WSL 2. Dự án dùng Docker Compose từ **2.24.6**. Docker cài Python, Node.js và pnpm bên trong image. Lần đầu cần Internet và dung lượng trống cho các image, model BGE-M3, tokenizer và dữ liệu. [Cài Git](https://git-scm.com/install/windows) · [Cài Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/)

```powershell
git --version
docker version
docker compose version
docker info --format '{{.OSType}} {{.Architecture}}'
```

Lệnh cuối cần báo `linux`. Nếu Docker báo không kết nối được Engine, mở Docker Desktop, đợi khởi động xong rồi chạy lại.

Clone kho mã nguồn sau khi được cấp quyền.

```powershell
git clone https://github.com/trungtada123/KLTN.git AstroFi
Set-Location .\AstroFi
```

Cấu hình Compose đầy đủ phục vụ Web, API FastAPI, PostgreSQL, Admin, worker RSS, SearxNG, Prefect và Telegram. Bộ thu giá SSI chạy cùng API.

### 1.2. Ba thư mục báo cáo tài chính

Chuẩn bị bộ dữ liệu BCTC đã phát hành cho Astro Fi rồi giải nén. Đặt các thư mục dữ liệu bên ngoài Git. Ví dụ dưới đây dùng ổ `C:`.

| Thư mục ví dụ | Cần có ở đúng cấp thư mục | Công dụng |
|---|---|---|
| `C:/AstroFi-data/release` | `release.json`, `exact-lookup.json`, `bundle/` | Kho PDF và chỉ mục để hỏi đáp ngay sau khi khởi động |
| `C:/AstroFi-data/worker` | Bộ worker R2 đã kiểm, gồm `catalog.tar.gz`, `exact-lookup.json` và `revision/revision_worker.py` | Khởi tạo bộ đọc BCTC |
| `C:/AstroFi-data/etl-build` | `BUNDLE_MANIFEST.json`, `workspace/` và bộ tài liệu nguồn tương ứng | Dựng ứng viên chỉ mục khi có PDF mới |

Nếu gói có cấu trúc `R2/worker`, trỏ vào đúng thư mục `worker`. Nếu nhóm cung cấp SHA-256 của ZIP, chạy `Get-FileHash -Algorithm SHA256 "C:\duong-dan\goi.zip"` rồi đối chiếu. Các thư mục này là đầu vào riêng của chế độ BCTC đầy đủ. Giữ nguyên cấu trúc file để Compose kiểm danh mục, chỉ mục và SHA-256 của PDF.

### 1.3. Tài khoản và khóa dịch vụ

| Cần chuẩn bị | Cách lấy và nơi sử dụng |
|---|---|
| **SSI FastConnect Data** API Key và API Secret | ETL thị trường. Đăng ký và kiểm tra quyền dữ liệu trong mục Dịch vụ API của SSI iBoard. [Hướng dẫn SSI FCData](https://www.ssi.com.vn/upload/files/KHCN/Huong-dan-GDCK/IB-Web/SSI_HUONG_DAN_SU_DUNG_FASTCONNECT_DATA.pdf#page=1) |
| **Một khóa Gemini API có thanh toán** | Tạo khóa trong Google AI Studio, bật thanh toán cho dự án cấp khóa và kiểm quyền gọi model. Dùng cùng khóa cho Chat, xếp hạng tin và hỏi đáp BCTC. [Gemini API keys](https://aistudio.google.com/docs/api-key) |
| **Telegram bot token** | Mở `@BotFather`, gửi `/newbot`, đặt tên hiển thị và username theo yêu cầu của Telegram, rồi lưu token bot. Mỗi token chỉ dùng cho một tiến trình nhận tin nhắn. [Hướng dẫn BotFather](https://core.telegram.org/bots/features#botfather) |
| **SSI FastConnect Trading** API Key và API Secret | Chỉ cần khi người dùng muốn xem danh mục Cash. Người dùng nhập hai khóa và OTP ở Web Astro Fi sau khi đăng nhập. [Hướng dẫn SSI FCTrading](https://www.ssi.com.vn/upload/files/KHCN/Huong-dan-GDCK/IB-Web/HUONG-DAN-SU-DUNG-FASTCONNECT-TRADING.pdf#page=1) |
| **LandingAI API key** | Tạo khóa trong tài khoản LandingAI để bộ ETL trích xuất bảng từ PDF mới. Bước quét và xác minh PDF có thể chạy với ngân sách OCR bằng 0. [LandingAI](https://landing.ai/) |

### 1.4. Chạy thử bằng dữ liệu mẫu

Nếu muốn xem Web trước khi điền khóa, dùng cấu hình lõi. Chế độ này nạp bộ giá mẫu và chưa cần khóa SSI, Gemini, Telegram hoặc gói BCTC. Dùng các cổng dưới đây nếu chúng còn trống.

```powershell
$core = 'infra/compose/docker-compose.core.yml'
docker compose -p astrofi-demo -f $core up -d --build --wait --wait-timeout 300
Invoke-RestMethod http://127.0.0.1:5173/api/v1/ready
```

Mở [Chat](http://127.0.0.1:5173/chat), [Thị trường](http://127.0.0.1:5173/market) hoặc [Đăng ký](http://127.0.0.1:5173/register). Khi thử xong, dừng bằng `docker compose -p astrofi-demo -f $core stop`. Dữ liệu thử được giữ lại theo tên project `astrofi-demo`.

## 2. Tạo cấu hình lần đầu

Nếu máy đã chạy Astro Fi, dùng lại tên Compose project, thông tin PostgreSQL và các khóa đã có. Đổi khóa mã hóa sẽ làm thông tin kết nối SSI đã lưu không đọc được. Đổi mật khẩu trong file cấu hình cần đồng bộ với mật khẩu PostgreSQL hiện hành.

### 2.1. File cấu hình và bí mật cục bộ

```powershell
if (Test-Path .env.stack) { throw 'Đã có .env.stack. Hãy sửa file hiện có.' }
Copy-Item .\infra\compose\.env.stack.example .\.env.stack
New-Item -ItemType Directory -Force .\.docker-data | Out-Null
(Resolve-Path .\.docker-data).Path.Replace('\','/')
```

Dùng kết quả dòng cuối làm đường dẫn tuyệt đối trong `.env.stack`. Tạo `api.env`, `ssi.env`, `telegram.env` và `admin.env` bên trong `.docker-data` bằng Notepad hoặc VS Code. Lưu UTF-8 và kiểm tra tên file không có đuôi `.txt`.

Máy mới cần ba giá trị riêng. Chạy đoạn này một lần ở máy vận hành và điền kết quả vào các file ở dưới. Các giá trị sẽ xuất hiện trên PowerShell, nên thao tác khi không chia sẻ màn hình.

```powershell
function New-AstroFiSecret {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    [Convert]::ToBase64String($bytes)
}
$dbSecret = (New-AstroFiSecret) -replace '[^A-Za-z0-9]', ''
$sessionSecret = (New-AstroFiSecret) -replace '[^A-Za-z0-9]', ''
$vaultSecret = (New-AstroFiSecret).Replace('+','-').Replace('/','_')
"PostgreSQL: $dbSecret"
"Phiên Web:  $sessionSecret"
"Mã hóa SSI: $vaultSecret"
```

**`.docker-data/api.env`**

```dotenv
IDENTITY_SESSION_SECRET=<giá trị Phiên Web>
CREDENTIAL_ENCRYPTION_KEY=<giá trị Mã hóa SSI>
LLM_ENABLED=true
QUERY_ROUTER_MODE=ai
MARKET_QUERY_ENGINE=text_to_sql
MARKET_HISTORY_START=2022-01-01
GEMINI_API_KEY=<khóa Gemini>
FINANCIAL_REPORTS_AI_DIALOGUE_ENABLED=true
NEWS_RETRIEVAL=semantic
NEWS_SEARXNG_URL=http://searxng:8080
```

Bộ đọc BCTC dùng chung `GEMINI_API_KEY`. Nếu cần khóa riêng cho BCTC, đặt thêm `FINANCIAL_REPORTS_GEMINI_API_KEY`. Giữ các model mặc định khi thiết lập lần đầu. Mỗi khi đổi model, kiểm quyền, thanh toán và hạn mức trong dự án cấp khóa.

**`.docker-data/ssi.env`**

```dotenv
SSI_FCDATA_API_KEY=<FastConnect Data API Key>
SSI_FCDATA_API_SECRET=<FastConnect Data API Secret>
SSI_FCDATA_PROTOCOL=v3
```

**`.docker-data/telegram.env`**

```dotenv
TELEGRAM_BOT_TOKEN=<token bot của bạn>
SSI_LIVE_ENABLED=true
CREDENTIAL_ENCRYPTION_KEY=<cùng giá trị Mã hóa SSI trong api.env>
```

**`.docker-data/etl.env`** chỉ tạo khi cần xử lý PDF mới bằng LandingAI. Dùng lại khóa Gemini của bước trên.

```dotenv
LANDINGAI_API_KEY=<khóa LandingAI>
FINANCIAL_REPORTS_GEMINI_API_KEY=<cùng khóa Gemini>
```

**`.docker-data/admin.env`** ban đầu nhập một dòng. Mục 2.3 sẽ bổ sung hash mật khẩu.

```dotenv
ADMIN_USERNAME=operator
```

Giữ các file chứa khóa trên máy chạy. Người nhận tự điền khóa được cấp cho họ.

### 2.2. File `.env.stack`

Giữ dòng `COMPOSE_FILE` và `COMPOSE_PATH_SEPARATOR` của mẫu để bật các thành phần của hệ thống. Chỉnh các dòng bên dưới trong file và thêm các dòng chưa có. Thay cả dấu `< >` bằng giá trị phù hợp. Với mật khẩu PostgreSQL do đoạn lệnh trên tạo, điền đúng cùng chuỗi cho mật khẩu và URL.

```dotenv
COMPOSE_PROJECT_NAME=astrofi
ASTROFI_WEB_PORT=5173
ASTROFI_API_PORT=8000
ASTROFI_ADMIN_PORT=5174
ASTROFI_POSTGRES_PASSWORD=<giá trị PostgreSQL>
ASTROFI_DATABASE_URL=postgresql+psycopg://finagent:<cùng mật khẩu>@postgres:5432/finagent
ASTROFI_API_ENV_FILE='C:/Projects/AstroFi/.docker-data/api.env'
ASTROFI_ADMIN_ENV_FILE='C:/Projects/AstroFi/.docker-data/admin.env'
ASTROFI_SSI_ENV_FILE='C:/Projects/AstroFi/.docker-data/ssi.env'
ASTROFI_TELEGRAM_ENV_FILE='C:/Projects/AstroFi/.docker-data/telegram.env'
ASTROFI_TELEGRAM_WEB_URL=http://127.0.0.1:5173
ASTROFI_SEED_MARKET=false
ASTROFI_NEWS_MODE=live
ASTROFI_RSS_INTERVAL_SECONDS=1800
ASTROFI_NEWS_ARCHIVE_ENABLED=true
ASTROFI_ETL_AUTO_SCHEDULE=true
ASTROFI_ETL_MAX_NEW_OCR=0
# Nếu đã tạo file etl.env, bỏ dấu # và sửa đường dẫn:
# ASTROFI_ETL_ENV_FILE='C:/Projects/AstroFi/.docker-data/etl.env'
BCTC_RELEASE_DIR='C:/AstroFi-data/release'
BCTC_R2_WORKER_DIR='C:/AstroFi-data/worker'
BCTC_ETL_BUILD_DIR='C:/AstroFi-data/etl-build'
BCTC_DOWNLOAD_MODELS=true
```

- `ASTROFI_ETL_AUTO_SCHEDULE=true` tạo lịch 20:00 khi đăng ký lịch lần đầu. Với ngân sách OCR bằng 0, lịch mới thu và xác minh PDF. Nếu muốn **dựng ứng viên chỉ mục tự động** từ lần thiết lập đầu, điền khóa vào `.docker-data/etl.env` ở mục 2.1 và đặt `ASTROFI_ETL_MAX_NEW_OCR` lớn hơn 0 trước lần khởi động đầu tiên. Khi lịch đã tồn tại, Prefect giữ trạng thái và tham số đã lưu. Việc nạp ứng viên vào kho hỏi đáp vẫn cần đối chiếu và thực hiện theo mục 7.2.
- Địa chỉ `127.0.0.1` dành cho máy chạy. Muốn mở các link Telegram từ điện thoại, xem mục 6.
- Nếu nhóm bàn giao cache model đủ phiên bản, dùng `BCTC_MODEL_CACHE_TYPE=bind`, `BCTC_MODEL_CACHE_SOURCE='C:/AstroFi-data/model-cache'` và `BCTC_DOWNLOAD_MODELS=false`. Cache cần có `sentence_transformers/` và `tiktoken/`.

Tạo chỗ gắn volume đầu ra của bộ đọc. Sửa `$releaseDir` cho đúng thư mục của máy bạn.

```powershell
$releaseDir = 'C:\AstroFi-data\release'
if (-not (Test-Path (Join-Path $releaseDir 'release.json'))) {
    throw 'Chưa tìm thấy release.json. Kiểm tra thư mục BCTC.'
}
$runtimeCache = Join-Path $releaseDir 'bundle/workspace/finagent_v1_1/.runtime_cache'
New-Item -ItemType Directory -Force $runtimeCache | Out-Null
docker compose --env-file .env.stack config --services
```

### 2.3. Đặt mật khẩu Admin

Dùng đoạn lệnh sau để gọi chính hàm tạo hash của Astro Fi. Nhập mật khẩu riêng dài từ 14 đến 256 ký tự khi được hỏi. Mật khẩu được nhập ẩn. Sau khi chạy xong, tài khoản Admin là `operator` và mật khẩu là giá trị vừa nhập.

```powershell
docker compose --env-file .env.stack build api
if ($LASTEXITCODE -ne 0) { throw 'Image backend chưa build xong.' }
$adminPassword = Read-Host 'Mật khẩu quản trị mới' -AsSecureString
$passwordPtr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($adminPassword)
try {
    $passwordText = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPtr)
    $passwordBytes = [Text.Encoding]::UTF8.GetBytes($passwordText)
    $passwordInput = [Convert]::ToBase64String($passwordBytes)
    $adminHash = $passwordInput | docker compose --env-file .env.stack run --rm -T --no-deps --entrypoint python api -c 'import base64,sys; from app.core.admin_security import hash_password; print(hash_password(base64.b64decode(sys.stdin.readline().strip()).decode()))'
    if ($LASTEXITCODE -ne 0 -or $adminHash -notmatch '^scrypt-v1\$') {
        throw 'Chưa tạo được hash. Kiểm tra độ dài mật khẩu và Docker.'
    }
    @('ADMIN_USERNAME=operator', ("ADMIN_PASSWORD_HASH='" + $adminHash + "'")) |
        Set-Content -Encoding ascii .\.docker-data\admin.env
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPtr)
    Remove-Variable passwordText,passwordBytes,passwordInput,adminPassword,adminHash -ErrorAction SilentlyContinue
}
```

Nếu dùng lại đoạn lệnh để đổi mật khẩu trên máy đã chạy, áp dụng bằng `docker compose --env-file .env.stack up -d --no-deps --no-build --force-recreate admin-api` rồi đăng nhập lại Admin.

## 3. Khởi động và kiểm tra hệ thống

Mở Docker Desktop rồi chạy từ thư mục Astro Fi.

```powershell
docker compose --env-file .env.stack config --services
docker compose --env-file .env.stack up -d --build --wait --wait-timeout 1200
docker compose --env-file .env.stack ps -a
```

Cấu hình đầy đủ gồm `postgres`, `market-init`, `financial-init`, `api`, `frontend`, `admin-api`, `admin-web`, `telegram`, `searxng`, `rss-worker`, `prefect` và `financial-etl`. Hai dịch vụ có hậu tố `-init` chạy một lần để nâng schema hoặc chuẩn bị kho và bộ đọc. `Exited (0)` là kết thúc thành công. Nếu lần đầu tải model hoặc phụ thuộc lâu hơn thời hạn đợi, kiểm nhật ký rồi chạy lại lệnh `up`.

| Mở ở đâu | Dùng làm gì |
|---|---|
| [Web Astro Fi](http://127.0.0.1:5173/chat) | Đăng ký, hỏi đáp, xem giá, tin và trích dẫn |
| [API health](http://127.0.0.1:8000/api/v1/health) · [Swagger](http://127.0.0.1:8000/docs) | Kiểm backend và xem giao diện thử API |
| [Admin](http://127.0.0.1:5174/) | Theo dõi ETL, kho BCTC, nguồn tin, tình trạng dịch vụ và nhật ký |
| [SearxNG cục bộ](http://127.0.0.1:8888/) | Kiểm bộ tìm web khi News Live gặp vấn đề |
| Chat riêng với bot Telegram | Gõ `/start` hoặc `/help` |
| Prefect trong Docker | Xem worker, lịch và lượt chạy qua Admin |

```powershell
Invoke-RestMethod http://127.0.0.1:5173/api/v1/health
Invoke-RestMethod http://127.0.0.1:5173/api/v1/ready
Invoke-RestMethod http://127.0.0.1:8000/api/v1/market/full/status |
    Select-Object enabled,worker_running,phase,expected_count,ready_count,no_data_count,history_end
```

`health` báo `ok` khi API đã nhận yêu cầu. Trên máy mới, `ready` có thể chưa đạt trong lúc bộ thu đang nạp lịch sử SSI. Khi đã có dữ liệu công bố, kiểm `mode=live` và `market_data=published_history`. Xem độ phủ trong Admin để biết nạp được bao nhiêu mã.

## 4. Vận hành ba luồng ETL

Đăng nhập **Admin → ETL dữ liệu**. Từng mục đọc trạng thái, lịch và kết quả từ luồng tương ứng.

### 4.1. ETL thị trường

1. Bộ thu tự lấy danh mục cổ phiếu HOSE, HNX và UPCoM, sau đó nạp nến ngày từ **01/01/2022** hoặc ngày bắt đầu có dữ liệu của mã. Khi danh mục SSI có dòng thiếu loại chứng khoán, bộ thu tra danh sách và thống kê chỉ số SSI để loại các mã chỉ số đã xác nhận. Khi chạy lại với cùng DB, nó đọc điểm đã lưu và bù phần lịch sử còn thiếu.
2. Trong phiên, hệ thống nhận báo giá qua SSI WebSocket. Web làm mới hiển thị khoảng mỗi phút. Khi kết nối lại, bộ thu có thể bù phút đã hoàn tất qua REST. Ngoài phiên hoặc ngày nghỉ, tra giá phiên giao dịch gần nhất và đối chiếu ngày giá.
3. Trong **ETL thị trường**, xem phiên đã công bố, mã có lịch sử, mã chờ nạp và các dòng bị loại. Mục **Chất lượng & thử lại** cho xem từng mã có lỗi hoặc đang chờ. Trạng thái **Nguồn chưa có phiên** dùng khi SSI trả lịch sử trống trong khoảng được yêu cầu.
4. Mở [Thị trường](http://127.0.0.1:5173/market), chọn FPT hoặc một mã đã có lịch sử, rồi đối chiếu ngày, giá đóng cửa và khối lượng với nguồn. Có thể tra các phiên bản lịch sử đã công bố ở cuối trang ETL.

### 4.2. ETL tin tức

1. Worker thu RSS định kỳ từ **CafeF và VnExpress mỗi 30 phút**. Lần đầu worker cũng rà archive của nguồn được hỗ trợ để nạp bài đăng trong khoảng **30 ngày** trước khi chạy. Việc rà chạy nền và tiếp tục theo mốc đã lưu. Số bài còn phụ thuộc nội dung nguồn cho phép lấy.
2. Trong **ETL tin tức**, xem tín hiệu worker, lượt gần nhất, thời điểm dự kiến thu tiếp, số URL mới, số phiên bản đã lưu và bài bị loại. Có thể có 0 URL mới và vẫn lưu phiên bản cập nhật của bài cũ. **Thu RSS ngay** xếp yêu cầu cho worker.
3. Mở [Thư viện tin](http://127.0.0.1:5173/news) và chọn một bài có trong kho. Hỏi Chat về sự kiện trong bài, rồi đối chiếu nội dung, mã và link gốc. SearxNG phục vụ tìm trên web theo câu hỏi. Trang **Nguồn Tin tức** tách nguồn tìm khi hỏi và nguồn RSS định kỳ.

### 4.3. ETL báo cáo tài chính

1. Vào **ETL báo cáo tài chính** và xem worker Prefect đã sẵn sàng, lịch **20:00 mỗi ngày** và **Lượt kế tiếp** theo giờ Việt Nam. Nếu lịch tắt, chọn **Bật lại lịch** và đợi mốc kế tiếp hiện trên Admin.
2. Bấm **Quét nguồn ngay** để kiểm trước giờ chạy định kỳ. Cấu hình Docker hiện quét CafeF cho PMS, FPT, PTX, HPG, VCB, SSI, BID và ACB. Có tối đa 20 lượt tải PDF mới mỗi lần theo cấu hình runner. PDF đủ căn cứ được đưa vào hàng chờ xử lý. PDF còn thiếu thông tin về doanh nghiệp, kỳ hoặc phạm vi vào nhóm cần kiểm tra.
3. Mở **Kho BCTC** và lọc theo mã, kỳ, loại báo cáo. Hỏi Chat về một ô số có trong PDF đang phục vụ. Nếu kho có báo cáo riêng FPT quý III/2026, thử `Tổng tài sản FPT tại 30/09/2026 theo BCTC riêng là bao nhiêu?`. Mở nguồn và kiểm giá trị, đơn vị, kỳ và trang PDF.
4. Lịch ở mục 2.2 chạy tự động phần thu và kiểm tra PDF. Kho đã bàn giao phục vụ Chat khi khởi động. Việc lập chỉ mục cho PDF mới và chuyển bản phát hành làm theo mục 7.

Tham khảo cấu hình và cách kiểm tra từng nhánh trong [runbook Market](docs/runbooks/full-market.md), [runbook News](docs/news-agent.md) và [runbook Admin](docs/runbooks/admin-console.md).

## 5. Sử dụng Web, danh mục và Telegram

### 5.1. Web và Chat

1. Mở [Đăng ký](http://127.0.0.1:5173/register), tạo tài khoản Astro Fi và đăng nhập. Admin dùng tài khoản riêng.
2. Ở [Chat](http://127.0.0.1:5173/chat), chọn **Tin FPT trong 7 ngày** hoặc **So sánh FPT và VCB**. Kết quả tin có ngày đăng và link bài gốc. Kết quả giá cho biết phiên đầu và phiên cuối đã dùng. Nếu kho chưa có tin FPT, hỏi mã của một bài vừa thấy trong thư viện.
3. Thử hỏi kết hợp `Cho tôi giá đóng cửa phiên gần nhất của FPT và một tin gần đây về FPT đã lưu trong hệ thống, kèm link bài gốc.`. Kiểm giá và thời điểm nguồn giá, sau đó mở link tin. Với câu BCTC, đối chiếu thêm đơn vị, kỳ và trang PDF.
4. Vào [chi tiết FPT](http://127.0.0.1:5173/asset/FPT), chọn khoảng biểu đồ. Chỉ báo cần đủ số nến theo phương pháp tính.

Chat lưu hội thoại trong PostgreSQL. Mở **Lịch sử** để xem lại và hỏi tiếp. Với câu hỏi dữ liệu Market, `MARKET_QUERY_ENGINE=text_to_sql` cho phép Chat tạo truy vấn chỉ đọc trên tập dữ liệu thị trường được phép. Khi thiếu dữ liệu, Chat nêu phần còn thiếu. Danh mục riêng chỉ được dùng qua luồng có xác thực và sự đồng ý của người dùng. [Luồng Chat](docs/runbooks/chat-orchestrator.md) · [Truy vấn dữ liệu Market](docs/runbooks/market-text-to-sql.md)

### 5.2. Danh mục SSI Cash

1. Đăng nhập, vào [Kết nối](http://127.0.0.1:5173/connections) rồi chọn SSI Trading. Nhập API Key và API Secret của FastConnect Trading. Lưu kết nối và làm theo bước nhập OTP nếu SSI yêu cầu.
2. Mở [Danh mục](http://127.0.0.1:5173/portfolio), chọn tiểu khoản Cash. Đối chiếu số lượng, giá vốn, số dư và tài sản ròng với cùng tiểu khoản trên SSI iBoard ở thời điểm tương đương.
3. Khi muốn hỏi về tài sản đang giữ, bật **Dùng danh mục của tôi** trong Chat và xác nhận thông báo sử dụng dữ liệu danh mục để AI phân tích. Ví dụ `Mã nào chiếm tỷ trọng lớn nhất trong danh mục của tôi và tin gần đây có gì đáng chú ý?`.
4. Khi SSI hết phiên, mở lại trang Kết nối và xác thực nếu được yêu cầu. Nhập khóa SSI và OTP trên Web Astro Fi.

### 5.3. Telegram

| Lệnh trong chat riêng với bot | Kết quả mong đợi |
|---|---|
| `/start` hoặc `/help` | Hiện menu |
| `/status` | Kiểm tình trạng API và dữ liệu |
| `/price FPT` | Tra giá FPT |
| `/chart FPT 1m` | Mở liên kết biểu đồ Web |
| `/news saved FPT` | Tra tin đã lưu |
| `/reports FPT` | Tra danh mục báo cáo của FPT |
| `/portfolio` | Hiện tùy chọn liên kết hoặc tóm tắt danh mục đã liên kết |
| `/portfolio_news 14` | Xem tin về mã đang giữ trong khoảng 14 ngày |

Để liên kết danh mục, gửi `/portfolio` rồi chọn **Liên kết tài khoản Astro Fi**. Mở lời mời, đăng nhập đúng tài khoản Web và nhập mã xác nhận do bot cấp. Quay lại Telegram và chạy `/portfolio`. Có thể hỏi thêm bằng `/portfolio <câu hỏi>` và xác nhận quyền sử dụng danh mục nếu được yêu cầu. Danh mục dùng trong chat riêng.

Telegram nhận tin qua polling. Tunnel phục vụ các liên kết Web, PDF và biểu đồ từ bot. Có thể xem cách khởi động riêng, kiểm thử và hủy liên kết trong [runbook Telegram](docs/runbooks/telegram-bot.md).

## 6. Mở Web trên điện thoại qua HTTPS

Liên kết PDF, biểu đồ và liên kết tài khoản gửi từ bot cần URL Web mở được trên điện thoại. Với domain do bạn quản lý, có thể dùng cấu hình **Cloudflare Tunnel** trong dự án. Trên máy chạy, cài `cloudflared` để tạo tunnel quản lý cục bộ, định tuyến DNS và nhận file JSON credential. [Hướng dẫn tạo tunnel và DNS](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/create-local-tunnel/)

```powershell
cloudflared tunnel login
cloudflared tunnel create astrofi
cloudflared tunnel route dns astrofi app.tenmiencuaban.vn
```

Tạo `.docker-data/tunnel.yml` và thay UUID, hostname. Tệp credentials thực tế được gắn vào đường dẫn trong container.

```yaml
tunnel: <UUID của tunnel>
credentials-file: /etc/cloudflared/credentials.json

ingress:
  - hostname: app.tenmiencuaban.vn
    service: http://frontend:80
  - service: http_status:404
```

Nối `,infra/compose/docker-compose.tunnel.yml` vào cuối dòng `COMPOSE_FILE` trong `.env.stack`, rồi thêm hoặc cập nhật các dòng sau.

```dotenv
ASTROFI_TUNNEL_CONFIG_FILE='C:/Projects/AstroFi/.docker-data/tunnel.yml'
ASTROFI_TUNNEL_CREDENTIALS_FILE='C:/duong-dan/tunnel-credentials.json'
ASTROFI_APP_ENV=production
ASTROFI_FRONTEND_ORIGIN=https://app.tenmiencuaban.vn
ASTROFI_CORS_ORIGINS=https://app.tenmiencuaban.vn
ASTROFI_ALLOWED_HOSTS=api,localhost,127.0.0.1,app.tenmiencuaban.vn
ASTROFI_TELEGRAM_WEB_URL=https://app.tenmiencuaban.vn
```

Áp dụng bằng `docker compose --env-file .env.stack up -d --wait --wait-timeout 1200`. Compose có thể tạo lại dịch vụ có cấu hình thay đổi. Mở `https://app.tenmiencuaban.vn/api/v1/health`. Thử đăng nhập, mở PDF và biểu đồ từ điện thoại bằng domain HTTPS. Tunnel nối tới frontend. Admin tiếp tục truy cập qua cổng cục bộ 5174.

## 7. Xử lý và nạp báo cáo tài chính mới

Chỉ thực hiện khi cần đưa PDF mới vào phần hỏi đáp. Kiểm hồ sơ thiếu thông tin bằng PDF và trang công bố trước khi đưa vào xử lý.

Khi kho đang phục vụ có thêm tài liệu so với bộ dựng, ETL bổ sung các PDF và tệp nguồn đã xác minh vào bản dựng riêng trước khi xử lý PDF mới. Hai đầu vào phải dùng cùng cấu hình truy hồi. Prefect kiểm lại việc giữ đủ các tài liệu đang phục vụ trước khi ghi nhận ứng viên.

### 7.1. Dựng ứng viên

Kiểm tra đã tạo `.docker-data/etl.env` theo mục 2.1 và đã điền đường dẫn tuyệt đối vào `ASTROFI_ETL_ENV_FILE` trong `.env.stack`. Đặt `ASTROFI_ETL_MAX_NEW_OCR` theo ngân sách tệp mới mỗi lượt, ví dụ `1` để chạy một ca nhỏ. Đợi các lượt hiện hành hoàn tất rồi áp dụng cấu hình cho riêng worker BCTC.

```powershell
docker compose --env-file .env.stack up -d --no-deps --no-build --wait financial-etl
docker compose --env-file .env.stack exec financial-etl /opt/prefect/bin/prefect deployment run financial-etl-recurring/docker --param scan_only=false
docker compose --env-file .env.stack logs --tail 80 financial-etl
```

Xem kết quả lượt mới trong Admin. `latest.json` chứa biên nhận. Nếu có ứng viên đã kiểm, `last-verified.json` chứa đường dẫn bundle, chỉ mục và SHA-256. Đổi ngân sách hoặc chạy tay với `scan_only=false` không đổi tham số lịch đã lưu. Với lịch đang ở chế độ **Thu và kiểm tra PDF**, tiếp tục dùng lượt xử lý tay sau khi kiểm hàng chờ.

### 7.2. Nạp ứng viên đã kiểm

Trước khi chuyển kho, xác nhận `last-verified.json` thuộc đúng lượt vừa chạy và ứng viên có đủ các báo cáo cần giữ. Giữ lại đường dẫn `BCTC_RELEASE_DIR` cũ. Chọn thư mục mới chưa tồn tại để chép file từ worker.

```powershell
$candidateDir = 'C:/AstroFi-data/release-reviewed-01'
if (Test-Path $candidateDir) { throw 'Chọn thư mục phát hành mới.' }
$receiptText = docker compose --env-file .env.stack exec -T financial-etl cat /var/lib/astrofi/financial-etl/last-verified.json
if ($LASTEXITCODE -ne 0) { throw 'Chưa đọc được biên nhận.' }
$receipt = $receiptText | ConvertFrom-Json
if (-not $receipt.bundle -or -not $receipt.exact_index) { throw 'Chưa có ứng viên đã xác minh.' }
New-Item -ItemType Directory $candidateDir | Out-Null
docker compose --env-file .env.stack cp "financial-etl:$($receipt.bundle)" "$candidateDir/bundle"
if ($LASTEXITCODE -ne 0) { throw 'Chưa chép được bundle.' }
docker compose --env-file .env.stack cp "financial-etl:$($receipt.exact_index)" "$candidateDir/exact-lookup.json"
if ($LASTEXITCODE -ne 0) { throw 'Chưa chép được chỉ mục.' }
$receipt.bundle = 'bundle'
$receipt.exact_index = 'exact-lookup.json'
$descriptor = $receipt | ConvertTo-Json -Depth 12
[IO.File]::WriteAllText((Join-Path $candidateDir 'release.json'), $descriptor, [Text.UTF8Encoding]::new($false))
New-Item -ItemType Directory -Force "$candidateDir/bundle/workspace/finagent_v1_1/.runtime_cache" | Out-Null
```

Đổi `BCTC_RELEASE_DIR` sang thư mục mới, chạy `docker compose --env-file .env.stack up -d --wait --wait-timeout 1200` vào thời điểm có thể nạp lại API. `financial-init` kiểm PDF và chỉ mục. Mở Kho BCTC, hỏi về một chỉ tiêu trong PDF mới và kiểm đúng số, kỳ, đơn vị, trang gốc. Nếu không qua kiểm, đặt lại `BCTC_RELEASE_DIR` cũ rồi chạy lại lệnh trên.

## 8. Dừng, chạy lại và xử lý lỗi

### 8.1. Vận hành hằng ngày

```powershell
# Sau khi mở Docker Desktop
docker compose --env-file .env.stack up -d --wait --wait-timeout 1200
docker compose --env-file .env.stack ps -a

# Khi muốn ngừng phục vụ
docker compose --env-file .env.stack stop
```

Dùng cùng checkout, `.env.stack`, `COMPOSE_PROJECT_NAME` và Docker context khi mở lại. `stop` giữ các volume lưu DB, tin, trạng thái bot, lịch Prefect, biên nhận và cache. Khi máy hoặc Docker tắt, các luồng thu dữ liệu tạm dừng. Sau khi mở lại, kiểm theo từng nhánh trong Admin:

- **Market** đọc mốc nạp đã lưu, bù các phiên còn thiếu rồi tiếp tục thu. Kiểm ngày phiên gần nhất đã công bố và các mã đang chờ.
- **News** giữ kho bài cũ, tiếp tục quét từ tiến độ đã lưu và thu RSS theo chu kỳ. Mức bù bài phụ thuộc archive và nguồn còn truy cập được.
- **BCTC** giữ kho đang phục vụ và lịch Prefect. Muốn rà PDF mới ngay khi mở lại, chọn **Quét nguồn ngay**. Ứng viên chỉ mục được đưa vào kho phục vụ theo mục 7.

Dùng `stop` cho việc dừng hằng ngày. Lệnh `down -v` sẽ xóa dữ liệu trong volume của project.

Trước khi chuyển máy hoặc cập nhật lớn, sao lưu PostgreSQL và giữ bản sao riêng của kho tin, trạng thái Telegram, dữ liệu Prefect, kho BCTC và khóa mã hóa tương ứng. Cùng tên project trên máy mới chỉ tạo các volume mới trên máy đó. Nếu mục tiêu là cài mới với dữ liệu trực tiếp, thực hiện từ mục 1 để bộ thu tự nạp. [Thử khôi phục PostgreSQL trong project riêng](infra/compose/README.md#thử-khôi-phục-postgresql)

Nếu chỉ vừa sửa mã Admin, dùng hai lệnh dưới. Lệnh đầu dựng image backend dùng chung. Lệnh sau chỉ tạo lại hai container Admin.

```powershell
docker compose --env-file .env.stack build api admin-web
docker compose --env-file .env.stack up -d --no-deps --no-build --force-recreate --wait admin-api admin-web
```

### 8.2. Tra sự cố

| Triệu chứng | Kiểm tra và xử lý |
|---|---|
| Compose báo thiếu biến hoặc thư mục | Kiểm tra thư mục đang đứng, dòng `COMPOSE_FILE`, các đường dẫn tuyệt đối và đuôi file. Dùng `config --services` để kiểm tên dịch vụ mà không in giá trị khóa. |
| Cổng đã được dùng | Kiểm tra có bản Astro Fi khác đang chạy. Dừng đúng bản hoặc đổi cổng Web, API hoặc Admin trong `.env.stack`. Nếu đổi cổng Web, cập nhật URL bot và cấu hình origin tương ứng. |
| `market-init` báo thiếu revision Alembic | Dùng cùng tên project và cùng `.env.stack`. Chạy `docker compose --env-file .env.stack up -d --build --wait --wait-timeout 1200` để API và init nhận cùng image. Nếu init cũ vẫn còn sau lần chạy với `--no-recreate`, gỡ riêng container bằng `docker compose --env-file .env.stack rm --stop --force market-init` rồi chạy lại lệnh `up`. |
| Dịch vụ khởi tạo thoát mã lỗi khác | Xem log tương ứng. Với Market kiểm DB và quyền đăng nhập. Với BCTC kiểm đủ ba thư mục, SHA-256 và cache. `Exited (0)` là bình thường. |
| Web mở nhưng chưa thấy giá | Xem `ready`, tín hiệu collector và tiến độ nạp. Kiểm quyền FCData nếu có lỗi xác thực. Ngoài phiên, đối chiếu ngày phiên gần nhất. |
| Tin chưa phủ đủ 30 ngày | Xem lượt thu và lỗi nguồn. Lượt nạp archive chạy nền. Thử hỏi một bài đã có trong thư viện để kiểm đường tìm bài và link. |
| Gemini báo 402, 429 hoặc 503 | Kiểm phản hồi nhà cung cấp. 402 thường cần kiểm thanh toán, 429 kiểm quota, 503 kiểm trạng thái dịch vụ và thử lại một lượt sau. Sau khi đổi khóa, Compose cần tạo lại API để nạp env mới. |
| Prefect sẵn sàng nhưng lịch tắt | Vào **ETL báo cáo tài chính**, bật lịch rồi chờ Prefect tạo lượt kế tiếp. Kiểm log worker nếu Admin không xác nhận worker đang sẵn sàng. |
| Bot im lặng hoặc trùng phiên | Kiểm token, log `telegram` và tình trạng Telegram trong Admin. Dừng worker hoặc webhook khác đang dùng cùng token trước khi chạy worker này. |
| Bot trả lời nhưng link điện thoại không mở | Kiểm tên miền HTTPS, tunnel và DNS. Địa chỉ `127.0.0.1` trên điện thoại trỏ vào chính điện thoại. |
| Danh mục Cash thiếu dữ liệu hoặc hết phiên | Kiểm đúng tài khoản và tiểu khoản, xác thực lại trên Web khi được yêu cầu. Nếu Web đọc được nhưng bot không đọc được, kiểm liên kết và khóa mã hóa có cùng giá trị ở API và bot. |

```powershell
docker compose --env-file .env.stack logs --tail 80 market-init financial-init
docker compose --env-file .env.stack logs --tail 80 api frontend admin-api admin-web
docker compose --env-file .env.stack logs --tail 80 rss-worker searxng prefect financial-etl telegram
```

## 9. Chạy bằng Windows và WSL

Cách này phù hợp khi phát triển trên Windows và dùng Ubuntu trong WSL để chạy backend. Cài WSL Ubuntu, Node.js từ 24 và pnpm 11. Nếu là bản clone mới, chạy `Setup.ps1` trước khi tự tạo `.env` để launcher chuẩn bị PostgreSQL cục bộ. Với máy đã có `.env`, Setup giữ nguyên cấu hình đó.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1
# Điền khóa SSI FCData trong .env trước khi chạy Market thật
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start.ps1 -DisableFinancialReports
```

Launcher nâng schema bằng Alembic, mở API và Web, rồi chạy collector trong nền. News worker chạy cùng launcher trừ khi dùng `-DisableNewsWorker`. Trên máy đã chuẩn bị bộ đọc R2, bỏ `-DisableFinancialReports` để bật BCTC. Xem cách cài bộ đọc, chạy SearxNG cục bộ và kiểm cho từng luồng trong [runbook Market](docs/runbooks/full-market.md), [hướng dẫn BCTC R2](scripts/financial-r2/README.md) và [hướng dẫn SearxNG trên WSL](scripts/news-search/README.md).

Admin chạy riêng. Dùng `.\Admin.ps1 -Local` để thiết lập mật khẩu, `.\Start-Admin.ps1` để mở và `.\Stop-Admin.ps1` để dừng riêng Admin. Dùng `.\Stop.ps1` để dừng Web, API và các worker do launcher chính quản lý. Giữ cùng checkout khi dừng. [Runbook Admin](docs/runbooks/admin-console.md)

## 10. Cấu trúc và kiểm thử

| Đường dẫn | Nội dung |
|---|---|
| `backend/` | API FastAPI, nghiệp vụ theo miền, migration Alembic và worker |
| `frontend/`, `admin-frontend/` | Giao diện Web và giao diện quản trị |
| [`contracts/`](contracts/README.md) | Hợp đồng API và lược đồ JSON |
| `data/` | Dữ liệu mẫu, manifest và bộ câu đánh giá News |
| `infra/` | Cấu hình Docker Compose, image và SearxNG |
| `scripts/` | Công cụ thiết lập, vận hành và kiểm thử |
| `docs/` | Kiến trúc và hướng dẫn chuyên sâu |

Giữ `.env`, `.env.stack`, `.docker-data`, dữ liệu nhà cung cấp và kết quả tạo trên máy ở ngoài Git.

Chạy các lệnh sau trong môi trường phát triển riêng. Các bộ test không cần khóa dịch vụ.

```powershell
pnpm install --frozen-lockfile
pnpm --dir frontend lint
pnpm --dir frontend test
pnpm --dir admin-frontend test
pnpm --dir admin-frontend build
./scripts/check_structure.ps1
```

```powershell
Push-Location .\backend
try {
    uv sync --locked --extra dev --extra news
    uv run --no-sync pytest
} finally {
    Pop-Location
}
```

CI kiểm cấu trúc, backend, Web và khả năng khởi động Compose từ PostgreSQL trống. Một số ca tích hợp cần môi trường PostgreSQL hoặc bộ dữ liệu đã chuẩn bị riêng. [Cấu hình CI](.github/workflows/ci.yml) · [Hướng dẫn kiểm thử](scripts/qa/README.md) · [Kiến trúc dự án](docs/architecture/repository-structure.md)
