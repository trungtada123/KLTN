# News và lịch sử chat — triển khai, nghiệm thu 08/10/2026

Hai ưu tiên đã triển khai: cải thiện việc chọn tin và tổng hợp cuối dựa trên bằng chứng; lưu hội thoại và xử lý câu hỏi tiếp theo bằng ngữ cảnh có giới hạn. Giao diện demo motion riêng chưa được đưa vào ứng dụng chính.

## News: hành vi đã thay đổi

- Lọc thực thể bằng nội dung chính và tiêu đề, tránh dùng các thẻ bài liên quan nhúng giữa bài làm bằng chứng liên quan. FPT Retail được nhận diện là FRT; nhắc địa danh TP.HCM không đủ để coi là tin cổ phiếu HCM. Metadata cũ trong snapshot không được viết lại để che lỗi.
- Tách các từ chỉ thời gian và cách hỏi chung khỏi yêu cầu liên quan từ vựng, tránh loại tin đúng chỉ vì bài không có chữ “ngày” hoặc “lưu ý”. Giữ bộ lọc knowledge-time và cửa sổ người dùng yêu cầu.
- Bước tổng hợp cuối chọn nhận định nổi bật, bảo đảm mỗi tài liệu/sự kiện đã chọn vẫn được thể hiện, giữ nhận định bắt buộc về mâu thuẫn, hủy, đính chính, giả thuyết và dữ liệu thị trường. Nhóm bài theo mã sự kiện thực có, không suy ra các tên miền là nguồn độc lập.
- Trình bày diễn biến, nguồn/ngày, giới hạn độ phủ và cơ chế ảnh hưởng có điều kiện. Dự báo tái cơ cấu chỉ số không thành xác nhận quỹ đã giao dịch; bài giá lịch sử không thành báo giá SSI hiện tại.
- Claim và đoạn nguồn gốc vẫn bất biến. Khi bật LLM Gateway, model được chọn và nhóm các fact có sẵn; output thiếu bằng chứng hoặc vi phạm ràng buộc bị từ chối và quay về tổng hợp theo quy tắc. Phiên bản prompt/cache đã tăng để không dùng lại bản tổng hợp cũ.
- Đoạn trích annotation cũ bị cắt giữa số như `30.000` hoặc `29.581` bị loại khỏi claim, metadata trạng thái/hiệu lực và bằng chứng về hiệu lực hiện tại. Giữ nguyên annotation và nội dung trong snapshot, không sửa dữ liệu quá khứ.

Pipeline lưu nguồn, phiên bản và snapshot hiện có được giữ lại. BM25 tiếp tục là mặc định; không bật dense/hybrid/reranker dựa trên bộ nghiệm thu này.

