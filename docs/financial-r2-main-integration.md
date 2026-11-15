# BCTC R2 trong hệ thống chính KLTN

Ngày bàn giao: 07/11/2026. Nhánh: `feature/bctc-r2-main-20261107`, xuất phát từ `trunggop` tại `5a0fe6e0731663b5e1914ee959a38bc20886ebe0`.

## Bản đang dùng

Source chạy trực tiếp từ `D:\KLTN`. Mở [chat chung](http://127.0.0.1:5173/chat); không cần trang BCTC riêng hoặc chọn công ty cố định trước. Hệ thống định tuyến câu hỏi giá/tin theo luồng cũ; câu hỏi báo cáo dùng catalog R2 gồm SAWACO, ACB, HPG và SHS. Nếu thiếu công ty hoặc kỳ, trả lời trong thẻ làm rõ. Bấm citation để xem đoạn/bảng/ô PDF theo quyền cuộc trò chuyện.

Khởi động:

```powershell
& 'D:\KLTN\scripts\financial-r2\Start.ps1'
```

[Hướng dẫn runtime và cấu hình máy](../scripts/financial-r2/README.md) có lệnh Stop và Rollback. Rollback tắt BCTC trên cùng source, không reset Git hoặc xóa database. Bản R2 đóng gói cũ được giữ để đối chiếu và hiện đã dừng, tránh hai worker chiếm GPU.

Backend chính dùng Python 3.12 trong WSL, worker nghiên cứu dùng Python 3.11 riêng, frontend Node chạy trên Windows. `.env` gốc tiếp tục cấp PostgreSQL và các dịch vụ thị trường/tin tức. Launcher không thay `.env`, đổi model các dịch vụ cũ hoặc chạy migration. Model/retrieval/Top5/catalog của BCTC giữ theo bản R2 đã chốt. Asset worker được kiểm hash và stage vào thư mục runtime riêng; PDF/vectors/model cache và secret không đưa vào Git.

## Phạm vi thay đổi

Đã chuyển 47 file từ source R2 đã xác minh manifest, gồm định tuyến chat, phiên làm rõ, quyền source/PDF, chỉ mục ô nguồn, cầu nối worker, lịch sử, giao diện và các kiểm thử liên quan. Bổ sung launcher cho source chính và tài liệu bàn giao.

Giữ nguyên ba file sửa backtest/provider có trong gói R2 nhưng ngoài phạm vi BCTC: `backend/app/api/v1/backtest.py`, `backend/app/contexts/market/infrastructure/sqlalchemy_provider.py`, `backend/tests/unit/test_backtest_api.py`. Không thay nghiệp vụ thị trường/tin tức hoặc tích hợp Telegram trong lượt này. Luồng nhập PDF/HNX có module tương thích đi kèm, nhưng chưa chạy tải/xử lý PDF mới hoặc mở rộng catalog.

## So kiểm thử trước và sau

| Kiểm | Trước | Sau |
| --- | --- | --- |
| Backend unit | 472 đạt, 1 lỗi | 642 đạt, 1 lỗi |
| Frontend unit | 41/41 đạt | 53/53 đạt |
| TypeScript | — | Đạt |
| Runtime lifecycle riêng | — | 5/5 đạt |

Lỗi backend duy nhất trước và sau là `test_discovery_limits_are_visible_while_stored_evidence_is_used`, ca tin tức đã có và phụ thuộc thời gian. Không có lỗi unit mới được phát hiện, không tuyên bố toàn bộ suite không lọc PASS. Unit dùng fixture/database tạm, không gọi dịch vụ bên ngoài.

Đã kiểm lại trên trình duyệt và API thật sau khi ghép: hỏi giá, lịch sử, kỹ thuật HPG; biểu đồ 1M/3M/1Y; tin đã lưu; tin mới; mô phỏng; danh mục yêu cầu xác thực; lịch sử và khóa phiên. Các luồng đã chạy được trước vẫn có đường chạy thành công sau khi ghép. Tin mới vẫn lỗi discovery, backtest vẫn `fixture-core-v0`, danh mục thật vẫn cần Trading. Các endpoint thị trường legacy còn 503 trong khi endpoint SSI cung cấp biểu đồ thành công. Lỗi có sẵn không bị đổi thành dữ liệu mẫu để báo đạt.

## Kiểm BCTC trong chat chính

| Ca | Kết quả thực tế |
| --- | --- |
| SHS tổng tài sản 30/06/2025 | 17.333.232.799.014 đồng; mở đúng `table_cell-253`, PDF trang 9. |
| Hỏi thiếu công ty → SHS → bấm ngày | Làm rõ trong thẻ, giữ ngày 30/06/2025, trả cùng ô nguồn; ba lượt không cần model để suy diễn số. |
| Chính sách hàng tồn kho HPG | Trả lời có nguồn `text-81` và `text-82`, trang 16; không hỏi lại kỳ thừa. |
| Định nghĩa tiền/tương đương tiền SAWACO | Dịch vụ phân tích gián đoạn; không có đáp án đã xác nhận. Giữ 5 đoạn liên quan và mở được trang PDF; không nói tài liệu thiếu thông tin. |
| SHS năm 2035 | Báo chưa có kỳ được yêu cầu, không lấy số năm 2025 thay. |
| SHS tài sản trừ nợ | 11.184.786.228.867 đồng, dẫn hai ô trang 9 và 10. |

Trong sáu ca, bốn ca có đáp án được nguồn hỗ trợ và một ca báo thiếu kỳ đúng; một ca chưa đo được đáp án do dịch vụ phân tích. Đây là kiểm tích hợp mẫu nhỏ, có AI hỗ trợ review; chưa phải accuracy trên mọi câu hoặc chứng nhận production. Tất cả các ca giữ ô nhập dùng được, tải lại thấy lịch sử, không hiện thẻ lỗi đỏ. Không chạy lại chọn lọc để thay kết quả gián đoạn.

Đã kiểm chuyển trong cùng hội thoại: BCTC đang hỏi công ty → hỏi giá HPG đi sang luồng thị trường → “Còn VCB thì sao?” giữ ngữ cảnh giá → quay về SHS đi đúng BCTC. Lượt HPG trong chuỗi này chưa lấy được SSI; VCB có kết quả. Lỗi SSI lần đầu cũng từng có ở bản gốc nên chưa kết luận do tích hợp. Gửi lại cùng `client_turn_id` giữ cùng lượt, không nhân đôi lịch sử.

Chủ hội thoại mở được lượt hỏi, preview và PDF đầy đủ; khóa khác nhận 404 trên history, turn, preview và PDF. SHA-256 PDF trả về khớp SHS trong catalog. Đây là kiểm quyền của các ca đã chạy, chưa phải audit bảo mật toàn hệ thống.

## Dừng, tắt BCTC và khởi động lại

Đã chạy Rollback thật: cả API cũ và worker trong process group riêng thoát; BCTC tắt, số hội thoại/lượt hỏi giữ nguyên. Chat giá và tin snapshot đều trả thành công khi worker không chạy. Sau đó Stop/Start bật lại R2. Stop kiểm PID/thời điểm/process group và đợi cả worker thoát, tránh giữ GPU sau khi API đã dừng. Mỗi launcher chỉ quản lý tiến trình của nó.

Những gì chưa làm: chưa đổi nhánh `trunggop`, chưa push lên remote, chưa bật Telegram/OTP/giao dịch/tunnel, chưa xử lý riêng lỗi tin live. Khi nhận nhánh này, cần dữ liệu worker và dependencies theo runtime guide; chỉ clone source chưa tự có PDF/vectors/model cache.

## Biên bản trên máy hiện tại

- [Kết quả đối chứng bản gốc](/D:/experiments/main_functional_20261107/report.md)
- [Biên bản tích hợp đầy đủ](/D:/experiments/r2_main_integration_20261107/report.md)
- [Outputs BCTC đã khóa](/D:/experiments/r2_main_integration_20261107/acceptance_001/locked_outcomes.json)
- [Kiểm các chức năng cũ](/D:/experiments/r2_main_integration_20261107/ordinary_regression/api_results.json)
- [Kiểm chuyển luồng và quyền PDF](/D:/experiments/r2_main_integration_20261107/cross_route_results.json)

Các đường dẫn ổ D ở trên là bằng chứng cục bộ, không thay thế dữ liệu/biên bản được chuyển cùng khi bàn giao sang máy khác.
