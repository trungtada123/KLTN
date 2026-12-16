# Kế hoạch tài khoản Astro Fi, lịch sử chat và SSI — bản đơn giản

Cập nhật yêu cầu ngày 18/11/2026: đăng ký, đăng nhập thông thường, không phụ thuộc dịch vụ gửi email hay ứng dụng xác thực bên ngoài. **Đăng ký thành công phải tự đăng nhập và vào ứng dụng ngay**, không yêu cầu nhập lại mật khẩu. Tài liệu này thay thế phương án email có xác nhận và bước chuyển sang đăng nhập sau đăng ký trước đây. Trạng thái triển khai và phần chưa nghiệm thu được ghi ở mục 8.

## 1. Mục tiêu và phạm vi

**Người dùng tạo tên đăng nhập và mật khẩu trên Astro Fi, rồi đăng nhập để lưu lịch sử chat và kết nối SSI của mình. Khách vẫn hỏi dữ liệu công khai như hiện nay.**

Nền phát triển là ứng dụng tích hợp đang dùng ở **5173**, đã ghi nhận commit `2a3bb44` trên `feature/phan-tich-danh-muc-ssi`. Triển khai trên nhánh riêng `feature/dang-nhap-lich-su-chat-ssi`. Khi bàn giao phải ghi đúng commit, cấu hình và kho dữ liệu; cổng chỉ là địa chỉ chạy.

Đợt này không cần SMTP, hộp thư thử, xác nhận email, đăng nhập Google/Facebook hoặc ứng dụng xác thực cho tài khoản Astro Fi. Phần Thị trường do bạn cùng nhóm phụ trách; kế hoạch tài khoản không thay cách hiểu câu hỏi hay truy vấn Thị trường.

## 2. Luồng người dùng

| Tình huống | Thao tác và kết quả |
| --- | --- |
| Chưa đăng nhập | Hỏi Thị trường, Tin tức và BCTC, hỏi tiếp, chọn **Báo cáo đang có**, mở nguồn như hiện tại. Lịch sử khách thuộc trình duyệt đang dùng. Danh mục cá nhân mời đăng nhập. |
| Đăng ký | Nhập **Tên đăng nhập**, **Mật khẩu**, **Nhập lại mật khẩu** → **Tạo tài khoản** → tự đăng nhập và vào ứng dụng ngay. Nếu bắt đầu từ Danh mục thì quay lại Danh mục; chỉ chấp nhận đường quay lại nội bộ hợp lệ. Không yêu cầu nhập mật khẩu lần nữa. |
| Đăng nhập | Nhập tên đăng nhập và mật khẩu. Nếu trước đó đang mở Danh mục thì quay lại Danh mục. |
| Chat sau đăng nhập | Cuộc trò chuyện mới lưu theo tài khoản. Cùng tài khoản đăng nhập ở trình duyệt khác sẽ thấy lịch sử và mở lại được nguồn. |
| Kết nối SSI lần đầu | Vào **Danh mục → Kết nối SSI**, nhập API Key và API Secret của mình, rồi xác thực SSI theo yêu cầu. Astro Fi lưu cặp khóa đã mã hóa theo tài khoản. |
| Quay lại SSI | Dùng lại khóa đã lưu. Phiên SSI còn hiệu lực thì đọc ngay; nếu cần xác thực lại, yêu cầu OTP theo quy định của SSI. Khóa hết hiệu lực hoặc bị thu hồi thì cần cập nhật khóa. |
| Đổi mật khẩu | Khi đang đăng nhập, nhập mật khẩu hiện tại và mật khẩu mới. Đổi thành công thu hồi các phiên đăng nhập cũ; đăng nhập lại bằng mật khẩu mới. Lịch sử và khóa SSI vẫn thuộc tài khoản đó. |
| Đăng xuất | Kết thúc phiên Astro Fi trên thiết bị và dọn dữ liệu riêng trên giao diện; giữ lịch sử và kết nối SSI đã lưu. |
| Ngắt SSI | Thu hồi kết nối và các phiên SSI đã lưu trong Astro Fi; giữ tài khoản và lịch sử chat. |

Ví dụ: Lan tạo `lan_nguyen`, được đăng nhập tự động và hỏi ngay hai câu BCTC. Hôm sau Lan đăng nhập bằng tên/mật khẩu trên máy khác, thấy lại hai câu và mở được ô PDF. Khi cần xem Danh mục, Lan mới nhập khóa SSI một lần. Những lần sau dùng lại khóa đã lưu và xác thực SSI theo trạng thái phiên thực tế.

## 3. Điều chỉnh so với kế hoạch cũ

