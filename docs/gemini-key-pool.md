# Cấu hình nhiều key Gemini

Phần này chỉ quản lý credential, hạn mức và chuyển dự phòng. Model, prompt,
retrieval, citation và quyền truy cập tài liệu giữ nguyên. RSS không dùng Gemini.

## Bạn điền ở đâu?

Mở `D:\KLTN\.env`, tìm đoạn **Gemini credential pool** cuối file. Có 5 cặp:

```dotenv
GEMINI_POOL_ENABLED=true
GEMINI_POOL_KEY_1=
GEMINI_POOL_PROJECT_1=
GEMINI_POOL_KEY_2=
GEMINI_POOL_PROJECT_2=
```

Dán key vào sau dấu `=` của `GEMINI_POOL_KEY_1`. Điền **Google Cloud project ID**
của key đó vào `GEMINI_POOL_PROJECT_1`; xem project trong Google AI Studio. Làm
tương tự với các slot còn lại. Không cần điền hết. Không dán key vào source,
tin nhắn, ảnh chụp hoặc báo cáo. File `.env` đã được Git bỏ qua.

Hai key cùng project phải ghi cùng project ID. Khác tài khoản không thay thế
việc xác định project. Nếu bỏ trống project, các key đó dùng chung nhóm hạn mức
`unknown`; hệ thống không giả định mỗi key có quota độc lập.

Không có slot nào được điền thì pool **chưa kích hoạt**, dù ENABLED=true;
backend và BCTC vẫn dùng key hiện tại. Khi điền ít nhất một slot rồi khởi động
lại, key mới được dùng cho cả backend và BCTC.

Mặc định `GEMINI_POOL_INCLUDE_LEGACY=true` giữ cả key cũ. Hai biến
`GEMINI_POOL_LEGACY_MAIN_PROJECT` và `GEMINI_POOL_LEGACY_FINANCIAL_PROJECT` cho
phép ghi đúng project của chúng. Bỏ trống thì chúng vào nhóm unknown. Đặt
INCLUDE_LEGACY=false nếu chỉ muốn dùng những slot mới. Key lặp lại được gộp;
hai slot cùng key nhưng khai khác project là cấu hình không hợp lệ.

Thứ tự ưu tiên cấu hình: biến môi trường tiến trình → `backend/.env` → `.env`
ở gốc repo. Tránh khai cùng biến pool trong nhiều file.

## Khởi động lại và kiểm tra

Chờ lượt hỏi hiện tại kết thúc, rồi chạy trong PowerShell:

```powershell
& .\scripts\financial-r2\Stop.ps1
& .\scripts\financial-r2\Start.ps1
```

Kiểm cấu hình có hiệu lực bằng lệnh sau. Lệnh chỉ in tên slot, project và số
lượt đã đặt chỗ; không in key và không gọi Gemini:

```bash
# Từ thư mục clone trong WSL, với môi trường Python backend đã kích hoạt.
python scripts/financial-r2/check_pool.py --repo "$PWD"
```

Không đưa đầu ra của `.env`, environment dump hoặc traceback chứa cấu hình
vào báo cáo. Chỉ dùng đầu ra đã lọc của lệnh trên.

## Hệ thống xử lý thế nào?

- Luân phiên key đủ điều kiện. Trạng thái dùng chung qua SQLite cục bộ giữa
  backend Python 3.12 và worker BCTC Python 3.11; không cần thêm Redis hay migration.
- Trước mỗi HTTP attempt, đặt chỗ nguyên tử, kiểm project/model và key đang
  bận. Mỗi retry cũng được đếm. Key cùng project/model dùng chung ngân sách.
- 429 làm nghỉ nhóm project/model; thời gian dựa vào thông báo provider.
  Lỗi quota ngày chờ đến mốc reset Pacific. Nếu không xác định được, dùng
  thời gian nghỉ ngắn bảo thủ, không tự suy ra ngày hết quota.
- Key không hợp lệ bị loại theo phiên bản key; thay key mới cùng slot không
  bị mang theo trạng thái key hỏng cũ. Lỗi có mã Google xác định key bị hạn chế
  theo API, địa chỉ IP hoặc ứng dụng sẽ tạm nghỉ key đó trên model đang gọi.
  Lỗi schema hoặc lỗi 403 không xác định được là do key sẽ dừng lượt gọi.
- 503/mạng thử lại có giới hạn, không đánh dấu hết quota ngày. Đổi key không
  bảo đảm sửa được dịch vụ Google đang quá tải.
- Khi key lỗi hoặc hết hạn mức, thử các key khác còn khả dụng trong thời gian
  của bước. Mỗi key bị từ chối chỉ thử một lần trong bước đó. Lỗi dịch vụ như
  503 hoặc lỗi mạng có tối đa một lượt thử lại. Backend có deadline chung 40 giây
  cho lượt HTTP; worker BCTC nhận thời gian còn lại từ host và vẫn giữ giới hạn
  chờ hiện có. Nguồn đã tìm được và phản hồi dự phòng hiện có được giữ nguyên.
