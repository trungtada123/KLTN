# Nghiệm thu Phân tích danh mục SSI

Ngày 17/11/2026, giờ Việt Nam. Nhánh triển khai `feature/phan-tich-danh-muc-ssi` được tạo từ `origin/main` tại `5b46471`. Phạm vi và điều kiện bàn giao theo [kế hoạch](../planning/ke_hoach_phan_tich_danh_muc_ssi.md). Hướng dẫn chạy và đối soát tài khoản thật nằm trong [runbook](../runbooks/portfolio-analysis.md).

## Kết quả đã có

| Phần kiểm | Bằng chứng và kết quả |
| --- | --- |
| Phân tích và quyền của Danh mục | 116 kiểm thử Python đạt ở lượt đầu. Bổ sung một ca kiểm ranh giới ngày, bộ API hiện có 18 ca đạt. Bao gồm hai người dùng thử chéo quyền, dữ liệu đủ/thiếu, rỗng, số dư âm, bản lưu và nguồn giá. |
| Vault và cấu hình SSI | 27 kiểm thử bổ sung đạt. Bộ kiểm quyền và vault có ca hai phiên SQL giữ ORM cũ, thu hồi trong phiên khác rồi thử ghi phản hồi xác thực muộn. Lượt ghi muộn bị từ chối và token giữ trạng thái đã thu hồi. |
| Hiểu câu hỏi với Gemini thật | 20/20 câu trong `backend/tests/fixtures/portfolio_questions.json` nhận đúng tập ý định. Các câu mô phỏng nhận đúng mã và phần trăm có dấu. Đánh giá điều tiết theo cửa sổ 60 giây. Lượt thử ban đầu chạm giới hạn 15 lượt/phút được ghi riêng là giới hạn dịch vụ. |
| Frontend | 121 kiểm thử đạt và build production thành công. Có ca phản hồi đến muộn sau đổi phiên, cache riêng, đổi nguồn, câu hỏi dài và nguồn chưa hỗ trợ. Build còn advisory kích thước bundle lớn. |
| Trình duyệt | Đạt 12 ca với Edge headless trên desktop và viewport điện thoại 390 px. Đã chạy lại sau các sửa từ rà độc lập. Có hỏi tự nhiên qua Gemini thật, xem căn cứ, tin theo mã, đổi ca dữ liệu, đăng xuất và xác nhận đổi chủ sở hữu phiên. |
| Rà độc lập | Phát hiện và sửa nguy cơ phản hồi xác thực muộn ghi đè thu hồi, kỳ tin tự nhiên bị thay bằng 30 ngày, và mô phỏng vị thế âm. Reviewer tái hiện lại ca thu hồi bằng hai phiên SQL và xác nhận bị từ chối. |

Các báo cáo JUnit, kết quả từng câu Gemini và ảnh kiểm trình duyệt nằm trong `.runtime/acceptance` trên máy làm việc. Chúng dùng dữ liệu tổng hợp hoặc tin công khai. Dữ liệu mẫu đi qua chuẩn hóa và định giá dùng cho SSI. Cùng một phản hồi API cấp bản chụp cho bảng và câu trả lời.

## Đáp án đối chiếu

HPG có 1.000 cổ phiếu, giá vốn 50.000, giá mẫu 60.000 đồng/cổ phiếu. FPT có 1.000 cổ phiếu, giá vốn 44.000, giá mẫu 40.000 đồng/cổ phiếu. Hai vị thế trị giá 100 triệu đồng, HPG chiếm 60%, HHI là 5.200/10.000 và lãi/lỗ chưa thực hiện tổng cộng +6 triệu đồng. Giả định HPG giảm 10% và FPT giữ nguyên cho chênh lệch −6 triệu, tương đương −6%, còn 94 triệu đồng.

Thiếu giá FPT chỉ còn 60 triệu đã định giá. Tỷ trọng, HHI và tổng lãi/lỗ chưa xác định. Vẫn tính được tác động −6 triệu trên vị thế HPG, giữ trạng thái thiếu cho tỷ lệ của toàn bộ phần cổ phiếu. Thiếu giá vốn FPT vẫn tính được tỷ trọng 60/40 và HHI, tổng lãi/lỗ để thiếu. Tài khoản rỗng có HHI chưa xác định. Các số dư tiền âm giữ đúng dấu.

Kho tin được lọc bằng liên kết bài và mã, chọn phiên bản mới nhất của cùng bài trước khi lọc mã, loại bài ngoài khoảng ngày và bài chưa biết ngày đăng. Đã kiểm 47 giờ được giữ, 49 giờ bị loại khi hỏi 48 giờ. “Hôm nay” bắt đầu từ nửa đêm Việt Nam. Kết quả ghi rõ phạm vi kho đã lưu và thời gian tìm.

## Kiểm trên môi trường vận hành

Bộ đầy đủ chạy trên Windows phát hiện các lỗi liên quan `fcntl`, encoding, đường dẫn dài và giới hạn độ dài biến môi trường chứa tên ca kiểm. Đã chạy lại trên `main` cũ cùng môi trường để xác nhận ba ca lỗi đại diện, gồm khóa `fcntl` của ETL và worker, cùng một kiểm tra thời gian chờ rất ngắn. CI Ubuntu tại `15d1a53` đạt **2.841 kiểm thử backend**, bỏ qua **15**, và **121 kiểm thử frontend**. Cả ba job cấu trúc, backend và frontend đều thành công. [Lượt CI](https://github.com/trungtada123/KLTN/actions/runs/44057224195)

Nhánh đã push lên GitHub và mở [PR nháp số 3](https://github.com/trungtada123/KLTN/pull/3). Bổ sung ranh giới ngày dùng khoảng nửa mở, để bài đăng đúng nửa đêm ngày kế tiếp được loại khỏi ngày người dùng hỏi. CI sẽ kiểm lại commit bổ sung này.

## Điều kiện còn chờ

Chủ tài khoản SSI cần thực hiện lượt đọc và đối soát Cash thật về số lượng, giá vốn, giá tham chiếu, thời gian và đơn vị. Nhãn đơn vị live hiện giữ trạng thái chưa xác minh của bộ tính hiện có. Chỉ sau bằng chứng đó mới chốt nghiệm thu SSI thật và quyết định đưa phần mới lên `main`.

Phiên riêng hiện là danh tính của trình duyệt, có thời hạn và thu hồi ở máy chủ. Đổi thiết bị hoặc hết phiên cần kết nối lại. Phần đăng nhập có phục hồi xuyên thiết bị được ghi rõ trong quyết định kiến trúc. Telegram tiếp tục dùng các luồng công khai đã có, dữ liệu Danh mục riêng dùng web trong phạm vi này.
