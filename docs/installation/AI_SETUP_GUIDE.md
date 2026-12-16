# Chạy Astro Fi trên máy mới

Dùng nhánh `main`, Windows x64, PowerShell 7, Git và Docker Desktop chạy Linux containers với Compose v2.24.6 trở lên. Không cần cài Python trên máy chủ. Máy kiểm tra có 5,79 GiB RAM cho Docker, dễ chậm khi tạo chỉ mục. Nên cấp 10–12 GiB nếu máy cho phép và dự trù 25 GiB đĩa trống cho lần dựng mới. Đây là dự toán. Cần Internet để tải image, model, gọi Gemini và tìm tin mới.

## Chọn cách chạy

- **Máy mới** cần mã nguồn, gói dữ liệu do nhóm gửi riêng và khóa Gemini của người dùng. Thực hiện phần [Lần đầu](#lần-đầu).
- **Máy đã cài bản demo** cần dựng lại image sau khi cập nhật mã. Dùng phần [Cập nhật bản đã cài](#cập-nhật-bản-đã-cài).
- **Mở lại bản đã cài cùng phiên bản** dùng `./scripts/demo.ps1 start` rồi `./scripts/demo.ps1 check`. Khi nghỉ dùng `./scripts/demo.ps1 stop` để giữ dữ liệu.

Các lệnh bên dưới dành cho project mặc định `astrofi-demo`. Nếu đã chọn `-Project`, `-DataDir` hoặc `-Admin`, giữ nguyên các tùy chọn của lần cài trước. Các bảng điều khiển dữ liệu Adminer, MinIO Console và Qdrant Dashboard trên máy phát triển thuộc cấu hình riêng. Script demo không mở các trang này. Admin Astro Fi là ứng dụng khác, tùy chọn ở cổng 5174.

## Lần đầu

Trong PowerShell 7, chọn thư mục cha còn đủ dung lượng. Nếu đã clone đúng nhánh, mở thư mục gốc của repo và bỏ qua hai lệnh đầu.

```powershell
git clone --branch main --single-branch https://github.com/trungtada123/KLTN.git AstroFi
Set-Location AstroFi
git branch --show-current
git rev-parse HEAD
```

Đối chiếu SHA với commit mà nhóm bàn giao. Mã `4684b96` trên gói dữ liệu chỉ định phiên bản đóng gói dữ liệu. Dùng mã nguồn trên nhánh `main`.

1. Nhận riêng `AstroFi-Data-v2.zip` từ nhóm. Gói gồm dữ liệu, metadata, bản sao PostgreSQL và image MinIO, không chứa mã Python FinAgent. Công cụ [dựng gói](../../workers/financial/README.md) lấy mã từ checkout, kiểm tra SHA-256 rồi tạo thư mục mới. Docker có thể cần tải image `python:3.12-slim` lần đầu. Không đưa dữ liệu hay file cấu hình riêng lên Git. Đặt ZIP trong Downloads. Dùng đường dẫn ngắn nếu Windows giới hạn độ dài tên tệp. Mở PowerShell 7 mới ở thư mục repo.

```powershell
docker info
docker compose version
git branch --show-current
$zip="$HOME/Downloads/AstroFi-Data-v2.zip"
if ((Get-FileHash $zip).Hash -ne '05ad18a85e07b4eabc81cea6ac687545641c01a13100e2bf97440f49b3d862c1') { throw 'Sai goi du lieu' }
$data="$HOME/AstroFi-Demo-Data"
if (Test-Path $data) { throw 'Kiem tra thu muc da ton tai truoc khi giai nen' }
./scripts/financial-r2/Package-Demo.ps1 -Zip $zip -DataDir $data
./scripts/demo.ps1 config
```

2. Điền khóa Gemini của người dùng vào dòng `GEMINI_API_KEY=` trong `$HOME/.astrofi-demo/api.env`. Không in khóa ra chat. Có thể đặt thêm `FINANCIAL_REPORTS_GEMINI_API_KEY` nếu dùng khóa riêng. Muốn dùng Admin, cấu hình ADMIN_USERNAME và ADMIN_PASSWORD_HASH theo hướng dẫn Admin trong repo ở `$HOME/.astrofi-demo/admin.env`, thêm `-Admin` vào setup và start. Giữ nguyên stack.env do script tạo. Cấu hình MinIO này dùng chung tài khoản quản trị cục bộ để khởi tạo và đọc bản demo. Chỉ dùng máy cá nhân cô lập, không công khai cổng hoặc dùng cho sản xuất.

3. Chạy từng lệnh và chờ hoàn tất. Không chạy hai lần setup đồng thời.

```powershell
./scripts/demo.ps1 setup
./scripts/demo.ps1 check
```

Những lần sau dùng `./scripts/demo.ps1 start` và `./scripts/demo.ps1 stop`. Stop giữ volume. Nếu dùng thư mục khác, truyền cùng `-DataDir C:/DuLieu` cho mọi lệnh. Đóng ứng dụng đang chiếm cổng 5173, 5174, 8000, 8888, 19090 sau khi hỏi chủ máy. Không thay đổi project khác.

## Cập nhật bản đã cài

**Chuyển từ gói cũ**. Dừng bản cũ bằng checkout cũ trước khi chuyển. Giữ nguyên dữ liệu, cấu hình và volume cũ. Dựng gói mới ở một đường dẫn khác và chạy các bước cài mới với `-DataDir` mới và `-Project astrofi-demo-v2` cho mọi lệnh demo. Gói mới là bản demo theo snapshot, không tự động di chuyển dữ liệu phát sinh của người dùng từ hệ thống cũ. Không dùng quy trình này để ghi đè hệ thống tích hợp.

**Cập nhật cùng phiên bản dữ liệu**. Nếu kiểm tra gói sau git pull báo khác mã hoặc khác manifest, dừng và dựng lại ở đường dẫn mới. Không sửa hash để bỏ qua kiểm tra.

Áp dụng cho bản demo đã cài bằng `scripts/demo.ps1` với cùng gói dữ liệu. Nếu máy đang chạy cấu hình Compose riêng, xác định đúng project, đường dẫn và volume trước khi cập nhật. Các lệnh này không quản lý project riêng của nhóm.

Các lệnh sau dành cho bản cài từ `main`. Nếu máy vẫn dùng nhánh tích hợp cũ, hãy kiểm tra các thay đổi riêng trước khi chuyển nhánh. Hướng dẫn [chỉ cập nhật API News ở mốc `5d20049`](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/installation/AI_SETUP_GUIDE.md?plain=1#L51-L72) chỉ áp dụng cho bản cũ.

Kiểm tra `git status` trước. Dừng nếu sai nhánh hoặc còn thay đổi cục bộ. Giữ thư mục dữ liệu đã giải nén, thư mục cấu hình và các volume. Lệnh `start` dùng image sẵn có nên cần chạy `setup` để dựng mã mới.

```powershell
if ((git branch --show-current) -ne 'main') { throw 'Sai nhánh' }
if (git status --porcelain) { throw 'Còn thay đổi cục bộ' }
git pull --ff-only origin main
if ($LASTEXITCODE -ne 0) { throw 'Kiểm tra lịch sử Git trước khi tiếp tục' }
git rev-parse HEAD
./scripts/demo.ps1 setup
./scripts/demo.ps1 check
```

Script kiểm manifest, dựng image và kiểm số dòng trước khi khôi phục PostgreSQL. Chỉ khi cả ba bảng giá, chỉ báo và tin đều trống và phiên bản schema phù hợp thì script mới nạp dump. Với bản đã nạp, giữ tệp `restored` do script tạo. Nếu báo `Unknown database`, xác minh lại project và dữ liệu với chủ máy. Không tự tạo dấu `restored` hoặc xóa volume.

## Kiểm tra sau khi chạy

| Vị trí | Cách kiểm tra |
|---|---|
| Web và API | Mở [Chat](http://127.0.0.1:5173/chat) và đăng ký hoặc đăng nhập tài khoản thử. Lệnh `check` cần báo API `ready` và Web HTTP 200. |
| Market | Hỏi “Trong tháng 11/2026, giá cao nhất của FPT là bao nhiêu và vào ngày nào?”. Với truy vấn SQL hoàn tất có lưu dấu vết, mở **Xem SQL thị trường** trong Chat hoặc trang bằng chứng. Đối chiếu bằng **SQL đã thực thi trên PostgreSQL**. Khi chờ hạn mức Gemini, tránh gửi liên tiếp cùng một câu. |
| BCTC | Hỏi “Theo báo cáo tài chính riêng của FPT, chỉ tiêu mã 110 tại ngày 30/06/2026 là bao nhiêu?”. Kiểm tra số tiền và mở nguồn theo hướng dẫn bên dưới. |
| News | Chọn một bài trong thư viện, hỏi lại bằng từ đồng nghĩa kèm tên doanh nghiệp và khoảng ngày đăng. Đối chiếu tiêu đề, nội dung và đường dẫn. Kiểm tra trạng thái đồng bộ trước khi đánh giá tìm kiếm vector. |

RSS tự chạy mỗi 30 phút theo cấu hình mặc định. Nút **Thu RSS ngay** trên Admin xếp yêu cầu cho worker. Nút **Làm mới** ở thư viện chỉ đọc lại kho. Để xem nhật ký gần nhất, thay tên project nếu cần.

```powershell
docker ps -a --filter "label=com.docker.compose.project=astrofi-demo"
docker logs --tail 12 astrofi-demo-rss-worker-1
docker logs --tail 5 astrofi-demo-news-sync-1
```

- `cycle_completed` là lượt RSS. `archive_pass_completed` là lượt quét bù 30 ngày. Xem `status`, `provider_events`, `index_errors` và `next_pass_seconds` nếu có.
- Khi nguồn giới hạn tần suất, worker giữ bài đang chờ và tôn trọng thời điểm được thử lại. `deferred` là số URL tạm hoãn. Lỗi trang danh sách VnExpress có thể có `resume_page`. Tránh khởi động lại liên tục. Liên kết bài trả 404 hoặc 410 được bỏ qua tạm thời trong RSS.
- `partial` cho biết lượt thu chưa đầy đủ. Các bài đã lưu vẫn có thể dùng. Kiểm tra lại sau lượt kế tiếp. `news_sync` cho biết tiến độ đồng bộ sang SeaweedFS và Qdrant, tách biệt với trạng thái thu bài.

## Dữ liệu và kiểm tra

- Dữ liệu gốc 4684b96 gồm public.dump chỉ lấy bảng thị trường và tin công khai cùng các bảng tham chiếu, 5 PDF, chỉ mục, image MinIO và giấy phép. Kiểm SHA trước khi dùng. PostgreSQL khởi tạo ở 0025, nạp trong một transaction rồi market-init nâng lên phiên bản hiện hành. Mốc nhập là 1.194.070 dòng giá, 1.194.070 dòng chỉ báo và 614 tài liệu News. RSS có thể làm số bài tăng sau đó.
- Market demo dùng snapshot cố định, không yêu cầu SSI. BCTC dùng FAISS, Qdrant đối chiếu, MinIO lưu PDF. Worker tải model BGE-M3 và Torch CPU lần đầu. Prefect không tự chạy OCR mới. Cấu hình LandingAI riêng nếu cần xử lý PDF mới. Telegram và SSI trực tuyến là tùy chọn ngoài demo, xem [hướng dẫn Compose](../../infra/compose/README.md). Không dùng token hoặc dữ liệu cá nhân của người khác.
- News tự đồng bộ từ PostgreSQL sang SeaweedFS và Qdrant. Tin mới cần thời gian lập chỉ mục. Chạy check nhiều lần để xem số complete, pending. API ready chưa chứng minh Hybrid hoạt động. Kiểm trace `_news_ranking.hybrid`, dense, seaweed và fallback. Lỗi vector có thể dùng lại kho PostgreSQL.
- Mở http://127.0.0.1:5173/chat, thử giá FPT trong tháng 11/2026, mã 110 trong BCTC riêng FPT tại 30/06/2026 (2.655.261.460.729 đồng, trang 8) và tin FPT có trong kho. Kiểm số, kỳ và từng nguồn. Thử restart bằng stop rồi start, kiểm lại. Admin ở 5174 khi bật.
- Nếu bị gián đoạn, kiểm `docker ps -a --filter name=astrofi-demo` và `docker logs --tail 40 <container>` trên máy, lọc thông tin riêng trước khi gửi log. Chạy setup lại cùng project sau khi sửa lỗi. Khi có dữ liệu lạ, dừng và báo chủ máy. Không xóa volume. Nếu tải model lỗi, kiểm mạng Docker, dung lượng và RAM. Nếu chỉ lỗi tin trực tuyến, kiểm SearXNG và RSS riêng. Nếu API thiếu khóa, cập nhật api.env rồi start. Tránh chia sẻ đầu ra docker compose config có chứa giá trị bí mật.

## Máy có nhiều project

Khi cần chạy song song, tạo project riêng bằng -Project astrofi-demo-check ngay từ config. Thêm ASTROFI_WEB_PORT, ASTROFI_API_PORT, ASTROFI_SEARXNG_PORT, BCTC_MINIO_PORT và ASTROFI_ADMIN_PORT với cổng trống vào stack.env của project. Truyền cùng tên project cho mọi lệnh. Chỉ chạy một stack khi thiếu RAM.

Để dùng lại model trên máy có sẵn cache, đặt BCTC_MODEL_CACHE_TYPE=bind, BCTC_MODEL_CACHE_SOURCE trỏ tới thư mục chứa sentence_transformers và tiktoken, BCTC_DOWNLOAD_MODELS=false. Đặt NEWS_MODEL_CACHE_TYPE=bind, NEWS_MODEL_CACHE_SOURCE trỏ vào thư mục sentence_transformers chứa models--BAAI--bge-m3, NEWS_MODEL_READ_ONLY=true và NEWS_MODEL_DOWNLOAD=false. Dùng đường dẫn tuyệt đối dạng C:/... và kiểm tra đủ snapshot 5617a9f61b028005a4858fdac845db406aefb181.


## Kiểm tra sau khi khởi động

Dùng một địa chỉ [Web Chat](http://127.0.0.1:5173/chat) cho cả bốn chức năng. API đi qua đường dẫn `/api/v1` trên cùng máy chủ. Cổng quản trị 5174 chỉ cần khi bật `-Admin`. Dùng nhất quán một tên máy chủ trong trình duyệt để giữ phiên.

- Chạy `./scripts/demo.ps1 start` rồi `./scripts/demo.ps1 check`. Thêm `-Admin` cho cả hai lệnh nếu cần kiểm tra quản trị. Script kiểm tra danh sách dịch vụ, API qua Web và ít nhất một PDF sẵn sàng. Khi tải mô hình lần đầu mất nhiều thời gian, xem nhật ký và chạy lại `check`. Không nhập lại dữ liệu để xử lý lỗi chờ.
- Với News, kiểm tra trạng thái đồng bộ. Thử phân biệt “tin về hội nghị G20” với “tin về cổ phiếu G20”. Kho mẫu có thể chưa chứa sự kiện mới. Kiểm tra bài, thời gian và nguồn trước khi đánh giá câu trả lời.
- Gói demo chỉ chứa dữ liệu mẫu. Để tra giá gốc và điều chỉnh qua SSI V3, cần kho đã nạp có `market_ssi.ssi_daily_latest` và `market_ssi.ssi_files`. Đặt `SSI_PARQUET_ENABLED=true` trong tệp API riêng khi kho sẵn sàng. Nếu dùng PostgreSQL riêng, đặt thêm `SSI_PARQUET_READ_DSN` cho tài khoản chỉ đọc, sử dụng địa chỉ mà container truy cập được. Tạo lại API sau khi đổi biến môi trường. Không đưa DSN lên Git.
- Để thử giả định danh mục, đăng nhập, chọn tiểu khoản SSI có vị thế và cho phép dùng danh mục. Câu hỏi về giá mục tiêu chỉ mô phỏng lãi lỗ. Không gửi mật khẩu, mã xác thực hoặc số tài khoản trong Chat.
