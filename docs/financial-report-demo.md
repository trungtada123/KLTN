# Demo nội bộ: hỏi đáp báo cáo tài chính trong chat KLTN

## Bản R2 đã ghép vào repo chính

Trên máy đã chuẩn bị, chạy `scripts/financial-r2/Start.ps1` từ repo và mở `http://127.0.0.1:5173/chat`. Đây là source trong `D:\KLTN`, không phải ứng dụng đóng gói chạy cổng 18913. Hướng dẫn môi trường, dừng và tắt BCTC ở [runtime R2](../scripts/financial-r2/README.md). Catalog R2 có SAWACO, ACB, HPG và SHS; PDF và chỉ mục được kiểm manifest khi khởi động.

## Cách sử dụng

Mở `/chat` và nhập câu hỏi trong ô chat chung. Backend nhận diện câu hỏi về báo cáo,
thị trường hoặc tin tức. Khi hỏi báo cáo, hệ thống tự chọn tài liệu
theo mã hoặc tên doanh nghiệp. Nếu bạn hỏi “Tổng tài sản là bao nhiêu?”, hệ thống
sẽ hỏi về công ty; nhập ngay dưới câu hỏi làm rõ, ví dụ “Hòa Phát”, để tiếp tục câu
hỏi ban đầu. Một lượt dùng một báo cáo. Demo tra cứu các PDF đã lập chỉ mục
(hiện có SAWACO, ACB, HPG và SHS); nếu thiếu báo cáo phù hợp, hệ thống báo rõ. Hệ thống
hiện tên báo cáo đã dùng cạnh câu trả lời. Việc chọn báo cáo không gọi Gemini.
Khi chưa rõ kỳ hay chỉ tiêu, có thể chọn gợi ý hoặc nhập câu trả lời trong thẻ
**Cần làm rõ**. Dùng ô chat lớn để đặt câu hỏi mới. Bấm trích dẫn để thấy vùng
bảng màu xanh và ô nguồn màu vàng trên trang PDF; có thể mở cả PDF ở đúng trang.
Câu trả lời là bản nháp cho người đọc kiểm tra. Để hỏi giá hoặc tin tức, nhập câu
hỏi mới ngay trong ô đó. Nếu một câu cần cả số liệu trong báo cáo lẫn dữ liệu thị
trường hoặc tin tức, chat đề nghị tách thành hai lượt để dẫn đúng nguồn cho mỗi phần.

Demo dùng một tiến trình API KLTN Python 3.12 và một worker Python 3.11 được gọi
qua stdin/stdout. Hai tiến trình chạy cùng hệ điều hành và thấy cùng đường dẫn.
Với cấu hình đã kiểm, chạy backend và worker trong WSL, còn trình duyệt và Vite
có thể chạy trên Windows. Chế độ demo có thể nạp BGE ở nền trước khi hỏi.
Trong lúc worker đang nạp hoặc đang xử lý, các cuộc trò chuyện khác vẫn dùng được
luồng giá và tin tức. Câu hỏi không được tự gửi lại khi mất kết nối hoặc bị lỗi.
Chat trả kết quả ngay khi xử lý xong. Thời gian chờ BCTC mặc định là 300 giây
(5 phút), có thể đặt ngắn hơn bằng `FINANCIAL_REPORTS_ANSWER_WAIT_SECONDS`.
Các tác vụ BCTC trong cùng một kế hoạch dùng chung hạn chờ, kể cả khi chờ
worker khởi động hoặc hoàn tất lượt trước. Market và News giữ hạn xử lý riêng.
Khi người dùng dừng hoặc hết thời gian chờ, worker có thể tiếp tục hoàn tất
thao tác đang chạy. Chat không tự gửi lại yêu cầu.

Để dùng số token đầu vào do Gemini báo về cho các lượt đã hoàn tất, chạy
`python -B scripts/stage_financial_worker_usage.py /catalog-goc /catalog-demo-moi`
từ `backend/`, rồi dùng thư mục mới làm `--bundle`. Mức trần và khoảng cách giữa
các request được giữ nguyên. Các lượt thiếu số token xác nhận vẫn dùng ước lượng.
Để nhập thêm PDF, xuất bản từ catalog gốc rồi tạo bản worker demo từ catalog mới.
Để quay lui, khởi động lại demo với đường dẫn catalog gốc.

Với câu tra cứu một ô trên bảng cân đối, có thể dựng chỉ mục trực tiếp từ các
ô đã xác minh bằng `scripts/build_financial_exact_lookup.py` với Python nghiên
cứu. Lệnh nhận thư mục bundle và đường dẫn JSON đầu ra. Trong môi trường API có
PyMuPDF, đặt `FINANCIAL_REPORTS_EXACT_INDEX` và `FINANCIAL_REPORTS_EXACT_INDEX_SHA256`
theo file vừa dựng. Chỉ mục chỉ dùng với manifest báo cáo tương ứng. Chat dùng
tra cứu trực tiếp khi tên dòng, kỳ, đơn vị và các điều kiện đã nêu khớp đúng một
ô có vùng PDF. Các câu còn lại tiếp tục qua worker. Khi cập nhật catalog, dựng
lại chỉ mục trước khi đổi cấu hình.

