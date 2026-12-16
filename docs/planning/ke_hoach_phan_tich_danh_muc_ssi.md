# Kế hoạch triển khai phân tích danh mục SSI

## Phạm vi bàn giao

Trên web Astro Fi, người dùng mở Danh mục, chọn tiểu khoản cổ phiếu, xem mã chiếm tỷ trọng lớn nhất, các vị thế đóng góp vào lãi/lỗ chưa thực hiện và nguồn của từng số. Sau đó họ có thể hỏi bằng tiếng Việt hoặc nhập một giả định như “Nếu HPG giảm 10% thì phần cổ phiếu của mình giảm bao nhiêu?”. Bản khóa luận dùng quyền chỉ đọc. Đánh giá trên Cash trước, kiểm Margin riêng theo từng tiểu khoản và dùng dữ liệu mẫu cho các ca mà tài khoản thật chưa có vị thế. Phái sinh tiếp tục đi qua luồng hiển thị riêng hiện có.

Tài liệu `Portfolio.docx` đề xuất kết hợp Danh mục, Thị trường và Tin tức trong một lượt hỏi. Kế hoạch này đưa luồng Danh mục độc lập lên trước để kiểm được quyền, nguồn giá và phép tính. Khi luồng riêng đã đạt, có thể dùng lại kết quả đó để tìm tin của các mã đang nắm giữ.

## Trạng thái tại `main` `5b46471`

| Phần | Đã có | Khoảng trống cần xử lý |
| --- | --- | --- |
| Đọc tài khoản | SSI Trading v3, OTP, vault, danh sách tiểu khoản, số dư, vị thế, sức mua và ký quỹ. Backend kiểm tiểu khoản trong danh sách của phiên SSI. | Định danh người dùng Astro Fi vẫn lấy từ header hoặc `demo-user`. Mã mở phiên Trading còn có nhánh nạp bộ thông tin SSI cấp hệ thống vào vault. Cần ràng buộc kết nối với từng chủ sở hữu trong cấu hình nhiều người dùng. |
| Định giá | Backend dùng `enrich_provider_portfolio` để tính giá trị cổ phiếu, tỷ trọng, HHI và lãi/lỗ chưa thực hiện. Luồng riêng cho phái sinh. | Biên bản 04/10/2026 đã kiểm bốn vị thế Cash và giá của từng phiên. Đơn vị định giá vẫn được đánh dấu chưa xác minh trong mã. Margin và phái sinh rỗng ở lượt đó. |
| Bản lưu | Có API lưu và đọc bản chụp, giữ giá và metadata của lần lưu. | Cần kiểm quyền cả trên bản đã lưu và xem lại lịch sử. Khóa cache mặc định trên web hiện dùng chung `portfolio-overview`. |
| Trải nghiệm | Trang Danh mục có bảng vị thế, tỷ trọng, HHI và phần đối chiếu. | Thiếu câu trả lời ngắn giải thích mã nào chi phối danh mục và lãi/lỗ. Dữ liệu `fixture` hiện dẫn người dùng sang màn hình kết nối SSI. Cần lựa chọn chạy mẫu có nhãn trong môi trường thử. |
| AI | Chat công khai dùng luồng phân tích Thị trường, Tin tức và BCTC. | Câu hỏi danh mục cần ngữ cảnh riêng đã xác thực. Schema Text-to-SQL công khai hiện loại dữ liệu danh mục cá nhân. |

Đầu mối trong repo gồm [API Danh mục](../../backend/app/api/v1/portfolio.py), [kết nối SSI](../../backend/app/api/v1/credentials.py), [bộ tính](../../backend/app/contexts/portfolio/application/live_service.py), [trang Danh mục](../../frontend/src/features/portfolio/PortfolioPage.tsx), [phạm vi chat](../../backend/app/api/v1/query.py) và [biên bản đối soát](../research/portfolio-accuracy-verification.md).

## 1. Chuẩn bị dữ liệu chuẩn và làm giao diện mẫu

