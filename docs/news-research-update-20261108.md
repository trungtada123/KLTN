# Tin tức: điểm tin, diễn biến và điều cần theo dõi

Đã cập nhật trên nhánh `feature/bctc-r2-main-20261107`, nối vào chat hiện có. Không thêm trang riêng, đổi model, TopK hoặc cơ sở dữ liệu.

## Hành vi đã bàn giao

| Câu hỏi | Cách trả lời |
|---|---|
| Tin mới/gần đây | Điểm tin theo nguồn, ngắn hơn bản tổng hợp cũ; không bắt mọi câu thành báo cáo nhiều phần. Giữ bài gốc và nút bằng chứng. |
| Diễn biến/thay đổi | Tìm mốc nguồn cũ và mới của cùng sự kiện, sắp theo ngày đăng. Mốc trước được ghi là lịch sử. Giữ kế hoạch, điều chỉnh, thực hiện và hủy riêng biệt. |
| Ý nghĩa/ảnh hưởng | Trình bày dữ kiện có nguồn rồi phân tích có điều kiện, nêu công bố/chỉ tiêu cần theo dõi. Không biến tin tốt thành lợi nhuận đã tăng hoặc khuyến nghị giao dịch. |
| So với lần xem trước | Lấy snapshot/thời điểm từ lượt tin thành công trước trong **đúng hội thoại có quyền**. Thiếu mốc thì nói rõ và vẫn tóm tắt nguồn hiện có. Không lấy câu trả lời cũ làm bằng chứng mới. |

Nhận diện nhu cầu truy hồi dùng các dấu hiệu tác vụ chung; model tổng hợp vẫn đọc nguyên câu hỏi và các fact đã kiểm. Đây chưa phải một lượt AI riêng để phân loại mọi cách nói. Bản dự phòng không gọi thêm model; số lượt tổng hợp/kiểm ngữ nghĩa tối đa giữ theo hệ thống hiện có.

## Các ràng buộc được giữ

- Nhánh điểm tin thông thường vẫn ưu tiên bản mới nhất, trạng thái còn dùng được và giới hạn theo sự kiện/nguồn. Chỉ nhánh diễn biến mới lấy thêm bản cũ làm mốc lịch sử trong cùng ngân sách tài liệu.
- Liên kết dựa vào event/quan hệ nguồn đã xác minh, revision cùng URL hoặc mã chương trình/dự án/hợp đồng rõ trong nguồn, cùng doanh nghiệp và người giao dịch khi có. Bài nêu nhiều mã không làm cầu nối để gộp dự án. Chỉ chung mã cổ phiếu hoặc cùng tháng không đủ.
- Nguồn/annotation được biết sau `as_of` không dùng để trả lời như đã biết trước đó. Ngày đăng, ngày cập nhật, ngày thu nhận và ngày sự kiện khác nhau.
- Nguồn mới vào kho sau lần đọc không tự có nghĩa sự kiện mới xảy ra. Không thấy cập nhật không đồng nghĩa kế hoạch đã dừng/chưa thực hiện.
- Thay đổi số giữa kế hoạch cũ và kết quả mới không tự là mâu thuẫn. Nguồn đồng thời bất đồng vẫn giữ cảnh báo và từng giá trị.
- Giữ kiểm quote/offset/hash/URL, số/ngày/chủ thể, trạng thái, độ phủ nguồn, semantic review và chặn khẳng định nhân quả giá không có căn cứ. Đổi cache prompt thành `news-final-v8` để không dùng nhầm bản tổng hợp cũ.

## Kết quả kiểm tra

Chốt **12 ca tin tức trước sửa**, dùng cùng nguồn và thời điểm cho bản trước và hai ứng viên. Có 4 ca dùng bài thật đã lưu, 8 ca dùng dữ liệu giả lập có nhãn để kiểm tình huống hiếm. Candidate B đạt 12 yêu cầu hành vi trong bộ khóa; **đây không phải 100% accuracy LLM trên 12 câu thật**. Các ca giả lập không được nhập vào kho live.

Các tình huống đã đối chiếu gồm đăng ký10 triệu→thực mua6 triệu và lý do; kế hoạch tháng12/2026→dời3/2027→hủy cùng một nhà xuất bản; hai dự án cùng công ty không được gộp; mâu thuẫn100/120 tỷ; nguồn biết sau cutoff; thiếu mốc đọc trước; thiếu lịch sử; phân tích hợp đồng/giải thưởng; dịch vụ lỗi. Những số này là dữ liệu kiểm thử giả lập, không phải công bố của FPT.

Kiểm luồng thật qua cùng API SSE của chat:

- Điểm tin, so với lần đọc thuộc hội thoại, chưa có lần đọc trước và ý nghĩa AI Factory đều có nguồn, không lỗi HTTP. Lượt snapshot cuối mất khoảng3,5–5,4 giây cho bốn câu tin.
- Kiểm thêm live: điểm tin khoảng15,6 giây, đối chiếu sau đó khoảng15,3 giây. Không có bài mới thêm ở lượt live này; không gọi việc dùng lại bài là đã phát hiện tin mới. Vietstock RSS vẫn cảnh báo.
- Có lượt model bị kiểm số từ chối và dùng tổng hợp dự phòng; giữ cảnh báo. Không tính fallback là LLM đã tổng hợp thành công.
- Giá HPG vẫn trả dữ liệu SSI; SHS vẫn trả17.333.232.799.014 đồng, mở đúng ô PDF trang9. Thời gian khoảng0,3 giây của SHS là đường tra ô, không phải tốc độ mọi câu BCTC.
- Tổng20 lần gọi model thật trong toàn chu kỳ, một lượt discovery live; không chạy bù chọn lọc để xóa lỗi. Có8 request tìm kiếm bên trong lượt discovery, khác với8 lượt hỏi.

Kiểm phần mềm: **893 backend PASS, một FAIL cũ**, frontend **55/55 PASS**, build/TypeScript/lint đạt. Test còn lỗi là `test_discovery_limits_are_visible_while_stored_evidence_is_used`, đã tái hiện trên source trước các lượt sửa tin tức. Không tuyên bố toàn bộ suite xanh. Build còn cảnh báo kích thước bundle vốn có.

Controlled FastAPI còn kiểm collector timeout + model503: giữ nguồn/bản dự phòng, không gọi lại model; PIT không đọc tin biết sau cutoff; luồng giá và quyền PDF BCTC giữ nguyên. Chấm nội dung/nguồn có AI hỗ trợ, **chưa human nghiệm thu**. Kiểm trình duyệt tương tác chưa chạy lại do quyền điều khiển trình duyệt đang tắt; lần này giữ nguyên frontend đã có link bài gốc.

## Dùng thử và kiểm lại

Mở [chat chính](http://127.0.0.1:5173/chat). Cùng một cuộc trò chuyện, có thể hỏi:

1. `FPT có tin gì mới?`
2. `So với lần xem trước, FPT có gì mới?`
3. `FPT AI Factory được vinh danh thì có ý nghĩa kinh doanh gì, cần theo dõi thêm điều gì?`

Câu2 có thể trả rằng chưa có nguồn mới sau mốc đọc. Đó là kết quả hợp lý nếu kho chưa cập nhật, không phải lỗi. Để kiểm thiếu mốc, hỏi câu2 trong hội thoại mới.

Khởi động/dừng vẫn theo [hướng dẫn R2](../scripts/financial-r2/README.md) và [helper tìm kiếm](../scripts/news-search/README.md). Không sửa `.env`, migration hoặc nguồn dữ liệu đã chốt. `Rollback.ps1` chỉ tắt BCTC, **không** hoàn tác bản sửa tin tức; source trước mốc này là commit `ce27e91`, dùng checkout riêng khi cần đối chứng.

Kiểm hồi quy không gọi provider, với dependencies dev của backend đã cài:

```powershell
Set-Location D:\KLTN
& .\backend\.venv\Scripts\python.exe .\backend\scripts\check_news_research.py
```

Lệnh này kiểm54 ca source/history/synthesis bằng fixture, không đọc `.env` riêng, không chứng minh provider thật luôn sẵn sàng.

## Giới hạn và điểm kết thúc

Chọn Candidate B cho pilot, dừng chu kỳ hai ứng viên ở đây. Những lần kiểm lại Candidate B sửa lỗi triển khai/guards, giữ toàn bộ outputs trước đó; không gọi chúng là các cấu hình model/retrieval mới.

Liên kết còn bảo thủ: dự án chỉ có tên tự do, bài bị cắt mất tham chiếu hoặc giao dịch không rõ đợt/người có thể chưa nối được. Kho thật hiện chưa chứng minh đầy đủ nhiều chuỗi cập nhật dài; ca ba mốc chủ yếu được kiểm có kiểm soát. Trả lời dự phòng có thể dài hơn bản do model tổng hợp. Cách hỏi ngoài dấu hiệu đã kiểm vẫn có thể cần cải thiện, không cam kết mọi câu tự nhiên đều đúng.

Chưa thêm dự đoán giá, chiến lược tin tức, Telegram alert hoặc thu thập định kỳ. Các phần đó là việc riêng sau mốc này.

Trên máy này, mở `D:\experiments\news_evolution_20261108\index.html` hoặc `report.md` để xem bảng từng ca, baseline, các lỗi trung gian, khóa outputs, source ledger và log. [Review rút gọn trong lịch sử Git](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/news-research-20261108.json) giữ kết quả và giới hạn cùng source.
