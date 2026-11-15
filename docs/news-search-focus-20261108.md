# Tìm tin theo chủ thể và sự việc người dùng hỏi

Ngày thực hiện: 08/11/2026. Phạm vi: sửa độ liên quan của truy vấn tin tức; không thay model, key pool, BCTC hoặc luồng thị trường.

## Vấn đề và nguyên nhân

Câu hỏi có lời nói tự nhiên như “NVIDIA ... mất 15 tỷ đô ... thực hư” trước đây bị rút thành các từ rời rạc. Số 15 bị bỏ; những từ như “tui”, “thấy”, “bị” tham gia tìm kiếm. Bộ lọc cho phép các bài trùng vài từ đi vào kết quả dù không nói về NVIDIA hoặc sự việc tài chính được hỏi. Ngay trong bài phù hợp, câu trích có thể thuộc một sự việc khác.

Một lỗi độc lập là SearxNG trả HTTP 200 nhưng các engine bên dưới đều lỗi; trước đây trường hợp này trông giống tìm kiếm thành công mà không có kết quả. Một số bài có NVIDIA là chủ thể phụ ở cuối bài cũng mất đoạn liên quan vì chỉ giữ 2.000 ký tự đầu.

## Hành vi mới

1. Tạo `SearchFocus` từ câu gốc: chủ thể trong catalog, nhu cầu kiểm chứng, hướng sự việc và số tiền người dùng nhớ. Đây là thông tin yêu cầu, không phải kết luận đúng/sai. Các động từ sự việc giữ dấu tiếng Việt; “tiền mặt” không bị hiểu thành “mất”.
2. Giữ cả biến thể tìm theo số tiền và biến thể bỏ số tiền. Một số nhớ nhầm không được biến thành bộ lọc cứng hoặc dữ kiện đã xác minh.
3. Kiểm chủ thể và sự việc ở các bước khám phá URL, chọn tài liệu và chọn câu trích. Không lấp đủ TopK bằng bài lệch yêu cầu.
4. Với câu hỏi tin chung, không tự áp điều kiện “mất tiền”. Câu kiểm chứng doanh nghiệp quốc tế đi vào News thay vì SSI.
5. Nếu SearxNG lỗi, thử chỉ mục Bing News RSS công khai theo ngân sách hữu hạn và các tên miền báo đã đăng ký. Chỉ mục chỉ tìm URL; bài gốc vẫn phải được tải, xác minh ngày và trích đúng văn bản.
6. Lưu trích đoạn đầu và cuối bài theo ranh giới câu, tổng không quá 2.000 ký tự, có dấu lược đoạn giữa. Không chọn nội dung lưu theo câu hỏi cụ thể. Quy tắc nhập phiên bản mới là `news-v3-bounded-lead-and-conclusion-excerpt`.
7. Trạng thái sự kiện gắn với một đoạn khác trong cùng bài không được mang sang nhận định đang trả lời. Các đoạn tóm tắt làm mất hoặc đổi đơn vị tiền phải bị từ chối và dùng phản hồi dự phòng theo nguồn.
8. Không có bằng chứng phù hợp thì nói chưa xác minh được. Lỗi dịch vụ và không có thông tin là hai tình huống khác nhau.

## Giới hạn và vận hành

- Chưa phải bộ hiểu mọi thực thể và mọi sự kiện. Chủ thể dựa trên catalog máy chủ, nhóm sự việc hiện còn hữu hạn.
- Nhận định báo chí là thông tin do nguồn đưa tin; một bài không tự tạo xác minh độc lập. Không suy từ tài sản cá nhân giảm sang doanh nghiệp lỗ tiền.
- Fallback RSS hiện ưu tiên tối đa ba miền báo trong nguồn được phép, tối đa bốn request khám phá, thời hạn khoảng năm giây. Nó không bảo đảm tìm đủ web. Tối đa hai URL có chủ thể phụ được mở để kiểm thân bài; chúng chưa được coi là bằng chứng trước khi vượt kiểm nội dung.
- Khóa chế độ `snapshot` vẫn không tìm web. Ghim thời điểm hoặc snapshot vẫn giữ nguyên kiểm ngày và thời điểm hệ thống biết nguồn.
- Biểu diễn trích đoạn thay đổi có thể tạo một phiên bản lưu mới dù trang gốc không sửa. Không gọi phiên bản đó là một sự kiện hoặc bài báo mới. Không sửa nguồn hoặc snapshot cũ.
- Không xử lý CAPTCHA hoặc đặt lại trạng thái engine để lách chặn. Cảnh báo tìm kiếm chưa đầy đủ vẫn được giữ dù nguồn dự phòng có kết quả.
- Cần khởi động lại backend để nạp code. Dùng launcher hiện có; không cần đổi `.env` hoặc model. Worker RSS độc lập không phụ thuộc Gemini cho từng bài.

## Bằng chứng nghiệm thu

Thư mục trên máy: `D:\experiments\news_event_focus_20261108`.

- `live_cases.json` và khóa SHA-256: bộ câu hỏi chốt trước.
- Các thư mục `live-*`: giữ từng lượt thật qua `/api/v1/query/stream`, gồm cả kết quả trung gian chưa đạt; không ghi đè để chọn điểm.
- `verification.json` của mỗi lượt: đối chiếu câu trích, offset và hash với phiên bản nguồn cố định trong PostgreSQL.
- `publisher_provenance.json`: kiểm đoạn Jensen Huang nằm trong thân bài gốc, dù slug URL của CafeF khác tiêu đề trang.
- `report.md`: kết quả cuối, thời gian và giới hạn; không quy đổi số test kỹ thuật thành accuracy tin tức.

Không thêm URL hay đáp án NVIDIA vào code hoặc fixture sản xuất. URL dùng để trả lời được khám phá qua chỉ mục công khai rồi nhập bằng collector hiện có. Kiểm thử đơn vị dùng dữ liệu mô phỏng có ghi rõ, không trộn vào kho thật.
