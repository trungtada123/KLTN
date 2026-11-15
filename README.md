# FinAgent

FinAgent is a greenfield graduation project for evidence-grounded Vietnamese stock-data analysis. The old DataPlatforms repository is a capability/reference baseline only; it is intentionally excluded from this repository.

The canonical implementation plan is [docs/planning/ke_hoach_hien_thuc_hoa_finagent.md](docs/planning/ke_hoach_hien_thuc_hoa_finagent.md). The repository is organized so two developers can work in parallel without sharing mutable infrastructure code.

## Main chat with financial report R2

Financial report R2 is integrated into the same chat as market data and news. On the prepared Windows/WSL machine, run `scripts/financial-r2/Start.ps1` and open `http://127.0.0.1:5173/chat`. Enter a company in the question; missing details are clarified inside the answer card. Citations open the source PDF with conversation-scoped access.

Read [the R2 main runtime guide](scripts/financial-r2/README.md) for dependencies, machine-local paths, startup, stop and disabling the feature. This launcher uses this repository's source, preserves the existing market/news configuration, and does not start Telegram, tunnels or periodic collectors. Worker data and secrets are provisioned separately; ordinary backend startup keeps the financial feature disabled unless configured.

For current web news discovery, start the separate [local search helper](scripts/news-search/README.md) as well. Saved-only news questions do not use it. Read [the bounded reliability update](docs/r2-reliability-update.md) for the verified changes, test scope and remaining limitations.

News chat now distinguishes brief updates, source-linked event history and conditional business interpretation. See [the research-news handoff](docs/news-research-update-20261108.md) for the frozen acceptance scope, previous-read comparison and known limits.

## Repository map

```text
backend/       FastAPI modular monolith, domain contexts, migrations, workers
frontend/      React application organized by user-facing feature
contracts/     API and JSON schemas shared by backend/frontend/tests
data/          Small committed fixtures and immutable snapshot manifests
experiments/   Evaluation datasets/configs; generated runs are ignored
artifacts/     Exported backtest/evaluation/ingestion outputs; ignored by default
docs/          Architecture, ADRs, research notes, runbooks and plan
infra/         Compose profiles, Dockerfiles, Prometheus and Grafana config
scripts/       Cross-platform bootstrap and structure checks
```

## Profiles

`core` is the default local profile: API, PostgreSQL and frontend. `full` adds Valkey worker, Qdrant and MinIO for P0b/P1 work. Airflow, RabbitMQ and live crawlers are intentionally not core dependencies.

## Start here

1. Copy `.env.example` to `.env` and review every value.
2. Read [docs/architecture/repository-structure.md](docs/architecture/repository-structure.md) and [CONTRIBUTING.md](CONTRIBUTING.md).
3. Run `./scripts/check_structure.ps1`.
4. Start implementation from a vertical slice: market fixture -> API -> `/chat` UI -> trace.

## Chat data and text-to-SQL

The chat capability/schema contract is available at `GET /api/v1/query/schema`.
It documents the stored market fields that can support flexible questions:
OHLCV, quotes, technical features, and fundamentals. For saved database data,
the planner may create a bounded, read-only market query and the answer is based
only on its returned rows. Empty results are reported as unavailable data, not
as zero. The SQL allowlist intentionally excludes credentials and private
portfolio tables because public chat/Telegram identity is not yet suitable for
per-user portfolio authorization.

Database text-to-SQL is enabled only when all of these backend settings are in
place:

```dotenv
MARKET_DATA_MODE=database
DATABASE_URL=<database-connection-string>
LLM_ENABLED=true
GEMINI_API_KEY=<server-side-secret>
```

`fixture` and SSI `live` modes do not run generated SQL; they keep their
deterministic/source-backed query path. Gemini credentials must remain in the
backend environment and must never use a `VITE_*` variable. Do not switch to
database mode until the database contains the canonical market tables and
current data revisions.

## Truy cập công khai qua domain

Môi trường hiện tại dùng Cloudflare Tunnel để đưa frontend lên domain cố định
`https://app.trungai.io.vn`. Frontend vẫn proxy các request `/api/v1` về backend
đang chạy tại cổng `8000`, vì vậy cần khởi động đủ backend và frontend trước khi
chạy tunnel.

