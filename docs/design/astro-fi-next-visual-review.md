# Astro Fi — đánh giá thị giác sau Concept A

Ngày: 06/10/2026. Phạm vi: nghiên cứu và đề xuất, chưa triển khai các thay đổi bên dưới.

## Căn cứ và nhận xét

Đối chiếu ảnh app thật `artifacts/design/polish-qa/live-chat-desktop-light.png`, tài liệu triển khai và kết quả kiểm tra chuyển động hiện có. Các kiểm tra kỹ thuật xác nhận hiệu ứng hoạt động; chúng không chứng minh người dùng đã hài lòng về thẩm mỹ. Đây là đánh giá thiết kế, không phải kết quả nghiên cứu người dùng.

Bản hiện tại đã có jade/gold, chuyển động điều hướng, drawer vào/ra, phản hồi composer và trạng thái agent theo SSE. Không nên tiếp tục chồng hiệu ứng lên mọi thành phần. Những vấn đề còn thấy trên desktop:

- Khung chào rất lớn, gần như một landing card, còn composer nằm ở một khối riêng. Hai khối có chiều rộng khác nhau và cạnh tranh về chiều sâu.
- Badge chế độ dữ liệu ở góc phải nằm tách khỏi nhiệm vụ chính. Nó tạo thêm vùng nhìn nhưng không giúp người dùng bắt đầu câu hỏi nhanh hơn.
- Bốn thẻ gợi ý khá giống nút biểu mẫu. Viền, nền và bo góc được dùng trên nhiều cấp nên phân cấp bề mặt chưa rõ.
- Bóng composer rộng và đậm hơn cần thiết, tạo cảm giác nổi tách khỏi phần chào.
- Các hiệu ứng nhỏ có thật nhưng chưa tạo thành một chuyển cảnh có bản sắc khi người dùng gửi câu hỏi.

## Hướng đề xuất

Giữ Concept A và bản sắc ngọc/navy; tổ chức chat như một không gian nghiên cứu. Một điểm tập trung cho trạng thái trống, một dòng quá trình làm việc khi đang chạy, một vùng đọc yên khi có kết quả.

### Chat trống

- Bỏ khung viền lớn quanh cụm chào, dùng nền ứng dụng và một vùng ánh sáng rất nhẹ quanh biểu tượng Astro Fi.
- Gộp tiêu đề, composer và gợi ý vào cùng trục, chiều rộng khoảng 760–820px trên desktop; kiểm tra thực tế ở màn hình thấp trước khi chốt.
- Đưa composer ngay dưới tiêu đề. Gợi ý nằm phía dưới, thấp hơn về tương phản và kích thước.
- Chuyển chế độ dữ liệu thành nhãn nhỏ gần tùy chọn thời điểm/nguồn, có giải thích khi mở, giữ thông tin xác minh quan trọng.
- Giảm bóng composer; viền/focus mới là tín hiệu tương tác chính.

### Khi agent chạy

- Chuyển từ cụm chào sang hội thoại bằng một chuyển cảnh ngắn, không ép người dùng đợi hiệu ứng mới thấy dữ liệu.
- Avatar và tên thao tác hiện tại là tâm điểm. Agent được chọn hiện thành chip có trạng thái riêng; mở chi tiết mới thấy nhật ký đầy đủ.
- Khi nhiều agent chạy song song, hiển thị cùng nhóm và giữ thời điểm/trạng thái thật. Không dựng pipeline nối tiếp giả.
- Thu gọn tiến trình sau khi hoàn tất; lỗi, dừng và thiếu dữ liệu cần biểu tượng/lời giải thích riêng.
- Không dùng phần trăm giả hoặc hiệu ứng gõ để giả streaming. Backend hiện cung cấp progress và kết quả cuối.

### Kết quả và nguồn

- Câu trả lời ưu tiên typography và khoảng trắng, giảm khung lồng nhau.
- Citation có phản hồi hover/focus và liên kết thị giác tới drawer nguồn.
- Drawer giữ vị trí đọc; mobile dùng sheet, kiểm tra bàn phím thật và scroll anchoring.
- Chuyển động dừng sau khi công việc kết thúc, để người dùng đọc ổn định.

## Quy tắc thị giác và chuyển động

- Giữ Inter/Be Vietnam Pro hiện có; trước tiên chỉnh phân cấp và khoảng cách, chưa cần đổi font.
- Navy cho nội dung, ngọc cho thao tác/thương hiệu, vàng cho chi tiết nhỏ. Giữ ngữ nghĩa màu tài chính và mức xác minh.
- Ba cấp bề mặt: nền, vùng tương tác, panel nổi. Không thêm viền/shadow cho mọi vùng.
- Hover/press khoảng 140–180ms; thay trạng thái khoảng 180–220ms; chuyển cảnh/drawer khoảng 240–320ms. Đây là thông số thử, cần duyệt clip.
- CSS đủ cho phản hồi nhỏ. Chỉ cân nhắc Motion cho chuyển vị trí/kích thước giữa các trạng thái nếu bản mẫu chứng minh cần; `layout`/`layoutId` hỗ trợ dạng này: [Motion](https://motion.dev/docs/react-layout-animations).
- Ưu tiên transform/opacity và đo trên trình duyệt thật, tránh animation gây layout/paint trên nhiều phần tử: [web.dev](https://web.dev/articles/animations-guide).
- Giữ tùy chọn giảm chuyển động và phản hồi trạng thái tĩnh tương đương: [W3C SC 2.3.3](https://www.w3.org/WAI/WCAG22/Understanding/animation-from-interactions.html).

## Cách duyệt trước khi triển khai

Làm bản mẫu ba trạng thái: chat trống, agent chạy song song, kết quả kèm nguồn. Có sáng/tối, desktop/mobile và clip toàn chuỗi. Dữ liệu mẫu phải ghi rõ QA.

Tiêu chí duyệt: người xem biết ngay nơi nhập câu hỏi; biết agent nào đang làm gì; không bị kéo khỏi đoạn đang đọc; các bề mặt có phân cấp; hiệu ứng nhìn thấy nhưng không làm chậm thao tác. Sau duyệt mới áp dụng cùng quy tắc cho News, Market và Connections. Build/test là điều kiện kỹ thuật, không thay việc duyệt thị giác.

Không đổi API, logic giá, OTP, bằng chứng hoặc `EquityChart` trong phạm vi làm đẹp.
