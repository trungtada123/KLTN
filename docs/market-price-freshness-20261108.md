# Chat giá SSI: chọn nguồn và thời điểm cập nhật

Ngày sửa: 08/11/2026. Phạm vi là chat ở cấu hình `MARKET_DATA_MODE=live`, `SSI_LIVE_ENABLED=true`; không chuyển nguồn, sửa `.env`, bật streaming hay thay model.

## Khi nào có dữ liệu mới?

- **Chat đọc theo yêu cầu.** Khi hỏi giá, backend gọi SSI nếu cache của đúng người dùng, mã và loại truy vấn đã hết hạn. Không có lịch tự tải chat mỗi 15 giây khi không ai hỏi.
- **Cache nội bộ tối đa 15 giây**, tính từ lúc đọc xong nguồn bằng đồng hồ monotonic. Giá gần đây, lịch sử theo khoảng ngày và nến theo phút có khóa riêng. Không lấy dữ liệu của khoảng này trả cho khoảng khác.
- **“Cập nhật lại giá …”, “làm mới giá …” hoặc `options.force_refresh=true`** bỏ qua cache nội bộ và đọc lại SSI. Điều này không xóa được cache của SSI.
- **SSI Securities Summary là nguồn tổng hợp.** Tài liệu SSI ghi dữ liệu summary/master data của ngày hiện tại có thể được cache phía nguồn tới một giờ. Gọi lại API không bảo đảm giá đổi ngay. Tham khảo: https://developers.ssi.com.vn/docs/sdk/python/service-classes#35-tổng-hợp-chứng-khoán-securities-summary
- **Câu hỏi ngay bây giờ/khớp lệnh hoặc một giờ cụ thể** thử nguồn nến một phút với timeout hữu hạn. Đây là giá nến, không gọi là tick khớp lệnh realtime. Nến cũ hơn năm phút được cảnh báo trễ. Thiếu nến đúng phút thì nói thiếu; không trả một giá đóng cửa ngày khác như thể đáp ứng đúng thời điểm.
- **Streaming và dashboard là đường riêng.** Lượt sửa này chưa nghiệm thu luồng giao dịch realtime trong giờ thị trường, không thay đổi worker dashboard hoặc phiên Trading/OTP.

Trong mọi câu trả giá đã đọc nguồn, giữ riêng: ngày giao dịch, thời điểm nến nếu có, lúc backend đọc nguồn và trạng thái cache. `available_at` là thời điểm nhận nguồn, không gán ngày giao dịch làm thời điểm hệ thống biết dữ liệu.

## Đã sửa gì?

1. Câu hỏi giá có chữ “mới nhất”, “hôm nay” hoặc “cập nhật” không tự thành truy vấn tin tức. Tin tức + giá vẫn giữ cả hai dịch vụ; BCTC giữ route riêng.
2. Câu hỏi ngày cụ thể truy đúng khoảng ngày; tương lai/ngày không hợp lệ được phản hồi rõ. Khoảng ngày không lấy toàn bộ lịch sử trả thay.
3. Giá mở cửa/cao nhất/thấp nhất/đóng cửa không hoán đổi. Số thập phân do nguồn trả về được giữ trong câu giá trực tiếp.
4. Nguồn tổng hợp đọc khoảng mười ngày cho giá gần nhất; câu lịch sử/chỉ báo giữ cửa sổ dài phù hợp. Duyệt đủ số trang được SSI công bố, kiểm lặp/trang rỗng/mâu thuẫn.
5. Kiểm mã thật trong hàng SSI, ngày, số hữu hạn, dữ liệu tương lai và hàng trùng mâu thuẫn. ISO datetime được đổi về ngày Việt Nam thay vì bỏ mất hàng mới.
6. Danh sách 50 mã trên dashboard không còn chặn một mã ba chữ được người dùng nhập rõ trong chat. Mã ngoài danh sách chỉ là ứng viên truy vấn; nguồn SSI phải trả đúng mã mới thành bằng chứng.
7. Câu nối tiếp giữ ý “đóng cửa” hay “hiện tại”, cùng ngày đã nêu. Trả lời tên mã sau câu hỏi thiếu mã được nối lại vào yêu cầu giá.
8. Câu tra một giá đã có dữ liệu đầy đủ được trả trực tiếp, không thêm vòng diễn đạt LLM. Các truy vấn phân tích rộng vẫn dùng đường tổng hợp hiện có.

## Kiểm tra và giới hạn

Kết quả trên máy: `D:\experiments\market_freshness_20261108`.

- `cases.json` và khóa: 12 câu đã chốt trước; giữ baseline và hai bản sửa A/B.
- `source_probe.json`: SSI trả dữ liệu công khai cho HPG/FPT/SHS và hai khoảng lịch sử FPT; không lưu token/auth payload.
- `candidate-b/raw.json`: toàn bộ 12 lượt API/SSE. `extra-final`: năm lượt hỏi thêm và hai lượt hồi quy tin/BCTC, báo riêng.
- `report.md`, `index.html`: xem từng câu, thời gian, nguồn và giới hạn.

Ngày chạy là Chủ nhật 08/11/2026; phiên 06/11 là phiên gần nhất trong dữ liệu SSI trả về. Không dùng kết quả này để tuyên bố giá realtime đã được kiểm trong phiên. Lịch nghỉ lễ không được tự dựng từ dữ liệu thiếu.

Các hạn chế ngoài lượt sửa: database snapshot có thể cũ nếu không nhập thêm; luồng dashboard có chính sách riêng; chưa hỗ trợ mọi câu tiếng Việt hoặc mọi cách viết mã; biên ngày một phía chưa rõ cần người dùng nêu từ/đến. Không tự chuyển sang fixture khi SSI lỗi. Mốc mới nhất trong nguồn không phải bảo đảm không có giao dịch muộn hơn ở nguồn khác.
