# Chạy Astro Fi bằng Docker Compose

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
