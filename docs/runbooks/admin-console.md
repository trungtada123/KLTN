# Quản trị dữ liệu và dịch vụ

Admin là website độc lập ở `http://127.0.0.1:5174`, có API riêng ở 8001
(`app.admin_main:app`), mã nguồn `admin-frontend/`, build `admin-frontend/dist/`.
Website người dùng giữ 5173/API 8000 (`app.main:app`), mã nguồn/build `frontend/`.
Website người dùng không có menu, route hay bundle admin; `/admin` và API admin
trên website người dùng trả 404. API admin không chứa API cá nhân hoặc collector.
Hai frontend chỉ chia sẻ một số primitive UI, logo và style; không dùng chung AppShell/router.

Snapshot, nhật ký ETL, kho báo cáo tài chính và nguồn tin được theo dõi tại website admin.
Nguồn biểu đồ và lịch sử ghim snapshot là thông tin nghiên cứu công khai.

## Thiết lập lần đầu trên máy hiện tại

Sau khi `Setup.ps1` hoàn tất, chạy trong PowerShell tại gốc dự án:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Admin.ps1 -Local
```

Tên mặc định là `operator` (có thể đổi bằng `-Username`). Công cụ yêu cầu tự nhập
mật khẩu hai lần, tối thiểu 14 ký tự. Nên dùng một cụm mật khẩu dài, riêng cho
quản trị. Không dùng khóa SSI, mật khẩu tài khoản chứng khoán hoặc mật khẩu đã
chia sẻ. Mật khẩu không xuất hiện trong command line và không được in ra.
Công cụ từ chối đầu vào không tương tác hoặc khi không thể tắt echo; không pipe
mật khẩu vào lệnh và không ghi phiên nhập mật khẩu vào log.

Công cụ chỉ thay các biến `ADMIN_*` trong `.env`, lưu mật khẩu dưới dạng hash
scrypt có salt; giữ các cấu hình SSI/database hiện tại. Không có mật khẩu mặc định.
Không gửi `.env` hay hash cho người khác.

Áp dụng cấu hình và migration:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start-Admin.ps1
# Khi cần dừng riêng admin:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Stop-Admin.ps1
```

Sau khi Start-Admin hoàn tất, mở `http://127.0.0.1:5174`. Trang chưa cấu hình sẽ hiện hướng dẫn,
không cấp quyền tự động theo IP, header hoặc tên `admin`. Người vận hành tự đặt
mật khẩu; mã nguồn và phép thử không khởi tạo tài khoản thật với mật khẩu biết sẵn.

`Start.ps1`/`Stop.ps1` chỉ điều khiển website người dùng và collector như trước.
`Start-Admin.ps1`/`Stop-Admin.ps1` điều khiển riêng website/API admin, không dừng
website người dùng hay PostgreSQL. Nếu collector chưa chạy thì admin vẫn xem dữ
liệu đã lưu và trạng thái heartbeat, không tự thu thập mới. Setup cài dependency
cho cả hai frontend workspace.

Nếu đã cấu hình admin theo bản cũ ở 5173, chạy lại `Admin.ps1 -Local` để chuyển
Origin sang 5174 và tự đặt lại mật khẩu, rồi khởi động lại **riêng admin**. Lệnh
khởi động không âm thầm sửa Origin hoặc mật khẩu hiện có.

## Phạm vi chức năng

| Phần | Làm được | Giới hạn |
|---|---|---|
| Tổng quan | Xem coverage, heartbeat, độ trễ nhận → DB và giới hạn thu thập | Không đọc biến môi trường, URL DB hay khóa nguồn |
| Chất lượng & thử lại | Lọc checkpoint, chọn mã đang lỗi và xác nhận xếp lượt thử lại | Chỉ mã thuộc universe cổ phiếu hiện hành; tối đa 200 mã/yêu cầu; không ép tải lại mã tốt/no-data |
| ETL thị trường | Xem độ phủ, phiên đã công bố, chất lượng từng lượt nạp và lịch sử theo phiên bản | Dữ liệu đã công bố được đọc ở chế độ chỉ đọc |
| ETL tin tức | Xem trạng thái worker, lượt kế tiếp, kết quả lưu kho và xếp một lượt thu RSS | Lượt thu theo yêu cầu dùng cùng giới hạn nguồn như lượt định kỳ |
| ETL báo cáo tài chính | Xem lịch Prefect, chế độ xử lý, lượt kế tiếp và hàng chờ. Có thể yêu cầu quét, đổi giờ và bật hoặc tạm dừng lịch | Nút quét cập nhật hàng chờ PDF theo deployment Prefect đã cấu hình |
| Kho BCTC | Lọc và mở PDF, xem tình trạng kho đang phục vụ | Đọc cùng kho đã cấu hình cho Admin |
| Nguồn Tin tức | Xem số bài, độ mới và kết quả theo nguồn | Báo riêng RSS định kỳ và tìm tin theo yêu cầu |
| Tình trạng dịch vụ | Mốc snapshot lịch sử SSI, trạng thái realtime, bộ đọc BCTC và cấu hình/kết quả từng bước Gemini | Thời điểm đọc trang tách khỏi thời điểm thu được bằng chứng. Giao diện ghi **Chưa xác nhận** khi thiếu bằng chứng hiện hành |
| Nhật ký quản trị | Xem 50 sự kiện gần nhất: đăng nhập, đăng xuất, yêu cầu thử lại | Không ghi mật khẩu, cookie, CSRF, IP, khóa, nội dung hội thoại hay danh mục |

