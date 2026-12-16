# Kế hoạch hoàn thiện Astro Fi trên Telegram

Bản đầu tập trung vào hỏi đáp công khai, xem nguồn và theo dõi mã cổ phiếu. Bắt đầu từ Báo cáo tài chính, sau đó nối Tin tức, Thị trường, Biểu đồ và Theo dõi vào menu. Mỗi nút xuất hiện sau khi chức năng tương ứng chạy được từ ứng dụng Telegram trên điện thoại.

## 1. Mốc mã và môi trường thử

- Nhánh phát triển `feature/telegram-astro-fi` bắt đầu từ commit `405a24a` của `origin/main`. Thư mục làm việc là `D:/experiments/KLTN-telegram`.
- Ghi mốc commit và kết quả đối chiếu ban đầu trên web cho BCTC, Tin tức và Thị trường. Dùng các câu đã chấm được số, kỳ, nguồn và thời điểm dữ liệu để xác định lỗi phát sinh ở bot hay từ API dùng chung.
- Chạy bot thử bằng tiến trình riêng. Nếu chạy đồng thời với bot chính, dùng hai token và hai tệp SQLite khác nhau. Mỗi token có một tiến trình polling. Nếu chỉ có một token, dùng Telegram API giả lập để kiểm cục bộ hoặc chuyển worker tại một thời điểm. Cấu hình thử lưu ngoài Git.
- Trước khi thử trên điện thoại, kiểm `--check`, quyền ghi trạng thái bot và URL HTTPS mở được từ thiết bị. Lần kiểm gần nhất script Windows thiếu `pydantic`, còn kiểm cấu hình trong WSL đã qua. Xác minh lại khi chọn môi trường chạy thử. [Hướng dẫn chạy và kiểm bot](../runbooks/telegram-bot.md#khởi-động-và-restart)

## 2. Việc làm theo thứ tự

| Đợt | Phần triển khai | Điều kiện để qua đợt |
| --- | --- | --- |
| 1 | **Báo cáo tài chính.** Sửa việc bot chặn nhầm câu công khai có chữ “số dư”. Dùng API hỏi đáp chung cho câu tự nhiên và nút BCTC. Giữ doanh nghiệp, loại báo cáo, kỳ, số, đơn vị, trang và trích dẫn đã xác minh trong nội dung Telegram. | PMS hợp nhất quý III/2026 trả **21/10/1999** cho câu hỏi ngày đăng ký doanh nghiệp lần đầu và dẫn **trang 3**. Câu về số dư tiền của FPT vào đúng nhánh BCTC. Câu hỏi tiếp đổi kỳ giữ đúng doanh nghiệp và chỉ tiêu. Hai nguồn của một phép so sánh được giữ đầy đủ. |
| 2 | **Tin tức.** Dùng `/news` và kho đã lưu. Khi người dùng yêu cầu danh sách bài theo mã, dùng quan hệ bài viết và mã đã có trong kho. Giữ tên nguồn, thời gian đăng và link bài gốc. | Thử mã có tin, mã chưa có bài phù hợp và tình huống nguồn tìm mới gián đoạn. Bài chỉ nhắc thoáng qua doanh nghiệp cần được đánh giá theo cùng tiêu chí liên quan trên hai kênh. |
| 3 | **Thị trường và Biểu đồ.** Kiểm `/price`, `/history`, `/compare` trên dữ liệu nhóm Thị trường cung cấp. Thêm `/chart FPT` với nút mở trang `/asset/FPT` trên điện thoại. Thống nhất nguồn và thời điểm dữ liệu với người phụ trách Thị trường trước khi bật nút. | So giá và đơn vị ở cùng nguồn, cùng phiên. Biểu đồ mở đúng mã, hiện đủ nến và khối lượng cho kỳ đang xem. Giá lưu từ phiên trước được ghi thời điểm rõ. Mã sai, thiếu báo giá hoặc nguồn lỗi đều có phản hồi đúng tình huống. |
| 4 | **Theo dõi và điều hướng.** Kiểm lại việc thêm, xem và bỏ mã bằng `/watch`. Dùng nút hai cột dưới `/start` và `/menu`, đồng thời đăng ký danh sách lệnh ngắn hiện khi gõ `/`. Bổ sung nút **Quay lại** ở menu con. | Mỗi nút vào đúng tác vụ. Một tin nhắn gửi tiếp giữ đúng ngữ cảnh sau khi mở menu. Nút **Cuộc trò chuyện mới** bắt đầu hội thoại mới khi người dùng chọn. Hai chat có danh sách riêng và danh sách đã lưu vẫn còn sau khi khởi động lại worker. |

Bot hiện gửi lệnh qua [API hỏi đáp chung](../../backend/app/integrations/telegram/backend_client.py). Đặt thay đổi điều hướng và hiển thị kết quả ở lớp [Telegram](../../backend/app/integrations/telegram_bot.py). Nếu đối chiếu cho thấy lỗi nằm ở luồng dùng chung, sửa tại nơi phát sinh và kiểm hồi quy trên cả web lẫn bot. Với Tin tức, kho có [quan hệ bài viết với mã](../../backend/app/contexts/news/infrastructure/models.py). Với Biểu đồ, dùng [trang cổ phiếu hiện có](../../frontend/src/features/asset/AssetPage.tsx).

Một nút BCTC trên bot cần dẫn tới PDF công khai đã đối chiếu hoặc luồng truy cập web đã cấp quyền cho người dùng. Truy vết và PDF thuộc hội thoại hiện cần khóa của đúng hội thoại. Giữ khóa ở phía máy chủ. Nếu nguồn chưa có URL dùng được trên điện thoại, vẫn hiện tên tài liệu, trang và trích đoạn có căn cứ. Luồng demo mở nguồn cần dùng một báo cáo có đường dẫn đã kiểm thực tế. [Kiểm quyền truy vết](../../backend/app/api/v1/query.py#L1640) · [Kiểm quyền PDF](../../backend/app/api/v1/financial_reports.py)

## 3. Menu và phần làm sau

Menu bản đầu lấy bố cục hai cột của ảnh tham khảo. Danh sách khi gõ `/` dùng cùng tên và mô tả với menu. Nút tình trạng hoặc chỉ dẫn khi thiếu dữ liệu cần cho người dùng biết có thể làm gì tiếp.

```text
[ Hỏi AI            ] [ Báo cáo tài chính ]
[ Thị trường        ] [ Tin tức           ]
[ Theo dõi          ] [ Trợ giúp          ]
```

- **Thị trường** mở **Giá**, **Biểu đồ**, **So sánh**. Câu hỏi tự nhiên vẫn đi qua luồng hỏi đáp chung.
- **Biểu đồ trong chat** có thể bổ sung dưới dạng ảnh nến và khối lượng từ cùng chuỗi dữ liệu. Chọn Mini App khi cần thu phóng và đổi kỳ tương tác trong Telegram. Mỗi dạng cần kiểm nguồn, ngày phiên cuối và khoảng thời gian đang hiển thị. [Tài liệu gửi ảnh](https://core.telegram.org/bots/api#sendphoto) · [Tài liệu Mini Apps](https://core.telegram.org/bots/webapps)
- **Danh mục SSI** có thể có nút **Mở danh mục trên web** sau khi kiểm được đăng nhập từ điện thoại. Tính năng xem số dư và vị thế trong bot cần thống nhất cách liên kết tài khoản và kiểm quyền trước khi đưa vào phạm vi triển khai.
- **Thông báo theo dõi** là đợt sau. Dùng BCTC mới đã qua kiểm tra, cho phép đăng ký, tắt và tránh gửi trùng sau restart.

## 4. Nghiệm thu trước khi gộp

| Cần kiểm | Bằng chứng nghiệm thu |
| --- | --- |
| Chức năng cũ | Kiểm các lệnh hiện có, hỏi tự nhiên, hỏi tiếp, hủy, tạo cuộc trò chuyện mới, đọc lại watchlist sau restart. Kiểm tra một lượt web cho từng nhóm BCTC, Tin tức, Thị trường. |
| Độ nhất quán | Ghi câu hỏi, nguồn hoặc phiên dữ liệu, kết quả web, kết quả bot và tình trạng. BCTC so số, đơn vị, kỳ và trang. Tin tức so mã, bài, nguồn và thời gian đăng. Thị trường so giá, phiên, đơn vị và dữ liệu biểu đồ. |
| Nút và lỗi | Thử nút giao diện thật trên điện thoại, bấm lặp, mã không tồn tại, thiếu dữ liệu và link mở nguồn. Kiểm hai chat độc lập để xác nhận cách ly trạng thái và bằng chứng theo quyền. |
| Bản chuẩn bị gộp | Chạy bộ kiểm thử Telegram/SSE liên quan và bộ kiểm CI backend, frontend, cấu trúc repo. Kiểm lại phạm vi diff và chạy lại các ca điện thoại bị ảnh hưởng sau khi đồng bộ `main`. |

Mỗi đợt có thể dùng một commit riêng để dễ xem phần thay đổi và xác định nguyên nhân khi kiểm thử thất bại. Tách phần chỉnh menu thành commit sau các chức năng mà nó công bố. Lưu kết quả thực tế vào mô tả pull request, gồm ca đã qua và các mục còn để sau.

## 5. Gộp vào main và quay lui

1. Khi bản Telegram qua nghiệm thu, đẩy `feature/telegram-astro-fi` lên GitHub và mở pull request vào `main`. Kiểm `origin/main` đã thay đổi gì kể từ mốc ban đầu. Nếu có cập nhật, đồng bộ nhánh tính năng, giải quyết xung đột tại đó rồi chạy lại kiểm thử liên quan.
2. Gộp pull request sau khi xem diff, CI đạt và các mục hiển thị trên bot dùng được trên điện thoại. GitHub cập nhật `main` khi gộp. Ghi lại SHA đã gộp và SHA phiên bản worker trước khi chuyển.
3. Khi chạy bản đã gộp, dừng worker cũ trước khi khởi động worker mới nếu dùng cùng token. Kiểm bot phản hồi một lần, danh sách theo dõi và hội thoại cũ đọc được, đồng thời xác nhận API và web còn hoạt động.
4. Nếu bản thử lỗi trước khi gộp, sửa hoặc quay về commit đạt gần nhất ngay trên nhánh Telegram. Nếu worker đã chuyển bản, dừng worker mới và chạy lại bản trước với cấu hình và dữ liệu trạng thái tương thích. Nếu cần hoàn tác mã đã gộp, mở commit hoặc pull request revert để giữ lịch sử GitHub và kiểm CI lại. Quy trình này áp dụng cho worker Telegram, còn script rollback R2 dành cho BCTC.

## 6. Trạng thái triển khai ngày 16/11/2026

- Đã nối kênh Telegram vào cùng AI router và luồng BCTC đang dùng trên web. Bộ lọc giữ câu hỏi công khai có chữ “số dư”. Menu chính có bốn chức năng và **Tính năng khác**. Danh sách `/` còn sáu lệnh. Các tác vụ cần mã hỏi người dùng nhập mã trước khi tra.
- BCTC giữ tên báo cáo, trang, dòng/cột và trích dẫn. **Xem bằng chứng** dùng ảnh trang và tọa độ từ API thật để gửi ảnh khoanh vùng, sau đó người dùng có thể chọn **Tải PDF gốc**. Tham chiếu được lưu riêng theo chat.
- `/price` yêu cầu cập nhật giá đóng cửa phiên gần nhất qua nguồn SSI. `/quote` đọc giá đã lưu. Hai lệnh ghi ngày phiên và thời điểm thu nhận từ nguồn tương ứng.
- `/news saved FPT` dùng quan hệ bài–mã và cùng quy tắc liên quan doanh nghiệp với kho tin. `/news FPT` vẫn hỏi qua AI. `/chart FPT 3m` mở lại biểu đồ web với đúng khoảng xem.
- Lượt thử Thị trường phát hiện người dùng Telegram mới chưa có chủ sở hữu phiên FCData trong database. Đã bổ sung khởi tạo chủ sở hữu cho phiên dữ liệu công khai, không tạo thông tin SSI cá nhân. Đã chuyển cửa sổ lịch sử theo tuần/tháng/quý/năm thành cận ngày trước SQL và tăng giới hạn khung SSE lên 4 MiB để nhận truy vết lịch sử một năm.
- Nghiệm thu máy đã có kết quả trong [biên bản Telegram](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/telegram-20261116.md). Xác nhận menu, tải PDF và mở biểu đồ trên điện thoại còn chờ. Nhánh chưa đủ điều kiện gộp vào `main` trước khi hoàn tất bước đó.