Nếu câu tra cứu chỉ thiếu ngày và bảng chứng minh được từ hai đến ba lựa chọn,
chat lấy ngày trực tiếp từ cột nguồn. Chọn ngày hoặc nhập đúng ngày trong thẻ
làm rõ có thể mở đúng ô mà không gọi model. Với câu cần worker, nhật ký phân
biệt bước xác định yêu cầu với bước tìm nguồn và soạn trả lời. Khi người dùng
dừng hoặc hết thời gian chờ, worker hoàn tất phần đã gửi rồi nhả slot. Lượt
đó không bắt đầu thêm bước sinh đáp án.

Để tập dượt trên cùng một ứng dụng, dùng launcher chuyên cho demo dưới đây.
Nó tạo một kho SQLite mới, bật dữ liệu giá mẫu, tạo một bản tin HPG minh họa
và khởi động worker ở nền. Lệnh mẫu từ thư mục `backend` trong WSL:

~~~bash
python -B scripts/run_financial_demo.py \
  --bundle /duong-dan/goi-worker \
  --worker-python /duong-dan/venv-nghien-cuu/bin/python \
  --embedding-cache /duong-dan/cache-bge \
  --tokenizer-cache /duong-dan/cache-tiktoken \
  --credential-env /duong-dan/rieng/.env \
  --state /duong-dan/demo-moi --port 18762
~~~

File cấu hình riêng chứa `GEMINI_API_KEY`; có thể bỏ `--credential-env` khi
đã cấp `FINANCIAL_REPORTS_GEMINI_API_KEY` cho backend. Chọn thư mục `--state`
mới cho mỗi lần tập để giữ nguyên lịch sử lần trước. Trên Windows, đặt
`$env:FINAGENT_BACKEND_URL = 'http://127.0.0.1:18762'` trong PowerShell và
chạy `corepack pnpm --dir frontend dev --host 127.0.0.1 --port 18763 --strictPort`.
Mở `http://127.0.0.1:18763/chat`.

- Bắt đầu trước buổi demo khoảng 10 phút. Trong chat, đợi thông báo worker đã sẵn sàng.
  Khởi động nền không gửi câu hỏi tới Gemini, nhưng thời hạn phiên worker
  90 phút bắt đầu lúc worker được tạo.
- Luồng tập: hỏi giá đóng cửa HPG, hỏi một số trong BCTC và mở đúng vùng PDF,
  rồi hỏi tin HPG ngay trong cuộc trò chuyện. Để hỏi tin mẫu, mở **Thời điểm và nguồn tin**,
  chọn **Chỉ dùng dữ liệu đã lưu** và dán mã snapshot mà launcher in ra.
  Giá và tin trong cấu hình này là dữ liệu minh họa.
- Nếu worker chậm, có thể mở cuộc trò chuyện khác để hỏi giá hoặc tin tức. Nếu nguồn
  không đủ, demo yêu cầu bằng chứng để đưa ra con số. Chuẩn bị ảnh trích dẫn
  đã kiểm để minh họa nếu Gemini không phục vụ trong buổi báo cáo.

Có thể cấu hình thủ công thay cho launcher:

1. Giữ nguyên cấu trúc gói FinAgent đã kiểm hash. Chuẩn bị Python 3.11, thư viện
   và cache đúng phiên bản theo `START_HERE.md` trong gói. Đặt cache
   `SENTENCE_TRANSFORMERS_HOME` và `TIKTOKEN_CACHE_DIR` trong môi trường backend.
2. Trong môi trường riêng của API, bật `FINANCIAL_REPORTS_ENABLED=true` và
   `FINANCIAL_REPORTS_UNIFIED_CHAT_ENABLED=true`, đặt
   `FINANCIAL_REPORTS_BUNDLE` tới thư mục gói (có `integration/client.py`) và
   `FINANCIAL_REPORTS_PYTHON` tới Python 3.11. Cấp khóa provider riêng qua
   `FINANCIAL_REPORTS_GEMINI_API_KEY` từ kho bí mật hoặc cấu hình cục bộ.
   Không đưa khóa vào Vite, URL hay file commit.
   Thêm `FINANCIAL_REPORTS_PREWARM=true` nếu muốn nạp worker ở nền.
3. Khởi động API trên loopback với một process, ví dụ từ `backend/`:
   `python -m uvicorn app.main:app --host 127.0.0.1 --port 18742`.
   Dùng database demo riêng hoặc cấu hình database KLTN đã có. Với database
   SQLite mới chỉ dành cho demo, tạo schema từ `Base.metadata` sau khi import
   các model của ứng dụng; không chạy thao tác này trên database chia sẻ.
