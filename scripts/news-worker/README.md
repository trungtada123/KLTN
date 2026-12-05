# Worker thu tin định kỳ

Worker chạy độc lập với web/API, thu tin từ RSS và kho công khai của nhà xuất
bản. Worker News dùng HTTP đến nhà xuất bản và PostgreSQL. Lệnh Start.ps1 ở gốc
repo bật worker cùng dự án khi News được bật. Cấu hình Docker dùng
`infra/compose/docker-compose.rss.yml`. Lệnh dừng giữ kho tin để dùng lại.

Luồng định kỳ dùng RSS CafeF (chứng khoán, doanh nghiệp, tài chính–ngân hàng,
vĩ mô) và VnExpress Kinh doanh. Ngân sách tải xoay vòng theo nhà xuất bản,
ưu tiên URL mới và các bài có dấu hiệu cập nhật. Trường hợp nguồn yêu cầu
tạm dừng qua HTTP 429 hoặc HTTP 503 có `Retry-After`, API và worker ghi nhớ
mốc được phép thử lại trong cache dùng chung. Kênh RSS Vietstock hiện dành
cho tra cứu khi được yêu cầu hoặc khi kho chưa đủ bằng chứng.

Worker gắn mã và chủ đề từ tiêu đề và nội dung bài trước khi giới hạn đoạn
trích lưu kho. Chat tự động ưu tiên bằng chứng đủ dùng từ kho được cập nhật
gần đây. Chọn Live hoặc yêu cầu rõ tìm trên web vẫn chạy bước tìm bổ sung.

Khi khởi động, worker thu RSS rồi nạp bù 30 ngày gần nhất theo ngày đăng
bài. VnExpress dùng các trang Kinh doanh có phân trang. CafeF dùng sitemap
và chọn tối đa hai bài mỗi nhóm chủ đề mỗi ngày trên bốn nhóm tài chính.
Worker đi qua các ngày trước khi tải thêm bài trong cùng ngày. Số đọc được
phụ thuộc vào nguồn còn cung cấp URL và ngày xuất bản xác minh được. Kho này
phục vụ tra cứu tin tài chính trong khoảng thời gian nạp, không phải bản sao
đầy đủ của hai báo.

Worker lưu tiến độ từng lô sau khi ghi PostgreSQL và tiếp tục khi khởi động
lại. Sau khi xong hàng đợi đang dở, worker rà tiếp đến mốc mới để bù các bài
xuất bản trong lúc hệ thống tắt. Kho lưu riêng ngày đăng và lúc bài lần đầu
khả dụng trong Astro Fi.
Lượt rà archive lặp lại mỗi 6 giờ sau khi xử lý xong. Khi danh mục hoặc bài
gặp lỗi, worker ghi nhận lỗi và thử rà lại sau 15 phút. Giữ cả volume
PostgreSQL lẫn volume trạng thái worker nếu cần tiếp tục đúng lô đang dở.

Trên máy Windows/WSL đã chuẩn bị cho KLTN:

```powershell
& D:\KLTN\scripts\news-worker\Start.ps1
& D:\KLTN\scripts\news-worker\Status.ps1
& D:\KLTN\scripts\news-worker\Stop.ps1
```

Script dùng cùng interpreter host, distribution WSL, PostgreSQL và đường dẫn
artifact của cấu hình KLTN. Đường dẫn UNC/Windows của artifact được chuyển
sang Linux như launcher web. Không reset database, migrate hoặc sửa `.env`.

## Giới hạn

Các giá trị mặc định có thể ghi đè trong `.env` nếu cần:

```dotenv
NEWS_WORKER_INTERVAL_SECONDS=1800
NEWS_WORKER_MAX_ARTICLES=16
NEWS_WORKER_CYCLE_TIMEOUT_SECONDS=60
NEWS_WORKER_STATE_DIR=.runtime/news-worker
NEWS_WORKER_ARCHIVE_ENABLED=true
```

Lượt đầu chạy ngay sau khởi động; lượt sau cách thời điểm bắt đầu lượt trước
30 phút, không cần có người hỏi chat. Interval tối thiểu 60 giây chỉ dành cho
kiểm thử hoặc nhu cầu đã xác định; nghiệm thu hai lượt ở cấu hình 30 phút
không được thay bằng hai lần gọi `--once` hay giảm interval rồi gọi là 30 phút.

Nút **Thu RSS ngay** dùng cùng worker định kỳ và cùng PostgreSQL với Admin.
Cập nhật schema tới `0023_news_worker_runtime` trở lên và khởi động lại worker
để Admin quan sát được nhịp chạy. API chỉ nhận yêu cầu khi có xác nhận worker
gần đây. Một yêu cầu đang chờ hoặc đang thu được dùng chung cho những lần
bấm liên tiếp. Nếu lượt tự động đang chạy, Admin hiện lượt đó.
Sau khi worker tắt đột ngột, worker thay thế có thể chờ hết thời hạn xác nhận
của tiến trình trước. Lệnh Start đợi worker mới thực sự nhận quyền chạy.

