# Cập nhật độ ổn định BCTC và tin tức — 07/11/2026

Nhánh: `feature/bctc-r2-main-20261107`. Mục đích là sửa ba nhóm lỗi đã xác minh trong lượt người dùng thử, giữ nguyên Top5, embedding, model và bộ báo cáo. Bản này dùng cho pilot nội bộ có đối chiếu nguồn; chưa có kết luận production.

## Đã thay đổi

| Phần | Thay đổi | Bằng chứng chạy thật |
|---|---|---|
| Đầu vào BCTC | Yêu cầu dẫn nguồn ở cuối câu không làm mất đường tra ô. Có thể bỏ “của”/đơn vị khi nguồn đã xác minh đơn vị. Giữ nguyên kỳ, chỉ tiêu, bảng, phạm vi và phép tính. | Hai cách hỏi tổng tài sản SHS cùng dẫn ô trang 9; hai cách hỏi phải thu HPG cùng dẫn ô trang 7. Không gọi Gemini ở bốn lượt này. |
| Phản hồi BCTC | Câu chính sách rõ với metadata nguồn phù hợp có thể đi thẳng đến đọc nguồn. Tách đầy đủ/một phần/chưa đủ nguồn/dịch vụ gián đoạn. | Chính sách hàng tồn kho HPG và định nghĩa tiền SAWACO dùng một lần gọi model. Câu tài sản + số nhân viên trả phần tài sản có nguồn, nói rõ phần nhân viên chưa xác minh; UI mở đúng PDF. |
| Tin tức | Khôi phục SearxNG riêng ở localhost8888; thống nhất nhận diện tin đã lưu/live và alias doanh nghiệp. | HPG: 5 bài mới vào kho, 3 có ngày, 3 mới được dẫn. Techcombank: 6 bài mới có ngày, 3 mới được dẫn. Hai câu tin đã lưu không chạy discovery. |

Đường tra nhanh chỉ áp dụng khi xác định được duy nhất ô phù hợp và PDF/index khớp hash. Ngoài nhóm đó, câu hỏi vẫn dùng đường AI/RAG cũ; không có cam kết mọi cách hỏi đều nhanh như tra ô.

Trả một phần hiện đã chạy thật cho danh sách chỉ tiêu độc lập cùng ngày có ô xác minh. Contract partial của worker chỉ công bố những claim có citation khớp; chưa có bằng chứng worker tự tạo partial tốt cho mọi câu văn bản. Các đoạn tìm được khi lỗi dịch vụ được ghi là nguồn cần đối chiếu, không mặc nhiên thành đáp án đã xác nhận.

## Kết quả và giới hạn

- Bộ 24 ca: 14 BCTC, 6 tin tức, 4 luồng cũ. **24/24 kiểm contract có kiểm soát đạt**, không phải 24/24 câu hỏi model thật đúng.
- Runtime dùng 14 lần gọi model, kể cả lần lỗi, và 2 lần tìm tin mới. Không chạy lại application generation để chọn đáp án đẹp. Các retry HTTP nội bộ vốn có được giữ nguyên và được tính vào quan sát thực tế.
- Backend: **819 PASS, 1 FAIL**. Ca chưa đạt là `test_query_stream.py::test_discovery_limits_are_visible_while_stored_evidence_is_used` (fixture tin lưu không trả claims trong lần chạy hiện tại). Kiểm riêng đúng ca này trên source commit trước sửa, cùng môi trường cô lập, cũng lỗi tại cùng assertion; đã lưu `baseline_regression.log`. Frontend **55/55 PASS**, TypeScript và production build đạt. Không công bố toàn bộ kiểm thử đều xanh.
- Giá và câu nối tiếp, biểu đồ 1M/3M/1Y, lịch sử/quyền PDF và mô phỏng vẫn hoạt động trong lượt kiểm. Giá dùng cache tổng hợp; mô phỏng vẫn là `fixture-core-v0`. Không diễn giải chúng thành phép đo cold-path hoặc kiểm chứng backtest SSI thật.
- Không có baseline runtime mới trước sửa. Không lấy các kết quả trên để khẳng định accuracy tăng bao nhiêu hoặc p95 giảm bao nhiêu.

