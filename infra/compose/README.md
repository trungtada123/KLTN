# Chạy Astro Fi bằng Docker Compose

## Bản đầy đủ từ `main`

Chạy từ thư mục gốc của bản clone với Docker Desktop hoặc Docker Engine và Compose 2.24.6 trở lên. Bản này gồm Web, API, PostgreSQL, Admin, bộ đọc BCTC, SSI, bot Telegram, SearxNG, worker RSS và Prefect ETL. Cloudflare Tunnel dùng thêm khi cần phục vụ tên miền HTTPS.

```powershell
Copy-Item infra/compose/.env.stack.example .env.stack
```

Điền `.env.stack` và chuẩn bị các tệp riêng trên máy chạy. Các đường dẫn mount và env file dùng đường dẫn tuyệt đối.

| Thành phần | Cần chuẩn bị |
| --- | --- |
| PostgreSQL | Đặt `ASTROFI_POSTGRES_PASSWORD` và `ASTROFI_DATABASE_URL` cùng mật khẩu. Dùng host `postgres`, cổng `5432` và DB `finagent` trong URL. Đặt `ASTROFI_SEED_MARKET=false` trước khi dùng dữ liệu thật. |
| Web và AI | `ASTROFI_API_ENV_FILE` chứa `IDENTITY_SESSION_SECRET`, `GEMINI_API_KEY`, `FINANCIAL_REPORTS_GEMINI_API_KEY`, `LLM_ENABLED=true`, `QUERY_ROUTER_MODE=ai`, `MARKET_QUERY_ENGINE=text_to_sql` và `NEWS_SEARXNG_URL=http://searxng:8080`. Có thể dùng cùng khóa Gemini cho hai biến hoặc dùng pool đúng cấu hình. Bật `FINANCIAL_REPORTS_AI_DIALOGUE_ENABLED=true` để dùng Gemini diễn giải BCTC. |
| Admin | `ASTROFI_ADMIN_ENV_FILE` chứa `ADMIN_USERNAME` và `ADMIN_PASSWORD_HASH`. Web quản trị mở ở `http://127.0.0.1:5174`. |
| SSI | `ASTROFI_SSI_ENV_FILE` chứa `SSI_FCDATA_API_KEY` và `SSI_FCDATA_API_SECRET`. Người dùng kết nối SSI Trading và xác thực OTP trên Astro Fi khi cần mở Cash. |
| Telegram | `ASTROFI_TELEGRAM_ENV_FILE` chứa `TELEGRAM_BOT_TOKEN`. `ASTROFI_TELEGRAM_WEB_URL` là URL HTTPS mà điện thoại mở được. Dùng một worker cho mỗi token. Nếu dùng Cash, đặt cùng `CREDENTIAL_ENCRYPTION_KEY` cho API và bot, cùng `SSI_LIVE_ENABLED=true` trong env Telegram. |
| BCTC | Giải nén gói kho đã nghiệm thu, trỏ `BCTC_RELEASE_DIR` vào thư mục `release` và `BCTC_R2_WORKER_DIR` vào thư mục `worker`. Lần đầu Compose có thể tải cache BGE-M3 và tokenizer. Có thể gắn cache đã có như phần Báo cáo tài chính bên dưới. |
| ETL BCTC | Trỏ `BCTC_ETL_BUILD_DIR` tới thư mục có `BUNDLE_MANIFEST.json` và `workspace/` của kho gốc dùng để dựng chỉ mục, trước bước bổ sung bộ đo token cho worker. `BCTC_RELEASE_DIR` cung cấp danh mục phục vụ để đối chiếu. Lịch Prefect mặc định tạm dừng. Trong Admin, dùng **Quét nguồn ngay** hoặc bật lịch khi muốn quét định kỳ. Mặc định không gửi OCR mới. Khi cần xử lý toàn văn, đặt `ASTROFI_ETL_ENV_FILE` tới tệp chứa `LANDINGAI_API_KEY` và `FINANCIAL_REPORTS_GEMINI_API_KEY`, rồi đặt `ASTROFI_ETL_MAX_NEW_OCR` theo ngân sách. Việc đưa ứng viên vào kho phục vụ cần kiểm biên bản và chuyển bản phát hành riêng. |

