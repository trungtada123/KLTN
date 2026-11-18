# Nghiệm thu tài khoản Astro Fi — 18/11/2026

## Phiên bản và phạm vi

Nhánh `feature/dang-nhap-lich-su-chat-ssi`, từ nền `2a3bb44` của bản tích hợp 5173. Các commit chức năng:

- `6cf22ed`: đăng ký, đăng nhập, đăng xuất và đổi mật khẩu bằng tên tài khoản; không email/SMTP.
- `4b5e696`: lịch sử theo tài khoản, quyền nguồn/trace/PDF và đổi phiên khi đang xử lý.
- `5466bf5`: khóa và phiên SSI riêng theo tài khoản; migration và runbook.
- `59331e1`: hiện kết nối SSI đã lưu, chỉ mở ô khóa khi người dùng chọn đổi khóa.
- `2266d3d`: đăng ký thành công tự đăng nhập bằng phiên tạo cùng giao dịch, vào thẳng trang nội bộ đã chọn.

Backend của `59331e1` giống `5466bf5`; commit sau chỉ sửa giao diện kết nối và ca kiểm liên quan. Bản dùng hằng ngày chạy từ `D:/experiments/KLTN-astrofi-auth` tại **http://127.0.0.1:5173/chat**, API 8000. Các web thử 18901/18902 đã được dừng. Chưa push hoặc merge vào `main`.

## Kết quả có bằng chứng

| Hạng mục | Kết quả | Bằng chứng cục bộ |
| --- | --- | --- |
| Backend đầy đủ | **3.099 đạt, 15 bỏ qua**, chạy từ Git archive sạch của `5466bf5`, không mang `.env` máy demo vào bộ kiểm. | `.runtime/auth-acceptance/backend-5466bf5.log`, `backend-final-status.json` |
| Frontend | **180 đạt**, kiểm TypeScript và build production thành công. | Bộ kiểm trong `frontend/tests/unit`; lệnh `npm run lint`, `npm test -- --reporter=dot`, `npm run build` trên source `59331e1`. |
| Tài khoản trên 5173 | **15/15 ca Chrome với backend/PostgreSQL thật đạt**: đăng ký, tên trùng, mật khẩu sai, xác nhận mật khẩu, đăng nhập, đổi mật khẩu, thu hồi phiên ở trình duyệt thứ hai, đăng xuất và bản nháp khách. | `.runtime/auth-acceptance/daily-ui/report.json` |
| Lịch sử và nguồn | Tài khoản hỏi được số FPT cuối kỳ và đầu năm. Trình duyệt thứ hai mở lại chat, trace và PDF trang 8 đúng ô. B/khách bị từ chối đọc/tiếp tục tài nguyên của A. Đăng xuất một thiết bị không xóa phiên thiết bị khác. | `.runtime/auth-acceptance/daily-financial/browser-proof.json` |
| Khách BCTC | Chọn báo cáo, hỏi cuối kỳ, hỏi tiếp đầu năm, mở hai ô khác nhau trang 8, tải lại trang và mở nguồn đạt trong lượt kiểm lại. PDF khớp SHA-256 catalog. | `.runtime/auth-acceptance/daily-guest-recheck/browser-proof.json` |
| Thị trường, Tin tức | Khách tra FPT ngày 17/11/2026 được 48.500 đồng; cổ tức HPG đủ ba mốc và mở nguồn chính thức HTTP 200. Biểu đồ 3 tháng và trang Backtest mở được. | `.runtime/auth-acceptance/public-smoke.json` |
| Lỗi kiểm phiên | **6/6 ca đạt**: khi `/auth/session` chậm/lỗi, không tải hoặc hiện lịch sử của cookie trong giao diện khách; thử lại khôi phục đúng tài khoản. Chỉ endpoint kiểm phiên được giả lập lỗi, còn tài khoản/kho dữ liệu thật. | `.runtime/auth-acceptance/review-authstatus-fixed.json` |
| SSI: lưu và dùng lại khóa | **4/4 luồng Chrome trên 5173 đạt**: lưu lần đầu; đăng xuất/đăng nhập lại không nhập khóa; đổi khóa không hiện bí mật đã lưu; ngắt SSI trở lại bước kết nối đầu tiên. Không gọi SSI thật. | `.runtime/auth-acceptance/daily-ssi-key-ui.json` |
| SSI: phiên và quyền | **36/36 kiểm tra HTTP đạt** trên PostgreSQL riêng: chủ A/B, đăng nhập lại, cùng tài khoản trên trình duyệt khác, đổi khóa, ngắt và thu hồi token. Phiên nhà cung cấp được tạo bằng token mẫu, có ghi rõ bước giả lập. | `.runtime/auth-acceptance/ssi-live-http.json` |
| Telegram | Menu, giá, tin đã lưu, ảnh PDF có khoanh ô và chặn câu hỏi SSI cá nhân đã chạy với API thật và đầu gửi Telegram giả lập. Bộ backend bao gồm hồi quy Telegram. | `.runtime/auth-acceptance/telegram-live-backend.json` |