- Trạng thái nghỉ và bộ đếm tồn tại sau restart. Lease tiến trình chết tự hết
  hạn. Không xóa file trạng thái để giả định quota Google đã được khôi phục.
- Khi pool đang hoạt động, worker BCTC dùng chế độ dịch vụ lâu dài: không
  dừng sau 90 phút hoặc 100 lượt tích lũy của phiên nghiên cứu. Mỗi câu vẫn
  phải có deadline hợp lệ từ host; mọi HTTP attempt vẫn chịu quota project/model
  được lưu bền vững và giới hạn retry. Không sửa hoặc xóa lịch sử transport
  để kéo dài thời gian. Chế độ nghiên cứu không bật cờ dịch vụ vẫn giữ giới hạn cũ.

File trạng thái mặc định `backend/.runtime/gemini-pool.sqlite3`. Nó không chứa
giá trị key, câu hỏi hoặc nội dung PDF. Chỉ dùng trên filesystem cục bộ cùng
máy; không chia sẻ file SQLite này qua network drive cho nhiều server.

## Giới hạn và quay lại bản cũ

Các biến RPM/RPD/TPM là **ngân sách tự đặt**, không phải quota được Google
xác nhận. Đối chiếu quota đúng project/model trong AI Studio. RPD local dùng
cửa sổ 24 giờ bảo thủ; cooldown từ lỗi Google theo mốc reset provider. Hoạt
động dùng key ở ứng dụng khác không được bộ đếm local quan sát; 429 từ Google
vẫn là tín hiệu quyết định. Giới hạn theo người dùng hiện có vẫn được giữ.

Model đang dùng phải được phép chạy ở các project được khai. Pool xoay key
trong phạm vi model được gọi. Có thể đặt `GEMINI_MARKET_FALLBACK_MODEL` để
luồng Thị trường thử một model thứ hai khi gặp lỗi dịch vụ tạm thời, trong
cùng ngân sách thời gian. Khi gặp giới hạn lượt gọi, hệ thống giữ quy tắc quota.
Một deployment trên máy này dùng chung state; nhiều máy
cần một hệ thống điều phối quota riêng.

Để quay lại đường cũ: đặt `GEMINI_POOL_ENABLED=false`, rồi Stop/Start như trên.
Các key cũ và các bản R2 đóng gói không bị thay thế. Không cần xóa database,
chỉ mục hay file trạng thái pool.

## Kiểm chứng

Chạy kiểm thử không mạng/không đọc `.env` bằng host Python:

```bash
python backend/scripts/check_gemini_pool.py
```

Kiểm adapter BCTC bằng Python 3.11 đã có requests:

```bash
# WORKER_PYTHON là đường dẫn worker Python trong machine.json.
PYTHONPATH="$PWD/backend" "$WORKER_PYTHON" -m pytest backend/tests/unit/test_financial_worker_pool.py -q -o addopts=
```

Để chạy thêm các test cần bộ R2 đã cài, đặt `FINAGENT_R2_TEST_CATALOG` thành
đường dẫn tới thư mục `catalog` trong `home` đã cấu hình ở `machine.json`.

Test giả lập kiểm round-robin, chung quota project, 429, key hỏng, 503, giới
hạn thời gian, khởi động lại và nhiều tiến trình tranh lượt. Đây không phải
bằng chứng mọi key bạn sẽ điền còn quota; cần lượt thử thật nhỏ sau khi điền.

Tham khảo: https://ai.google.dev/gemini-api/docs/rate-limits

### Kết quả kiểm ngày 08/11/2026

Các dòng dưới là biên bản ban đầu trước khi điền pool. Bản sửa vòng đời dịch vụ
sau đó được ghi riêng tại `D:/experiments/financial_runtime_lifetime_20261108/report.md`.

- Bộ backend đầy đủ: **938 đạt, 1 bỏ qua, 1 lỗi có từ trước**. Lỗi còn lại là
  `test_discovery_limits_are_visible_while_stored_evidence_is_used`, có dữ liệu
  tin tức phụ thuộc ngày; đã được ghi trong nghiệm thu news-research trước
  thay đổi pool. Không coi đây là bộ test hoàn toàn xanh.
- 15 test adapter BCTC chạy bằng Python 3.11 đạt; module này bị bỏ qua trên
  host Python 3.12 do host không cài requests, nên được kiểm riêng.
- 5 test vòng đời launcher đạt. Kiểm offline qua entrypoint worker thật đạt
  ready → close với key giả và mạng bị chặn; không thay file đóng gói R2.
- Lint và diff whitespace đạt. Sau restart, web/API HTTP 200; BCTC ready với
  4 báo cáo. Các slot key mới vẫn trống, pool chưa kích hoạt, key cũ giữ nguyên.
- Chưa kiểm quota hoặc HTTP generation bằng key mới của người dùng. Cần điền
  key/project rồi chạy một lượt thử nhỏ trước buổi demo.
