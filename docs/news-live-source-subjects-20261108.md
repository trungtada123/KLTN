# Tìm tin mới theo chủ thể

Khi ứng dụng ở chế độ cập nhật, “TIN tức mới nhất của nvidia” và “NVIDIA có
tin gì mới?” đi qua News Agent, tìm RSS/search, đọc bài gốc, lưu nguồn rồi
mới chọn bằng chứng. Đọc kho là bước đầu, không phải giới hạn của chế độ này.
“Chỉ dùng kho tin đã lưu” và mốc quá khứ/snapshot vẫn không thu web hiện tại.

NVIDIA Newsroom/Blog được thêm trong registry nguồn, dùng feed chính thức
https://nvidianews.nvidia.com/rss.xml, cùng origin group `nvidia`. Tin được
lưu excerpt tối đa 2.000 ký tự với URL, hash, ngày đăng và thời điểm thu thực tế.
Không tự gán nguồn quốc tế thành Việt Nam. Tên công ty cụ thể ngoài universe
trong nước có thể tìm nguồn quốc tế; bộ lọc cho doanh nghiệp Việt Nam và vĩ
mô mặc định vẫn giữ yêu cầu liên hệ phù hợp.

Các chữ framing viết hoa như TIN không còn thành mã cổ phiếu. Query search
nhóm đầy đủ OR domain, redirect bảo toàn dấu / khi tải nhưng canonical ID
lưu kho không đổi. Nguồn vẫn chịu HTTPS, DNS công khai, robots, hạn mức tải,
ngày có căn cứ và kiểm đoạn trích.

Nguồn ngoài registry chưa tự động được đọc. Muốn thêm publisher khác, khai
báo nguồn/nhóm sở hữu, domain/feed, chính sách lưu, subject aliases và phạm vi
quốc gia trong `backend/app/contexts/news/infrastructure/sources.py`, rồi
kiểm tải và truy xuất. Không bỏ allowlist để giải quyết một ca không có tin.

Biên bản thực thi: `D:/experiments/news_external_query_20261108/report.md`.
Lượt API thật chọn sáu bài, năm bài từ NVIDIA vừa thu; bản tổng hợp AI của
câu gốc dùng fallback trích đoạn và còn tiếng Anh. Đây chưa phải bảo đảm phủ
mọi tin trên web. Không đổi model, `.env`, dữ liệu BCTC hoặc schema database.