### Khởi động hằng ngày

Luồng khuyến nghị là chạy một lệnh duy nhất. Script sẽ kiểm tra Python, Node.js,
pnpm và cloudflared, tự kiểm tra cổng trước khi khởi động, chờ health check của
backend/frontend rồi in URL local và domain công khai:

```powershell
cd T:\KLTN\KLTN
powershell -ExecutionPolicy Bypass -File .\scripts\start-finagent.ps1
```

Script mở các tiến trình trong cửa sổ PowerShell riêng. Giữ các cửa sổ đó mở
trong thời gian sử dụng ứng dụng. Khi hoàn tất, truy cập:

- Frontend local: `http://127.0.0.1:5173`
- Domain công khai: `https://app.trungai.io.vn`
- Backend health: `http://127.0.0.1:8000/api/v1/health`

Để chỉ chạy local khi chưa cần domain, dùng `-SkipTunnel`. Mặc định script cũng
khởi tạo phiên SSI FCData và đọc thử quote live trước khi báo khởi động thành công;
nếu SSI/DNS đang lỗi, script sẽ dừng và không giả mạo dữ liệu fixture. Nếu cần mở
giao diện offline để sửa UI, dùng `-SkipDataWarmup` (chỉ dùng khi chấp nhận không
có dữ liệu real). Nếu DNS/domain đang
chậm cập nhật, dùng `-NoWait`; tunnel vẫn được khởi động nhưng script không chờ
HTTP public phản hồi:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start-finagent.ps1 -SkipTunnel
powershell -ExecutionPolicy Bypass -File .\scripts\start-finagent.ps1 -SkipDataWarmup
powershell -ExecutionPolicy Bypass -File .\scripts\start-finagent.ps1 -NoWait
```

Nếu muốn đổi cổng, truyền `-BackendPort` và `-FrontendPort`; URL health và URL
local sẽ được cập nhật theo cổng mới.

### Chạy thủ công (dự phòng)

Nếu cần xem log từng dịch vụ, vẫn có thể mở ba cửa sổ PowerShell:

```powershell
# 1) Backend
cd T:\KLTN\KLTN\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# 2) Frontend (cửa sổ mới)
cd T:\KLTN\KLTN
pnpm --dir frontend dev --host 0.0.0.0 --port 5173

# 3) Cloudflare Tunnel (cửa sổ mới)
cd T:\KLTN\KLTN
powershell -ExecutionPolicy Bypass -File ".\scripts\start-cloudflare-tunnel.ps1"
```

Sau khi tunnel in thông báo `Registered tunnel connection`, truy cập
`https://app.trungai.io.vn`. Không cần chạy ngrok nữa. Domain chỉ truy cập được
khi máy chủ và cả ba tiến trình đang hoạt động; hãy giữ cửa sổ tunnel mở.

### Thiết lập lần đầu / xử lý sự cố

- Cài `cloudflared` tại `C:\Users\Trung\cloudflared\cloudflared.exe` và đăng nhập
  một lần bằng `cloudflared tunnel login`, chọn zone `trungai.io.vn`.
- Nếu gặp `Blocked request. This host ... is not allowed`, bảo đảm
  `frontend/vite.config.ts` có `app.trungai.io.vn` trong `server.allowedHosts` và
  khởi động lại frontend.
- Nếu gặp lỗi cổng `10048`, cổng đó đã có tiến trình đang chạy; không khởi động
  thêm bản thứ hai. Script mới sẽ tái sử dụng dịch vụ đang healthy và dừng với
  thông báo rõ ràng nếu cổng bị tiến trình khác chiếm. Kiểm tra thủ công bằng:
  `Get-NetTCPConnection -State Listen -LocalPort 8000,5173`.
- Nếu báo thiếu `node`, `pnpm` hoặc `cloudflared`, cài/đưa chúng vào `PATH` của
  chính cửa sổ PowerShell đang chạy script rồi kiểm tra lần lượt bằng
  `node --version`, `pnpm --version` và `cloudflared --version`. Không nên
  hard-code đường dẫn runtime của một máy khác vào repository.
