# FinAgent

FinAgent is a greenfield graduation project for evidence-grounded Vietnamese stock-data analysis. The old DataPlatforms repository is a capability/reference baseline only; it is intentionally excluded from this repository.

The canonical implementation plan is [docs/planning/ke_hoach_hien_thuc_hoa_finagent.md](docs/planning/ke_hoach_hien_thuc_hoa_finagent.md). The repository is organized so two developers can work in parallel without sharing mutable infrastructure code.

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
