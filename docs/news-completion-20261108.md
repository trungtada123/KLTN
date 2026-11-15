# Tin tức: chế độ nguồn, lịch sử sự kiện và worker RSS

Chu kỳ này hoàn thiện ba phần: giải thích đúng nguồn đã kiểm, chuẩn bị lịch
sử sự kiện thật để hỏi đáp, và thu RSS định kỳ khi không có người hỏi. Giữ
model, kiểm bằng chứng, giới hạn tài liệu và cơ chế bảo vệ dữ liệu lịch sử.
Không bổ sung dự đoán giá, backtest tin tức hoặc Telegram.

## Cách dùng

Khởi động web bằng `scripts/financial-r2/Start.ps1`, mở
http://127.0.0.1:5173/chat. Các ví dụ:

| Muốn làm gì | Câu hỏi ví dụ |
|---|---|
| Chỉ đọc dữ liệu đã có | Trong kho tin đã lưu, FPT có tin gì gần đây? |
| Cập nhật web | FPT có tin gì mới? |
| So với lần đọc trước | So với lần xem trước, FPT có gì mới trong kho đã lưu? |
| Xem một chuỗi sự kiện | Trong kho tin đã lưu, diễn biến FPT AI Factory hợp tác NVIDIA tại Việt Nam như thế nào? |
| Đối chiếu thay đổi | Phương án cổ tức năm 2024 của Hòa Phát đã thay đổi thế nào? |
| Dùng nguồn ở mốc quá khứ | Chọn thời điểm phân tích hoặc bộ snapshot đã lưu trên giao diện |

So sánh lần trước dùng bằng chứng của đúng hội thoại đã được kiểm quyền;
không lấy nội dung câu trả lời AI cũ làm sự thật mới. Nếu chưa có mốc đọc,
hệ thống nói rõ. Một nguồn được thu nhận hôm nay có thể có ngày đăng từ năm
trước; điều đó không chứng minh sự kiện vừa xảy ra. Nguồn cũ vừa được bổ sung
liên kết được phân biệt với một bài mới.

Đầu câu trả lời ghi nguồn thực tế: kho đã lưu, nguồn ở mốc đã chọn, cập nhật
web hoàn tất trong phạm vi đã kiểm, hay cập nhật chưa đầy đủ/không thực hiện
được. Nguồn lỗi không được diễn đạt thành “không có tin mới”. Nếu bản tổng
hợp AI lỗi hoặc không đạt kiểm bằng chứng, hệ thống ghi rõ đang dùng phản
hồi dự phòng và giữ phần có nguồn.

## Sáu chuỗi dữ liệu đã chuẩn bị

| Doanh nghiệp | Chuỗi | Cách hiểu đúng |
|---|---|---|
| FPT | AI Factory/NVIDIA, tháng 4–12/2024 | Công bố kế hoạch → giới thiệu cơ sở và lịch sẵn sàng dịch vụ; không suy ra doanh thu |
| FPT | Cổ tức tiền mặt năm 2024, tháng 3–4/2025 | Đề xuất → ĐHĐCĐ phê duyệt; không tự coi là đã chi trả |
| HPG | Cổ tức năm 2024, tháng 3–7/2025 | Phương án tiền mặt/cổ phiếu → sửa phương án → thông báo giao dịch cổ phiếu phát hành |
| HPG | Dung Quất 2, tháng 8–9/2025 | Chuẩn bị hoàn thành → công bố hoàn thành đồng bộ dự án |
| TCB | Cổ tức tiền mặt năm 2024, tháng 4–9/2025 | Phê duyệt → công bố triển khai và lịch thanh toán; không xác nhận thanh toán đã xảy ra |
| TCB | Sinh lời tự động 2.0, cuối 2024–9/2025 | Chương trình kích hoạt sản phẩm → thông tin giải thưởng/cập nhật sản phẩm; giải thưởng không chứng minh lợi nhuận |

Có 13 nguồn gốc được nhập, gồm nguồn doanh nghiệp và trích đoạn báo chí.
Quan hệ trong sáu chuỗi này được chuẩn bị có chọn lọc, kiểm bằng đoạn nguồn
và ít nhất hai dấu hiệu nhận diện chung. Đây không phải phép đo chứng minh
hệ thống tự phát hiện đúng mọi chuỗi sự kiện. Ba doanh nghiệp là phạm vi dữ
liệu demo, không phải danh sách giới hạn chức năng.