Không coi mở trang Backtest là nghiệm thu thuật toán Backtest; không coi Telegram giả lập là thao tác trên điện thoại. Không coi token SSI mẫu là một lượt xác thực và đọc dữ liệu SSI thật.

## Dữ liệu và triển khai

Đã sao lưu PostgreSQL và lịch sử nguồn BCTC trước khi nâng kho dùng hằng ngày từ `0016_market_query_scopes` lên `0018_conversation_account_owner`. Kiểm trước/sau giữ nguyên **689 hội thoại, 953 lượt chat**, dữ liệu giá, tin, trace và các kết nối cũ; hội thoại cũ vẫn có `user_id=NULL`. Không chuyển dữ liệu demo sang tài khoản mới. Khóa mã hóa hiện có được giữ nguyên. Bằng chứng ở `.runtime/auth-acceptance/daily-migration-proof.json`.

Bản sao trước triển khai nằm trong thư mục riêng của máy vận hành `/var/tmp/astrofi-accounts-backup-20261118`, bao gồm DB và bản sao nhất quán nguồn SQLite. Không đưa cấu hình có bí mật hoặc bản sao dữ liệu riêng vào Git. Xem [runbook](../runbooks/astrofi-accounts.md) trước khi khôi phục hoặc chuyển source.

## Giới hạn và việc còn chờ

- Các lượt kiểm đầu có lỗi AI 503/hết thời gian hoặc diễn đạt bị giữ lại. Trên bản 5173 đã có lượt hỏi tiếp đầu năm hiện đúng số và nguồn khi chạy lại; các lượt trượt vẫn được giữ trong bằng chứng. Đăng nhập không xử lý các lỗi dịch vụ AI này.
- Hai lỗi phát hiện khi rà soát đã được sửa: phản hồi lỗi Danh mục thiếu chống cache/echo nội dung riêng, và giao diện lịch sử hiện trong lúc trạng thái tài khoản chưa xác định.
- Chưa có tự khôi phục khi quên mật khẩu. Đổi mật khẩu bằng mật khẩu hiện tại đã hoạt động.
- **SSI thật chưa kết nối thành công**: ngày 18/11/2026 người dùng báo chưa kết nối được và chọn chốt phần hiện tại. Chưa có thông báo lỗi cụ thể để xác định nguyên nhân. Không tiếp tục yêu cầu lượt OTP/Cash trong đợt này và không coi SSI thật đã nghiệm thu đạt. Khi mở lại phần này, cần đối chiếu số lượng, giá vốn, đơn vị, ngày giá và thử đăng xuất/đăng nhập lại; không đưa khóa hay OTP vào biên bản.
- **Chờ nhánh Thị trường của bạn cùng nhóm**: người dùng xác nhận phần đó chưa làm xong và yêu cầu đợi. Giữ nhánh hiện tại riêng; chỉ kiểm tích hợp và quyết định merge khi có đúng phiên bản được hai người thống nhất.

