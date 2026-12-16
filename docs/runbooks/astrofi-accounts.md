# Vận hành tài khoản Astro Fi, lịch sử chat và SSI

## Phạm vi

Tài khoản Astro Fi dùng **tên đăng nhập và mật khẩu**. Đăng ký thành công tự đăng nhập và vào ứng dụng ngay, không yêu cầu nhập lại mật khẩu, email, SMTP hoặc dịch vụ đăng nhập bên ngoài. Đường dẫn người dùng là `/register`, `/login` và `/account`. Trang tài khoản cho đổi mật khẩu bằng mật khẩu hiện tại; đợt này chưa có tự khôi phục khi quên hẳn mật khẩu.

Khách vẫn dùng Thị trường, Tin tức, BCTC và nguồn dẫn. Danh mục cá nhân yêu cầu đăng nhập. Lịch sử tạo sau khi đăng nhập thuộc tài khoản và mở lại được trên thiết bị khác. Lịch sử khách, Telegram và dữ liệu thử cũ giữ quyền sở hữu cũ; không tự chuyển vào tài khoản vừa tạo.

Tên đăng nhập có 3–40 ký tự ASCII gồm chữ, số, dấu chấm, gạch dưới hoặc gạch ngang. Backend bỏ khoảng trắng ở hai đầu và chuyển về chữ thường trước khi kiểm trùng. Mật khẩu có 12–128 ký tự, giữ nguyên khoảng trắng; không được đưa mật khẩu vào log, file nghiệm thu hoặc tham số dòng lệnh.

## Cấu hình trước khi bật

Dùng cấu hình riêng trong `.env` của bản triển khai. Không commit file này.

```dotenv
ACCOUNT_AUTH_ENABLED=true
ACCOUNT_SESSION_SECONDS=43200
CREDENTIAL_STORAGE_MODE=database
CREDENTIAL_ENCRYPTION_KEY=<khoa-ma-hoa-da-cap-rieng-cho-may-chu>
PORTFOLIO_PRIVATE_AUTH_ENABLED=true
SSI_TRADING_USE_SYSTEM_CREDENTIALS=false
SSI_CAPTURE_ENABLED=false
```

`CREDENTIAL_ENCRYPTION_KEY` là khóa mã hóa của kho SSI hiện có. Giữ khóa ổn định, sao lưu riêng an toàn cùng thông tin phiên bản khóa. Tự tạo khóa mới khi đã có dữ liệu mã hóa sẽ làm các kết nối cũ không giải mã được. Không thay khóa này như một bước khởi động hằng ngày.

`DATABASE_URL` phải trỏ tới PostgreSQL dự định dùng. `FRONTEND_ORIGIN`, `CORS_ORIGINS` và `ALLOWED_HOSTS` cần khớp địa chỉ phục vụ. Khi chạy cục bộ, dùng `APP_ENV=development` và một địa chỉ thống nhất như `http://127.0.0.1:5173`. Khi triển khai cho người dùng từ xa, dùng HTTPS và cấu hình môi trường triển khai tương ứng; cookie tài khoản có `HttpOnly`, `SameSite=lax`, và `Secure` khi chạy HTTPS hoặc ngoài môi trường local/test/development. Kiểm proxy chuyển đúng giao thức và cookie.

SSI thật cần thêm `SSI_LIVE_ENABLED=true` cùng mapping/quyền API hợp lệ như cấu hình SSI hiện có. Cờ tài khoản không tự cấp quyền SSI hoặc tự làm mới quyền của nhà cung cấp. FCData vẫn dùng kết nối hệ thống cho dữ liệu công khai. Trading sử dụng khóa riêng của người đang đăng nhập, kể cả nếu file cấu hình cũ còn chứa cặp khóa demo.

Backend lưu phiên đăng nhập và giới hạn xác thực trong PostgreSQL. Không cần cấu hình `IDENTITY_SESSION_SECRET` hay registry trình duyệt để cấp **phiên tài khoản mới**; những trường này thuộc chế độ phiên trình duyệt cũ khi tắt tài khoản. Giữ cấu hình cũ nếu vẫn cần quay lại chế độ đó.

## Chuẩn bị migration và sao lưu