Yêu cầu thử lại chỉ đưa `next_retry_at` của checkpoint lỗi về thời điểm hiện tại.
Collector vẫn giữ giới hạn tốc độ và tự xử lý khi đến lượt; không hứa hoàn tất
ngay nếu collector đang dừng hoặc nguồn vẫn lỗi. Các mã không còn lỗi được bỏ qua.
Thay đổi checkpoint và bản ghi audit commit trong cùng transaction.

Nguồn trả chưa có lịch sử (`no_data`) không đồng nghĩa lỗi, nên không có nút
thử lại tùy tiện. Chỉnh tốc độ, retention, khóa và việc khởi động/dừng tiến trình
thuộc cấu hình máy chủ hiện có, không mở thành nút thực thi lệnh hoặc sửa file trên web.

### Nguồn của ba màn hình chỉ đọc

- **Windows/WSL.** `Start-Admin.ps1` lấy bộ BCTC được chọn trong launcher của cùng checkout khi khởi động. Sau khi chuyển bộ BCTC, khởi động lại riêng Admin để nạp đường dẫn được chọn. `ADMIN_FINANCIAL_RELEASE` có thể chỉ định `release.json` nếu quản trị viên chuẩn bị bộ đọc riêng. Admin hiển thị **Kho đã cài** khi chưa đối chiếu được với API chính đang phục vụ.
- **Docker.** Dùng `docker-compose.admin.yml` cùng bản lõi. Khi đã dùng thêm `docker-compose.financial.yml`, thêm `docker-compose.admin-financial.yml` để Admin đọc cùng bản phát hành BCTC qua bind mount chỉ đọc. Admin không cần môi trường Python R2, cache mô hình hoặc thông tin xác thực Gemini.
- **Biên bản.** `ADMIN_FINANCIAL_UPDATE_RECEIPT` nhận đường dẫn cố định tới `summary.json` từ một lượt ETL BCTC. `NEWS_WORKER_STATE_DIR` chỉ tới thư mục chứa `latest.json` của worker RSS sử dụng cùng cơ sở dữ liệu. Trong Docker, nếu worker RSS hoặc các biên bản chạy ngoài stack, gắn thư mục tương ứng vào `admin-api` ở chế độ chỉ đọc và đặt đường dẫn trong container. Thiếu biên bản, dữ liệu quá cũ hoặc kho không khớp được hiển thị theo bằng chứng còn lại.
- **Trạng thái API chính.** `OPERATIONS_STATUS_DIR` trỏ tới cùng thư mục ở API chính và Admin. Launcher WSL mặc định dùng `.runtime/operations-status` trong checkout. Compose dùng volume `admin_operations`, Admin gắn chỉ đọc. API chính xác nhận tiến trình đọc BCTC từ bộ đọc hiện có và ghi kết quả từng bước Gemini của các yêu cầu đang phục vụ. Mỗi bước Gemini có thể thuộc một lượt hỏi khác nhau. Mở trang Admin chỉ đọc các ghi nhận đã có. Khởi động API chính bằng launcher mới để bắt đầu có dữ liệu.
- **Tham chiếu bộ đọc BCTC công khai trên Admin thử.** Có thể đặt `ADMIN_FINANCIAL_OPERATIONS_STATUS_DIR` đến thư mục heartbeat của API công khai và gắn chỉ đọc. Dùng cùng `ADMIN_FINANCIAL_RELEASE` với bộ đọc được theo dõi. Một lượt quét nguồn trong Prefect không phải biên bản cập nhật kho.
- **SSI.** Mục lịch sử dùng cùng tiêu chí dữ liệu với `/ready`. Mục realtime cần heartbeat hiện hành và một thời điểm giao dịch hợp lệ để báo đang nhận dữ liệu. Snapshot lịch sử vẫn có thể truy vấn khi luồng realtime đang chờ.
- **Quan sát nguồn tin.** API chính và worker RSS ghi kết quả vào `news-source-observations.sqlite3` trong `OPERATIONS_STATUS_DIR`. Launcher RSS trên WSL mặc định dùng cùng `.runtime/operations-status`. Với worker chạy riêng, cấp quyền ghi vào thư mục dùng chung cho worker và quyền chỉ đọc cho Admin. Đọc cache giữ nguyên thời điểm quan sát. Sau một giờ, giao diện giữ lần ghi nhận cũ và báo trạng thái hiện tại là **Chưa xác nhận**.