| Nội dung | Quyết định |
| --- | --- |
| Email, xác nhận email, gửi lại thư | Bỏ khỏi đợt này. Dùng tên đăng nhập riêng, không thu email trong mẫu đăng ký. |
| SMTP và hộp thư thử | Không cần triển khai hoặc vận hành. |
| Quên mật khẩu qua email | Chưa làm. Không hiện nút hứa gửi thư đặt lại mật khẩu. |
| Đổi mật khẩu bằng mật khẩu hiện tại | Có trong phần tài khoản cơ bản. |
| Lịch sử theo tài khoản, kiểm quyền A/B | Giữ, vì đây là giá trị chính của đăng nhập. |
| Khóa SSI mã hóa, kết nối dùng lại, OTP SSI | Giữ theo yêu cầu ban đầu. OTP SSI là bước riêng, không phải bước đăng ký Astro Fi. |
| Bắt đăng nhập để hỏi dữ liệu công khai | Không áp dụng. |

Giới hạn cần hiểu: khi quên hẳn mật khẩu, phiên bản này **chưa có tự khôi phục tài khoản**. Cơ chế khôi phục sẽ là hạng mục riêng, không đưa một cách đặt lại thiếu kiểm chứng vào bản đầu. Tên đăng nhập cũng không chứng minh danh tính ngoài đời; quyền đọc SSI vẫn qua kết nối và xác thực của SSI.

## 4. Cách thực hiện bên trong hệ thống

### Tài khoản

- Tận dụng `users.id` làm ID cố định. Tên đăng nhập là trường riêng, chuẩn hóa và kiểm trùng tại cơ sở dữ liệu; không tạo email giả để thay tên đăng nhập.
- Đề xuất tên đăng nhập 3–40 ký tự, dùng chữ không dấu, số, dấu chấm, gạch dưới hoặc gạch ngang; không phân biệt hoa/thường. Mật khẩu tối thiểu 12 ký tự, chấp nhận khoảng trắng, không ép công thức hoa/thường/ký hiệu. Trường nhập lại mật khẩu chỉ dùng kiểm khớp.
- Backend lưu bản băm mật khẩu bằng thư viện hiện có, cấp phiên bằng cookie `HttpOnly`, dùng `Secure` khi triển khai HTTPS và giới hạn lượt đăng nhập sai. Không lưu mật khẩu trong trình duyệt hoặc log.
- Đăng ký tạo tài khoản và phiên đăng nhập trong cùng giao dịch. Chỉ trả thành công khi đã lưu đủ tài khoản và phiên, đồng thời cấp cookie theo chính sách đăng nhập. Frontend nhận trạng thái đã đăng nhập từ phản hồi đăng ký, cập nhật chủ lịch sử/cache và chuyển về đường nội bộ hợp lệ. Tên trùng hoặc đăng ký thất bại không được cấp phiên cho tài khoản đã tồn tại.
- Đổi mật khẩu kiểm mật khẩu hiện tại. Đăng xuất và thu hồi phiên có hiệu lực cả khi gọi API trực tiếp. Đây là phần bên trong của đăng nhập, người dùng không phải cài thêm công cụ.

### Lịch sử và quyền truy cập

- Hội thoại tạo sau khi đăng nhập gắn với ID tài khoản do backend xác định. Áp dụng cùng quyền cho danh sách, nội dung, xóa, hỏi tiếp, truy vết, bằng chứng và nguồn PDF.
- Đăng xuất hoặc đổi người dùng phải dọn dữ liệu riêng đang hiển thị và chặn kết quả của yêu cầu cũ xuất hiện trong phiên mới.
- Lịch sử khách và Telegram cũ giữ chủ sở hữu hiện có. Không tự nhập lịch sử khách hoặc dữ liệu `demo-user` vào tài khoản mới. Đợt này chưa liên kết tài khoản web với tài khoản Telegram.

### SSI

- Dùng lại kho mã hóa, luồng OTP, kiểm quyền tiểu khoản và bộ tính Danh mục. Lưu bền vững theo ID tài khoản Astro Fi.
- Backend không trả API Secret hoặc token SSI về giao diện và không ghi vào log. OTP chỉ dùng cho lượt xác thực SSI.
- Chế độ nhiều tài khoản không tự cấp khóa Trading dùng chung từ `.env` cho người mới. FCData công khai vẫn dùng cấu hình hệ thống.
- Kiểm chủ sở hữu khi đọc tiểu khoản, bản chụp và phân tích. Đăng xuất giữ khóa; ngắt SSI mới thu hồi kết nối trong Astro Fi.