1. Chốt nhánh/commit ứng viên, dừng ghi trong khoảng sao lưu và chuyển phiên bản. Ghi đầu schema hiện tại, cấu hình dữ liệu công khai và vị trí kho bằng chứng BCTC. Không chạy migration lên database chưa xác nhận.
2. Sao lưu PostgreSQL đầy đủ, kiểm bản sao khôi phục được trên database riêng. Có thể dùng dịch vụ PostgreSQL đã cấu hình trong `.pg_service.conf` và `.pgpass`; không đặt mật khẩu trong lệnh. Ví dụ, `astrofi` dưới đây là tên dịch vụ của máy vận hành:

   ```bash
   pg_dump --dbname=service=astrofi --format=custom --file=/secure-backup/astrofi-before-accounts.dump
   pg_restore --dbname=service=astrofi_rehearsal --no-owner --no-privileges /secure-backup/astrofi-before-accounts.dump
   ```

   Đích `astrofi_rehearsal` phải là database riêng đã chuẩn bị để thử. Không khôi phục đè lên kho đang phục vụ trong bước diễn tập. Nếu máy dùng cách cấp thông tin PostgreSQL khác, áp dụng quy trình sao lưu tương đương và giữ bí mật trong cấu hình được bảo vệ.
3. Sao lưu riêng khóa mã hóa SSI và dữ liệu nguồn BCTC của runtime. Tệp `report-sources.sqlite3` cần sao lưu nhất quán bằng SQLite backup API hoặc khi dịch vụ đã dừng. Giữ các catalog/PDF đang phục vụ để nguồn trong lịch sử vẫn mở được.
4. Trong WSL, mở thư mục `backend` của đúng bản clone, cài dependencies đã khóa rồi nâng schema bằng cùng cấu hình với backend:

   ```bash
   uv sync --locked --python 3.12 --extra news --extra dev
   .venv/bin/python -c 'from app.core.config import Settings; from alembic import command; from alembic.config import Config; cfg = Config("alembic.ini"); cfg.set_main_option("sqlalchemy.url", Settings().database_url.replace("%", "%%")); command.upgrade(cfg, "head")'
   ```

5. Đối chiếu head của checkout. Phần tài khoản bổ sung `0017_account_auth` và `0018_conversation_account_owner` sau `0016_market_query_scopes`: thêm tên đăng nhập, băm mật khẩu, phiên, giới hạn xác thực và `conversations.user_id`. Hội thoại khách/Telegram cũ có `user_id=NULL` và giữ khóa quyền cũ. Không tự nhận lịch sử `demo-user` cho một tài khoản đăng ký mới.

Bản diễn tập và chuyển kho ngày 18/11/2026 đã giữ nguyên 689 hội thoại và 953 lượt trong lần nâng `0016` lên `0018`; đó là bằng chứng migration trên bản sao, không phải tuyên bố kho đang phục vụ đã được nâng cấp. Với mọi lần triển khai tiếp theo, kiểm lại số lượng và khả năng mở nguồn trên bản sao của chính kho đó.

## Khởi động một bản dùng hằng ngày

Dùng launcher BCTC đã chuẩn bị của chính checkout để giữ backend, worker và catalog cùng phiên bản. Hướng dẫn dependencies, WSL, Node và `scripts/financial-r2/local/machine.json` ở [runbook R2](../../scripts/financial-r2/README.md).

Từ thư mục gốc trên Windows:

```powershell
& .\scripts\financial-r2\Start.ps1
```

Địa chỉ ứng dụng là `http://127.0.0.1:5173/chat`; backend cổng 8000 là dịch vụ phía sau, không phải phiên bản thứ hai để người dùng chọn. Launcher kiểm schema so với đầu Alembic của checkout. Nếu báo lệch schema, kiểm `DATABASE_URL` và migration; không bỏ qua kiểm tra để bật ứng dụng.

Để nạp mã/cấu hình mới, dừng đúng bản do launcher quản lý trước:

```powershell
& .\scripts\financial-r2\Stop.ps1
& .\scripts\financial-r2\Start.ps1
```

Không đóng tiến trình khác chỉ vì trùng cổng. Nếu cổng bị chiếm, xác định checkout và launcher đang sở hữu nó trước khi dừng. Launcher R2 không tự bật Telegram, tunnel hay ETL định kỳ; kiểm từng dịch vụ riêng nếu nằm trong phạm vi nghiệm thu.

## Hành vi cần thấy trên web