```powershell
docker compose --env-file .env.stack config --services
docker compose --env-file .env.stack up -d --build --wait --wait-timeout 1200
docker compose --env-file .env.stack ps
```

Mở Web tại `http://127.0.0.1:5173/chat` và Admin tại `http://127.0.0.1:5174`. Kiểm `/api/v1/health` và `/api/v1/ready` qua cổng Web. Kho giá thật cần thời gian đồng bộ hoặc khôi phục snapshot trước khi `/ready` báo sẵn sàng. Chạy `docker compose --env-file .env.stack logs --tail 80 rss-worker financial-etl` để đọc kết quả của hai worker. Prefect và dữ liệu ETL dùng volume riêng.

Khi cập nhật mã nguồn, chạy lại `up -d --build --wait` với cùng file môi trường và tên project. Compose dựng image backend qua dịch vụ `api` và dùng cùng image cho `market-init`. Dùng `up` ở chế độ tạo lại mặc định để container cũ nhận image mới. Nếu trước đó dùng `restart` hoặc `--no-recreate` và init báo thiếu revision, chạy `docker compose --env-file .env.stack rm --stop --force market-init` rồi chạy lại lệnh `up` ở trên. Lệnh này chỉ gỡ container khởi tạo và giữ volume PostgreSQL.

Để chạy một lượt ETL xử lý toàn văn theo ngân sách đã đặt, dùng lệnh dưới đây trong container. Khi lịch đã tồn tại, Prefect giữ giờ và trạng thái mà Admin đã lưu. **Quét nguồn ngay** luôn chỉ thu thập và xác minh hồ sơ.

```powershell
docker compose --env-file .env.stack exec financial-etl /opt/prefect/bin/prefect deployment run financial-etl-recurring/docker --param scan_only=false
```

Sau khi ứng viên qua kiểm thử, `last-verified.json` trong volume ETL chứa đường dẫn `bundle`, `exact_index` và hai SHA-256. Dùng `docker compose --env-file .env.stack cp` để chép hai đường dẫn đó ra thư mục phát hành mới với tên `bundle/` và `exact-lookup.json`. Chép descriptor thành `release.json` và sửa hai đường dẫn bên trong thành `bundle` và `exact-lookup.json`, giữ các SHA-256. Chép các biên nhận MinIO cùng inventory vector vào thư mục release nếu descriptor có khai báo, giữ SHA-256 và sửa đường dẫn tương đối để container đọc được. Thư mục cũ phải còn trên máy để phục hồi mount.

Dùng `scripts/financial-r2/compose_release.py` với Python có HTTPX. Chạy `confirm` cho baseline trước, sau đó dùng `activate` hoặc `rollback`. Trình quản lý dùng project hiện có và tạo lại các dịch vụ có mount BCTC gồm API, Admin API và ETL. Chờ lượt ETL hiện hành kết thúc trước khi chuyển release. Nếu smoke lỗi, trình quản lý phục hồi mount của release đang chọn. Đặt `BCTC_R2_QDRANT_TRACE` trong env API tới tệp trên volume BCTC dùng chung với máy chạy gate, rồi khai báo đường dẫn nhìn từ host trong hồ sơ smoke.

```powershell
$flags = @('--repo', (Get-Location).Path, '--env-file', '.env.stack', '--project-name', 'astrofi', '--state-dir', 'C:\qa\financial-serving', '--url', 'http://127.0.0.1:8000/api/v1')
python scripts/financial-r2/compose_release.py confirm @flags --release C:\qa\A\release.json --smoke-case C:\qa\smoke-a.json
python scripts/financial-r2/compose_release.py activate @flags --release C:\qa\B\release.json --smoke-case C:\qa\smoke-b.json
python scripts/financial-r2/compose_release.py rollback @flags --smoke-case C:\qa\smoke-a.json
```