Ngày công bố và thời điểm thu nhận được lưu riêng. Các nguồn bổ sung hôm
nay không được xuất hiện trong kết quả mô phỏng thời điểm trước khi hệ thống
thực sự thu được chúng. Snapshot giữ nguyên phiên bản, đoạn trích và mã kiểm
tra nội dung. Một thay đổi chỉ về cách chú giải không được gọi là bài mới.

## Thu thập định kỳ

Worker độc lập với web và chỉ thu RSS; không gọi Gemini hoặc SearxNG.
Mặc định 30 phút/lượt, tối đa 16 tài liệu và deadline toàn lượt 60 giây,
bao gồm parser và database. Mỗi lượt chạy trong tiến trình con có giới hạn;
lượt lỗi được ghi lại và scheduler tiếp tục. Khóa chống chạy trùng tồn tại
suốt đời worker. PostgreSQL điều phối các lượt lưu trùng với live chat.

```powershell
& D:\KLTN\scripts\news-worker\Start.ps1
& D:\KLTN\scripts\news-worker\Status.ps1
& D:\KLTN\scripts\news-worker\Stop.ps1
```

Web không tự bật worker. Dừng RSS không dừng web/database. Muốn tìm web theo
câu hỏi, helper SearxNG vẫn cần chạy riêng theo `scripts/news-search/README.md`.
Xem [hướng dẫn worker](../scripts/news-worker/README.md) để đổi ngân sách,
đọc nhật ký, xác minh PID và dừng đúng tiến trình.

Nhật ký phân biệt bài ở URL mới, phiên bản nội dung/metadata mới, dữ liệu đã
dùng lại, bài bị loại và nguồn lỗi. RSS không tự tạo lịch sử vài năm và không
bảo đảm mọi công bố của mọi doanh nghiệp đều được thu đủ.

## Thêm lịch sử khác

Chuẩn bị manifest theo ví dụ `docs/demo-news-history-20261108.json`: ngày
nguồn có căn cứ, đoạn chứng minh, hai dấu hiệu nhận diện sự kiện ở từng mốc.
Chạy kiểm tải trước, chỉ thêm `--commit` sau khi xem receipt:

```powershell
wsl -d FinAgentFinalV1 -u root -- /root/.local/finagent-kltn-runtime/host-venv/bin/python /mnt/d/KLTN/backend/scripts/import_news_history.py --manifest /mnt/d/KLTN/docs/demo-news-history-20261108.json --output /mnt/d/experiments/news-history-check
```

Không sửa ngày thu nhận thành ngày đăng. Không lấy kết quả search snippet,
trang danh mục hay chữ ký số của PDF ảnh làm nội dung công bố. Nếu nguồn
không đọc được, ghi là chưa thu được; không bịa đoạn thay thế.

## Phạm vi nghiệm thu

Bộ khóa trước gồm 12 tình huống tin tức và 2 ca hồi quy giá/BCTC. Kiểm giả
lập lỗi dùng database riêng; nguồn giả không được nhập vào database thật.
Kết quả HTTP/SSE, nguồn đã tải, vận hành định kỳ và nghiệm thu human được
phân biệt trong báo cáo; không lấy số ca chức năng để gọi là accuracy.

Chi tiết được lưu tại `D:\experiments\news_completion_20261108`: protocol,
source ledger, outputs đã khóa, bảng review và biên nhận worker. Một câu dài
kèm yêu cầu kiểm nguồn vẫn có thể tìm hụt bài; câu trả lời lịch sử có thể dài
vì kèm cả tin liên quan. Giới hạn Top8 có thể bỏ một mốc trung gian và sẽ báo
lịch sử chưa đầy đủ. Đây là giới hạn còn lại của bản pilot có người review.

Không cần đổi `.env`, model hoặc database schema để tắt worker. Để quay lại
mã trước, dùng Git sau khi bảo toàn thay đổi local; không xóa kho tin, quota
ledger, snapshot hoặc các bản R2 đã đóng gói.
