# ETL thị trường và backtest từ cùng snapshot

Luồng hiện hành tự khám phá toàn bộ cổ phiếu SSI xác nhận Stock trên
HOSE/HNX/UPCOM, tải lịch sử daily không điều chỉnh trong 400 ngày lịch, tiếp tục
checkpoint và cập nhật khi ứng dụng chạy. Không lấy phái sinh, ETF hay chỉ số.
Hướng dẫn cài mới, khởi động, phục hồi và backup:
[runbook toàn thị trường](full-market.md). Không cần cấu hình R2 để chạy market.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Setup.ps1
# Điền cặp khóa Market DATA vào .env theo runbook, rồi:
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Start.ps1
```

Start tự nâng Alembic đến head hiện hành, không reset dữ liệu. Stop rồi Start
lại giữ checkpoint. Không chạy thêm collector pilot để cập nhật toàn thị trường.
`scripts/market-etl/Run.ps1` là công cụ pilot 5 mã cũ cho thực nghiệm có giới hạn,
không phải quy trình khởi động hệ thống hiện hành.

Website người dùng: `/market` duyệt danh mục, `/asset/HPG?snapshot=<id>` xem
lịch sử ghim snapshot, `/backtest` chọn cùng snapshot để chạy chiến lược.
Backtest trả ID và content hash để đối chiếu biểu đồ. Snapshot cũ bất biến khi
nguồn có bản sửa giá. Nhật ký ETL, lỗi và thao tác thử lại ở
[website admin độc lập](admin-console.md), không nằm trên website người dùng.

## Luồng và trạng thái

```text
Khám phá danh mục Stock → checkpoint từng mã → tải và kiểm OHLCV
 → ghi revision + chỉ báo từ các prefix lịch sử
 → tất cả mã ready/no_data tại cutoff: xuất snapshot toàn danh mục
 → snapshot và biên bản kết thúc commit cùng transaction
 → API, biểu đồ và backtest đọc snapshot đã chọn