Khi cần mở tên miền, thêm `,infra/compose/docker-compose.tunnel.yml` vào cuối `COMPOSE_FILE` trong `.env.stack`. Sao chép [mẫu cấu hình tunnel](cloudflared.config.example.yml) ra ngoài repo, điền UUID của tunnel và hostname, rồi đặt `ASTROFI_TUNNEL_CONFIG_FILE` và `ASTROFI_TUNNEL_CREDENTIALS_FILE` trỏ đến hai tệp riêng. Tunnel chỉ nối vào Web. Trên Linux, cấp quyền đọc hai tệp cho UID/GID container `65532`. Đặt `ASTROFI_APP_ENV=production`, khai báo URL HTTPS trong `ASTROFI_FRONTEND_ORIGIN`, `ASTROFI_CORS_ORIGINS`, `ASTROFI_TELEGRAM_WEB_URL` và thêm hostname vào `ASTROFI_ALLOWED_HOSTS`. DNS cần trỏ sẵn tới tunnel đó. Dùng một connector cho tên miền demo khi chuyển máy.

```powershell
docker compose --env-file .env.stack stop
```

Các volume giữ tài khoản, trạng thái bot, tin đã thu, cache và biên bản ETL khi dừng hoặc tạo lại container. Nếu chỉ muốn thử bằng dữ liệu mẫu, bắt đầu với bản lõi bên dưới.

## MinIO cho BCTC

Thêm `,infra/compose/docker-compose.financial-minio.yml` vào cuối `COMPOSE_FILE` để bật lưu PDF lên S3. Các thư mục release, kho R2 và exact index vẫn theo cấu hình BCTC. API đọc PDF từ release hoặc bộ đệm cục bộ khi mở nguồn.

| Biến trong env riêng | Giá trị |
| --- | --- |
| `BCTC_MINIO_IMAGE` | Image đã ghim theo digest hoặc tag do script QA dựng. `BCTC_MINIO_PULL_POLICY` mặc định `never`. |
| `BCTC_MINIO_DATA_DIR`, `BCTC_PDF_CACHE_DIR` | Hai thư mục đã tạo trên máy. Thư mục đầu chứa object MinIO, thư mục sau chứa các tệp `<sha256>.pdf` để API gắn chỉ đọc. |
| `BCTC_MINIO_PORT` | Cổng QA trên localhost, mặc định `19090`. ETL dùng `http://financial-minio:9000` trong mạng Compose. |
| `BCTC_MINIO_ROOT_USER`, `BCTC_MINIO_ROOT_PASSWORD` | Tài khoản quản trị riêng để tạo bucket và quyền truy cập. |
| `BCTC_MINIO_BUCKET`, `BCTC_MINIO_ACCESS_KEY`, `BCTC_MINIO_SECRET_KEY` | Bucket riêng, quyền đọc và ghi object dưới `bctc/pdfs/` cho bước xuất bản. |
| `BCTC_MINIO_READ_ACCESS_KEY`, `BCTC_MINIO_READ_SECRET_KEY` | Tài khoản chỉ đọc object cho bước phục hồi và xác minh. |

Dựng image MinIO Community cho QA từ mã nguồn đã ghim. Script dùng Go 1.24.8, kiểm commit upstream và ghi SHA-256 của binary cùng image ID ra thư mục làm việc. Dùng Docker engine có nơi lưu image và volume trên ổ đã chọn.

```powershell
.\infra\docker\financial\build-bctc-minio-qa.ps1 -WorkDir C:\astrofi-bctc-minio-qa
docker compose --env-file .env.stack config --quiet
docker compose --env-file .env.stack up -d --no-deps financial-minio
```

