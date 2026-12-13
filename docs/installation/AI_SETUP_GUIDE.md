# Chạy Astro Fi trên máy mới

Dùng nhánh `integration/astrofi-bctc-news-market`, Windows x64, PowerShell 7, Git và Docker Desktop chạy Linux containers với Compose v2.24.6 trở lên. Không cần cài Python trên máy chủ. Máy kiểm tra có 5,79 GiB RAM cho Docker, dễ chậm khi tạo chỉ mục. Nên cấp 10–12 GiB nếu máy cho phép và dự trù 25 GiB đĩa trống cho lần dựng mới. Đây là dự toán. Cần Internet để tải image, model, gọi Gemini và tìm tin mới.

## Lần đầu

1. Nhận riêng `AstroFi-Demo-Data.zip` từ nhóm. Chỉ dùng gói tin cậy vì gói chứa mã worker, image MinIO và bản sao PostgreSQL. Không đưa dữ liệu hay file cấu hình riêng lên Git. Đặt ZIP trong Downloads. Dùng đường dẫn ngắn nếu Windows giới hạn độ dài tên tệp. Mở PowerShell 7 mới ở thư mục repo.

```powershell
docker info
docker compose version
git branch --show-current
$zip="$HOME/Downloads/AstroFi-Demo-Data.zip"
if ((Get-FileHash $zip).Hash -ne 'cf05b5d08982758265d058266ada0aca0172c85f23545926e2a186348b23fe75') { throw 'Sai goi du lieu' }
$data="$HOME/AstroFi-Demo-Data"
if (Test-Path $data) { throw 'Kiem tra thu muc da ton tai truoc khi giai nen' }
Expand-Archive -LiteralPath $zip -DestinationPath $data
./scripts/demo.ps1 config
```

2. Điền khóa Gemini của người dùng vào dòng `GEMINI_API_KEY=` trong `$HOME/.astrofi-demo/api.env`. Không in khóa ra chat. Có thể đặt thêm `FINANCIAL_REPORTS_GEMINI_API_KEY` nếu dùng khóa riêng. Muốn dùng Admin, cấu hình ADMIN_USERNAME và ADMIN_PASSWORD_HASH theo hướng dẫn Admin trong repo ở `$HOME/.astrofi-demo/admin.env`, thêm `-Admin` vào setup và start. Giữ nguyên stack.env do script tạo. Cấu hình MinIO này dùng chung tài khoản quản trị cục bộ để khởi tạo và đọc bản demo. Chỉ dùng máy cá nhân cô lập, không công khai cổng hoặc dùng cho sản xuất.

3. Chạy từng lệnh và chờ hoàn tất. Không chạy hai lần setup đồng thời.

```powershell
./scripts/demo.ps1 setup
./scripts/demo.ps1 check
```

Những lần sau dùng `./scripts/demo.ps1 start` và `./scripts/demo.ps1 stop`. Stop giữ volume. Nếu dùng thư mục khác, truyền cùng `-DataDir C:/DuLieu` cho mọi lệnh. Đóng ứng dụng đang chiếm cổng 5173, 5174, 8000, 8888, 19090 sau khi hỏi chủ máy. Không thay đổi project khác.

## Dữ liệu và kiểm tra

- Gói 4684b96 gồm public.dump chỉ lấy bảng thị trường và tin công khai cùng các bảng tham chiếu, release 5 PDF, worker R2, build bundle, image MinIO và giấy phép. Kiểm SHA trước khi dùng. PostgreSQL khởi tạo ở 0025, nạp trong một transaction rồi market-init nâng lên phiên bản hiện hành. Mốc nhập là 1.194.070 dòng giá, 1.194.070 dòng chỉ báo và 614 tài liệu News. RSS có thể làm số bài tăng sau đó.
- Market demo dùng snapshot cố định, không yêu cầu SSI. BCTC dùng FAISS, Qdrant đối chiếu, MinIO lưu PDF. Worker tải model BGE-M3 và Torch CPU lần đầu. Prefect không tự chạy OCR mới. Cấu hình LandingAI riêng nếu cần xử lý PDF mới. Telegram và SSI trực tuyến là tùy chọn ngoài demo, xem [hướng dẫn Compose](../../infra/compose/README.md). Không dùng token hoặc dữ liệu cá nhân của người khác.
- News tự đồng bộ từ PostgreSQL sang SeaweedFS và Qdrant. Tin mới cần thời gian lập chỉ mục. Chạy check nhiều lần để xem số complete, pending. API ready chưa chứng minh Hybrid hoạt động. Kiểm trace `_news_ranking.hybrid`, dense, seaweed và fallback. Lỗi vector có thể dùng lại kho PostgreSQL.
- Mở http://127.0.0.1:5173/chat, thử giá FPT trong tháng 11/2026, mã 110 trong BCTC riêng FPT tại 30/06/2026 (2.655.261.460.729 đồng, trang 8) và tin FPT có trong kho. Kiểm số, kỳ và từng nguồn. Thử restart bằng stop rồi start, kiểm lại. Admin ở 5174 khi bật.
- Nếu bị gián đoạn, kiểm `docker ps -a --filter name=astrofi-demo` và `docker logs --tail 40 <container>` trên máy, lọc thông tin riêng trước khi gửi log. Chạy setup lại cùng project sau khi sửa lỗi. Khi có dữ liệu lạ, dừng và báo chủ máy. Không xóa volume. Nếu tải model lỗi, kiểm mạng Docker, dung lượng và RAM. Nếu chỉ lỗi tin trực tuyến, kiểm SearXNG và RSS riêng. Nếu API thiếu khóa, cập nhật api.env rồi start. Tránh chia sẻ đầu ra docker compose config có chứa giá trị bí mật.

## Máy có nhiều project

Khi cần chạy song song, tạo project riêng bằng -Project astrofi-demo-check ngay từ config. Thêm ASTROFI_WEB_PORT, ASTROFI_API_PORT, ASTROFI_SEARXNG_PORT, BCTC_MINIO_PORT và ASTROFI_ADMIN_PORT với cổng trống vào stack.env của project. Truyền cùng tên project cho mọi lệnh. Chỉ chạy một stack khi thiếu RAM.

Để dùng lại model trên máy có sẵn cache, đặt BCTC_MODEL_CACHE_TYPE=bind, BCTC_MODEL_CACHE_SOURCE trỏ tới thư mục chứa sentence_transformers và tiktoken, BCTC_DOWNLOAD_MODELS=false. Đặt NEWS_MODEL_CACHE_TYPE=bind, NEWS_MODEL_CACHE_SOURCE trỏ vào thư mục sentence_transformers chứa models--BAAI--bge-m3, NEWS_MODEL_READ_ONLY=true và NEWS_MODEL_DOWNLOAD=false. Dùng đường dẫn tuyệt đối dạng C:/... và kiểm tra đủ snapshot 5617a9f61b028005a4858fdac845db406aefb181.
