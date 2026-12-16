# Tổng hợp cuối từ bằng chứng News và SSI

Web và Telegram dùng chung `POST /api/v1/query/stream`; kết quả cuối đi qua bộ tổng hợp có cùng các ràng buộc. Luồng market đơn lẻ cũng đi qua bước này, thay cho việc viết lại dữ liệu SSI bằng một prompt không kiểm tra đầu ra.

## Cấu hình

Trong `.env` ở thư mục dự án, đặt `GEMINI_API_KEY`, `LLM_ENABLED=true` và chọn `GEMINI_MODEL`. Không đưa khóa vào chat, tham số URL hay báo cáo kiểm thử. Khởi động lại backend sau khi thay cấu hình. Endpoint `/api/v1/query/gemini/status` chỉ hiển thị trạng thái hoạt động, model và giới hạn gọi.

Model là tùy chọn. Khi thiếu bằng chứng, model tắt, lỗi, hết ngân sách hoặc đầu ra bị từ chối, hệ thống trả bản tổng hợp theo quy tắc cùng cảnh báo. Không dùng dữ liệu mẫu thay dữ liệu SSI thiếu. Khi người dùng ghim `as_of` hoặc snapshot mà nhánh SSI trực tiếp chưa có bằng chứng lịch sử tương ứng, hệ thống từ chối lấy giá hiện tại để thay thế.

## Ranh giới kiểm chứng

- Model nhận projection của các nhận định đã chọn, đoạn nguồn và số liệu SSI; không được sửa các claim canonical.
- Đầu ra cấu trúc gồm đoạn trả lời, ID bằng chứng và vai trò trả lời/phân tích có điều kiện. Server gắn nguồn từ ID, không nhận URL do model tạo.
- Kiểm tra xác định đối chiếu số, ngày, thực thể, trạng thái, ID citation và độ phủ. Một lượt model kiểm tra ngữ nghĩa bổ sung có thể từ chối câu diễn giải thiếu hỗ trợ. Lượt này không phải kiểm chứng độc lập và không chứng minh tin là đúng.
- Suy luận ảnh hưởng được phân biệt với sự kiện nguồn; không khẳng định quan hệ nhân quả giá hoặc mục tiêu giá khi nguồn không hỗ trợ.
- Giới hạn hai lượt model, timeout từng lượt, ngân sách dữ liệu và đầu ra. Cache theo phiên bản prompt, model, câu hỏi, phiên bản bằng chứng và ngữ cảnh; chỉ lưu đầu ra đã qua kiểm tra.

## Kiểm thử model thật

`backend/scripts/check_grounded_llm.py` dùng corpus tin công khai đóng băng. Runner kiểm tra hash corpus, độ nguyên vẹn claim, quote/offset/hash/URL và lookahead; ghi model, số case được chấp nhận và độ trễ. Không gọi tìm kiếm live hoặc sửa corpus. Tối đa ba câu hỏi mỗi lần chạy. Bộ kiểm tra này là smoke/regression, chưa phải bộ nhãn chuẩn do con người đánh giá.

Từ thư mục backend, bật `LLM_ENABLED=true` chỉ cho tiến trình kiểm thử rồi chạy runner với `--corpus ../artifacts/evaluations/news-core-20261008/corpus.json --output ../artifacts/evaluations/llm-telegram-20261008/real-model-smoke.json`. Báo cáo không chứa khóa. Dùng `--limit 1` để kiểm tra một câu trước.

Các cảnh báo `news_final_synthesis_llm`, `news_synthesis_cache_hit`, `news_final_synthesis_rules`, `news_final_synthesis_unavailable` và `news_final_synthesis_rejected` phân biệt chế độ trả lời. Không báo “đã dùng model” nếu thực tế đã fallback. Các category từ chối phục vụ chẩn đoán mà không ghi nội dung model vào log.