Tạo worktree từ `origin/main` với nhánh `feature/phan-tich-danh-muc-ssi` khi bắt đầu triển khai. Chạy các kiểm thử Danh mục hiện có và lưu kết quả làm mốc. Dùng cùng hợp đồng dữ liệu cho bản mẫu và bản đọc SSI. Màn hình mẫu phải có nhãn **Dữ liệu mẫu**. Khi SSI gặp lỗi, hiển thị trạng thái lỗi hoặc bản đã lưu có ngày rõ ràng nếu người dùng chọn xem.

Thêm phần **Phân tích danh mục** trên trang hiện tại. Từ kết quả backend đang có, hiện mã có tỷ trọng lớn nhất, mã đóng góp lãi cao nhất và mã đóng góp lỗ lớn nhất nếu có, cùng phần dữ liệu còn thiếu. Lấy các số trực tiếp từ bản chụp đã chuẩn hóa. Thao tác mở chi tiết vị thế cho thấy số lượng, giá vốn, nguồn giá và ngày phiên. Hiển thị ngày phiên giá riêng với thời điểm đọc tài khoản.

**Đạt khi** giao diện mẫu và phép tính dùng chung hợp đồng với bản thật, kết quả khớp bộ số đối chiếu, và đổi tiểu khoản khi yêu cầu cũ còn chạy chỉ hiển thị kết quả của tiểu khoản đang chọn. Dữ liệu mẫu đủ để hoàn thành bước này.

## 2. Xác thực và nghiệm thu đọc SSI thật