- Lần đầu dùng tunnel, đăng nhập một lần rồi chọn zone `trungai.io.vn`:
  `& "$env:USERPROFILE\cloudflared\cloudflared.exe" tunnel login`.
- Nếu backend/frontend đã chạy, chạy lại script sẽ tái sử dụng chúng thay vì tạo
  tiến trình thứ hai. Muốn xem trạng thái health nhanh, mở các URL health ở trên.
- Nếu tunnel không kết nối, kiểm tra log có dòng `Registered tunnel connection`
  và DNS record `app` đang trỏ tới tunnel, trạng thái Proxied trên Cloudflare.

### Kiểm thử và bảo mật trước khi public

- Secret SSI/Gemini chỉ được đặt trong `.env`/secret store phía backend. Không
  thêm `VITE_*` chứa API key, secret, private key hoặc OTP; frontend chỉ gọi
  `/api/v1` qua proxy.
- Backend chặn Host ngoài danh sách `ALLOWED_HOSTS` và CORS chỉ cho các origin
  trong `CORS_ORIGINS`. Không đặt wildcard `*` khi public.
- Telegram bot dùng cùng `POST /api/v1/query` với web chat. Để bật bot DM công
  khai, thu hồi token từng được gửi qua chat, tạo token mới trong BotFather, rồi
  đặt token mới trực tiếp vào `.env` ở máy chủ backend (không commit hoặc đưa
  vào frontend):

  ```dotenv
  TELEGRAM_ENABLED=true
  TELEGRAM_BOT_TOKEN=<token-moi>
  TELEGRAM_REQUESTS_PER_MINUTE=30
  TELEGRAM_REQUESTS_PER_DAY=500
  ```

  Khởi động lại backend bằng `scripts/start-finagent.ps1`; mở bot trong Telegram
  và nhấn `/start`. Người dùng có thể gửi câu hỏi trực tiếp hoặc dùng
  `/ask <câu hỏi>`. Bot chỉ phản hồi chat riêng, giữ identity/session riêng theo
  Telegram chat ID, dùng lại câu trả lời và claims từ query pipeline, và áp giới
  hạn 5 câu/phút mỗi chat cùng quota toàn bot. Vì bot cho phép mọi người dùng,
  quota này là giới hạn dùng chung; hãy giảm quota hoặc tắt bot nếu phát hiện lạm
  dụng. Không gửi OTP, SSI API secret hay dữ liệu tài khoản qua bot công khai.
  Các lệnh nhanh gồm `/price`, `/history`, `/technical`, `/fundamental`,
  `/quote`, `/compare`, `/market`, `/top tăng`, `/top giảm`, `/watch`, `/filings FPT`,
  `/capabilities`, `/status`, `/source`, `/refresh FPT`, `/news` và `/portfolio`.
  `/technical` và `/fundamental` trả cả nhóm chỉ số có dữ liệu; nếu thiếu snapshot,
  bot sẽ báo thiếu thay vì điền số mặc định. Với SSI live, chỉ báo kỹ thuật được
  tính từ chuỗi giá đóng cửa khi đủ số phiên; `securitiesSummary` không chứa
  fundamentals nên bot sẽ báo rõ khi người dùng hỏi P/E, EPS, doanh thu hoặc
  lợi nhuận. Câu hỏi ngoài phạm vi dữ liệu không còn bị diễn giải thành giá đóng
  cửa. Lệnh `/refresh FPT` bỏ qua cache; các câu hỏi SSI cùng mã trong 15 giây
  dùng chung kết quả mới lấy để giảm độ trễ và số request.
  Bot giữ mã cổ phiếu
  cuối cùng trong bộ nhớ tiến trình để hiểu câu hỏi nối tiếp; khởi động lại
  backend sẽ xóa ngữ cảnh này. `/refresh FPT` chạy lại mã qua cùng query
  pipeline; không làm mới danh mục cá nhân. `/news` báo chưa khả dụng khi chưa
  có nguồn tin kiểm chứng. `/portfolio` không trả số dư qua bot công khai; hãy
  đăng nhập web để xem dữ liệu tài khoản riêng.
  `/quote FPT` là alias tường minh cho tra giá; `/capabilities` liệt kê phạm vi
  dữ liệu có thể hỏi. `/watch FPT`, `/watch` và `/watch clear` quản lý danh sách
  mã theo dõi tạm trong bộ nhớ backend; danh sách tách theo chat và mất khi
  backend khởi động lại. Đây chưa phải cảnh báo giá chủ động.
  `/watch remove FPT` bỏ một mã; danh sách giới hạn 20 mã mỗi chat. Trong chế độ
  SSI live, `/market` và `/top` báo rõ cần mã vì SSI indexSummary/ranking toàn
  thị trường chưa được nối; bot không thay bằng fixture.
  `/filings FPT` đọc tối đa một trang metadata công bố chính thức từ SSC, cache
  3 phút và hiển thị URL nguồn; bot không tự tải PDF hay gọi đó là tin tức thị
  trường. `/news` vẫn từ chối khi chưa có nguồn news được kiểm duyệt riêng.