| Thao tác | Kết quả |
| --- | --- |
| Đăng ký | Kiểm hai mật khẩu khớp, backend lưu tài khoản và phiên trong cùng giao dịch, cấp cookie rồi trả trạng thái đã đăng nhập. Giao diện vào đường nội bộ hợp lệ đã yêu cầu, mặc định `/chat`; không chuyển qua mẫu đăng nhập. Tên trùng hoặc lỗi không cấp phiên cho tài khoản đã có. |
| Đăng nhập | Backend xác minh mật khẩu và cấp cookie ngẫu nhiên. Không dùng `X-User-ID` để chọn chủ dữ liệu riêng. |
| Đăng xuất | Thu hồi cookie hiện tại ở backend, dọn chat/danh mục riêng trên giao diện. Các thiết bị khác vẫn giữ phiên của chúng nếu chưa hết hạn. |
| Đổi mật khẩu | Yêu cầu mật khẩu hiện tại. Đổi thành công thu hồi mọi phiên Astro Fi, yêu cầu đăng nhập lại; chat và khóa SSI vẫn thuộc cùng tài khoản. |
| Mở lịch sử ở máy khác | Đăng nhập cùng tài khoản để thấy hội thoại mới đã lưu, hỏi tiếp và mở đúng nguồn BCTC. |
| Khách hoặc B mở URL riêng của A | Bị từ chối; không được trả nội dung chat, truy vết hoặc ảnh/PDF riêng của A. |

Nếu đổi tài khoản giữa lúc đang phát câu trả lời, giao diện hủy luồng cũ và dọn cache. Backend kiểm lại phiên trước khi trả dữ liệu riêng, kể cả kết quả xử lý dài và ảnh/PDF. Một yêu cầu dịch vụ AI thất bại vẫn có thể xuất hiện trong lịch sử như lượt chưa hoàn tất; điều này không đồng nghĩa mất quyền hội thoại.

Sau đăng ký, lịch sử tài khoản mới bắt đầu với các cuộc trò chuyện của tài khoản đó; lịch sử khách vẫn ở phạm vi khách và không tự nhập. Kiểm cả trường hợp đăng ký từ lời mời ở Danh mục: sau thành công đã đăng nhập và quay lại Danh mục, trong khi đường `next` trỏ ra ngoài ứng dụng phải bị loại. Các lần quay lại hoặc sau đăng xuất vẫn dùng mẫu đăng nhập thông thường.

## SSI: đăng nhập lại và ngắt kết nối

1. Người dùng đăng nhập Astro Fi rồi vào **Kết nối SSI**. Lần đầu nhập cặp khóa Trading của mình. Backend lưu mã hóa và chỉ trả trạng thái kết nối; không trả API Secret hoặc token nhà cung cấp.
2. Bắt đầu xác thực SSI và làm theo yêu cầu OTP của SSI. Không lưu OTP làm mật khẩu Astro Fi. Không thử OTP của chủ tài khoản khi chưa có họ tham gia.
3. Khi quay lại, backend tìm phiên `authenticated` còn hiệu lực thuộc đúng tài khoản. Không tạo yêu cầu OTP chỉ vì tải lại trang. Phiên chờ OTP, khóa, giả lập, bị thu hồi hoặc hết hạn không được coi là phiên SSI thật đã khôi phục.
4. Khi phiên hết hiệu lực, dùng khóa đã lưu để bắt đầu xác thực lại. Khóa không còn hợp lệ thì cập nhật khóa. Đổi khóa thu hồi các phiên SSI gắn với khóa cũ.
5. **Đăng xuất Astro Fi** giữ khóa SSI. **Ngắt kết nối SSI** thu hồi khóa và các token SSI đã lưu trong Astro Fi; đăng nhập lại không làm sống lại các token đó.

Ca dùng token SSI giả lập trong kho SQL chỉ chứng minh lưu trữ, khôi phục và phân quyền của Astro Fi. Trước nghiệm thu SSI thật, chủ tài khoản cần kết nối qua nhà cung cấp, chọn Cash và đối chiếu số lượng, giá vốn, đơn vị, ngày giá theo [runbook Danh mục](portfolio-analysis.md).

## Kiểm nhanh và chẩn đoán

