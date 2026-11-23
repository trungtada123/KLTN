# Vận hành và kiểm Phân tích danh mục

## Dùng bản thử

Mở trang `/portfolio`, chọn **Thử với dữ liệu mẫu** để xem năm tình huống gồm đủ dữ liệu, thiếu giá FPT, thiếu giá vốn, danh mục rỗng và số dư tiền âm. Bộ mẫu đi qua cùng chuẩn hóa và định giá với luồng SSI. Nhãn **Dữ liệu mẫu** và ngày nguồn luôn đi cùng kết quả.

Phần **Phân tích danh mục** cho xem tỷ trọng lớn nhất, đóng góp lãi/lỗ và nguồn số. Hỏi “Tui đang tập trung tiền ở đâu và tổng lãi lỗ chưa chốt ra sao?”. Ô **Thử thay đổi giá** thực hiện giả định trực tiếp, dùng được khi model chưa xử lý được câu hỏi. Nút **Xem tin các mã đang giữ** đọc tối đa ba bài mỗi mã trong kho lưu của 30 ngày gần nhất. Khi câu hỏi nêu ngày hoặc giờ, kết quả dùng đúng khoảng đó và ghi mốc giờ Việt Nam.

Danh mục dùng một bản chụp cho bảng số và câu trả lời. Khi hỏi tiếp, ý định trước chỉ được giữ trong nguồn và tiểu khoản đang xem. Đổi nguồn sẽ hủy lượt đang chạy. Khi thiếu giá, chỉ hiện phần đã định giá và giữ trạng thái thiếu cho tổng. Khi thiếu giá vốn, tỷ trọng có thể vẫn tính được nhưng lãi/lỗ toàn phần cổ phiếu cần đủ đầu vào. Trường hợp có số lượng hoặc giá trị cổ phiếu âm cần đối soát nguồn trước khi phân tích. [Hợp đồng số liệu](portfolio-data-accuracy.md)

## Cấu hình

Khi `ACCOUNT_AUTH_ENABLED=true`, dùng [runbook tài khoản Astro Fi](astrofi-accounts.md): người dùng đăng nhập bằng tên đăng nhập/mật khẩu, khóa và phiên SSI thuộc ID tài khoản cố định, có thể dùng lại trên thiết bị khác. Đăng xuất Astro Fi giữ kết nối đã lưu; **Ngắt kết nối SSI** mới thu hồi khóa và phiên SSI trong Astro Fi. Cấu hình registry trình duyệt và hành vi **Kết thúc phiên riêng** ở các đoạn dưới mô tả chế độ cũ khi tài khoản tắt, không phải luồng tài khoản mới.

Backend cần các biến `PORTFOLIO_PRIVATE_AUTH_ENABLED=true`, `IDENTITY_SESSION_SECRET` từ 32 byte, `IDENTITY_SESSION_SECONDS` và `IDENTITY_SESSION_STORE`. Production phải có secret ổn định và đường dẫn lưu registry ổn định. Các worker của cùng máy dùng chung tệp này. Development tự tạo secret tiến trình nếu chưa cấu hình. Khởi động lại với secret mới làm các cookie trước đó hết hiệu lực.

Kết nối SSI cần `SSI_LIVE_ENABLED=true`, `CREDENTIAL_ENCRYPTION_KEY` và cấu hình lưu vault hiện có. Chế độ riêng dùng kết nối do người dùng nhập. Kết nối Trading cấp hệ thống của bản thử cũ được giới hạn ở chế độ phát triển có chủ đích. Sau khi chuyển sang phiên riêng, người dùng cần kết nối lại bằng phiên mới. Token và OTP chỉ đi qua backend. `SSI_CAPTURE_ENABLED=false` là mặc định. Capture được bật cho đối soát chứa dữ liệu cá nhân và chỉ dùng tại nơi chủ tài khoản cho phép.

Phiên hiện tại gắn với trình duyệt. Hết phiên hoặc đổi trình duyệt cần kết nối lại SSI. Nút **Kết thúc phiên riêng** thu hồi quyền của cookie cũ, xóa lựa chọn và trạng thái riêng trên giao diện. Lưu bản chụp vẫn theo chủ sở hữu phiên. Khả năng khôi phục danh mục qua nhiều thiết bị phụ thuộc một luồng đăng nhập tiếp theo. [Quyết định kiến trúc](../architecture/adr/0006-portfolio-private-browser-session.md)

Gemini dùng cấu hình và key pool sẵn có. `LLM_ENABLED` và thông tin model được cấu hình theo [hướng dẫn key pool](../gemini-key-pool.md). Bộ câu hỏi có giới hạn lượt/phút. Khi đánh giá liên tục, điều tiết theo cửa sổ 60 giây và lưu riêng lỗi dịch vụ với lỗi hiểu ý. Danh mục nguồn, số tài khoản, số dư và kết quả tính được giữ ở backend. Câu chứa dữ liệu tài khoản hoặc số liệu riêng được hướng sang lựa chọn trên giao diện.

## Kiểm dữ liệu thật cùng chủ tài khoản

1. Chủ tài khoản mở phiên riêng, nhập kết nối SSI và xác thực OTP trực tiếp trên hệ thống.
2. Chọn Cash có ít nhất một vị thế. Ghi loại tài khoản, số vị thế và thời gian đối chiếu.
3. So từng trường số dư tiền, số có thể rút, nợ, số lượng nắm giữ, số lượng bán được, giá vốn, giá thị trường và đơn vị với SSI tại mốc giá phù hợp.
4. Mở căn cứ giá để kiểm nguồn và ngày phiên. Giữ số SSI báo cáo cùng ước tính Astro Fi nếu có chênh lệch. Đơn vị live hiện vẫn có nhãn chưa xác minh, chỉ cập nhật khi có bằng chứng mapping tương ứng.
5. Đổi tiểu khoản, hết phiên và mở lại bản lưu. Kiểm tài khoản rỗng giữ đúng trạng thái rỗng. Dùng hai phiên trình duyệt để kiểm yêu cầu của A với tài nguyên B bị từ chối.
6. Chạy lại câu hỏi và mô phỏng trên đúng dữ liệu đó. Lưu kết quả đạt/trượt và lý do. Biên bản công khai dùng số lượng ca và trạng thái đối chiếu, giữ thông tin tài khoản và số riêng tại nơi được phép.

## Kiểm mã

Chạy `python -m pytest` trong thư mục `backend`. Các ca mới ở `test_portfolio_analysis.py`, `test_portfolio_analysis_api.py`, `test_portfolio_question_interpreter.py` và `test_private_portfolio_identity.py`. File `backend/tests/fixtures/portfolio_questions.json` chứa 20 câu tự nhiên và nhãn kỳ vọng để thử với model thật.

Chạy bộ frontend theo script của repo gồm lint, test và build. CI hiện chạy backend trên Ubuntu. Một số ca ETL và worker hiện hữu dùng `fcntl`, vì vậy lần kiểm toàn bộ trên Windows cần ghi đúng các lỗi môi trường. Những giới hạn đó được ghi trong [biên bản nghiệm thu](../acceptance/portfolio-analysis-20261117.md). Phần SSI thật chỉ chốt khi đã có lượt kiểm của chủ tài khoản.