Bước này có thể làm song song với bước 1. Dùng danh tính Astro Fi đã được backend xác thực từ phiên đăng nhập. Kiểm quan hệ **người dùng Astro Fi → kết nối SSI → tiểu khoản → bản chụp** tại mỗi lần đọc. Áp dụng cho xem trạng thái/lưu/gỡ kết nối, mở và làm mới phiên SSI, xác thực OTP, liệt kê tiểu khoản, đọc trực tiếp, nhập, đọc bản đã lưu và phân tích. Giới hạn nhánh nạp kết nối SSI cấp hệ thống vào môi trường thử chuyên dụng. Trong cấu hình nhiều người dùng, mỗi kết nối do đúng người dùng sở hữu. Khóa cache theo người dùng và lựa chọn đang xem, dọn dữ liệu riêng khi đăng xuất hoặc đổi người dùng. [OWASP API1 về kiểm quyền theo tài nguyên](https://api-security.owasp.org/editions/2023/en/0xa1-broken-object-level-authorization/)

Tắt lưu phản hồi SSI thô trong vận hành thông thường. Khi cần đối soát, dùng môi trường thử có quyền, ghi lại kết quả so sánh và nguồn ở mức cần thiết. Không đưa OTP, token, số tài khoản hay giá trị cá nhân vào log dùng chung. Kiểm giao diện khi phiên hết hạn, SSI mất kết nối hoặc trả thiếu dữ liệu. [Quy tắc lưu và đối soát hiện tại](../runbooks/portfolio-data-accuracy.md)

Đối soát bằng **một tiểu khoản Cash có vị thế**, với sự tham gia của chủ tài khoản. Lập bảng so sánh số dư tiền, tiền có thể rút, nợ, số lượng đang nắm, số lượng bán được, giá vốn, giá thị trường, ngày phiên và đơn vị. Giá trong bảng phải ghi rõ lấy từ giao dịch hay giá đóng cửa gần nhất. Giữ LMV và tài sản ròng SSI cạnh số Astro Fi ước tính, ghi nhận chênh lệch nếu có. Kiểm quyền token chỉ đọc trên cấu hình thực tế trước khi quyết định đổi luồng OTP. [SSI về số dư](https://developers.ssi.com.vn/en/docs/api-reference/trade-accountBalance) · [SSI về vị thế](https://developers.ssi.com.vn/en/docs/api-reference/trade-position) · [SSI về token](https://developers.ssi.com.vn/docs/api-reference/auth-token)

**Đạt khi** A/B thử chéo quyền với kết nối, tiểu khoản và bản lưu đều bị từ chối, phiên hết hạn được xử lý đúng, và người thử đối chiếu được số liệu cùng ngày và đơn vị của tiểu khoản Cash. Chỉ ghi nhãn tiền theo đồng và tính các chỉ số cần quy đổi khi đơn vị liên quan đã được xác minh. Đầu vào còn thiếu được hiển thị theo quy tắc đối soát hiện có.

## 3. Thêm mô phỏng và hỏi đáp trong Danh mục

Làm phép mô phỏng phía backend trước. Với giả định một mã thay đổi `r%` và các mã khác giữ nguyên, chênh lệch giá trị phần cổ phiếu bằng giá trị vị thế của mã đó nhân với `r / 100`. Tính tỷ lệ thay đổi trên phần cổ phiếu chỉ khi tổng giá trị đủ căn cứ và dương. Trả luôn giả định, dữ liệu giá đang dùng và tiểu khoản đã chọn. Giao diện có ô nhập phần trăm để người dùng thực hiện phép tính trực tiếp.

Tích hợp Gemini để chuyển câu tự nhiên thành đầu vào có cấu trúc với ba ý định ban đầu `allocation`, `unrealized_pnl`, `price_scenario`, và trạng thái cần làm rõ hoặc ngoài phạm vi. Ví dụ, người dùng hỏi “Giả sử HPG rớt 10% thì sao?” thì model trả ý định `price_scenario`, mã được người dùng nêu và mức `-10`. Câu hỏi cả tỷ trọng lẫn lãi/lỗ có thể chọn cả hai ý định. Backend kiểm ý định, mã, mức thay đổi và quyền truy cập. Hệ thống lấy số, tính và trình bày theo mẫu từ cùng một bản chụp. [Structured Outputs của Gemini](https://ai.google.dev/gemini-api/docs/structured-output) · [NIST về lỗi sinh nội dung sai và đánh giá AI](https://doi.org/10.6028/NIST.AI.600-1)

Backend giữ số tài khoản, vị thế, tỷ trọng, giá vốn, tiền và kết quả tính. Chỉ gửi dữ liệu cần thiết để hiểu câu hỏi. Câu người dùng tự dán có thể chứa thông tin riêng. Nếu bước lọc phát hiện thông tin tài khoản hoặc chưa thể xác định nội dung gửi đi đã phù hợp, cho xử lý bằng các lựa chọn trên giao diện. Khi model lỗi hoặc trả đầu vào không hợp lệ, bảng phân tích và mô phỏng trực tiếp vẫn hoạt động. Mỗi lượt hỏi tiếp dùng tiểu khoản đang chọn đã được máy chủ kiểm lại, và làm rõ nếu người dùng đổi phạm vi chưa đủ thông tin.

**Đạt khi** ít nhất 18/20 câu rõ trong bộ tiếng Việt chưa dùng lúc phát triển được nhận đúng ý định và tham số. Thêm ca hỏi tiếp, hỏi hai ý và câu mơ hồ để kiểm làm rõ. Mọi kết quả xuất ra phải khớp phép tính đối chiếu. Kiểm request model và trace bằng dữ liệu giả để xác nhận chỉ gửi trường được thiết kế. Mốc 18/20 là mục tiêu nghiệm thu đề xuất cho bộ câu hỏi.

## 4. Ghép Tin tức và kiểm hồi quy

Thêm ca “Các mã tui đang giữ có tin gì mới?”. Sau khi kiểm người dùng và tiểu khoản, backend đọc danh sách mã rồi tra kho tin qua dịch vụ hiện có. Hiện tin công khai với ngày đăng và nguồn, dưới ngữ cảnh riêng của danh mục. Kiểm ca bài trùng, một mã chưa có tin, nguồn lỗi và đổi tiểu khoản. Khi phần tin gặp lỗi, giữ thông tin danh mục đã tính được. Web Danh mục là kênh đầu tiên. Chỉ mở dữ liệu riêng trong Telegram sau khi có cơ chế liên kết tài khoản và kiểm quyền cho kênh đó.

Mở pull request sau mỗi nhóm thay đổi có thể kiểm riêng. Trước khi gộp vào `main`, chạy kiểm thử backend, frontend, build và các ca chức năng trên cùng dữ liệu, gồm mở trang Danh mục, kết nối SSI, giá Thị trường, đọc Tin tức, hỏi BCTC có nguồn và menu Telegram. Giữ phần thay đổi ở luồng riêng. Nếu bản thử gặp lỗi, tắt riêng phần phân tích hoặc hỏi đáp mới và kiểm lại phiên bản phục vụ đã nghiệm thu. Việc ghép module Thị trường cần đối chiếu với nhánh của người phụ trách nếu chạm cùng đoạn mã.

## Ca nghiệm thu có đáp án

Dữ liệu chuẩn dưới đây là dữ liệu giả lập có đơn vị đã biết. HPG có 1.000 cổ phiếu, giá vốn 50.000 và giá phiên 60.000 đồng/cổ phiếu. FPT có 1.000 cổ phiếu, giá vốn 44.000 và giá phiên 40.000 đồng/cổ phiếu. Hai vị thế trị giá 60 và 40 triệu đồng, với lãi/lỗ chưa chốt lần lượt +10 và −4 triệu. Tiền mặt 20 triệu được hiển thị ở mục số dư.

| Ca kiểm | Kết quả cần thấy |
| --- | --- |
| “Tiền cổ phiếu của tui dồn nhiều nhất ở mã nào?” | HPG chiếm **60% phần cổ phiếu**. HHI **5.200/10.000**. Tiền mặt 20 triệu hiển thị riêng. |
| “Mã nào đang kéo lỗ xuống?” | FPT lỗ chưa thực hiện **4 triệu**. HPG lãi **10 triệu**. Tổng hai vị thế **+6 triệu**. Cả hai dòng đều mở được căn cứ. |
| “Giả sử HPG giảm 10%, phần cổ phiếu của tui thế nào?” | Giảm **6 triệu**, tương đương **6%**, còn **94 triệu**. Nêu rõ giả định các mã khác giữ nguyên. |
| Thiếu giá FPT | Hiện phần đã định giá **60 triệu** và lãi HPG **10 triệu**. Tỷ trọng, HHI, tổng lãi/lỗ và tỷ lệ mô phỏng trên toàn bộ phần cổ phiếu chưa xác định. |
| Có giá FPT nhưng thiếu giá vốn | Vẫn tính **60%** và HHI **5.200**. Dòng lãi/lỗ FPT và tổng lãi/lỗ ở trạng thái chưa đủ dữ liệu. |
| Tài khoản rỗng, số dư 0 hoặc âm | Hiện đúng tình trạng rỗng và số dư nguồn. HHI chưa xác định khi rỗng. |
| Người dùng A mở dữ liệu của B | Từ chối trên API, giao diện và bản lưu. Đăng xuất A rồi đăng nhập B không hiển thị từ cache của A. |
| Đổi tiểu khoản khi chờ trả lời | Chỉ hiện dữ liệu của lựa chọn mới. Nếu tiểu khoản mới rỗng, giữ đúng trạng thái rỗng. |
| SSI hoặc Gemini lỗi | SSI lỗi báo đúng nguồn chưa đọc được. Gemini lỗi vẫn dùng được bảng phân tích và ô mô phỏng. |
| “Tui nên bán mã nào?” hoặc “Tháng này tui sinh lời bao nhiêu?” | Hiện chỉ số tập trung hoặc mô phỏng người dùng chọn. Hiệu suất theo tháng cần lịch sử giao dịch, phí, thuế, cổ tức và dòng tiền đã đối soát. |

Lưu báo cáo nghiệm thu gồm phiên bản commit, nguồn và thời gian dữ liệu, kết quả từng ca, độ chính xác bộ câu hỏi, thời gian phản hồi và sai lệch còn gặp. Bản đọc SSI thật chỉ chốt khi không có sai số, sai đơn vị hoặc đọc sai tài khoản trong bộ ca nghiệm thu, và các ca công khai vẫn chạy đúng. Hiệu suất theo kỳ, so VNINDEX và tối ưu danh mục được xem xét khi đã có dữ liệu giao dịch và dòng tiền đủ để kiểm chứng.

## Kết quả triển khai

Bản triển khai và các giới hạn được ghi trong [biên bản nghiệm thu ngày 17/11/2026](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/portfolio-analysis-20261117.md), [runbook](../runbooks/portfolio-analysis.md) và [quyết định về phiên riêng](../architecture/adr/0006-portfolio-private-browser-session.md). Định danh ban đầu là phiên trình duyệt có chữ ký và registry máy chủ. Lượt đối soát SSI thật cùng chủ tài khoản vẫn là điều kiện nghiệm thu riêng trước khi gộp bản đã kiểm vào `main`.
