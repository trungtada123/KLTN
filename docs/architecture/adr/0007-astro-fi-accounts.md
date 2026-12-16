# Tài khoản Astro Fi và quyền sở hữu dữ liệu

## Trạng thái

Đã triển khai phương án tên đăng nhập/mật khẩu trên nhánh `feature/dang-nhap-lich-su-chat-ssi`, từ nền `2a3bb44`. Phương án này thay thế thiết kế xác nhận email và SMTP trước đó. Mã chưa được coi là đã bàn giao chỉ từ trạng thái này: phải chốt commit ứng viên, cấu hình và các ca nghiệm thu còn lại trước khi bật trên bản dùng hằng ngày hoặc gộp.

## Quyết định

Hệ thống dùng tên đăng nhập duy nhất và mật khẩu, với khóa chính `users.id` để nhận diện người dùng qua nhiều trình duyệt. Tên đăng nhập là trường riêng, không dùng email giả. PostgreSQL lưu bản băm Argon2id của mật khẩu và bản băm của mã phiên. Cookie phiên là mã ngẫu nhiên, có thời hạn và được thu hồi tại máy chủ. Không cần xác nhận email, SMTP hoặc dịch vụ đăng nhập bên ngoài.

Theo yêu cầu cập nhật ngày 18/11/2026, đăng ký thành công **tự đăng nhập và vào ứng dụng ngay**. Tài khoản mới và phiên đăng nhập được tạo trong cùng giao dịch; phản hồi 201 cấp cookie và trạng thái tài khoản. Frontend cập nhật chủ lịch sử/cache rồi chuyển tới đường nội bộ hợp lệ đã yêu cầu, mặc định `/chat`. Không bắt nhập lại mật khẩu sau đăng ký. Tên trùng hoặc lỗi đăng ký không cấp phiên của tài khoản đã có. Các lần quay lại dùng luồng đăng nhập thông thường.

Đổi mật khẩu yêu cầu mật khẩu hiện tại và thu hồi các phiên đăng nhập cũ. Khôi phục khi quên hẳn mật khẩu chưa thuộc đợt triển khai này; giao diện không cung cấp đường dẫn gửi thư khôi phục.

Chat khách và Telegram tiếp tục dùng quyền hội thoại hiện có. Hội thoại mới của tài khoản liên kết với `users.id`. Phạm vi xác thực được áp dụng đồng nhất khi đọc lịch sử, truy vấn, theo dõi lượt, đọc truy vết và mở nguồn PDF. Dữ liệu cũ giữ chủ sở hữu hiện có. Các migration là bổ sung và triển khai trước khi bật chế độ tài khoản.

Việc chuyển sang trạng thái tài khoản ngay sau đăng ký không tự nhập lịch sử khách hoặc dữ liệu demo vào tài khoản đó. Các kết quả kiểm giao diện cũ yêu cầu đăng nhập sau đăng ký là bằng chứng lịch sử; cần bộ kiểm mới cho cấp phiên khi đăng ký và chuyển trang trước khi chốt ứng viên.

Kết nối SSI và bản chụp của tài khoản sử dụng cùng `users.id`. Chế độ tài khoản dùng kho mã hóa và lưu trữ bền vững cho khóa Trading. Đăng xuất thu hồi phiên web hiện tại và xóa trạng thái riêng trên giao diện. Ngắt SSI thu hồi kết nối và các phiên SSI liên quan. Chế độ tài khoản chặn việc dùng khóa Trading cấp hệ thống. Những tài khoản, hội thoại hoặc phiên thử cũ tiếp tục thuộc định danh gốc.

## Triển khai

Bật `ACCOUNT_AUTH_ENABLED=true` sau khi mã được điều chỉnh đúng phương án mới, migration và kho SSI riêng sẵn sàng, đồng thời các ca nghiệm thu đạt. Truy cập khách vẫn dùng các trang công khai kể cả khi chưa có tài khoản. Dùng nguồn và câu hỏi kiểm đã ghi trong [kế hoạch nghiệm thu](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/planning/ke_hoach_dang_nhap_lich_su_chat_va_ssi.md). OTP của SSI vẫn là bước riêng theo yêu cầu của nhà cung cấp.

[Runbook tài khoản](../../runbooks/astrofi-accounts.md) mô tả cấu hình, migration, sao lưu, khởi động trên 5173 và quay lui. Các bằng chứng HTTP SSI dùng token giả lập chỉ kiểm kho và quyền của Astro Fi; nghiệm thu SSI thật vẫn cần chủ tài khoản.
