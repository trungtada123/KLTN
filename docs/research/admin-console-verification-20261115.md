# Kiểm chứng khu quản trị dữ liệu thị trường

**Thiết kế `/admin` cùng website trong lượt kiểm này đã được thay thế** bằng
website/API độc lập. Cách chạy hiện hành: [runbook admin](../runbooks/admin-console.md).
Kết quả dưới đây ghi lại lượt ban đầu, không mô tả địa chỉ hiện hành.

Chốt ngày 15/11/2026. Phạm vi là quản trị dữ liệu thị trường chung, tách khỏi
giao diện nghiên cứu. Không phải triển khai hệ thống identity người dùng đa tài khoản.

## Kết quả theo yêu cầu

| Yêu cầu | Thực hiện và bằng chứng |
|---|---|
| Tách lịch sử/snapshot và vận hành khỏi thị trường | Public market không còn panel snapshot, nhật ký ETL, thẻ checkpoint hay chi tiết collector. Kiểm SSR và Chrome; admin có tab Snapshot & ETL riêng. |
| Quản lý tập trung có mục đích | Bốn phần: tổng quan coverage/collector, checkpoint và yêu cầu thử lại, snapshot/receipt, audit. Chỉ đọc và một thao tác khôi phục có giới hạn; không thêm CRUD người dùng, SQL console hoặc thực thi lệnh. |
| Quyền được kiểm ở API | Các API admin yêu cầu phiên độc lập; các header demo/role không cấp quyền. Endpoint receipt cũ cũng được chặn. |
| Không mở dữ liệu cá nhân cho admin | Truy vấn chỉ dùng các bảng thị trường và bảng admin mới. Browser không gọi API cá nhân trong phân đoạn admin; DTO bỏ raw provider rows, lỗi tự do và các trường canary. Chat SQL không được đọc ba bảng admin mới. |
| Thao tác có thể truy vết và khôi phục an toàn | Retry chỉ cập nhật mốc thử lại của mã lỗi trong universe hiện hành, giữ revision và giá. Audit commit cùng transaction; lỗi ghi audit rollback cả thao tác. |
| Giữ luồng nghiên cứu | Backtest vẫn chọn snapshot; biểu đồ ghim chuyển sang `/asset/:ticker?snapshot=...`, không thay dữ liệu khi snapshot lỗi. Các chỉ báo hiện tại không trộn vào biểu đồ ghim. |
| Giao diện dùng được | Chrome kiểm bốn tab, đăng nhập, xác nhận/hủy retry, audit, đăng xuất; có ảnh desktop/sáng/tối và các kích thước 320/390/768 px. |

## Kiểm thử

- Bộ offline: **2.518 backend pass, 14 skip**, **102 frontend test pass**; build đạt.
- Trong đó **27 ca bảo vệ admin**: giả mạo quyền, truy cập không phiên, CSRF/Origin,
  cookie, hết hạn/đăng xuất/đổi mật khẩu, throttle, dữ liệu quá lớn, allowlist,
  rollback audit và bootstrap giữ nguyên cấu hình khác.
- Bộ Chrome + HTTP + PostgreSQL riêng: **29 kiểm tra đạt**, không lỗi JavaScript.
- Throttle PostgreSQL tại mốc 19/20: tám yêu cầu đồng thời, đúng **1 thành công,
  7 nhận 429**, kiểm chứng khóa row dùng chung thay vì bộ đếm trong process.
- Bộ hồi quy thị trường thật: **23 kiểm tra đạt**; biểu đồ/backtest giữ cùng
  snapshot hash và lịch giao dịch thực tế.
- Ruff cho các module mới/sửa liên quan đạt; `Admin.ps1` parse không lỗi.
- Kiểm riêng bootstrap: từ chối stdin không tương tác và từ chối fallback có
  thể echo mật khẩu, không gọi ghi cấu hình trong cả hai tình huống.

## Phân biệt môi trường kiểm tra

Browser admin dùng ba cổ phiếu mô phỏng và 60 dòng giá trong schema
`qa_admin_<uuid>` thuộc PostgreSQL; API/web QA chạy ở 8013/5176. Mật khẩu được
tạo ngẫu nhiên, truyền qua stdin/bộ nhớ, không lưu vào source, báo cáo hoặc command
line. Sau kiểm tra giữ nguyên 60 dòng, tập snapshot và revision checkpoint;
schema QA được xóa và chỉ các tiến trình QA do phép thử tạo được dừng.

Bản ứng dụng chính đã migrate tới `0020_admin_console`; thị trường vẫn `ready`,
1.517 mã, 1.460 có lịch sử, 57 no-data, 0 lỗi/0 chờ. Snapshot vẫn
`market-full-v3-8791d76e3ce94eacb38f777b` tại lần đối chiếu cuối.

Admin chính **chưa được cấp mật khẩu tự động**. `/admin/access` trả
`configured=false`; API quản trị từ chối truy cập và trả `Cache-Control: no-store`.
Người vận hành tự đặt mật khẩu bằng `Admin.ps1 -Local` hoặc thiết lập HTTPS,
rồi khởi động lại theo [runbook](../runbooks/admin-console.md).

## Bằng chứng và giới hạn

`artifacts/qa/admin-console/`: `offline/summary.json`, `offline/backend.xml`,
`browser.json`, `isolation.json`, `postgres-throttle.json` và các ảnh giao diện.
Hồi quy market: `artifacts/qa/full-market-browser/report.json`.

Chưa kiểm thử xâm nhập độc lập, SSO/MFA hoặc nhiều người vận hành. Identity demo
`X-User-ID` trong các API cá nhân của ứng dụng vẫn cần hạng mục xác thực người dùng
riêng trước khi phục vụ đa tài khoản thật. Không lấy kết quả admin mới để khẳng định
toàn bộ hệ thống đã có phân quyền đa người dùng an toàn.
