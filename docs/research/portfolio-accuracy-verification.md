# Kết quả đối soát Danh mục SSI

Ngày kiểm tra: 04/10/2026, giờ Việt Nam. Nguồn nghiên cứu là [hợp đồng SSI và SDK chính thức](portfolio-ssi-contract-audit.md); quy tắc triển khai được ghi trong [runbook Danh mục](../runbooks/portfolio-data-accuracy.md). Các kiểm tra live là đọc dữ liệu, không đặt lệnh hay chuyển tiền.

## Những lỗi đã sửa

- Bỏ phép điều chỉnh giá trị từng dòng để ép tổng bằng LMV SSI. Giá trị cổ phiếu được tính từ chính khối lượng và giá SSI đã đọc; số SSI tổng hợp vẫn giữ riêng để đối chiếu.
- Bỏ chuyển ngầm từ tiểu khoản Margin rỗng sang Cash. Identity được kiểm tra trên account-info, balance, PPMMR và position, ở cả API lẫn giao diện.
- Không đổi số thiếu thành 0, không lấy sức mua làm tiền mặt, không lấy lượng được bán làm lượng nắm giữ, không bịa tài sản đầu tư từ phần dư tài sản. Số dư tiền âm được giữ nguyên.
- Không đưa phái sinh qua công thức cổ phiếu. Balance và PPMMR có nguồn riêng; vị thế mở và đóng không bị gộp.
- Lưu số Decimal chính xác và nguồn bất biến; đọc lại snapshot không lấy giá hiện tại để thay giá đã lưu. Dữ liệu cũ chưa có nguồn được ghi rõ chưa kiểm chứng.
- Khi đổi tiểu khoản, xóa kết quả cũ và hủy request lỗi thời. Bảng có vùng cuộn riêng trên điện thoại.

## Bằng chứng kiểm tra

| Yêu cầu | Bằng chứng trực tiếp | Kết quả và phạm vi |
| --- | --- | --- |
| Biết SSI thực tế trả gì | Đọc account-info, accountBalance, position, ppmmrAccount riêng cho ba loại tiểu khoản; đối chiếu capture với response API ứng dụng | Cả Cash, Margin, Derivative đều HTTP 200 và đúng identity. Cash có 4 dòng cổ phiếu; Margin có 0 dòng; phái sinh có 0 vị thế mở/đóng trong lần đọc này. |
| Giữ đúng số provider | So sánh cash, totalDebt, totalEquity, LMV với từng field response SSI | Khớp nguyên trạng, kể cả số dư tiền âm. Hai endpoint cùng tên field nhưng khác số được giữ riêng với cảnh báo. |
| Không scale dòng cổ phiếu | So sánh từng market value với quantity × price, từng P/L với (price − costPrice) × quantity, và tổng với các dòng | Cả 4 dòng Cash khớp đúng phép tính Decimal; LMV và TotalEquity SSI khác số tính vẫn được công khai, không sửa cho khớp. |
| Giá có bằng chứng | Gọi securitiesSummary độc lập cho từng mã, so giá và ngày với quote ứng dụng | Cả 4 giá và ngày giao dịch khớp. Giá thống kê ngày giữ `price_as_of=null`; thời điểm thu thập không được dùng làm giờ khớp. |
| Không gán đơn vị chưa xác minh | Metadata đơn vị/giả định trong snapshot và cách hiển thị số | Phép tính đủ đầu vào vẫn ghi đơn vị chưa xác minh, là ước tính của ứng dụng. UI không gắn hậu tố đồng hoặc tự đổi scale cho các số SSI chưa có mapping. |
| Lưu và đọc không sai lệch | Replay hai response thật Cash/Margin trong DB kiểm tra riêng, đọc qua reader ứng dụng | Cash, debt, equity, market value, P/L, HHI, settlement fields, quote metadata, cảnh báo và đối soát khớp chính xác. Lưu lặp cùng snapshot không tạo bản mới. Không ghi snapshot kiểm tra vào danh mục production của người dùng. |
| API import hoạt động trọn luồng | Gọi route POST import với token/SSI thật, chỉ override database ứng dụng trong process kiểm tra; gọi GET overview qua cùng app | Hai route đều HTTP 200, đúng account và 4 vị thế; số dư âm, phép tính Decimal, chuỗi chính xác và giả định đơn vị được giữ. Selector mặc định tìm được portfolio duy nhất. Registry production có đủ 4 mã và schema thực tế hỗ trợ dữ liệu này. |
| Database hỗ trợ dữ liệu thật | Migration thực tế PostgreSQL và ràng buộc ORM | Head `0014_portfolio_signed_balances`; realized P/L và HHI có thể chưa biết, cash và equity có dấu, giá trị cổ phiếu vẫn không âm. |
| Giao diện đúng tài khoản | Chọn lần lượt Cash → Margin → Derivative → Cash trên `https://app.trungai.io.vn/portfolio` | Bảng Cash khớp API; Margin không hiển thị cổ phiếu Cash; phái sinh có phần riêng, không có bảng cổ phiếu hoặc nút lưu snapshot cổ phiếu. |
| Snapshot đã lưu vẫn nói rõ giới hạn | Render payload GET từ import trong DB riêng ở trình duyệt kiểm tra, tắt phiên SSI trong profile kiểm tra và thay riêng response GET bằng payload đó | Hiển thị 4 vị thế và nguồn/ngày giá; đúng một ghi chú đơn vị trước các chỉ số, không gắn hậu tố đồng. Đây là kiểm tra render có response được kiểm soát, không phải snapshot được ghi vào production. |
| Không co nhỏ trên mobile | Đo viewport và document trong Chrome với chiều rộng 390 và 1440 pixel | Mobile `innerWidth=390`, `scrollWidth=390`; bảng tự cuộn ngang. Desktop không tràn trang. |
| Trường thiếu, trùng, sai và lỗi upstream | Unit tests của normalizer, quote boundary, ingestion, reader và presentation | Kiểm tra explicit zero, missing cost/quote/quantity, NaN/Infinity, duplicate, identity sai, ngày tương lai/cũ, giờ Việt Nam, quote conflict, upstream 503 và truyền cancellation. |

