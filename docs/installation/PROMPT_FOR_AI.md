# Bàn giao Astro Fi cho máy thành viên

Hãy trực tiếp cài đặt và kiểm tra Astro Fi trên máy này bằng PowerShell 7 và Docker Desktop. Giữ nguyên `main`. Dùng nhánh `integration/astrofi-bctc-news-market` của https://github.com/trungtada123/KLTN.git.

1. Kiểm tra thư mục hiện tại, trạng thái Git, project Docker, cổng và dung lượng. Máy mới thì clone đúng nhánh với `--single-branch`. Máy đã có bản demo thì giữ dữ liệu, kiểm tra thay đổi chưa commit và chỉ cập nhật bằng `git pull --ff-only` trên đúng nhánh. Báo SHA đang dùng.
2. Đọc [AI_SETUP_GUIDE.md](AI_SETUP_GUIDE.md) và [scripts/demo.ps1](../../scripts/demo.ps1). Phân biệt cài mới, dựng lại bản đã có và mở lại cùng phiên bản. Dùng đúng tên project và thư mục dữ liệu xuyên suốt. Không tự dừng project khác.
3. Với máy mới, tìm `AstroFi-Demo-Data.zip` trong Downloads hoặc hỏi chủ máy vị trí gói nhóm gửi riêng. Xác minh SHA-256 theo hướng dẫn trước khi giải nén ngoài repo. Chạy `config`, để chủ máy tự nhập khóa Gemini trong tệp riêng. Không yêu cầu dán khóa vào chat.
4. Chạy `setup` khi cài hoặc cập nhật, sau đó chạy `check`. Script tự nạp dữ liệu vào cơ sở dữ liệu trống phù hợp. Kiểm tra số dòng giá, chỉ báo, bài báo, tiến độ đồng bộ News, model và khả năng mở PDF. Phân biệt số bài trong gói với số bài sau khi RSS chạy.
5. Thử ba câu theo hướng dẫn, kiểm SQL Market, trích dẫn BCTC, bài gốc News và dấu vết Hybrid nếu có. Thử `stop`, `start`, `check` trên project demo này rồi để Web chạy. Báo địa chỉ Web, SHA, kết quả từng bước, lỗi và phần chưa kiểm. Chỉ ghi đạt khi có bằng chứng.
6. Giữ dữ liệu, volume và cấu hình riêng. Không ghi đè repo đang sửa, không push hoặc merge, không đăng ký dịch vụ ngoài, không bật giao dịch. Không chia sẻ thông tin đăng nhập, tệp môi trường hay log chứa bí mật.