- Chạy toàn bộ backend ở profile fixture để test không gọi SSI thật:

  ```powershell
  cd T:\KLTN\KLTN\backend
  $env:SSI_LIVE_ENABLED="false"
  $env:LLM_ENABLED="false"
  .\.venv\Scripts\python.exe -m pytest
  ```

- Chạy frontend test và type check:

  ```powershell
  cd T:\KLTN\KLTN\frontend
  pnpm test
  pnpm run lint
  ```

  `pnpm test` đã dùng `--configLoader runner` để không ghi file cấu hình tạm
  vào `node_modules` trên ổ T. Nếu pnpm vẫn bị Windows chặn tạo file tạm ở
  thư mục gốc ổ T, chạy trực tiếp lệnh đã được xác minh:

  ```powershell
  .\node_modules\.bin\vitest.cmd run --configLoader runner
  .\node_modules\.bin\tsc.cmd -p tsconfig.app.json --noEmit
  ```
- Bộ test bao phủ OTP sai định dạng, retry quá số lần, hết hạn, timeout SSI,
  phản hồi SSI lỗi, dữ liệu rỗng và kiểm tra không lộ secret ở frontend.
- Sau mỗi lần deploy hoặc đổi tunnel, chạy kiểm tra tự động:

  ```powershell
  cd T:\KLTN\KLTN
  powershell -ExecutionPolicy Bypass -File .\scripts\check-public-safety.ps1
  ```

  Lệnh này kiểm tra backend/frontend local, HTTPS domain và header `CF-Ray` để
  xác nhận request thực sự đi qua Cloudflare Tunnel.

## Safety and reproducibility

No credentials, raw provider dumps, generated experiment runs or local reference repositories are committed. Every backtest/evaluation run must record a dataset snapshot ID, code commit, strategy/config hash and seed.

## News Agent

Nhánh tin tức đã tích hợp vào Query API và màn hình Chat/Evidence, có nguồn được duyệt, kiểm tra thời gian, snapshot bất biến và mức xác minh theo claim. Xem [hướng dẫn vận hành và thực nghiệm](docs/news-agent.md). BM25 là mặc định; dense/hybrid/reranker chỉ bật sau benchmark.

Chat lưu hội thoại trong PostgreSQL, khôi phục sau refresh/restart và hỗ trợ hỏi tiếp với ngữ cảnh thực thể, chủ đề, thời gian và chế độ truy hồi. Xem [hướng dẫn giao diện chat](docs/chat-interface.md) và [nghiệm thu News + lịch sử chat ngày 08/10/2026](docs/research/news-chat-priorities-20261008.md).

## Telegram Astro Fi

Bot chat riêng dùng chung query pipeline, tiến độ agent và bằng chứng với web.
`/price` chỉ đọc báo giá SSI đã lưu; `/news` dùng News Agent và bước tổng hợp cuối.
Worker có hàng đợi bền, chống xử lý lặp, hủy câu hỏi và watchlist riêng theo người dùng.
Token được nhập trực tiếp vào `.env`; kiểm tra offline qua `scripts/start-telegram.ps1 -CheckOnly`.
Xem [thiết kế](docs/research/telegram-bot-design.md) và [khởi động/kiểm thử](docs/runbooks/telegram-bot.md).
