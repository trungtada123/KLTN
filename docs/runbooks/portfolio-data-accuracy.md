# Đối soát Danh mục SSI

Hợp đồng và mẫu SSI được nghiên cứu trong [báo cáo chuyên gia](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/research/portfolio-ssi-contract-audit.md). Số SSI cung cấp và số ứng dụng tính có nguồn riêng; chênh lệch không được xóa bằng cách điều chỉnh từng vị thế.

## Tài khoản và nguồn

- Khám phá tiểu khoản bằng `GET /api/v3/account/info`, rồi chỉ đọc tiểu khoản người dùng chọn. Tài khoản Margin không có vị thế không được chuyển thành Cash.
- `accountNo` trong balance, PPMMR và các hàng position phải khớp. PPMMR của Cash và Margin đã quan sát có các tổng khác nhau; không cộng hoặc lấy giá trị lớn nhất giữa hai tiểu khoản.
- Số dư chính lấy từ `accountBalance.accountBalance`; PPMMR cùng tên được giữ riêng. Giá trị 0 và số dư tiền âm là dữ liệu hợp lệ; không đổi số âm thành 0. Trường vắng, không hợp lệ hoặc không hữu hạn giữ trạng thái chưa biết.
- `quantity`, `costPrice`, `sellableQuantity` là các trường riêng. Không dùng lượng được bán hoặc lượng chờ thanh toán làm lượng nắm giữ. `totalDebt` không được thay bằng `liability`; `buyT0` không phải `purchasingPower`.
- Hàng vị thế giống hệt bị lặp được bỏ lặp với cảnh báo. Hai hàng cùng mã nhưng mâu thuẫn bị từ chối; chưa có căn cứ coi chúng là những lô độc lập để cộng.

## Giá và công thức

1. Giá giao dịch SSI v3 chỉ nhận từ `DATA / trade.<symbol>` với mã, giá hữu hạn và thời gian giao dịch hợp lệ. Không dùng giá mua/bán trong topic quote làm giá khớp.
2. Nếu không nhận được giao dịch trong thời gian đọc giới hạn, dùng `securitiesSummary.close` của phiên phù hợp gần nhất trong 10 ngày, giữ mã và ngày được SSI trả. Không dùng fixture trong SSI live. Giá thống kê ngày không có giờ giao dịch được để `price_as_of=null`.
3. Mỗi hàng: `market_value = quantity × price`; lợi nhuận chưa chốt tính từ `(price − costPrice) × quantity`. Không sửa giá trị hàng để ép tổng bằng LMV. Vị thế số lượng 0 có mức phơi nhiễm 0; giá và giá vốn thiếu vẫn thể hiện là thiếu.
4. `market_value` toàn danh mục chỉ có khi mọi vị thế định giá được; `priced_market_value` là phần đã định giá. Tổng lợi nhuận chưa chốt chỉ có khi đủ đầu vào cho mọi vị thế. Không gắn tổng một phần thành tổng đầy đủ.
5. LMV và `totalEquity` SSI báo cáo được giữ riêng. `total_value` ưu tiên nguyên trạng `totalEquity`, kể cả 0. Chỉ dùng phép tính `cash + market_value − totalDebt` khi đủ đầu vào và gắn nguồn là phép tính của ứng dụng. Đây chưa phải công thức được SSI xác nhận.
6. Tỷ trọng và HHI dùng tổng giá trị các vị thế cổ phiếu đã định giá, không dùng NAV, sức mua hay LMV để điều chỉnh. Danh mục trống không có HHI. Không áp HHI danh mục mua thuần cho vị thế giá trị âm.

Không tạo khoản “tài sản đầu tư qua đêm” từ phần dư tổng tài sản. Chỉ trường `investmentAsset` tường minh mới cung cấp khoản đó. Các nhóm block/restricted hoặc buying/bought không bị cộng thành một nhóm mới chưa được xác nhận.

`valuation_complete` và `pnl_complete` chỉ mô tả độ phủ đầu vào của phép tính. Chúng không chứng minh đơn vị hoặc công thức NAV SSI. Snapshot ghi `valuation_kind=application_estimate`, `valuation_units_status=unverified` và ba giả định: quantity là đơn vị cổ phiếu; giá thị trường/giá vốn cùng scale; số dư tiền/nợ/equity cùng scale. Giao diện giữ nguyên số nguồn, không tự nhân 1.000 và không gắn hậu tố đồng cho field chưa có mapping đơn vị được xác nhận. Phần ước tính và chênh lệch cũng được đọc theo giả định này.

## Thời gian và lưu trữ

`collected_at`/`as_of` trong live overview là thời điểm ứng dụng đọc; `provider_received_at` giữ riêng thời gian phản hồi từng endpoint. Chúng không thay cho thời gian báo giá. Giá có `price_source`, `price_as_of`, `price_trading_date`, `price_observed_at`; dữ liệu lưu giữ cùng metadata này.

Migration `0012_portfolio_sources` bổ sung JSON nguồn bất biến và cho phép realized PnL chưa biết; `0013_portfolio_optional_hhi` cho phép HHI chưa định nghĩa; `0014_portfolio_signed_balances` cho phép số dư tiền và tổng equity có dấu, giữ ràng buộc giá trị cổ phiếu không âm. Bản lưu `provider-v2` giữ số Decimal chính xác dưới dạng chuỗi trong metadata, không đọc lại giá mới để dựng snapshot cũ. Các số trong cột Numeric là projection; metadata giữ nguyên độ chính xác nguồn.

`POST /api/v1/portfolio/import/ssi` lưu snapshot Cash/Margin đủ dữ liệu, dùng cùng luồng giá đã xác minh với live overview. Dữ liệu thiếu bị báo lỗi rõ, không chèn 0 để vượt schema. Tài khoản được lưu riêng. Đọc bằng `GET /api/v1/portfolio/overview?account_no=...` hoặc `portfolio_id=...`, có thể kèm `as_of`; không đọc tài khoản của người dùng khác hay chọn ngầm bản xung đột cùng thời điểm. Bản provider-v1 cũ giữ nhãn chưa được kiểm chứng.

Realized PnL chưa được xác định từ lịch sử giao dịch, vì vậy là `null`, không phải 0. Snapshot provider không phải ledger giao dịch.

## Phái sinh

Phái sinh đọc `querySummary=false`, giữ riêng balance, PPMMR, vị thế mở và vị thế đóng cùng đường nguồn. Không dùng công thức cổ phiếu, không cộng SSI/VSDC như các khoản độc lập, không tự quy đổi đơn vị của ratio hay P/L. Hệ số hợp đồng và giá đánh dấu chưa được xác minh nên các phép định giá phái sinh để chưa biết. Lưu snapshot cổ phiếu không áp cho phái sinh; bản nguồn được giữ trong capture.

## Capture riêng tư

SSI capture loại credential/token nhưng **vẫn chứa số tài khoản và dữ liệu tài chính**. Đây là dữ liệu debug riêng tư, không phải dữ liệu đã ẩn danh. Thư mục capture và `.runtime` được Git bỏ qua; API đọc capture yêu cầu khóa debug server và không công khai trong UI. Không gửi hoặc dùng capture này làm fixture công khai. UI cung cấp nguồn và đối soát, không trả toàn bộ raw capture.

Giao diện đổi tiểu khoản phải xóa kết quả cũ trong lúc chờ, khóa query theo session/tài khoản, hủy request đã lỗi thời và kiểm tra danh tính trong response. Các trường mở rộng chỉ hiển thị khi nguồn có cung cấp; nhãn không tự gán ý nghĩa kinh tế cho field chưa được SSI định nghĩa.