[Mô hình dữ liệu](../../backend/app/db/models.py) · [Lịch sử chat](../../backend/app/api/v1/conversations.py) · [Kho khóa SSI](../../backend/app/contexts/identity/application/credential_vault.py)

## 5. Thứ tự triển khai

| Bước | Làm gì | Điều kiện chuyển bước |
| --- | --- | --- |
| **1. Tài khoản cơ bản** | Dùng tên đăng nhập/mật khẩu; đăng ký đồng thời tạo phiên và vào ứng dụng. Làm đăng nhập cho lần quay lại, đăng xuất, đổi mật khẩu và lời mời đăng nhập ở Danh mục. | Đăng ký thành công tự đăng nhập, không nhập lại mật khẩu. Quay về đúng trang nội bộ; tên trùng/thất bại không cấp phiên. Khách vẫn dùng trang công khai. Không phát sinh yêu cầu SMTP. |
| **2. Lịch sử theo tài khoản** | Gắn hội thoại mới với tài khoản và giữ quyền mở nguồn, xử lý đổi phiên. | A mở cùng chat và ô PDF ở hai trình duyệt. B/khách không mở được dữ liệu A. Hỏi tiếp và tải lại trang vẫn đúng. |
| **3. SSI theo tài khoản** | Lưu khóa riêng, khôi phục phiên còn hiệu lực, xác thực lại khi cần, đổi khóa và ngắt kết nối. | A đăng nhập lại vẫn có kết nối. B không dùng được kết nối A. Đăng xuất và ngắt SSI có đúng hai tác dụng đã mô tả. |
| **4. Kiểm bản tích hợp** | Kiểm migration trên bản sao dữ liệu, thử khách và tài khoản; kiểm cùng bản Thị trường đã thống nhất với bạn cùng nhóm. | Các ca dưới đây đạt trên đúng commit ứng viên. Ghi riêng lỗi có sẵn và lỗi phát sinh. |

Mã trên nhánh riêng đã chuyển sang tên đăng nhập/mật khẩu, không còn luồng email trong chức năng tài khoản. Chỉ đưa lên bản dùng hằng ngày sau khi kiểm đúng ứng viên và cấu hình. Kết quả kiểm phương án email trước đây không thay thế nghiệm thu phương án này.

## 6. Ca kiểm bắt buộc trước khi gộp

1. Khách hỏi BCTC và hỏi tiếp đổi kỳ, mở danh sách báo cáo và đúng ô PDF; hỏi tin có nguồn, tra giá và mở biểu đồ. Không bị ép đăng nhập.
2. Tạo tài khoản mới: đã có cookie phiên hợp lệ, trạng thái tài khoản hiện ngay và chuyển đúng trang nội bộ, không ghé mẫu đăng nhập. Thử đường quay lại bên ngoài để xác nhận bị loại; tên trùng, hai mật khẩu không khớp và đăng ký thất bại không được cấp phiên. Đăng xuất rồi kiểm đăng nhập thông thường với mật khẩu đúng/sai.
3. A đăng nhập hai trình duyệt, thấy cùng lịch sử và mở được nguồn. B/khách gọi trực tiếp tài nguyên của A bị từ chối.
4. A đang chờ câu trả lời thì đăng xuất rồi B đăng nhập: kết quả cũ không xuất hiện trong phiên B. Sau đăng xuất vẫn chat như khách.
5. Đổi mật khẩu yêu cầu mật khẩu hiện tại đúng. Mật khẩu và phiên cũ hết hiệu lực; đăng nhập lại vẫn thấy lịch sử và kết nối SSI.
6. A lưu khóa SSI, đăng xuất rồi đăng nhập lại: không phải nhập lại khóa hợp lệ. Kiểm riêng phiên SSI còn hạn và phiên cần OTP mới.
7. B không xem hoặc dùng được khóa, phiên, tiểu khoản hay bản chụp của A. Thử OTP sai/hết hạn, khóa bị thu hồi, đổi khóa và ngắt kết nối.
8. Chủ tài khoản SSI thực hiện thêm một lượt Cash thật, đối chiếu số lượng, giá vốn, đơn vị và ngày giá. Phân biệt ca giả lập với ca thật.
9. Migration bổ sung giữ hội thoại khách, Telegram và nguồn PDF cũ. Có bản sao trước khi áp dụng vào kho đang phục vụ; không tự chuyển dữ liệu demo sang người mới.
10. Chạy kiểm thử backend, frontend, build và hồi quy Telegram. Kiểm lại sau khi kết hợp với đúng bản Thị trường của bạn cùng nhóm, chỉ kết luận phạm vi có bằng chứng.

## 7. Nhánh và bàn giao