Bộ backend sau bổ sung metadata đơn vị/giả định: **322 tests đạt**; sau chuẩn hóa import/định dạng, **54 tests tập trung Danh mục đạt**. Giao diện cuối: **24 tests đạt trên 6 files**, build production thành công. Kiểm tra tĩnh và `git diff --check` trong phạm vi file Danh mục đã sửa đạt. Bộ backend còn cảnh báo deprecation TestClient; build còn advisory về bundle lớn, không phải lỗi mới của phép tính Danh mục.

Các helper live/roundtrip/browser và kết quả chi tiết nằm trong `.runtime/portfolio-audit/`, được Git bỏ qua. Capture nguồn và screenshot chứa thông tin tài khoản/tài chính nên không đính kèm vào báo cáo công khai này. Console kiểm tra chỉ in loại tài khoản, số hàng và kết quả so sánh.

## Giới hạn cần đọc đúng

Đây là chứng minh cho code và các mẫu đã quan sát, không phải cam kết mọi response SSI trong tương lai đều đúng. Phép tính từ số lượng, giá và giá vốn là ước tính của ứng dụng; không được gọi là NAV hay P/L đã được SSI xác nhận. Tài liệu endpoint chưa xác nhận toàn bộ công thức của LMV, TotalEquity hoặc cách định giá tổng hợp, vì vậy chênh lệch còn tồn tại được hiển thị thay vì giải thích bằng giả định.

Mẫu phái sinh thật đang rỗng. Xử lý vị thế không rỗng đã được kiểm tra bằng dữ liệu hợp đồng giả lập, chưa được chứng minh bằng vị thế live trong tài khoản hiện tại. UI giữ giá trị gốc và ghi rõ giới hạn hệ số hợp đồng/giá đánh dấu; không phát sinh định giá phái sinh chưa có căn cứ. Realized P/L vẫn chưa biết nếu không có lịch sử giao dịch đã đối soát.