### Điều khiển ETL

**BCTC.** Dùng Prefect của môi trường hiện hành với cấu hình kho và thư mục hàng chờ đã kiểm. Trong backend Admin đặt `ADMIN_FINANCIAL_PREFECT_API_URL` tới API Prefect nội bộ. Chọn deployment bằng UUID trong `ADMIN_FINANCIAL_PREFECT_DEPLOYMENT_ID` hoặc tên đầy đủ trong `ADMIN_FINANCIAL_PREFECT_DEPLOYMENT_NAME`. Đặt `ADMIN_FINANCIAL_ETL_STATE_DIR` tới thư mục `qa_root` của runner. Nếu Admin chạy riêng, gắn thư mục biên bản ở chế độ chỉ đọc. Runner ghi biên bản `latest.json` và giữ biên bản của từng lượt.

Đăng ký deployment bằng `python -m scripts.prefect_financial_recurring serve --config <config> --name <deployment> --schedule` để tạo lịch mặc định 20:00 giờ Việt Nam. Khi khởi động lại với cùng tên, runner dùng lịch đã lưu ở Prefect. Dùng đúng checkout, kho và thư mục hàng chờ của môi trường. Khi diễn tập, tắt các lệnh kích hoạt kho và khởi động API chính, rồi đặt `max_new_ocr=0`. Kiểm lại cấu hình thu thập, OCR và xuất bản trước khi bật lịch của môi trường công khai.

Admin hiển thị riêng giờ đã lưu, lượt theo lịch tiếp theo, trạng thái runner, lượt hoàn tất gần nhất và hàng chờ. **Tạm dừng lịch** áp dụng cho các lượt theo lịch chưa bắt đầu. **Quét nguồn ngay** gửi một lượt thu thập và cập nhật hàng chờ. Kết quả đổi lịch được đọc lại từ Prefect và thao tác được ghi vào nhật ký.

Khi trang CafeF ghi rõ doanh nghiệp, kỳ và phạm vi của đúng tệp BCTC, lượt quét dùng trực tiếp mô tả đó và Admin dẫn link **Theo công bố CafeF**. Tệp vẫn được kiểm tra tính toàn vẹn. Hồ sơ thiếu thông tin tiếp tục đối chiếu phần còn thiếu trong PDF. Việc đọc bảng số và thuyết minh để lập chỉ mục thuộc bước đưa báo cáo vào kho.

PDF scan có thể chứa chữ ký số dưới dạng văn bản, còn phần bìa và nội dung là ảnh. Trên máy chạy collector, cài Tesseract và dữ liệu ngôn ngữ `vie`/`eng`, rồi đặt `"ocr": "/usr/bin/tesseract"` và `"scan_local_identity_ocr": true` để lượt quét đọc các trang đầu tại máy. Lượt quét kiểm lại hồ sơ cũ từ đúng PDF đã lưu, với tối đa `max_identity_rechecks` hồ sơ mỗi lượt. Trong **Hồ sơ cần xử lý**, trạng thái **Chờ đưa vào kho** nghĩa là hồ sơ đã xác minh được thông tin và còn chờ các bước ETL tiếp theo. Lượt chỉ quét không dùng hạn mức API OCR, lập chỉ mục hay xuất bản.

Khi PDF trùng mã doanh nghiệp và SHA-256 với một tài liệu có kỳ và phạm vi đã xác minh trong kho đã duyệt của ETL, hồ sơ được ghi nhận là **Đã có trong kho**. Môi trường thử có thể cấu hình `reference_release` đến `release.json` của kho đang dùng để đối chiếu ở chế độ chỉ đọc. ETL đối chiếu SHA-256 của danh mục và chỉ mục trước khi dùng tham chiếu. Với PDF mới, khi đã có căn cứ về công ty và kỳ, ETL có thể đọc thêm một số trang thuyết minh bằng Tesseract để tìm phạm vi. Admin hiển thị thông tin và trang PDF cho từng trường khi có bằng chứng đã ghi.