```

Có công việc lịch sử mới thì tạo receipt running với phạm vi ngày, nguồn, số dòng
nhận/hợp lệ/bị loại/trùng/ghi mới và kết quả từng mã. Chu kỳ không có công việc
mới không cần tạo receipt rỗng. Heartbeat riêng chứng minh tiến trình còn sống;
receipt running còn lại sau mất điện được leader mới ghi failed/interrupted.

`ready` ở checkpoint nghĩa đã kiểm xong phạm vi yêu cầu và có lịch sử hợp lệ;
`no_data` nghĩa nguồn trả rỗng trong phạm vi; `retry` nghĩa lỗi chưa giải quyết.
Không tự bù ngày nghỉ, ngày thiếu hoặc giá 0. Khi còn retry/pending, giữ snapshot
cũ và không công bố tập toàn danh mục mới.

Receipt `complete` nghĩa lượt không có cảnh báo chất lượng. `partial` có thể
đã công bố snapshot với các dòng hợp lệ nếu tất cả mã đã ready/no_data, nhưng
còn dòng nguồn sai bị cách ly hoặc mã không có dữ liệu. Manifest ghim các cảnh
báo đó. `failed` gồm lỗi nghiêm trọng, publication thất bại hoặc bị ngắt.
Nếu DB không truy cập được, hệ thống không thể ghi receipt ngay lúc đó; leader
mới xử lý biên bản còn running sau khi DB hoạt động lại.

Các trạng thái này không chứng minh provider có đủ mọi phiên giao dịch từng
xảy ra. Kiểm ngày thực tế, coverage và cảnh báo của snapshot khi đưa vào báo cáo.
Báo giá realtime được lưu riêng, không dùng để giả làm nến lịch sử đã đóng.

## Quy tắc an toàn dữ liệu

- Giá OHLC/quote phải hữu hạn và dương. Volume phải là số nguyên không âm;
  thiếu volume không tự biến thành 0. Không nhận `NaN`/`Infinity`.
- Dòng sai định dạng, ngoài phạm vi, tương lai hoặc duplicate mâu thuẫn làm mã
  đó bị cách ly hoặc yêu cầu thử lại theo loại lỗi; không đưa dòng sai vào giá.
  Duplicate giống nhau được gộp và đếm riêng.
- Lặp lại cùng dữ liệu dùng cùng revision/snapshot, không thêm bar/chỉ báo.
  Nếu dữ liệu nguồn thay đổi, tạo revision/snapshot mới; snapshot cũ không đổi.
- Backtest dùng giao timestamp thật giữa các mã. Không có phiên chung thì 422;
  không gán ngày mã này sang mã khác theo thứ tự. Thông báo số phiên giữ lại.
- Trong live/database, thiếu snapshot hoặc chọn fixture đều bị 422; không tự
  rơi về dữ liệu mẫu. Fixture chỉ dành cho môi trường fixture và có nhãn rõ.
- API lịch sử/response backtest ghi timestamp theo múi giờ Việt Nam để không
  lệch ngày phiên khi UTC nằm ở 17:00 ngày trước.

## Thời điểm và giới hạn nghiên cứu

Ngày giao dịch, thời điểm thu thập và `available_at` là những trường khác nhau.
Với lịch sử SSI, `available_at` ghi thời điểm quan sát được trong lần thu thập,
không được suy ra rằng provider đã công bố bản sửa giá đó từ ngày giao dịch.
Snapshot giữ cutoff quan sát; chỉ báo được tính từ các prefix lịch sử.

Vì vậy backtest hiện là **mô phỏng hồi cứu trên snapshot đã chọn**. Không gọi
đây là bằng chứng hoàn chỉnh về historical point-in-time của mọi bản sửa giá.
Giao diện ghi rõ giới hạn này. Chiến lược vẫn không dùng các phiên sau để tạo
tín hiệu; việc chứng minh hiệu quả định lượng và dữ liệu PIT bổ sung thuộc bước
thực nghiệm tiếp theo.

## API và kiểm thử lại

- Receipt ETL: website admin riêng tại `http://127.0.0.1:5174`; xem [hướng dẫn admin](admin-console.md). Endpoint `/api/v1/market/etl-runs` trên API người dùng đã được gỡ.
- `GET /api/v1/market/snapshots`
- `GET /api/v1/market/snapshots/{id}/history/{ticker}`
- `POST /api/v1/backtests` với `dataset_snapshot_id` rõ ràng.

Hợp đồng: [market-etl-v1](../../contracts/market-etl-v1.md).

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\qa\Verify.ps1
node scripts/qa/check_full_market_browser.mjs
```

Browser test cần dependency Playwright theo `scripts/qa/README.md`, dùng Chrome
headless/profile riêng. Nó kiểm chart và backtest dùng cùng hash/snapshot, ngày
Việt Nam, 5 mã thật và từ chối fixture; không gọi Gemini.

Trong WSL, chạy với host Python trong machine.json:

```bash
"$host_python" scripts/qa/verify_market_etl_postgres.py
```

Script lấy database từ Settings, chạy test trong schema PostgreSQL ngẫu nhiên
`qa_etl_*` rồi chỉ xóa schema test đó. Các ca gồm thiếu một mã, giá sai, thiếu
volume, malformed row, duplicate xung đột, dữ liệu tương lai, lỗi xác thực,
chống trùng và giữ nguyên snapshot cũ khi có revision mới. `--real` chạy thêm
hai lượt SSI pilot thật và kiểm lượt sau không thêm bar/chỉ báo; đây là phép thử
tùy chọn cũ, không cần chạy cùng collector tự động.

Bằng chứng trên máy: `artifacts/qa/etl-release-final/`,
`artifacts/qa/market-etl-postgres/`, `artifacts/qa/market-etl-browser/`.

Kết quả nghiệm thu: [phần 1 và 2](../research/market-etl-acceptance-20261114.md).
