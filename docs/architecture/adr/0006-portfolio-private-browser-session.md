# Phiên riêng và phân tích Danh mục SSI

Ngày 17/11/2026. Phạm vi áp dụng là chức năng Danh mục trong [kế hoạch triển khai](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/planning/ke_hoach_phan_tich_danh_muc_ssi.md).

## Bối cảnh

Astro Fi có vault theo chủ sở hữu, luồng OTP SSI và bộ đọc tiểu khoản. Frontend cũ dùng `X-User-ID: demo-user`. Cơ chế đó chưa xác thực được chủ sở hữu tài nguyên cá nhân. Trang Danh mục đã có bộ chuẩn hóa và tính giá trị, tỷ trọng, HHI và lãi/lỗ chưa thực hiện.

## Quyết định

Máy chủ cấp một danh tính phiên trình duyệt ngẫu nhiên qua cookie có chữ ký HMAC, `HttpOnly`, `SameSite=Lax` và thời hạn. Registry SQLite giữ hash cookie, danh tính và thời hạn. Mỗi lần truy cập riêng kiểm chữ ký và registry. Kết thúc phiên xóa quyền dùng cookie cũ và thu hồi phiên Trading trong vault. Cập nhật phiên Trading dùng điều kiện nguyên tử để một phản hồi OTP hoặc refresh đến muộn chỉ ghi được khi phiên và credential còn hiệu lực. Đổi thông tin kết nối thu hồi các phiên gắn với thông tin trước đó.

Phần dữ liệu riêng nhận chủ sở hữu từ phiên máy chủ. Các API Thị trường và FCData công khai tiếp tục dùng hợp đồng hiện có. Bộ thông tin Trading cấp hệ thống chỉ thuộc chế độ phát triển cũ. Trong chế độ phiên riêng, người dùng phải cấu hình kết nối của mình.

Đây là danh tính phiên trình duyệt. Hết hạn hoặc đổi trình duyệt sẽ cần kết nối lại. Đăng nhập có phục hồi danh mục qua nhiều thiết bị cần một thiết kế định danh tiếp theo. Registry dùng được cho một máy chủ và các worker dùng chung tệp. Triển khai nhiều máy cần kho phiên chung.

Phân tích dùng lại bản chụp của bộ tính hiện có. Câu hỏi gửi Gemini chỉ phục vụ lấy ý định và tham số giả định, với bộ lọc dữ liệu riêng trước khi gửi. Backend thực hiện phép tính và tạo câu trả lời. Cùng một phản hồi cung cấp bản chụp cho bảng vị thế và phần phân tích. Kịch bản giá giữ giả định các vị thế còn lại và khối lượng đứng yên. Tin của danh mục được đọc từ liên kết mã và bài trong kho đã lưu, giữ ngày đăng và khoảng thời gian người dùng hỏi.

## Nghiệm thu

Kiểm A/B truy cập chéo, cookie giả, hết phiên, đăng xuất phát lại cookie, phản hồi xác thực đến muộn, đổi credential và dữ liệu sau đổi tiểu khoản. Phép tính dùng dữ liệu giả lập có đáp án và các ca thiếu giá/giá vốn. Mở dữ liệu SSI thật cần đối soát nguồn và đơn vị với chủ tài khoản. [Biên bản kiểm](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/portfolio-analysis-20261117.md)