Để mở PDF trong mục **Hồ sơ cần xử lý**, đặt `ADMIN_FINANCIAL_ETL_ARCHIVE` đến thư mục `archive` của cấu hình runner và cấp Admin quyền đọc. Với hồ sơ **Cần kiểm tra**, mở **Xem bằng chứng** rồi đối chiếu PDF với trang công bố để xác minh doanh nghiệp, kỳ và loại báo cáo. Sau khi có đủ bằng chứng, người vận hành ghi kết quả qua `python -m scripts.download_financial_disclosures --archive <archive> --apply-review <review.json>`. Tệp JSON chứa danh sách các bản ghi gồm `ticker`, `sha256`, `report_scope`, `report_frequency`, `fiscal_year`, `fiscal_quarter`, `period_end`, `evidence_urls` và `review_note`. Công cụ kiểm lại SHA-256 của PDF trước khi ghi kết quả. Lượt ETL kế tiếp đọc lại kết quả duyệt. Báo cáo cần qua các bước lập chỉ mục và xuất bản trước khi sử dụng trong chat.

Phạm vi mặc định `pilot` gồm PMS, FPT và PTX. Đặt `"profile": "pilot_extended"` trong cấu hình runner để quét thêm HPG, VCB, SSI, BID và ACB. Mỗi biên bản ghi danh sách mã, trạng thái quét và số hồ sơ mới. Giới hạn `max_documents` áp dụng cho PDF tải mới mỗi lượt.

**RSS.** Chạy migration `0023_news_worker_runtime` và khởi động worker định kỳ trên cùng PostgreSQL với Admin. Nút **Thu RSS ngay** xếp yêu cầu vào một ô chờ dùng chung. Worker định kỳ tiếp nhận yêu cầu và giữ khoảng cách tối thiểu giữa các lượt. Xem trạng thái nhận yêu cầu và kết quả lượt thu ở mục **ETL dữ liệu → ETL tin tức**.

**SSI.** Tổng quan hiển thị riêng giao dịch realtime gần nhất, phiên chốt dữ liệu lịch sử, thời điểm công bố snapshot và tình trạng đối chiếu danh sách mã. Dùng **Thử lại mã lỗi** trong mục Chất lượng để xếp lại mã gặp lỗi.

Khi demo, lọc **HPG** trong Kho BCTC và mở PDF, đối chiếu số bài của một nguồn đã lưu, rồi mở Tổng quan để xem mốc snapshot SSI cạnh trạng thái realtime. Ca Gemini gián đoạn được kiểm bằng biên bản có ghi bước và thời điểm.

## Đăng nhập và bảo vệ phiên

- Quyền admin dùng mật khẩu người vận hành và phiên riêng; `X-User-ID`, `X-Role`
  hoặc giá trị lưu trong trình duyệt không cấp quyền.
- Hash scrypt `N=32768, r=8, p=3`, salt 128 bit. Token phiên ngẫu nhiên 256 bit;
  database chỉ lưu SHA-256 của token xác thực.
- Cookie `HttpOnly`, `SameSite=Strict`, giới hạn đường dẫn `/api/v1/admin`;
  `Secure` bật mặc định. Không lưu token xác thực hay mật khẩu trong localStorage.
- Mỗi thao tác thay đổi phải qua kiểm tra Origin được khai báo và CSRF gắn với
  phiên hiện tại. Đăng nhập cũng kiểm tra Origin để chống login CSRF.
- Tối đa 8 giờ/phiên, tự hết hạn sau 30 phút không có thao tác thay đổi. Polling
  và đọc trang không gia hạn phiên. Đăng xuất xóa phiên ở máy chủ.
- Giới hạn đăng nhập dùng database: tối đa 20 lần/15 phút cho cổng quản trị,
  dùng chung các API worker; không tin `X-Forwarded-For` để bỏ giới hạn.
- JSON quản trị tối đa 8 KiB; lỗi validation không phản hồi lại nội dung đầu vào.
  Phản hồi admin có `Cache-Control: no-store`.

`ADMIN_SESSION_MINUTES` cho phép 15–720 phút; `ADMIN_IDLE_MINUTES` cho phép 5–60
phút. Đọc trạng thái của hệ thống quá thời hạn thì đăng nhập lại.

