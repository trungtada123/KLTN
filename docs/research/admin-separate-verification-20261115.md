# Kiểm chứng website admin độc lập — 15/11/2026

Thay thế thiết kế `/admin` trong SPA người dùng.

| Ranh giới | Người dùng | Admin |
|---|---|---|
| Website | 5173 | 5174 |
| API | 8000, `app.main:app` | 8001, `app.admin_main:app` |
| Package | `frontend` | `admin-frontend` |
| Build | `frontend/dist` | `admin-frontend/dist` |
| Khởi động/dừng | `Start.ps1` / `Stop.ps1` | `Start-Admin.ps1` / `Stop-Admin.ps1` |
| Giao diện | AppShell nghiên cứu | Header, shell và điều hướng admin riêng |

Admin giữ đăng nhập, kiểm tra phiên/Origin/CSRF, các tab tổng quan, checkpoint,
snapshot/ETL và audit. Không đưa các API cá nhân sang admin. Admin API không có
lifespan khởi chạy collector, Telegram hoặc worker báo cáo tài chính.

## Bằng chứng

- **2.529 backend pass, 14 skip**; gồm kiểm quyền admin và 12 kiểm tra ranh giới dịch vụ.
- **96 test frontend người dùng + 6 test frontend admin đạt**; hai build đạt.
- **38 kiểm tra Chrome + HTTP + PostgreSQL đạt**, không lỗi JavaScript. Bao gồm
  đăng nhập, bốn tab, retry/audit, đăng xuất, responsive, public không proxy admin,
  admin từ chối Origin public, cookie không làm public có quyền admin, hai localStorage
  tách theo origin, public không phục vụ mã nguồn admin qua Vite và URL `/admin` cũ trả 404.
- Kiểm build public không có `AdminPage`, cookie `finagent_admin`, `X-Admin-CSRF`
  hoặc chuỗi màn hình đăng nhập admin. Không còn import admin trong `frontend/src`.
- **23 kiểm tra thị trường/backtest thực tế đạt** sau khi khởi động lại bản chính.
- Lifecycle thật: dừng public thì admin vẫn HTTP 200; dừng admin thì public vẫn HTTP 200;
  Start-Admin lặp lại giữ nguyên PID/start-time của hai tiến trình admin đã sở hữu.
- `pnpm install --frozen-lockfile --ignore-scripts` đạt cho cả ba workspace.

`artifacts/qa/admin-separate/offline` chứa kết quả backend, hai bộ frontend và hai
build. `artifacts/qa/admin-console` chứa `browser.json`, `postgres-throttle.json`,
`isolation.json`, ảnh hai website và `lifecycle.json`. Phép thử browser dùng schema
PostgreSQL riêng với dữ liệu cổ phiếu mô phỏng; không thay lịch sử/snapshot hay dữ
liệu người dùng trong schema chính. Mật khẩu QA ngẫu nhiên không được lưu vào báo cáo.

## Cách chạy và giới hạn

Xem [runbook hiện hành](../runbooks/admin-console.md). Admin có thể chạy trước
website người dùng, đọc dữ liệu đã lưu mà không tự khởi động collector. Lệnh khởi
động không tự đặt mật khẩu hoặc thay Origin của chủ máy.

Khi triển khai công khai phải dùng hostname admin riêng, build riêng, cookie
host-only và HTTPS; khác cổng trên localhost không cách ly cookie theo RFC 6265.
Chưa triển khai DNS/chứng chỉ cho một domain mới trong lượt này. Cơ chế identity
demo của người dùng và giới hạn SSO/MFA vẫn như runbook; việc tách website không
được dùng để khẳng định toàn bộ ứng dụng đã có xác thực đa người dùng hoàn chỉnh.
