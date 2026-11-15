# Astro Fi — hoàn thiện Concept A và chuyển động

Ngày: 06/10/2026. Đã triển khai trên app đang chạy ở `http://127.0.0.1:5173/chat` và `https://app.trungai.io.vn/chat`.

## Phần đã thực hiện

- Màu thương hiệu ngọc `#17675E` ở giao diện sáng và `#78D8C5` ở giao diện tối; vàng dùng làm chi tiết trang trí. Giữ màu giá tài chính và trạng thái xác minh riêng.
- Hệ token dùng chung cho tốc độ chuyển động, easing và chiều sâu bề mặt. Dùng CSS và vòng đời React, không thêm thư viện chuyển động vào bundle.
- Điều hướng có chỉ báo active di chuyển, sidebar mở/thu gọn mềm, phản hồi hover/nhấn và chuyển màu theme. Đổi route dùng fade để tránh biến phần chứa composer thành một vùng định vị mới.
- Chat trống có một tiêu đề, bốn gợi ý 2×2, avatar với quỹ đạo xuất hiện ngắn và composer nổi nhẹ gần nội dung. Composer nằm trong luồng khi chat trống; hội thoại dùng header gọn và vùng cuộn có khoảng dành cho composer.
- Tên agent, trạng thái được chọn/đang chạy/hoàn tất/giới hạn/dừng lấy từ sự kiện SSE. Các thao tác đồng thời hiện riêng. Sau kết quả, tiến trình thu về bản tóm tắt ngắn; không giả phần trăm hoàn thành hoặc streaming từng chữ.
- Chữ điều khiển và tiến trình dễ đọc hơn, nội dung trả lời 16–17px, bảng và cảnh báo có phân cấp rõ. Markdown và liên kết bằng chứng giữ các kiểm tra hiện có.
- Nguồn mở bằng drawer có hiệu ứng vào/ra, highlight đoạn đã chọn; điện thoại dùng panel từ dưới lên. Hộp thoại giữ focus, scroll lock và nền inert trong lúc đóng. Hủy OTP/request xảy ra ngay khi đóng logic, không chờ animation.
- OTP có đích trả focus rõ ràng cho nút tiếp tục/bắt đầu phiên; khi không còn đích hợp lệ, focus quay về nội dung ứng dụng. Giữ validation 4–8 số, timeout 25 giây và chống phản hồi đến muộn.
- News có phân cấp nguồn/tiêu đề/ngày rõ hơn và phân trang 10 bài trên phần dữ liệu đã tải, tối đa 50 bài theo API hiện có. Đếm kết quả toàn kho và đếm bài đã tải được ghi riêng; tìm kiếm vẫn gọi API toàn kho. Không tạo ảnh hay tóm tắt giả.
- Market có skeleton xuất hiện trễ và highlight ngắn khi giá/biến động/khối lượng thực sự đổi. Lần đầu, đổi session hoặc dữ liệu không đổi không tạo tín hiệu giá giả; dữ liệu số được hiển thị ngay.
- Asset, Portfolio, Evidence, Backtest và Connections cùng hệ bề mặt, typography, loading/empty state. Hàm `EquityChart` của Backtest được so sánh nguyên văn với bản trước và không thay đổi.
- Tôn trọng reduced motion của hệ điều hành; thêm tùy chọn giảm hiệu ứng trong sidebar và menu Thêm, lưu qua reload. Thiết lập được áp dụng ở HTML trước khi React chạy. Avatar được tải ưu tiên.

## Kiểm tra và bằng chứng

| Phạm vi | Kết quả / bằng chứng |
|---|---|
| Bản dựng | `tsc -b && vite build` qua |
| Unit frontend | 8 file, 32 test qua; gồm kiểm tra suy ra trạng thái agent từ sự kiện |
| Responsive | 8 trang × 320/390/768/1440px × sáng/tối = 64 bố cục, không tràn trang/lỗi JS trong bộ kiểm tra |
| Thao tác | 21 tình huống qua, gồm tìm ticker ngoài 50 hàng, citation, focus, OTP lỗi/hết hạn/đóng khi chờ, dừng agent, danh mục âm/thiếu/phái sinh và phân trang tin |
| Chuyển động | 15 kiểm tra qua ở chế độ motion bình thường; xác minh animation thực sự chạy, drawer vào/ra, rapid close, theme/reduced motion, agent song song, vị trí tiến trình mobile, Enter khi IME đang nhập và highlight giá |
| App thật | Localhost và domain trả HTTP 200, token mới/ảnh thương hiệu hoạt động, theme và reduced motion lưu qua reload, không có lỗi JS trong smoke check |
| Biểu đồ Backtest | `EquityChart` giống nguyên văn bản trước polish |

Kết quả máy đọc được ở `artifacts/design/polish-qa/completion-audit.json`, `browser-results.json`, `motion-results.json`, `live-smoke-results.json`. Ảnh và clip ở cùng thư mục. `live-chat-*` là ảnh app thật, không gửi câu hỏi; ảnh/clip `agents-running-*`, `answer-*` dùng dữ liệu QA ghi nhãn rõ và các request bị chặn trong browser riêng. Không nhúng fixture vào production.

## Giới hạn thực tế

Chưa kiểm tra trên iOS/Android vật lý, chưa chứng nhận WCAG và chưa benchmark FPS trên máy yếu. Kiểm tra OTP dùng fixture, không gửi OTP hoặc mở tài khoản Trading thật trong đợt này. SSE vẫn là tiến trình cộng kết quả cuối; streaming token phía backend là công việc riêng nếu muốn bổ sung.

Vite còn cảnh báo chunk JS lớn: khoảng 504KB gzip, chủ yếu là bundle chung có thư viện biểu đồ đã có từ trước. Đợt polish không thêm dependency chuyển động; chia bundle là hạng mục tối ưu riêng. Font vẫn có fallback khi dịch vụ font bên ngoài không truy cập được.

Bản sao trước thay đổi nằm trong `artifacts/design/polish-backup-20261006/`. Không reset các thay đổi khác đang có trong dự án.