## Khi đưa lên HTTPS

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Admin.ps1 -Username operator -Origin https://ten-mien-cua-ban
```

Website admin có hostname riêng, ví dụ `admin.example.com`, website người dùng
ở `app.example.com`. Admin host phục vụ `admin-frontend/dist` và chỉ proxy
`/api/v1/admin/*` về 8001. Public host phục vụ `frontend/dist`, proxy API người
dùng về 8000, chặn `/admin` và `/api/v1/admin/*` (404). Không gộp hai build vào một SPA.

Frontend admin và API admin phải chung origin qua reverse proxy, giữ Host phù hợp.
Khai báo chính xác `ADMIN_ORIGINS`, `ADMIN_ALLOWED_HOSTS` và giữ
`ADMIN_COOKIE_SECURE=true`; không dùng wildcard hoặc tin header role từ client.
Bootstrap `-Origin` cập nhật hai biến admin theo hostname đã chọn, không đổi
CORS của website người dùng.
Chỉ dùng `-Local` với trình duyệt localhost/127.0.0.1 trên máy phát triển, không
đưa cấu hình HTTP đó ra Internet. `-Local` không phải quy tắc firewall.

Cookie không cách ly theo cổng: localhost khác cổng chỉ là cách chạy phát triển.
Môi trường thật dùng hostname riêng, cookie host-only và HTTPS. Hai API vẫn kiểm
phạm vi route, Origin và phiên; public API không nhận quyền admin dù trình duyệt
mang cookie admin. Xem [RFC 6265](https://datatracker.ietf.org/doc/html/rfc6265#section-8.5).

## Đổi mật khẩu, mất mật khẩu, vô hiệu hóa

Chạy lại `Admin.ps1` bằng quyền truy cập máy chủ và đặt mật khẩu mới. Khởi động
lại **mọi admin API worker** bằng Stop-Admin/Start-Admin; phiên hash cũ bị từ chối.
Không có đường reset mật khẩu công khai trên web.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Admin.ps1 -Disable
# Khởi động lại riêng admin API để áp dụng ADMIN_ENABLED=false.
```

Lỗi 401: đăng nhập lại. 403: kiểm Origin/HTTPS hoặc tải lại trang để lấy CSRF mới.
429: chờ cửa sổ giới hạn đăng nhập. 503 khi chưa thiết lập: chạy bootstrap và
Start-Admin để migrate, kiểm đúng `.env` của checkout. Không đưa mật khẩu/khóa vào ảnh lỗi.

## Ranh giới bảo mật hiện có

Admin chỉ quản lý dữ liệu thị trường chung; không có API quản lý người dùng,
đọc hội thoại, xem khóa SSI, xem danh mục/phiên Trading, chạy SQL hoặc đọc log/file tùy ý.
SQL dành cho chat vẫn dùng allowlist bảng thị trường, không thêm bảng phiên/audit admin.

Luồng người dùng của dự án hiện vẫn có mô hình identity demo bằng `X-User-ID`;
đây **không phải hệ thống đăng nhập người dùng đa tài khoản đáng tin cậy**. Phiên
admin mới không nâng header demo thành danh tính đã xác thực. Trước khi phục vụ
nhiều người dùng thật, cần một hạng mục riêng cho đăng nhập người dùng và phân
quyền sở hữu tài nguyên ở các API cá nhân; không xem việc có trang admin là đã
giải quyết toàn bộ bảo mật ứng dụng.

## Chạy lại kiểm chứng

```powershell
pnpm.cmd --dir frontend test
pnpm.cmd --dir frontend build
pnpm.cmd --dir admin-frontend test
pnpm.cmd --dir admin-frontend build
backend/.venv/Scripts/python.exe scripts/qa/run_offline.py --output artifacts/qa/admin-console/offline
backend/.venv/Scripts/python.exe scripts/qa/verify_admin_console.py
```

Phép thử browser tạo schema PostgreSQL riêng và bốn tiến trình QA sở hữu trên
8013/5176 (admin), 8014/5177 (public), dùng dữ liệu cổ phiếu mô phỏng, mật khẩu ngẫu nhiên truyền trong bộ nhớ;
xóa schema QA và dừng đúng tiến trình đó khi xong. Cần Chrome và Playwright theo
`scripts/qa/README.md`. Chưa hỗ trợ nhiều tài khoản quản trị/SSO/MFA trong phiên bản này.

Căn cứ thiết kế quyền tối thiểu và kiểm tra phía máy chủ:
[OWASP Authorization](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html),
[OWASP Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).
Các nguyên tắc này không thay thế kiểm thử xâm nhập độc lập hoặc hạng mục xác thực người dùng.