- Làm trên `feature/dang-nhap-lich-su-chat-ssi`, từ nền 5173 đã ghi nhận. Ghi SHA và phạm vi thay đổi khi chốt ứng viên; không coi tên nhánh là đủ để xác định bản đã kiểm.
- Chia commit theo tài khoản, lịch sử và SSI. Đối chiếu đúng nền tích hợp trước khi mở PR, tránh kéo nhầm các thay đổi chưa gộp khác vào `main`.
- Ghi commit và cấu hình đã kiểm. Chỉ cập nhật bản dùng hằng ngày ở 5173 sau khi ứng viên đạt; không bắt người dùng chọn giữa hai phiên bản web.
- Dùng [runbook tài khoản](../runbooks/astrofi-accounts.md) để cấu hình, sao lưu, diễn tập migration và chuyển bản. Không coi script quay lui BCTC là quay lui phần tài khoản.

## 8. Trạng thái triển khai đang kiểm — 18/11/2026

Đã có mã đăng ký, đăng nhập, đăng xuất và đổi mật khẩu bằng tên đăng nhập; quyền lịch sử chat và kết nối SSI dùng ID tài khoản. Các kiểm thử đã chuyển theo phương án không email.

Bằng chứng cục bộ trong `.runtime/auth-acceptance/` ghi nhận:

- `ui/report.json`: 15 ca giao diện với backend/PostgreSQL thật đạt theo luồng cũ đăng ký rồi chuyển đến đăng nhập, gồm tên trùng, đổi mật khẩu, thu hồi phiên ở trình duyệt khác và khách vẫn vào các trang công khai. Đây là bằng chứng lịch sử; chưa chứng minh yêu cầu mới tự đăng nhập sau đăng ký.
- `migration-proof.json`: diễn tập từ `0016` lên `0018` trên bản sao PostgreSQL giữ nguyên dữ liệu đã chốt, gồm 689 hội thoại và 953 lượt; chủ khách/Telegram cũ vẫn chưa gắn tài khoản.
- `financial/browser-proof.json`: tài khoản hỏi được FPT cuối kỳ và đầu năm, trình duyệt thứ hai mở lại đúng PDF; khách và B bị từ chối ở các URL riêng. Lượt đầu có lỗi dịch vụ AI hoặc phần diễn đạt; lượt kiểm lại khách trên 5173 đã trả đúng số và mở đúng ô. Giữ các lượt trượt trong biên bản.
- `ssi-live-http.json`: kiểm lưu khóa, đăng nhập lại, khôi phục phiên, quyền A/B, đổi khóa và ngắt kết nối qua HTTP thật trên PostgreSQL riêng. Token SSI được tạo giả lập trong bước có ghi rõ; không có yêu cầu tới nhà cung cấp SSI thật.

Các tệp `.runtime` là bằng chứng máy phát triển, không được commit và không thay cho biên bản nghiệm thu của commit cuối. Đã chuyển bản dùng hằng ngày sang 5173 và kiểm lại giao diện tài khoản, lịch sử, ô PDF, giá, tin và biểu đồ. Còn chờ lượt Cash thật với chủ tài khoản và bản Thị trường của bạn cùng nhóm (người dùng xác nhận đang làm dở, yêu cầu đợi). Chưa push hoặc merge. Xem [biên bản nghiệm thu và giới hạn](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/astrofi-accounts-20261118.md).

Yêu cầu tự đăng nhập sau đăng ký được bổ sung ngày 18/11/2026 và triển khai tại `2266d3d`. Bộ kiểm mới `auto-login/report.json` có 15 ca Chrome đạt với backend/PostgreSQL thật; `auto-login/direct-chat.json` có 5 ca bổ sung đạt. Các ca này xác nhận đăng ký cấp cookie, vào đúng trang nội bộ, giữ phiên khi tải lại và chủ lịch sử thuộc tài khoản mới. Backend có 119 ca liên quan đạt và frontend có 184 ca đạt, kiểm kiểu/build thành công. Bằng chứng mới được ghi riêng với 15 ca cũ; lịch sử khách vẫn không tự nhập vào tài khoản mới. Bộ backend đầy đủ trên Git archive sạch của `2266d3d` đạt 3.102 ca, bỏ qua 15; xem log và phạm vi trong biên bản nghiệm thu.

Ngày 18/11/2026, người dùng báo chưa kết nối được SSI thật và chọn chốt đợt triển khai ở phạm vi hiện có. Dừng lượt nghiệm thu SSI thật trong đợt này, không coi là đã đạt. Giữ yêu cầu kiểm SSI thật và bản Thị trường khi mở lại nghiệm thu trước khi gộp/phát hành. Xem phần chốt đợt trong biên bản; chưa push hoặc merge.