Lượt thu xếp riêng từ Admin giữ khoảng cách 60 giây với lượt thu trước và
mốc tự động kế tiếp. Nếu lượt tự động đã gần tới hạn, worker gộp yêu cầu
vào lượt tự động đó. Lượt thu do Admin xếp riêng giữ giờ tự động, có `scheduled: false` và
`request_id` trong biên bản. Tiến trình `--once` dành cho kiểm thử giữ nguyên
cách chạy riêng và dùng khóa thư mục hiện có.

Collector giữ giới hạn tải bài, thời gian toàn lượt, số tải đồng thời và
robots/nguồn cho phép. Kết nối PostgreSQL có connect timeout 5 giây, statement
timeout 10 giây và lock timeout 5 giây. Bài chỉ được lưu nếu qua quy tắc nguồn,
retention và hash. Timeout/failure không làm mất snapshot đã lưu trước đó.

Mỗi lượt chạy trong một tiến trình con được sở hữu riêng. Deadline 60 giây
bao cả đọc/lưu SQL, tải nguồn và parse; quá hạn thì chỉ dừng tiến trình con
của lượt đó, giữ scheduler để thử tiếp ở mốc kế tiếp. Cấu hình kết nối truyền
qua pipe stdin, không đưa mật khẩu vào command line hoặc log. Khởi động/import
cũng nằm trong ngân sách thời gian này.

Khóa `flock` tồn tại suốt đời tiến trình, kể cả khi chạy qua entrypoint worker
cũ. Chạy Start thêm lần nữa dùng lại worker đang sở hữu; không tạo tiến trình
thu thập thứ hai. Lệnh Stop đối chiếu PID, thời điểm bắt đầu, process group và
đường gọi trước khi gửi tín hiệu. PID đã tái sử dụng thì từ chối dừng.

## Nhật ký

Mặc định thư mục private `D:\KLTN\.runtime\news-worker` gồm:

- `process.json`: căn cứ sở hữu tiến trình; không phải bằng chứng nó còn sống.
- `started.json`: mốc bắt đầu worker.
- `cycles.jsonl`: toàn bộ kết quả từng lượt, không chỉ lượt đạt.
- `latest.json`: kết quả lượt hoàn tất gần nhất, có mốc lượt kế tiếp.
- `archive-state.json`: hàng đợi và tiến độ của lượt rà archive.
- `archive-latest.json`: kết quả lô archive gần nhất.
- `worker.log`: stdout đã lọc và thông báo vận hành.

Status kiểm tiến trình thật, không suy từ file lock/receipt. Nhật ký tách
`new_urls`, `new_versions`, `reused_incoming`, `reused_cached`,
`rejected_articles`, `article_requests`, `article_failures`,
`discovery_failures`. Một URL có bản sửa là phiên bản mới, không tự thành bài
hoặc sự kiện mới. Cache/304/nội dung không đổi được tính riêng, không đếm cả
kho cũ thành số bài đã dùng lại. Warning chỉ ghi mã loại, không ghi payload,
key, environment hay traceback từ provider.

Worker và live chat có thể thu trùng cùng nguồn. Trên PostgreSQL, thao tác
lưu được xếp hàng bằng transaction advisory lock; nếu hai lượt cùng thu một
revision, bản đã commit trước giữ nguyên capture time. Nguồn thay đổi vẫn là
revision riêng; các snapshot cũ không bị viết lại. Đây là bảo vệ runtime
PostgreSQL của bản demo, không phải cam kết mọi backend SQL khác có cùng
cơ chế điều phối nhiều writer.

Kho tin được nuôi đều không đồng nghĩa có đầy đủ lịch sử. RSS thiên về bài
mới; nguồn cũ cần bổ sung riêng. Các ngày xuất bản và thu nhận vẫn được giữ
tách biệt, không backdate dữ liệu vừa thu để dùng cho mốc quá khứ.

## Kiểm thử không gọi mạng

```powershell
wsl -d FinAgentFinalV1 -u root -- /root/.local/finagent-kltn-runtime/host-venv/bin/python /mnt/d/KLTN/backend/scripts/check_gemini_pool.py backend/tests/unit/test_news_worker.py backend/tests/unit/test_news_worker_cycle.py backend/tests/unit/test_news_ingestion.py
```

Lệnh kiểm sử dụng fixture và collector giả, không phải hai lượt thu RSS thật.
Kết quả vận hành thật phải đối chiếu tiến trình sống và `cycles.jsonl`.