Để tạo bucket QA `astrofi-bctc-pdf-qa` cùng hai tài khoản, nạp các biến ở bảng trên vào tiến trình PowerShell cục bộ. Chạy `go run -mod=readonly <đường-dẫn-tuyệt-đối>\infra\docker\financial\minio-qa-bootstrap.go` từ thư mục `minio-upstream` do script vừa tạo. SDK quản trị và S3 dùng phiên bản đã ghim trong `go.mod` của upstream.

Từ thư mục `backend/`, chạy lệnh bằng Python có `requirements-financial-pdf.txt`. Trên máy QA, đặt `BCTC_MINIO_ENDPOINT_URL` đến cổng loopback đã công bố. Mỗi lần chạy dùng một thư mục biên nhận mới.

```powershell
python -m scripts.financial_pdf_minio --artifact-dir C:\qa\sync sync --release C:\qa\older\release.json --release C:\qa\current\release.json
python -m scripts.financial_pdf_minio --artifact-dir C:\qa\restore-proof restore --release C:\qa\current\release.json --output C:\qa\restored
python -m scripts.financial_pdf_minio --artifact-dir C:\qa\history-proof hydrate-cache --release C:\qa\older\release.json --release C:\qa\current\release.json --output C:\qa\pdf-cache
```

`sync` dùng quyền xuất bản, kể cả khi đồng bộ riêng các bản cũ. `restore` và `hydrate-cache` dùng thông tin chỉ đọc. `restore` yêu cầu thư mục trống và giữ nguyên cấu trúc bundle, exact index và descriptor. Phục hồi cần bản sao metadata của release. MinIO chỉ chứa các PDF.

Trước khi kích hoạt hoặc rollback, nạp cache của cả release đang phục vụ và release đích. Đặt `--output` của `hydrate-cache` đúng thư mục host mà Compose bind vào `FINANCIAL_REPORTS_PDF_CACHE_DIR` của API. Nếu một release khai báo MinIO hoặc API đang gắn cache, cả cấu hình đích lẫn cấu hình phục hồi phải có cache chỉ đọc. Giữ cùng mount cache với API đang chạy để các trích dẫn lịch sử tiếp tục mở được. Cổng kiểm từng SHA-256 trước khi tạo lại container và báo tên PDF cần nạp lại nếu thiếu hoặc sai byte. Khi kiểm thất bại, mount và biên nhận đang phục vụ được giữ nguyên. Chuẩn bị cache cho các release cũ còn được trích dẫn, kể cả bundle legacy.

Khi MinIO gián đoạn, bản đang phục vụ tiếp tục đọc PDF và bằng chứng đã có trong release hoặc cache. Bước phục hồi và xác minh ứng viên cần đọc đủ object từ MinIO. Sao lưu descriptor, bundle, exact index hiện tại và legacy, dữ liệu hội thoại cùng lịch sử bằng chứng theo cấu hình đang chạy.

Giữ SQLite của bot khi chuyển máy để mở lại bằng chứng từ các nút đã gửi trên Telegram.

