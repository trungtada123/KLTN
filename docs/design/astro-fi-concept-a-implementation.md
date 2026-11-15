# Concept A trên ứng dụng Astro Fi

Ngày hoàn thiện: 06/10/2026. Bản triển khai dùng thiết kế Research Notebook đã được người dùng duyệt; app thật chạy tại `http://127.0.0.1:5173/chat` và `https://app.trungai.io.vn/chat`.

## Thiết kế và tổ chức mã

- Nền sáng `#F6F7F9`, nội dung `#17263B`, chữ phụ `#5F6F85`, thao tác chính navy `#223B56`, liên kết/focus indigo. Chế độ tối dùng các lớp navy `#0B111A` / `#121C2A` / `#192638`.
- Inter cho điều khiển; Be Vietnam Pro cho tiêu đề và câu trả lời 16px. Giá và số lượng dùng tabular numerals. Màu trạng thái hệ thống tách khỏi màu tăng/giảm giá.
- Sidebar 224px, thu gọn 64px và lưu lựa chọn; tablet dùng rail biểu tượng. Điện thoại có Hỏi đáp / Thị trường / Tin tức / Danh mục / Thêm. Bộ lọc và bảng rộng được cuộn trong vùng riêng.
- `concept-a.css` sở hữu token ngữ nghĩa, shell và dialog; `concept-pages.css`, `concept-chat.css`, `concept-connections.css` sở hữu từng nhóm giao diện. `main.tsx` nạp chúng sau CSS nền hiện có. CSS cũ vẫn cung cấp một số cấu trúc tương thích.
- `AccessibleDialog.tsx` dùng chung cho More, OTP và bằng chứng: Escape, focus return, Tab/Shift+Tab, loại nội dung details đang đóng khỏi thứ tự bàn phím, scroll lock và cleanup khi đóng.

## Hành vi đã triển khai

- Chat giữ SSE, lựa chọn thời điểm/snapshot/news mode và khả năng dừng. Tiến trình dùng sự kiện thật; thao tác đồng thời hiển thị riêng, nhật ký mặc định đóng. Hủy hoặc nhận kết quả không tiếp tục biểu thị thao tác đang chạy.
- Markdown được dựng bằng React, không chạy HTML từ câu trả lời; hỗ trợ tiêu đề, đoạn, danh sách, bảng, trích dẫn và code. Liên kết chỉ dùng HTTP/HTTPS không chứa thông tin đăng nhập. Đây là renderer cho các cấu trúc được hỗ trợ, không phải bộ CommonMark đầy đủ.
- Trích dẫn mở drawer chỉ khi thứ tự nguồn và URL khớp một tài liệu bằng chứng thực tế. Tham chiếu `[1]` tự do không được tự động gắn vào claim đầu tiên. Đếm tài liệu và đếm nguồn đưa tin được trình bày riêng.
- Cảnh báo hiển thị trước câu trả lời. Drawer giữ đoạn trích, ngày công bố/thu thập/hiệu lực và mức hỗ trợ thực tế của nhận định. Chi tiết trace/snapshot nằm trong vùng nâng cao đóng mặc định.
- Thị trường tìm trên toàn bộ danh sách SSI trước giới hạn 50 hàng; thiếu giá/khối lượng/biến động không đổi thành 0. Không suy ra trần/sàn bằng ngưỡng phần trăm gần đúng. Sự kiện stream đã thu được được phân biệt với trang polling REST.
- Thư viện tin giữ tìm kiếm debounce, loading/error/empty và thao tác tải lại danh sách. Ngày đăng, thời điểm lưu và cập nhật kho được ghi riêng; không tạo ảnh hay trích đoạn giả khi API chỉ có metadata.
- Trang cổ phiếu đưa câu hỏi có ticker sang composer, không tự gửi. Biểu đồ giá co giãn theo container/sidebar và đổi màu theo theme; dữ liệu OHLC/volume không đổi.
- Connections tách cấu hình FCData, cấu hình Trading và phiên xác thực. OTP nhập/dán 4–8 chữ số; không đọc clipboard tự động hoặc khẳng định đã gửi SMS. Request có timeout 25 giây, chống gửi trùng và bỏ qua kết quả đến muộn sau đóng/hết hạn.
- Sau lỗi OTP, số lượt còn lại được ghi chưa có phản hồi vì API lỗi không cung cấp số mới. Kết quả chưa rõ không được tự nâng thành phiên xác thực thành công.
- Danh mục giữ các nhánh Cash/Margin/Derivative, danh tính tiểu khoản, thời điểm, nguồn, số âm và dữ liệu thiếu. Backtest giữ nguyên hàm `EquityChart`, số liệu và phí/thuế đã có.

## Xác minh

- Build frontend thành công; Vitest: 7 file, 29 test qua, gồm 5 test mới cho Markdown và ánh xạ trích dẫn.
- Edge headless với profile mới, toàn bộ API tài khoản/OTP/câu hỏi được chặn và thay bằng fixture trong **môi trường kiểm tra**: 8 trang × 320/390/768/1440px × sáng/tối = 64 bố cục; không tràn trang hoặc lỗi JavaScript.
- 19 kiểm tra thao tác qua, gồm tìm ticker ngoài 50 hàng đầu, thu gọn rail, prefill không tự gửi, bảng/cảnh báo, citation, focus summary, Escape, dừng và kết quả đến muộn, OTP lỗi/thành công/hết hạn, More, danh mục thiếu/âm/phái sinh và tiến trình đồng thời.
- App thật trên localhost và domain: HTTP 200, có shell Concept A, chuyển theme và lưu lựa chọn qua reload, không có lỗi JavaScript. Kiểm tra này không gửi câu hỏi hay OTP.
- Hàm `EquityChart` được so sánh nguyên văn với bản sao trước triển khai và không thay đổi.
- Kết quả và ảnh kiểm tra: `artifacts/design/concept-a-live-qa/`. Các fixture có nhãn QA và không được nhúng vào mã production. Bản sao giao diện trước thay đổi: `artifacts/design/concept-a-implementation-backup-20261006/`.

## Giới hạn kiểm tra

OTP/đọc tài khoản được kiểm tra bằng dữ liệu thử, chưa xác minh bằng phiên SSI thật trong đợt đổi giao diện này. Chưa kiểm tra trên thiết bị iOS/Android vật lý hoặc chứng nhận WCAG đầy đủ. Vite vẫn cảnh báo bundle lớn do ứng dụng nạp các thư viện biểu đồ; tối ưu chia bundle là công việc tiếp theo riêng. Font có fallback hệ thống khi Google Fonts không truy cập được.