Hai ca thật vẫn chưa đạt:

1. HPG làm rõ loại lợi nhuận đúng, nhưng dịch vụ không hoàn tất sau lời làm rõ; yêu cầu đặt lại câu gốc và chưa có nguồn để mở ở lượt lỗi đó. Câu nối tiếp phụ thuộc không chạy.
2. Một cách hỏi phép trừ SHS tính đúng, có hai ô nguồn; cách diễn đạt khác vẫn trả trạng thái cần rà soát, chưa có kết quả tính. Không cộng trường hợp bị chặn này vào đáp án đúng.

Tin mới còn cảnh báo RSS/provider lỗi và bài thiếu ngày bị loại. Có lượt tổng hợp LLM bị kiểm số từ chối, hệ thống dùng lại trích đoạn/rule đã có. Khả năng tìm tin mới đã được chứng minh ở hai lượt, chưa chứng minh mọi nguồn và mọi chủ đề luôn sẵn sàng.

Output được khóa trước review và giữ cả các lượt lỗi. UI partial lượt đầu observer timeout; diagnostic riêng sau đó mở đúng PDF. Hai kết quả được giữ riêng. Chấm nguồn/nội dung có AI hỗ trợ, chờ human nghiệm thu.

## Chạy trên máy hiện tại

```powershell
& 'D:\KLTN\scripts\news-search\Start.ps1'
& 'D:\KLTN\scripts\financial-r2\Start.ps1'
```

Mở [chat](http://127.0.0.1:5173/chat). Worker cần nạp xong; API healthy không chứng minh Gemini đang phục vụ. Helper tin tức chạy độc lập, có [hướng dẫn cài/đóng](../scripts/news-search/README.md). Máy mới cần dựng môi trường theo [hướng dẫn hệ thống](../scripts/financial-r2/README.md), không chỉ sao chép hai script.

Các câu để kiểm lại:

- `Tổng tài sản SHS tại ngày 30/06/2025 là bao nhiêu đồng? Dẫn ô nguồn.`
- `Phải thu ngắn hạn của khách hàng HPG tại 30/06/2025 là bao nhiêu?`
- `Trong BCTC riêng HPG nửa đầu năm 2025, hàng tồn kho được xác định theo cơ sở nào?`
- `Tổng tài sản và số lượng nhân viên của SHS tại 30/06/2025 là bao nhiêu?`
- `HPG có tin gì mới trong 7 ngày qua? Dẫn nguồn và ngày đăng.`
- `Trong các tin HPG đã lưu, có sự kiện nào đáng chú ý? Dẫn nguồn và ngày đăng.`
- `Techcombank có tin gì trong 7 ngày qua? Dẫn nguồn và ngày đăng.`

Đóng bằng `scripts/financial-r2/Stop.ps1` và `scripts/news-search/Stop.ps1`. Các lệnh chỉ dừng process do launcher nhận diện, giữ database và cấu hình. `.env`, khóa dịch vụ và bản đóng băng R2 không bị sửa trong chu kỳ này.

`scripts/financial-r2/Rollback.ps1` **chỉ tắt BCTC trên cùng source**, không hoàn tác Git hoặc bản sửa tin tức. Source trước chu kỳ là commit `80ca19c8250454c690a7bbb6ef78ebb686dca090`; dùng checkout riêng nếu cần đối chứng, không reset thư mục còn thay đổi.

## Hồ sơ nghiệm thu

[Ma trận 24 ca và quyết định](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/r2-reliability-20261107.json) được lưu trong lịch sử Git. Trên máy chạy, dữ liệu thô, khóa SHA-256, giao thức, log kiểm thử và ảnh ở `D:\experiments\r2_reliability_20261107`; mở `index.html` hoặc `report.md`. Dữ liệu thô không chứa khóa phiên của người dùng và không được ghi đè bằng kết quả chấm.

Kết thúc chu kỳ ở phạm vi trên, không tiếp tục tăng TopK, đổi embedding/model hoặc sửa riêng từng câu. ETL PDF mới, FPT, Telegram và các dịch vụ giao dịch không nằm trong đợt này.