4. Trên Windows, đặt `$env:FINAGENT_BACKEND_URL = 'http://127.0.0.1:18742'` và chạy
   `corepack pnpm --dir frontend dev --host 127.0.0.1 --port 18743 --strictPort`.
   Mở `http://127.0.0.1:18743/chat`. Không mở tunnel khi bật chế độ demo.

Ca kiểm có nguồn: trên báo cáo HPG, hỏi dòng phải thu ngắn hạn của khách hàng,
mã 131, cột Số cuối kỳ ngày 30/06/2025 trên bảng cân đối kế toán riêng. Giá trị
đối chiếu là **210.890.145.821 đồng**, trang PDF 7, ô `table_cell-72`.

Khóa cuộc hội thoại trong trình duyệt giữ quyền truy cập lượt hỏi và nguồn. Câu
hỏi và bản nháp được lưu trong lịch sử có khóa của chat. Khi mở nguồn, backend kiểm
thêm ID cuộc trò chuyện, lượt hỏi và phiên bản của lượt. Các endpoint trace công
khai của chat không lưu bản nháp BCTC. Sau khi khởi động lại, lịch sử vẫn còn, còn
ngữ cảnh làm rõ và trình xem nguồn của lượt cũ có thể hết hạn. Khi đó, đặt lại câu
hỏi để mở nguồn.

Hai biến `FINANCIAL_REPORTS_ENABLED` và `FINANCIAL_REPORTS_UNIFIED_CHAT_ENABLED`
mặc định tắt. Để quay lại đường chat cũ, đặt cả hai thành `false` rồi khởi động lại
API. Nếu cần chạy lại giao diện demo trước khi gộp, tạo worktree từ mốc
`backup/financial-dialogue-before-unified` (`d1d7284`). Bản chính trước tích hợp
là `5a0fe6e`. Chat thị trường, tin tức và Telegram dùng đường xử lý hiện tại.

## Nhập một báo cáo mới

Tải báo cáo bằng adapter SSC theo [runbook](runbooks/ssc-ingestion.md). Chọn đúng
một hồ sơ công bố trong kết quả khám phá rồi gọi `download_report(report)`. Đầu
vào của bước dưới là manifest JSONL mà adapter ghi sau khi xác minh PDF. Dùng
mã SHA-256 từ `DownloadResult.sha256` để chọn đúng file trong manifest.

Chạy từ `backend/` trong WSL, dùng Python backend cho lệnh chính và Python 3.11
nghiên cứu cho bước lập chỉ mục. Đặt `SENTENCE_TRANSFORMERS_HOME` và
`TIKTOKEN_CACHE_DIR` như khi chạy worker. Ví dụ với môi trường đã cài
`landingai-ade==1.18.1` và khóa LandingAI trong file cấu hình riêng:

~~~bash
python -B scripts/publish_financial_report.py \
  --verified-manifest /thu-muc-etl/ssc-manifest.jsonl \
  --workspace-root /thu-muc-etl --artifact-root /kho-artifact \
  --pdf-sha256 MA_SHA256_CUA_PDF \
  --base-bundle /goi-dang-dung --releases-root /kho-catalog \
  --research-python /venv-nghien-cuu/bin/python \
  --preparation-root /kho-luot-trich-xuat \
  --run-parser --credential-env /duong-dan-rieng/.env
~~~

`--parser-packages` có thể chỉ tới thư mục `site-packages` của môi trường parser
Python 3.11 riêng. `--run-parser` thực hiện một lượt LandingAI cho PDF mới, có
thể tính phí. Nếu đã có `preparation_receipt.json` thành công từ quy trình đã pin,
dùng `--prepared-receipt /.../preparation_receipt.json` thay cho `--run-parser`.
Khi đầu vào đến từ HNX, dùng `--source hnx` với manifest tải đã xác minh, có
`source: hnx` và URL HTTPS chính thức trong `source_page_url` và `attachment_url`.
Nhãn xuất xứ được giữ riêng cho hai kênh công bố.

Lệnh trả `PUBLISHED` sau khi kiểm bộ nguồn và dựng chỉ mục. Bản sao đầy đủ trong
trường `bundle` gồm các báo cáo cũ, báo cáo mới và vectors FP32 đã kiểm hash.
Để kiểm bằng web, chạy một API demo riêng với `--bundle` trỏ vào đường dẫn này.
Để quay lại catalog trước đó, chạy với đường dẫn `--base-bundle` ban đầu. Chạy
lại cùng mã SHA trả `REUSED` và dùng lại catalog/chỉ mục. Tác vụ lỗi giữ nguyên
catalog đang phục vụ. `available_at` vẫn để trống nên báo cáo mới chỉ được dùng
cho hỏi đáp.
