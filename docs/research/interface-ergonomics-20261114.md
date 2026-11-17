# Cải thiện trải nghiệm Astro Fi — 14/11/2026

## Mục đích và căn cứ

Ưu tiên ba việc: tìm cổ phiếu, đọc dữ liệu và chuyển sang nghiên cứu/backtest.
Giữ nhận diện Astro Fi hiện tại, dùng nền trung tính, điểm nhấn xanh và phân cấp
chữ rõ ràng. Màu tăng/giảm có thêm dấu và mũi tên để không chỉ phụ thuộc màu.

Căn cứ thiết kế:

- [WCAG 2.2](https://www.w3.org/TR/WCAG22/): tương phản, reflow, bàn phím và focus.
- [W3C: kích thước mục tiêu thao tác](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html): tối thiểu 24 CSS px hoặc khoảng cách/ngoại lệ phù hợp; các ô nhập và nút chính trên điện thoại hướng tới 44 px.
- [React: lazy và Suspense](https://react.dev/reference/react/lazy): tải mã màn hình theo nhu cầu, có trạng thái chờ.

Đây là cải thiện dựa trên kiểm tra giao diện và hướng dẫn công khai, chưa phải
nghiên cứu người dùng bằng tuyển mẫu, cũng không phải chứng nhận toàn bộ WCAG.

## Vấn đề và thay đổi

| Vấn đề quan sát | Thay đổi |
|---|---|
| Trạng thái vận hành và snapshot chiếm phần đầu trang thị trường | Đặt tổng quan gọn, tìm kiếm và bảng mã trước; snapshot và vận hành phía sau, có lối tắt |
| Bảng nhiều cột làm người dùng mất mã đang xem | Cột mã và tiêu đề cố định trong vùng cuộn; bảng không kéo dài toàn trang |
| Điện thoại phải vuốt qua tên doanh nghiệp mới thấy giá | Ưu tiên mã, giá và thay đổi; tên đầy đủ vẫn có trong hồ sơ |
| Ô chọn mặc định quá nhỏ, chữ và số thiếu nhất quán | Ô nhập/chọn tối thiểu 44 px, số căn phải và dùng tabular numerals, khoảng cách thống nhất |
| Không rõ tìm kiếm rỗng phải làm gì | Có thông báo và nút xóa bộ lọc; lỗi đọc dữ liệu có nút thử lại |
| Hồ sơ có mã trạng thái và tên trường kỹ thuật khó hiểu | Nhãn tiếng Việt, chỉ báo có tên dễ đọc; revision/thời điểm nhận nằm trong phần nguồn mở rộng |
| Form backtest lệch hàng và khó theo dõi | Hai cột trên desktop, một cột trên điện thoại, nút chạy rõ ràng ở cuối |
| Trạng thái rỗng danh mục thiếu tiêu đề trang | Giữ tiêu đề và mô tả công việc ngay cả khi cần kết nối tài khoản |
| Tên mô hình chiếm vị trí chính trên chat | Hiển thị chức năng trợ lý; giữ trạng thái khả dụng |
| Mọi màn hình tải cùng gói JavaScript | Tách route bằng lazy/Suspense, trì hoãn mã biểu đồ khi chưa cần |

## Bảo toàn ý nghĩa dữ liệu

Không đổi công thức, snapshot, phạm vi cổ phiếu hay cơ chế ETL. Kết nối nguồn
chưa nhận giá vẫn được ghi rõ; giá đóng cửa không được trình bày như tick mới.
Cảnh báo dữ liệu thiếu, dòng cách ly, hash và receipt vẫn truy cập được.

## Kiểm chứng có thể chạy lại

Kết quả lượt kiểm cuối: **35 tổ hợp màn hình/kích thước/giao diện đạt**, **7 thao tác
đạt**, không lỗi JavaScript được ghi nhận. Tất cả token chữ được kiểm trên nền
surface đạt ít nhất 4,5:1; thấp nhất ở giao diện sáng khoảng 5,02:1, tối khoảng
8,25:1. **96 frontend test đạt**, production build đạt và **23 kiểm tra thị trường /
snapshot / backtest đạt**. Phần danh mục kiểm trạng thái chưa đăng nhập tài khoản;
không suy rộng thành đã kiểm mọi số dư/vị thế SSI thật.

Ứng dụng đang chạy ở `http://127.0.0.1:5173`:

```powershell
pnpm.cmd --dir frontend test
pnpm.cmd --dir frontend build
node scripts/qa/check_workspace_ui.mjs
node scripts/qa/check_full_market_browser.mjs
```

`check_workspace_ui.mjs` chụp 7 màn hình (thị trường, hồ sơ FPT, backtest,
chat, danh mục, tin và kết nối) ở desktop 1440 px, mobile 390 px, narrow 320 px,
tablet 768 px và desktop tối. Kiểm tràn ngang toàn trang, nhãn ô nhập, tiêu đề,
độ rộng thẻ tổng quan, vị trí tìm kiếm và giá nhìn thấy trên điện thoại.
Kiểm tương phản các token chữ chính, phụ, mờ, tăng và giảm trên nền surface.
Kiểm thao tác bàn phím, lọc sàn, tìm kiếm, xóa lọc, mở hồ sơ, lưu giao diện và
menu điện thoại. Không gửi chat, OTP, lưu khóa hoặc lệnh giao dịch.

Bằng chứng: `artifacts/qa/workspace-ui/report.json` và các ảnh trong cùng thư mục.
Kiểm biểu đồ/backtest dùng cùng snapshot: `artifacts/qa/full-market-browser/report.json`.
Các phép đo tương phản token không thay thế kiểm tra tất cả cặp màu, trạng thái
và trải nghiệm với trình đọc màn hình. Dữ liệu tài khoản đã đăng nhập thực tế
không được dùng trong lượt kiểm giao diện này.

Build đã giảm entry JavaScript từ khoảng 1.603 kB xuống 238 kB (gzip khoảng
75 kB); đây là kích thước entry, không phải toàn bộ tài nguyên của một phiên.
Gói biểu đồ dùng chung còn khoảng 1.118 kB và vẫn có cảnh báo chunk lớn.