Việc tách đánh giá thành nhận định nguyên tử và kiểm tra trích dẫn tham khảo [FActScore](https://aclanthology.org/2023.emnlp-main.741/) và [ALCE](https://aclanthology.org/2023.emnlp-main.398/). Các kiểm tra hiện tại không phải phép đo đầy đủ của hai benchmark này.

## Hội thoại và ngữ cảnh hỏi tiếp

Migration `0015_conversation_history` thêm các bảng hội thoại/lượt hỏi vào PostgreSQL. API query thường và stream nhận thêm `conversation_id`, `client_turn_id` và header `X-Conversation-Key`. Client cũ không gửi các trường này vẫn dùng query API hiện có.

| API | Chức năng |
|---|---|
| `POST /api/v1/conversations` | Tạo hội thoại, tùy chọn tiêu đề |
| `GET /api/v1/conversations?offset=0&limit=50` | Danh sách theo capability, có total/has_more |
| `GET /api/v1/conversations/{id}` | Câu hỏi, câu trả lời, trạng thái và cấu hình đã lưu |
| `GET /api/v1/conversations/{id}?turns_offset=0&turns_limit=200` | Đọc một trang lượt hỏi cũ |
| `DELETE /api/v1/conversations/{id}` | Xóa hội thoại của capability hiện tại; từ chối khi có lượt đang chạy |

Capability ngẫu nhiên được giữ trong localStorage theo origin; backend chỉ lưu SHA-256. Khác capability không đọc được hội thoại và nhận 404. Response lịch sử có `Cache-Control: private, no-store` và `Vary: X-Conversation-Key`. Đây là cơ chế gắn với trình duyệt, chưa phải đăng nhập/tài khoản hoặc đồng bộ nhiều thiết bị. Xóa dữ liệu trình duyệt mất khả năng truy cập lịch sử; localhost và domain có capability riêng.

Một hội thoại chỉ có một lượt accepted/running bằng ràng buộc DB. `client_turn_id` chống xử lý lại: cùng ID và đúng input trả lại response đã lưu; thay input báo xung đột. Lượt lỗi/hủy phải gửi ID mới. Lượt bị gián đoạn quá 20 phút được đánh dấu hủy khi đọc/tiếp tục. Trace và evidence khôi phục từ DB sau khi backend restart.

Ngữ cảnh chỉ lấy từ tối đa 6 lượt thành công gần nhất, gồm thực thể, chủ đề, tác vụ, cửa sổ thời gian, `as_of`, pin snapshot và chế độ news. Câu trả lời cũ/toàn văn nguồn không được đưa vào làm bằng chứng cho lượt mới.

- “Còn VCB thì sao?” sau tin FPT thay mã thành VCB, giữ tác vụ và cửa sổ trước đó.
- Chuyển sang RSI hoặc hỏi nguồn/tác động được nhận diện bằng các mẫu tác vụ giới hạn; tham chiếu không rõ yêu cầu làm rõ.
- Cửa sổ tin khác với mốc biết thông tin `as_of`. Khoảng thời gian mới không tự xóa mốc lịch sử; yêu cầu chuyển về hiện tại được xử lý rõ ràng.
- Follow-up thực sự kế thừa effective `news_mode` nếu người dùng chưa chỉ định; explicit mode mới luôn thắng. Raw options giữ nguyên cho kiểm tra retry, effective options ở `request_context.resolved_options`.
- Giao diện khôi phục effective controls, kể cả giá trị null để xóa pin cũ. Snapshot trả về từ query live không tự biến thành pin cho lượt sau. Cuộc trò chuyện mới xóa controls cũ.

UI có lịch sử, cuộc trò chuyện mới, xóa, bản nháp khi điều hướng và khôi phục kết quả/bằng chứng. Với lượt đã lưu, UI nói rõ chi tiết tiến trình chưa lưu thay vì dựng lại log giả. Danh sách hội thoại có tải thêm; thread hiện hiển thị 200 lượt gần nhất và thông báo khi còn lượt cũ, chưa có nút tải lượt cũ trong thread.

## Bằng chứng nghiệm thu

Corpus cố định gồm 135 tài liệu công khai đã được lưu theo chính sách nguồn. Snapshot: `news-5979250231999a959c5c0fc2d851c1b205d86905bd6758c6e54fc87acb85cbdb`. Mốc đo: `2026-10-08T12:24:09.126053+00:00`. SHA-256 corpus: `4ddf498147f9411d292b391a005a686caa3f965248d32f886a350bef328f6362`.

| Kiểm tra | Kết quả |
|---|---|
| 15 câu hỏi thật trên cùng corpus, câu hỏi và `as_of` | Trước sửa 7/15; sau sửa 15/15 |
| Knowledge-time và trích đoạn nguồn đã lưu | 0 lookahead trong bộ kiểm tra; kiểm tra URL/hash/offset/quote qua |
| Backend unit suite | 420 test qua trong profile thử nghiệm riêng |
| Frontend unit suite | 41 test qua; lint và production build qua |
| Ruff phần thay đổi + structure check | Qua |
| API thật + restart | 3 lượt lưu/khôi phục; retry trả đúng response đã lưu; khác capability 404; private-cache headers đúng |
| Trình duyệt desktop/mobile | 17 assertions qua, 5 ảnh kiểm chứng, không có pageerror |
| Local/backend/domain | SSI live ready; domain `/chat` HTTP 200; domain health `ok` |

Thử trình duyệt dùng hội thoại QA riêng, gồm hai lượt FPT → VCB trước backend restart và một lượt HDBank qua UI sau restart. Kiểm tra reload, evidence, history, bản nháp, xóa controls khi tạo mới và mobile 390 px. Hội thoại QA và capability tạm đã được xóa; không dùng lịch sử của người dùng để thử.

Kết quả chi tiết: `artifacts/evaluations/news-core-20261008/improved.json`, `baseline.json`, `api-qa.json`, `news-api-qa.json` và `browser/qa.json`. Corpus và case hash nằm trong report. Baseline lưu output trước sửa; không phải bản đóng gói môi trường/code đầy đủ để tái chạy mọi phiên bản cũ.

## Cách chạy lại

Từ thư mục gốc dự án:

```powershell
& backend\.venv\Scripts\python.exe backend\scripts\check_news_core.py `
  --corpus artifacts\evaluations\news-core-20261008\corpus.json `
  --cases data\evaluation\news\core.real-20261008.json `
  --out artifacts\evaluations\news-core-20261008\improved.json `
  --baseline artifacts\evaluations\news-core-20261008\baseline.json
```

Runner không gọi web/LLM và exit 1 nếu một case thất bại. Case có kỳ vọng do agent xây dựng từ tin thật, `agent_review_pending_human`; không chỉnh kỳ vọng để che lỗi. Corpus/hash/mốc thời gian phải khớp khi so sánh baseline.

Backend suite chạy trong process riêng với `ALLOWED_HOSTS=localhost,127.0.0.1,testserver,app.trungai.io.vn`, `MARKET_DATA_MODE=fixture`, `QUERY_TRACE_MODE=fixture`, `CREDENTIAL_STORAGE_MODE=memory`, `SSI_LIVE_ENABLED=false`, `LLM_ENABLED=false`. Profile này không sửa `.env` hoặc chuyển ứng dụng live sang fixture. Frontend: `pnpm --dir frontend test`, `lint`, `build`; cấu trúc: `scripts/check_structure.ps1`.

## Giới hạn và bước đo tiếp theo

- Bộ 15 case là acceptance cơ học, không có human gold; không kết luận tăng Recall/nDCG, citation semantic correctness hay giảm fake news từ tỷ lệ này. Zero lookahead chỉ được chứng minh trên các đầu vào đã kiểm tra.
- Corpus có ít tài liệu cũ và không có hiệu lực from/to để xác nhận chính sách sáu tháng còn tác động. Case đó chủ động báo thiếu bằng chứng. Cần thêm tài liệu gốc, sửa đổi và diễn biến hiệu lực được gắn nhãn.
- Máy hiện tại chạy final synthesis theo quy tắc. Nhánh LLM được kiểm tra với gateway mô phỏng, chưa có đánh giá model live. Paraphrase tự do và phân tích tài chính mở cần validator/benchmark ngữ nghĩa trước khi nới ràng buộc.
- Nguồn chỉ đề cập doanh nghiệp trong một phần bài vẫn có thể ít giá trị hơn công bố trực tiếp. Cần đánh giá thủ công độ hữu ích, đa dạng sự kiện và chất lượng từng trích đoạn.
- Frontend production build còn cảnh báo bundle khoảng 1,58 MB; tối ưu tải theo trang là công việc riêng, chưa ảnh hưởng việc nghiệm thu chức năng này. Backend có deprecation warnings từ dependency hiện tại, không có test thất bại.
- Thực nghiệm chính cần hoàn thiện 60 case với development/holdout theo sự kiện/thời gian, ít nhất 20% gắn nhãn đôi, rồi mới quyết định hybrid/reranker theo các ngưỡng đã chốt.