- `GET /api/v1/auth/session` trả `{enabled,user}`; khách có `user:null`. Không cần đăng nhập để đọc trạng thái này.
- `POST /api/v1/auth/register` thành công trả 201 kèm trạng thái tài khoản, tên chuẩn hóa, thông báo và cookie phiên. `GET /api/v1/auth/session` ngay sau đó phải nhận đúng người dùng mà không gọi thêm `/login`. Tên đã dùng trả 409; dữ liệu không hợp lệ trả 422 mà không lặp lại mật khẩu hoặc cấp phiên.
- `POST /api/v1/auth/login` sai tên/mật khẩu trả 401; vượt lượt trả 429 kèm `Retry-After`. Bộ giới hạn hiện dùng cửa sổ 15 phút và lưu trong PostgreSQL, không bỏ qua bằng cách mở tab mới.
- `GET /api/v1/connections/ssi/trading/session` trả metadata phiên hợp lệ, 401 khi chưa đăng nhập, 404 khi chưa có phiên dùng được, 503 khi kho Trading riêng chưa cấu hình bền vững.
- Nếu đăng nhập thành công nhưng yêu cầu sau vẫn là khách, kiểm cookie, hostname đang mở, HTTPS/proxy và frontend đang trỏ đúng backend; tránh dùng xen kẽ `localhost` với `127.0.0.1`.
- Nếu đăng ký/API tài khoản trả 503, kiểm PostgreSQL và migration trên đúng checkout. Nếu SSI trả 503, kiểm chế độ vault `database`, khóa mã hóa và kết nối DB; không chuyển sang `memory` để coi như đã lưu lâu dài.
- Không nhập khóa vào báo cáo lỗi. Chỉ lưu status, trace ID, thời điểm, commit, loại tài khoản và kết quả đã che thông tin riêng.

## Quay lui

Giữ commit cũ, bản sao DB và cấu hình trước khi chuyển. Nếu cần quay lui source, dừng đúng ứng dụng, khôi phục cấu hình tương ứng và chạy bản đã xác định; kiểm schema mà launcher yêu cầu trước khi mở lại. Không dùng `Rollback.ps1` của R2 để coi như đã quay lui tài khoản: script đó chỉ đổi chế độ BCTC của cùng source.

Không chạy `alembic downgrade 0016_market_query_scopes` lên kho đã có tài khoản hoặc hội thoại riêng mới. Downgrade gỡ quan hệ chủ tài khoản và bảng đăng nhập, làm mất dữ liệu phân quyền. Phương án an toàn là giữ schema, hoặc khôi phục **bản sao trước triển khai vào database riêng**, kiểm cùng source cũ rồi mới quyết định chuyển dịch vụ. Bản sao trước triển khai không chứa phát sinh sau đó; cần giữ snapshot hiện tại để bảo toàn và xử lý các phát sinh này.

Tắt `ACCOUNT_AUTH_ENABLED` không phải cách chuyển chat tài khoản thành chat khách. Dữ liệu tài khoản mới vẫn cần quyền sở hữu và nguồn phù hợp; không sửa `user_id` hay tạo khóa khách thay thế để mở chúng.

## Bằng chứng và giới hạn nghiệm thu

Các test mã nằm ở `test_account_auth.py`, `test_account_chat_ownership.py`, `test_account_ssi.py` và `tests/integration/test_account_migrations.py`; frontend có bộ kiểm API, điều hướng và chủ hội thoại. Chạy backend trên Linux/WSL theo môi trường CI, rồi frontend lint/test/build. Kiểm lại trên đúng commit dự kiến bàn giao, không dùng log của commit khác để kết luận.

Trong checkout phát triển, `.runtime/auth-acceptance/` giữ bằng chứng cục bộ đã che bí mật: migration PostgreSQL, 15 ca giao diện với backend thật, lịch sử/PDF và HTTP SSI. **15 ca giao diện cũ kiểm luồng đăng ký rồi chuyển đến đăng nhập** và chỉ là bằng chứng lịch sử. Bộ mới tại `auto-login/report.json` (15 ca) và `auto-login/direct-chat.json` (5 ca) đã kiểm tự đăng nhập bằng cookie cấp khi đăng ký, chuyển trang nội bộ, giữ phiên khi tải lại và quyền lịch sử. Bộ backend kiểm lỗi tạo phiên rollback tài khoản, tên trùng không đổi phiên và đổi mã phiên khi đăng ký mới. Thư mục này không đóng vào Git. Bằng chứng SSI HTTP ghi rõ token nhà cung cấp là giả lập và không có yêu cầu tới SSI thật. Các lượt BCTC có cả thành công và lỗi AI 503/hết thời gian; không chấm lỗi nhà cung cấp thành thành công của luồng nghiệp vụ.

Chỉ chốt nghiệm thu sau khi kiểm đủ [kế hoạch](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/planning/ke_hoach_dang_nhap_lich_su_chat_va_ssi.md), gồm lượt Cash thật với chủ tài khoản và hồi quy trên bản đã tích hợp thay đổi Thị trường thống nhất với bạn cùng nhóm. Chưa có bằng chứng hai mục đó thì giữ trạng thái chờ nghiệm thu, không merge chỉ vì kiểm thử tự động đã xanh.

[Biên bản bản dùng hằng ngày 18/11/2026](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/astrofi-accounts-20261118.md) ghi commit, phạm vi kiểm và hai cổng nghiệm thu còn chờ.