Bản Community do script dựng dùng để nghiệm thu nội bộ trên một máy. Mã nguồn upstream được phát hành theo AGPLv3 và không còn được bảo trì. Nếu triển khai MinIO AIStor, cần chọn bản được hỗ trợ và license phù hợp với cấu hình. [Mã nguồn MinIO Community](https://github.com/minio/minio) · [Điều khoản phiên bản AIStor](https://docs.min.io/aistor/operations/licenses/)

## Bản lõi

Chạy các lệnh từ thư mục gốc repo. Cấu hình mặc định dùng dữ liệu mẫu và lắng nghe trên máy cục bộ. Web dùng cổng `5173`, API dùng `8000`, còn PostgreSQL chỉ có trong mạng Compose. Đổi cổng bằng `ASTROFI_WEB_PORT` và `ASTROFI_API_PORT` khi máy đang chạy một bản Astro Fi khác.

```powershell
$core = 'infra/compose/docker-compose.core.yml'
docker compose -p astrofi -f $core up -d --build --wait --wait-timeout 300
Invoke-RestMethod http://127.0.0.1:5173/api/v1/health
Invoke-RestMethod http://127.0.0.1:5173/api/v1/ready
```

Lần đầu, `market-init` chạy Alembic và nạp dữ liệu giá mẫu trước khi API mở. Web phục vụ tại `http://127.0.0.1:5173/chat`. Mở `/register` để tạo tài khoản thử. Thư viện Python và giao diện lần lượt dùng `backend/uv.lock` và `pnpm-lock.yaml`.

`docker compose -p astrofi -f $core stop` dừng các dịch vụ. Lệnh `down` gỡ container và giữ volume. Dùng lại cùng tên project để mở lại dữ liệu PostgreSQL và dữ liệu API đã lưu.

## Thử khôi phục PostgreSQL

Dùng một tên project riêng để tạo PostgreSQL trống trước. Thay đường dẫn dump trong ví dụ bằng đường dẫn bản sao cần thử. Các lệnh dưới đây khôi phục dữ liệu vào project `astrofi-restore`.

```powershell
$restore = @('-p', 'astrofi-restore', '-f', $core)
$dump = 'D:\backup\astrofi.pg.dump'
docker compose @restore up -d --wait postgres
$db = docker compose @restore ps -q postgres
docker cp $dump "${db}:/tmp/astrofi.pg.dump"
docker compose @restore exec -T postgres pg_restore -U finagent -d finagent --no-owner --no-acl --single-transaction --exit-on-error /tmp/astrofi.pg.dump
docker compose @restore exec -T postgres psql -U finagent -d finagent -v ON_ERROR_STOP=1 -c 'SELECT version_num FROM alembic_version;'
```

Nếu cần bật web sau khôi phục, đặt `ASTROFI_SEED_MARKET=false`, đặt `ASTROFI_MARKET_SNAPSHOT_ID` theo bản sao và chọn bộ cổng thử riêng. Alembic vẫn chạy khi khởi động. Dữ liệu ngoài PostgreSQL, gồm kho BCTC, kho tin, SQLite Telegram và khóa mã hóa tương ứng với bản sao, cần được khôi phục theo đường dẫn và volume của từng dịch vụ.

## Dịch vụ tùy chọn

Thêm các file `-f` sau cấu hình lõi trong cùng câu lệnh `docker compose`. Giữ tên project và danh sách file nhất quán khi dừng hoặc chạy lại. Dùng đường dẫn tuyệt đối cho các file cấu hình riêng nằm ngoài repo.

| File Compose | Cấu hình cần có |
| --- | --- |
| `docker-compose.admin.yml` | `ASTROFI_ADMIN_ENV_FILE` trỏ tới file có `ADMIN_USERNAME` và `ADMIN_PASSWORD_HASH`. Admin mở tại `http://127.0.0.1:5174`, đổi cổng qua `ASTROFI_ADMIN_PORT`. |
| `docker-compose.admin-financial.yml` | Thêm cùng overlay Admin và BCTC để Admin tra cứu PDF và chỉ mục từ `BCTC_RELEASE_DIR` qua mount chỉ đọc. |
| `docker-compose.ssi.yml` | `ASTROFI_SSI_ENV_FILE` trỏ tới file có `SSI_FCDATA_API_KEY` và `SSI_FCDATA_API_SECRET`. API chuyển sang chế độ live và khởi động bộ thu SSI. Đặt `ASTROFI_SEED_MARKET=false` với kho giá đã khôi phục. |
| `docker-compose.telegram.yml` | `ASTROFI_TELEGRAM_ENV_FILE` trỏ tới file có `TELEGRAM_BOT_TOKEN`. Đặt `ASTROFI_TELEGRAM_WEB_URL` bằng địa chỉ web HTTPS. Bot gọi API nội bộ qua `http://api:8000` và lưu SQLite trên volume riêng. Khi bật Cash, thêm `CREDENTIAL_ENCRYPTION_KEY` chung cho web và bot, cùng `SSI_LIVE_ENABLED=true` trong file của Telegram. |
| `docker-compose.financial.yml` | `BCTC_RELEASE_DIR` trỏ tới thư mục có `release.json`, `bundle/` và `exact-lookup.json`. `BCTC_R2_WORKER_DIR` trỏ tới thư mục worker R2 đã chuẩn bị của bản phát hành. |

### Admin và Telegram

Tạo mật khẩu Admin bằng chức năng `hash_password` hiện có. Trong file cấu hình riêng của Admin, đặt giá trị `ADMIN_PASSWORD_HASH` trong dấu nháy đơn để Compose giữ nguyên các ký tự `$`.

Để chạy Telegram với một tên miền đã trỏ đến web, đặt `ASTROFI_FRONTEND_ORIGIN`, `ASTROFI_CORS_ORIGINS` và `ASTROFI_ALLOWED_HOSTS` tương ứng. Danh sách host cần có `api,localhost,127.0.0.1` để worker và health check truy cập được. Cấu hình HTTPS dùng `ASTROFI_APP_ENV=production`, mật khẩu PostgreSQL riêng và `IDENTITY_SESSION_SECRET` ổn định trong file `ASTROFI_API_ENV_FILE`. Đặt cùng thông tin xác thực DB ở `ASTROFI_POSTGRES_PASSWORD` và `ASTROFI_DATABASE_URL`, mã hóa URL phần mật khẩu trong chuỗi kết nối khi cần. Mỗi token Telegram chỉ dùng với một worker đang polling.

### Báo cáo tài chính

PDF, chỉ mục và worker R2 được gắn từ bên ngoài. Container `financial-init` dựng môi trường Python riêng và lưu vào volume `financial_worker`. Mô hình và tokenizer dùng volume `financial_models`. Có thể nạp cache có sẵn với hai thư mục `sentence_transformers/` và `tiktoken/`, hoặc đặt `BCTC_DOWNLOAD_MODELS=true` khi khởi tạo cache. Cùng tên project sẽ dùng lại các volume khi đổi image web hoặc API. Đặt `ASTROFI_BCTC_ENV_FILE` cho cấu hình Gemini của luồng BCTC khi cần.

Để kiểm câu hỏi có Gemini qua chat, bật `LLM_ENABLED=true`, `QUERY_ROUTER_MODE=ai`, `MARKET_QUERY_ENGINE=text_to_sql` và `FINANCIAL_REPORTS_AI_DIALOGUE_ENABLED=true` trong file này cùng cấu hình khóa Gemini. Có thể đặt `FINANCIAL_REPORTS_PREWARM=true` để nạp bộ đọc ngay khi API khởi động. Khi nghiệm thu luồng đọc thuyết minh, chờ `worker_startup` chuyển sang `ready` trong phản hồi danh mục BCTC.

Tạo sẵn thư mục `bundle/workspace/finagent_v1_1/.runtime_cache` trong bản phát hành để Compose gắn volume đầu ra. Trên Windows, có thể để model cache ở ổ D bằng `BCTC_MODEL_CACHE_TYPE=bind` và `BCTC_MODEL_CACHE_SOURCE=D:/astrofi/bctc-cache`. Tạo thư mục cache trước khi chạy và giữ cấu trúc hai thư mục con như trên. [Chuẩn bị worker và bản phát hành BCTC](../../scripts/financial-r2/README.md)

```powershell
docker compose -p astrofi -f $core -f infra/compose/docker-compose.financial.yml up -d --build --wait --wait-timeout 600
```

`docker-compose.news.yml` có SearxNG riêng. Với API chạy bằng Docker, đặt `ASTROFI_NEWS_MODE=live` và cấu hình `NEWS_SEARXNG_URL` trong file môi trường API. `docker-compose.full.yml` bổ sung Valkey, Qdrant và MinIO cho môi trường phát triển.
