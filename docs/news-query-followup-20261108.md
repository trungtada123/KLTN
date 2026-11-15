# Sửa câu hỏi tự nhiên khiến tin FPT bị rỗng

08/11/2026 — nhánh `feature/bctc-r2-main-20261107`.

Lượt người dùng hỏi `cho tui những tin tức mới nhất của fpt` đã có bài trong kho nhưng bị loại hết: mã viết thường chưa được nhận là `FPT`, còn từ `tui` bị coi là từ khóa bắt buộc phải có trong bài.

Đã sửa nhận dạng mã ở câu hỏi người dùng và tách lời đề nghị khỏi nội dung tìm kiếm. Giữ cách nhận diện doanh nghiệp trong bài báo, ràng buộc ngày/nguồn, chủ đề, VND tiền tệ, FPT Telecom/Retail, HCM địa danh và câu hỏi nhiều doanh nghiệp. Không thay model/TopK hoặc sửa BCTC.

Đối chứng đúng snapshot 50 tài liệu của lượt lỗi, cùng thời điểm: câu gốc từ 0 lên 2 bài đủ điều kiện; câu gọn `Tin tức mới nhất của FPT` giữ 2 bài. Không thu thập thêm để đạt kết quả replay này.

Kiểm luồng chat SSE thật sau sửa:

- Câu gốc trả `success`, 3 bài có ngày/URL, khoảng 11,8 giây; có 9 claim từ 3 bài, không gọi là 9 tin độc lập. Các bài từ một nhà xuất bản.
- `Bạn ơi, cho mình tin HPG đã lưu nhé` trả từ kho, 5 bài, khoảng 3,9 giây; không chuyển thành tìm tin mới.
- Cảnh báo Vietstock RSS/bài thiếu ngày còn được giữ, không lấy việc có đáp án để tuyên bố mọi nguồn đã hoạt động.

Kiểm tập trung ban đầu 115 PASS. Sau khi thêm nguyên câu người dùng vào test hồi quy, lượt cuối toàn bộ news + lịch sử + stream: 225 PASS, 1 FAIL; lỗi còn lại là test kho tin theo thời gian đã được ghi nhận trước lượt sửa, không công bố mọi test đều PASS. Lint và diff-check đạt. Chưa có human nghiệm thu mọi nhận định hoặc bằng chứng xử lý tốt mọi câu khẩu ngữ.

Chi tiết trên máy: `D:\experiments\news_fpt_followup_20261107\report.md`, gồm raw snapshot, phản hồi SSE, khóa hash và log. Collector có lỗi in console Unicode sau khi nhận đủ hai response; raw HTTP/SSE vẫn giữ nguyên, không chạy lại để thay kết quả. Lỗi này được ghi riêng với lỗi ứng dụng.

Mở [chat chính](http://127.0.0.1:5173/chat), tải lại trang và hỏi lại trong hội thoại mới. Lượt lỗi đã lưu trước đó được giữ nguyên cho truy vết. [Hướng dẫn khởi động](../scripts/financial-r2/README.md) và [helper tìm kiếm](../scripts/news-search/README.md) không đổi.
