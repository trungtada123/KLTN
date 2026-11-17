# Rút gọn thông báo Tin tức ngày 17/11/2026

## Quyết định hiển thị

Giữ các giới hạn có thể làm người đọc hiểu sai kết quả. Chuyển phương thức xử lý và thông số thu nhận vào phần chi tiết, giữ nguyên mã cảnh báo trong dữ liệu truy vết.

| Nội dung cũ | Cách hiển thị |
| --- | --- |
| Tiêu đề dài về việc đã thử cập nhật nhưng kiểm tra chưa đầy đủ | Một câu: “Một số nguồn chưa đọc được; kết quả dựa trên các nguồn đã dẫn.” |
| Toàn bộ nguồn cập nhật bị gián đoạn | “Chưa cập nhật được tin trên web; kết quả dựa trên kho đã lưu.” Không suy ra không có tin mới. |
| Số phiên bản bài vừa thu nhận | Giữ trong dữ liệu thu nhận/truy vết; ngày đăng và liên kết bài vẫn ở phần nguồn. |
| “Đang đối chiếu thông tin bạn nêu” trong câu trả lời đã hoàn tất | Bỏ lời báo tiến độ chung. Vẫn nói rõ số tiền chưa xác minh hoặc chưa có đoạn xác nhận khi thực sự thiếu. |
| AI/quy tắc/cache/budget, bản tổng hợp AI bị từ chối | Web đưa vào “Chi tiết xử lý” mặc định đóng. Telegram giữ mã gốc và đường truy vết, không lặp giải thích kỹ thuật trong tin nhắn chính. |
| Mâu thuẫn nguồn, thiếu xác nhận đã thanh toán, chưa xác định ngày đăng, dữ liệu cũ, thiếu một ý | Giữ ở câu trả lời hoặc cảnh báo có liên quan. |

Các thông báo kỹ thuật trong lịch sử chat web được rút gọn ở lớp hiển thị bằng danh sách câu mở đầu do hệ thống tạo đã biết chính xác. Dữ liệu đã lưu không sửa. Bộ lọc dừng khi gặp nội dung trả lời, không xóa những từ tương tự nằm trong trích dẫn hoặc đoạn trả lời thật.

## Kiểm chứng

- Backend: **2.888 đạt, 15 bỏ qua**. Bao gồm nguồn cập nhật lỗi vẫn giữ bằng chứng, mã lỗi tổng hợp vẫn lưu, số liệu AI bịa bị loại, chế độ kho/lịch sử không gọi web, và thông tin thu nhận không bị coi là ngày xảy ra sự kiện.
- Frontend: **131 đạt**, TypeScript/build qua. Kiểm phần chi tiết mặc định đóng, giữ cảnh báo có ý nghĩa, nguồn và số bài; lọc đúng tiền tố cũ mà không làm mất trích dẫn.
- Chrome: phát lại phản hồi API thật đã lưu từ lượt FPT ngày 16/11 qua giao diện hiện tại. Nội dung, số liệu, URL gốc và giới hạn nguồn giữ nguyên; không còn các tiền tố kỹ thuật ở phần đọc chính. Mở “Chi tiết xử lý” vẫn thấy `news_final_synthesis_rejected`.
- Bằng chứng cục bộ: `D:/experiments/telegram-acceptance-20261116/news-notice-browser.json` và `news-notice-browser.png`. Đây là kiểm phát lại kết quả có sẵn, không phải một lượt tìm tin trực tuyến mới.

Việc rút gọn thông báo không cải thiện khả năng truy cập các nguồn đang lỗi. Các giới hạn đó vẫn cần đối chiếu khi đánh giá độ mới và độ đầy đủ của câu trả lời.

## Bỏ cảnh báo chung theo phạm vi câu hỏi

Sau phản hồi về hộp **Giới hạn dữ liệu**, web bỏ hộp cảnh báo chung trước phần Tin tức. Lỗi nguồn phụ và thông tin bài bị loại nằm trong **Chi tiết xử lý**. Giới hạn thực sự được nêu cạnh nội dung liên quan, tránh lặp nếu đáp án đã giải thích. Trạng thái thiếu kết quả không được đổi thành thành công chỉ vì thay cách trình bày.

- Câu lịch sử đã có đoạn nguồn trả lời đủ: lỗi RSS phụ không sinh lời cảnh báo chung. Các mã lỗi vẫn giữ nguyên trong truy vết.
- Câu hỏi tin mới trong 48 giờ mà cập nhật thất bại: vẫn hiện **“Chưa cập nhật được tin trong 48 giờ qua; kết quả dựa trên kho đã lưu.”**
- Câu hỏi TCB đã trả cổ tức chưa: vẫn giữ đoạn báo nguồn mới xác nhận lịch thanh toán, chưa xác nhận đã chi trả. Thiếu ý này không bị che bởi việc bỏ hộp cảnh báo.
- Nguồn mâu thuẫn, giá cũ và lỗi chưa nhận diện vẫn được thông báo cụ thể. Khi chưa có bằng chứng, lỗi cập nhật không bị diễn giải thành không có tin mới.
- Telegram áp dụng cùng nguyên tắc, kể cả khi câu trả lời dài cần chia tin nhắn. Dữ liệu thị trường không được coi là bằng chứng Tin tức để bỏ cảnh báo.

Kiểm Chrome phát lại ba bộ bằng chứng API đã lưu dưới điều kiện lỗi nguồn được kiểm soát; không gọi mô hình hoặc tìm web mới. Cả ba ca đạt. Bằng chứng và ảnh nằm tại `D:/experiments/news-limits-20261117`: `cases.json`, `browser-proof.json`, `historical_supported.png`, `latest_failed.png`, `payment_unconfirmed.png`. Toàn bộ backend cuối đạt **2.922**, bỏ qua **15**; frontend đạt **136**, TypeScript/build qua; Telegram đạt **89** ca liên quan.