Phần mã và các ca đã nêu đã có bằng chứng. Nghiệm thu SSI thật và cổng kiểm bản tích hợp cuối vẫn mở; tài liệu này không tuyên bố toàn hệ thống đã nghiệm thu đầy đủ.


## Bổ sung: đăng ký tự đăng nhập — 18/11/2026

Theo yêu cầu mới, `POST /auth/register` lưu tài khoản và phiên trong cùng giao dịch, trả cookie cùng trạng thái đã đăng nhập. Frontend nhận trực tiếp trạng thái này, chuyển về trang nội bộ đã chọn (mặc định Chat), không gọi thêm `/auth/login` và không yêu cầu nhập lại mật khẩu.

- **3.102 kiểm thử backend đầy đủ đạt, 15 bỏ qua**, chạy từ Git archive sạch của đúng `2266d3d`, không kèm `.env` máy phát triển. Log và mã thoát ở `.runtime/auth-acceptance/backend-2266d3d.log` và `backend-2266d3d-status.json`.
- **119 kiểm thử backend liên quan đạt**, gồm đăng ký, đăng nhập, đổi mật khẩu, phân quyền chat/SSI, stream và migration. Bổ sung ca lỗi tạo phiên phải rollback cả tài khoản, tên trùng không thay phiên hiện tại và đăng ký mới đổi mã phiên cũ. Log: `.runtime/auth-acceptance/auto-login/backend-targeted.log`.
- **184 kiểm thử frontend đạt**, TypeScript và build production thành công. Bộ API bác phản hồi đăng ký không có phiên hợp lệ.
- **15/15 ca Chrome đạt trên 5173 với PostgreSQL thật**, thay ca điền sẵn màn hình đăng nhập bằng ca đăng ký một lần vào thẳng Danh mục, không phát sinh API đăng nhập lần hai. Bằng chứng mới: `.runtime/auth-acceptance/auto-login/report.json`.
- **5/5 ca Chrome bổ sung đạt**: đăng ký mặc định vào Chat, cookie nhận ngay quyền lịch sử, tải lại giữ đăng nhập, khách không mở được lịch sử vừa tạo và cookie có `HttpOnly`. Bằng chứng: `.runtime/auth-acceptance/auto-login/direct-chat.json`.

Các số 3.099 backend/180 frontend trong bảng ban đầu là mốc kiểm trước thay đổi tự đăng nhập. Bản `2266d3d` đã có kết quả đầy đủ mới: 3.102 backend và 184 frontend đạt; 15 ca backend được bỏ qua, không coi là đã chạy thành công. Backend đã được nạp lại trên 5173; không thay schema, kho SSI, BCTC hoặc bộ xử lý Thị trường cho thay đổi này. Các cổng nghiệm thu SSI thật và bản Thị trường của bạn cùng nhóm vẫn còn chờ.


## Chốt đợt triển khai theo phản hồi người dùng — 18/11/2026

Người dùng xác nhận chưa kết nối được SSI thật và chọn chốt phần đang có, không tiếp tục lượt nghiệm thu SSI trong đợt này. Hoàn tất bàn giao phần đã triển khai và kiểm: đăng ký tự đăng nhập, đăng nhập/đăng xuất/đổi mật khẩu, lịch sử và quyền nguồn theo tài khoản, lưu và dùng lại khóa SSI theo các ca kiểm đã ghi.

Việc chốt đợt này là chấp nhận bàn giao phạm vi hiện tại; không phải kết luận mọi kết nối SSI thật đã hoạt động. Lượt OTP/Cash thật chưa đạt, nguyên nhân chưa xác định. Kiểm tích hợp với phần Thị trường vẫn đợi bạn cùng nhóm hoàn thành theo yêu cầu trước đó. Hai mục này được giữ làm việc cần thực hiện khi mở lại nghiệm thu hoặc cân nhắc gộp/phát hành.

Không thay mã ứng dụng hoặc dữ liệu SSI theo phản hồi chốt này. Nhánh `feature/dang-nhap-lich-su-chat-ssi` được giữ riêng; chưa push hoặc merge vào `main`.
