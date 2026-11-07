# Chạy hệ thống chính có Báo cáo tài chính R2

Các script này chạy **mã nguồn trong repo hiện tại**, không chạy bản chụp ứng dụng ở thư mục exports. Chat dùng cổng 5173; backend dùng cổng 8000. Backend Python 3.12 và worker Python 3.11 cùng chạy trong WSL để mở được cùng PDF và vùng nguồn. Frontend vẫn chạy bằng Node trên Windows.

## Trên máy đã chuẩn bị

Trước lần chuyển launcher, dừng đúng bản chính đang dùng cổng 8000/5173 bằng script dừng của bản đó. Dừng bản chụp R2 nếu đang chạy để tránh hai worker cùng nạp BGE lên GPU 4 GB. Không tắt PostgreSQL. Script dưới đây từ chối chiếm cổng của ứng dụng khác, không tự tắt ứng dụng theo tên.

```powershell
& 'D:\KLTN\scripts\financial-r2\Start.ps1'
```

Mở `http://127.0.0.1:5173/chat`. Đợi worker báo sẵn sàng rồi hỏi BCTC. API healthy chưa đồng nghĩa model đã nạp xong hoặc Gemini đang phục vụ tốt.

Để dùng tìm tin mới trên máy này, khởi động thêm helper riêng (đã cài):

```powershell
& 'D:\KLTN\scripts\news-search\Start.ps1'
```

Helper dùng SearxNG cùng commit với compose news, chạy riêng trong WSL cổng localhost8888; không yêu cầu Docker Desktop. Lần dựng máy khác cần `-Bootstrap` và dependencies theo [hướng dẫn helper](../news-search/README.md). Không chạy đồng thời helper và container cùng cổng8888. Dừng web không tự dừng helper; dùng `scripts/news-search/Stop.ps1` khi muốn dừng riêng. Câu hỏi “tin đã lưu” hoặc thời điểm lịch sử không chạy tìm kiếm bên ngoài; chế độ live vẫn có thể báo giới hạn nếu một nguồn lỗi.

```powershell
& 'D:\KLTN\scripts\financial-r2\Stop.ps1'
```

Lệnh dừng chỉ dừng frontend/backend do chính launcher ghi nhận, gồm worker con trong nhóm process riêng của backend. Nó đợi cả worker thoát, không chỉ đợi API thoát; nếu cần buộc dừng thì kiểm lại các process đã xác minh trước khi gửi tín hiệu. Database được giữ. Nếu ID process đã được hệ điều hành dùng lại hoặc không còn đủ căn cứ sở hữu nhóm process, script báo cần kiểm tra và không gửi tín hiệu sang ứng dụng khác.

## Cấu hình và dữ liệu

- `.env` gốc tiếp tục cấp PostgreSQL, SSI, tin tức và LLM cho hệ thống chính. Launcher không ghi `.env`, không đổi các chế độ thị trường/tin tức/model. Kho tin viết dạng UNC Windows được dịch thành đường dẫn Linux tương ứng trong tiến trình WSL.
- Cấu hình máy có thể đặt ở `scripts/financial-r2/local/machine.json`, dựa theo `machine.example.json`. Các đường dẫn Python/cache/assets trong JSON là đường dẫn Linux của WSL. File này chỉ chứa đường dẫn và lựa chọn công khai, không chứa API key/mật khẩu; thư mục `local` được Git bỏ qua.
- Lần đầu cần `worker` của gói `KLTN_BCTC_R2_20261107` tại đường dẫn `assets_release`. Bootstrap kiểm SHA-256 của đúng 7 assets đã đo, giải nén catalog có kiểm đường dẫn và manifest, rồi lưu ở `home` riêng. Các lần sau dùng bộ assets đã staged và xác minh lại, không cần dùng source ứng dụng trong gói exports.
- Backend dùng `FINANCIAL_REPORTS_ENABLED`, `FINANCIAL_REPORTS_UNIFIED_CHAT_ENABLED`, `FINANCIAL_REPORTS_PREWARM` và fast path trong **môi trường tiến trình**. Mặc định trong Settings vẫn tắt. Exact index được kiểm bằng hash và đối chiếu manifest nguồn.
- Khóa BCTC lấy theo thứ tự: `FINANCIAL_REPORTS_GEMINI_API_KEY` đã cấu hình, file riêng được `gemini_env` trỏ tới, rồi khóa Gemini của Settings gốc. JSON và source không chứa khóa. Đặt `gemini_env: null` nếu muốn chỉ dùng khóa trong cấu hình gốc.
- Database cần chạy sẵn và có migration `0015_conversation_history`. Preflight kiểm kết nối/schema nhưng không migrate, reset, tạo mới hoặc đổi mật khẩu database. Nó không chuyển sang fixture nếu database lỗi.
- Các virtualenv, model cache, assets đã staged, log riêng và credentials không được đóng vào commit. Máy khác cần dựng Python 3.12/3.11, dependencies backend/worker, Node và cache BGE theo gói bàn giao rồi đổi `machine.json`.

Worker dùng stdin/stdout nội bộ, không có cổng HTTP riêng để mọi ứng dụng cùng gọi. Mỗi backend giữ worker và phiên làm rõ riêng; không chia sẻ worker giữa bản gốc và bản chụp.

## Tắt BCTC / quay lui vận hành

```powershell
& 'D:\KLTN\scripts\financial-r2\Rollback.ps1'
```

Lệnh này dừng đúng bản đang quản lý rồi mở lại **cùng source, cùng branch** với BCTC tắt. Nếu dừng lỗi thì không tiếp tục khởi động. Nó không reset/switch Git hoặc xóa dữ liệu. Có thể chạy `Start.ps1 -DisableFinancialReports` sau khi dừng để đạt cùng kết quả. Muốn bật BCTC lại: Stop rồi Start bình thường.

Nếu frontend mới khởi động thất bại, Start dọn các process vừa tạo trong chính lượt đó. Backend/frontend đang được tái sử dụng từ lượt trước không bị dừng như một phần dọn lỗi này.

Launcher không bật Telegram, Cloudflare Tunnel, worker thu thập định kỳ, gửi OTP hoặc giao dịch. Những phần đó cần quy trình riêng; sự hiện diện của cấu hình SSI không chứng minh đã có phiên Trading.

## Trước khi bàn giao

Kiểm một câu giá/tin đã lưu trên chat thường; hỏi BCTC rõ và mơ hồ; mở trích dẫn; tải lại lịch sử; thử sai quyền; tắt BCTC rồi xác nhận chat thị trường/tin vẫn chạy. Phân biệt lỗi có sẵn ở bản gốc với lỗi mới do tích hợp. Không dùng cache hoặc fixture để gọi một lượt chưa lấy được dữ liệu live là đã đạt.
