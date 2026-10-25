# Astro Fi — nghiên cứu hoàn thiện giao diện và chuyển động

Ngày: 06/10/2026. Trạng thái: đề xuất, chưa triển khai. Người dùng yêu cầu nghiên cứu trước, sẽ gọi triển khai sau. Tài liệu này bổ sung Concept A đã duyệt, không thay thế yêu cầu nghiệp vụ.

## 1. Kết luận

Giao diện đã có cấu trúc và nhiều hành vi đúng, nhưng lớp thị giác còn quá phẳng, chữ phụ nhỏ, trạng thái agent giống nhật ký kỹ thuật. Cảm giác chưa hoàn thiện đến từ bố cục, phân cấp và phản hồi tương tác cùng lúc. Chỉ thêm animation vào bố cục hiện tại sẽ không giải quyết đủ.

Hướng đề xuất: giữ tinh thần sổ nghiên cứu của Concept A, thêm bản sắc Astro Fi bằng navy, điểm nhấn ngọc/vàng, chiều sâu nhẹ và chuyển động có mục đích. Chat là nơi thể hiện cá tính; bảng thị trường và báo cáo ưu tiên đọc số liệu ổn định.

## 2. Căn cứ quan sát và giới hạn

- Đã mở app thật trên domain ở Chat, News, Market; xem Chat sáng/tối và mobile 390px bằng trình duyệt mới. Ảnh và quan sát lưu trong `artifacts/design/concept-a-polish-research/`.
- Chat desktop có cả tiêu đề giới thiệu trang và cụm chào ở giữa cùng giải thích chức năng tương tự. Khoảng cách giữa gợi ý và composer lớn; ô nhập chưa trở thành tâm điểm.
- Mobile giữ cả hai lớp giới thiệu và badge nên mất nhiều chiều cao trước khi tới gợi ý/ô nhập. Cần kiểm tra thêm khi bàn phím thật mở.
- News hiện là một danh sách dài, mật độ tương tự nhau giữa các bài. Cần phân cấp tiêu đề, nguồn, thời gian và điều khiển tốt hơn; không tự tạo tóm tắt hoặc ảnh khi API chưa có.
- Root font 14px, nhiều nhãn chat dùng 0.66–0.78rem, tương đương khoảng 9–11px. Đây là vấn đề đọc và phân cấp, không phải vấn đề chọn font mới.
- `concept-chat.css` có `.chat-turn { animation: none }`, thẻ tiến trình `transition: none`, tắt lớp trang trí active và nhiều shadow. Vẫn có spinner/pulse nhỏ; không phải toàn bộ app không có hiệu ứng.
- Dialog hiện trả `null` ngay khi đóng nên chưa có giai đoạn thoát. Thêm hiệu ứng sau này cần quản lý vòng đời focus, scroll lock và request riêng.
- Luồng chat hiện xử lý SSE `progress` và `result`, chưa xử lý token/delta của câu trả lời. Hiệu ứng gõ từng chữ ở frontend không biến nó thành streaming thật.
- Ảnh tiến trình/kết quả từ `concept-a-live-qa/` là fixture có nhãn QA, chỉ dùng xem cấu trúc hiển thị. Đợt nghiên cứu này không gửi câu hỏi đầu tư, OTP hay đọc khóa.
- Kiểm tra bố cục và hành vi trước đây không phải kiểm chứng thẩm mỹ hoặc độ mượt. Ảnh tĩnh cũng không đủ đánh giá toàn bộ chuyển động.

## 3. Phong cách thị giác đề xuất

### Màu sắc

Giữ nền sáng `#F6F7F9`, mặt nội dung trắng, chữ navy `#17263B`; tối giữ `#0B111A`, `#121C2A`, `#192638`. Tăng phân biệt giữa nền, thẻ nội dung, composer và panel nổi bằng viền mềm/đổ bóng có chọn lọc.

Ứng viên màu thương hiệu: ngọc đậm `#17675E` cho chi tiết/action sáng; ngọc sáng `#78D8C5` cho chi tiết tối; vàng trầm `#B7954B` cho quỹ đạo/logo và đường nhấn nhỏ. Đây là màu đề xuất, chưa đo contrast cho mọi cặp nền và chưa chốt thay token. Vàng dùng trang trí, không dùng làm chữ nhỏ trên nền sáng. Các màu giá tăng/giảm/trần/sàn giữ ngữ nghĩa riêng.

Ánh sáng ngọc/vàng mờ quanh avatar và viền composer khi focus/agent hoạt động sẽ nối giao diện với logo. Giới hạn trong vùng nhỏ; phần đang đọc và bảng dữ liệu cần yên. Không đưa gradient vào toàn bộ nền hoặc mọi nút.

### Chữ và bố cục

- Giữ Inter cho điều khiển, Be Vietnam Pro cho tiếng Việt dài và tiêu đề; số tài chính dùng tabular numerals. Tự host font có thể xem xét ở bước triển khai.
- Chữ điều khiển 13–14px; metadata quan trọng 12–13px; nội dung trả lời 16–17px, line-height khoảng 1.65–1.75. Tránh dùng chữ dưới 12px cho thông tin người dùng phải đọc.
- Tiêu đề chào 30–34px desktop, 24–28px mobile. Chỉ một cụm giới thiệu chính khi chat trống; khi có hội thoại thu gọn thành tiêu đề/breadcrumb nhỏ.
- Vùng đọc dài khoảng 720–780px. Composer là điểm tương tác chính: chiều sâu nhẹ, viền rõ, focus riêng, tùy chọn ít gây nhiễu. Gợi ý nằm gần composer hơn.
- Có ba cấp bề mặt: nền, thẻ nội dung, panel nổi. Radius nhỏ cho badge/control, lớn hơn cho composer/dialog; tránh mọi thành phần cùng hình thức.
- News có hàng bài dễ quét, title lớn hơn metadata, nguồn/ngày thẳng hàng; dùng phân trang hoặc nạp thêm khi API hỗ trợ. Màn hình thị trường giữ bảng đủ dày để so sánh nhưng không thu nhỏ toàn bộ chữ để nhét dữ liệu.

## 4. Hệ chuyển động đề xuất

Các thời lượng dưới đây là lựa chọn ban đầu của Astro Fi để thử nghiệm, không phải số liệu đã đo hay token bắt buộc của thư viện.

| Vùng | Chuyển động | Thời lượng/mốc ban đầu | Điều kiện |
|---|---|---|---|
| Nút/gợi ý | Màu, viền, nâng 1–2px; nhấn nhẹ | 140–180ms | Chỉ phần tử tương tác, giữ focus bàn phím rõ |
| Điều hướng | Chỉ báo active di chuyển; rail mở/thu gọn | 180–260ms | Không scale chữ; biểu đồ vẫn resize đúng |
| Đổi trang | Fade và dịch 4–6px | 160–220ms | Không chặn nội dung hoặc chạy lại khi polling |
| Composer | Viền ngọc/focus, đổi nút Gửi ↔ Dừng | 140–180ms | Đồng bộ trạng thái gửi/hủy thật |
| Agent được chọn | Chip xuất hiện, trạng thái chạy/đợi riêng | 180–220ms | Danh sách lấy từ server; agent song song không ép thành chuỗi |
| Bước xử lý | Dòng thao tác chuyển mềm, chỉ báo hoạt động | 180–240ms | Hiển thị ngay sự kiện đến; không kéo dài bước để diễn hiệu ứng |
| Hoàn tất/lỗi/dừng | Chuyển biểu tượng và thu gọn tiến trình | 160–220ms | Dừng animation đang chạy ngay; giữ giới hạn dữ liệu dễ thấy |
| Câu trả lời | Xuất hiện theo khối, nhẹ và một lần | 140–180ms | Kết quả có sẵn đọc được ngay; không giả token streaming |
| Bằng chứng | Drawer trượt/overlay fade; đánh dấu đoạn được chọn | 240–320ms; highlight khoảng 800ms | Bàn phím, focus và cleanup đúng; không làm mất vị trí đọc |
| News | Hiện nhẹ nhóm bài đầu | Tổng khoảng 250ms | Không chạy waterfall hàng chục bài hay chạy lại mỗi lần refresh |
| Giá thị trường | Nền ô đổi nhẹ khi giá thực sự thay đổi | 300–600ms | Hiển thị số thật ngay, không nội suy ra giá không có |
| Loading | Skeleton theo bố cục thật | Chỉ hiện nếu tải kéo dài khoảng 150ms | Reduced motion bỏ shimmer; không giả phần trăm hoàn thành |

Logo có thể có một quỹ đạo xuất hiện ngắn khi vào chat, và vòng sáng nhẹ trong lúc có request. Chuyển động trang trí tự kết thúc; nếu muốn loop lâu cần cơ chế tắt/pause phù hợp. Không dùng hiệu ứng nền liên tục chỉ để màn hình có vẻ đang xử lý.

## 5. Chat cần kể rõ quá trình làm việc

Chuỗi hình ảnh cần nhìn thấy được: gửi câu hỏi → hệ thống chọn agent → từng thao tác chạy/hoàn tất → tổng hợp → kết quả và nguồn. Chỉ hiển thị bước mà sự kiện backend thực sự cung cấp; có khoảng chờ thì ghi đang chờ phản hồi, không tự suy ra bước.

Thẻ tiến trình nên có avatar, tên thao tác hiện tại đọc được, agent chip có trạng thái và nhóm thao tác đồng thời. Mở nhật ký khi cần chi tiết. Sau khi có kết quả, giữ bản tóm tắt quá trình ngắn thay vì một vùng log lớn cạnh phần trả lời.

Các trạng thái thành công, hoàn tất một phần, lỗi và hủy phải khác nhau về biểu tượng/lời giải thích. Không lấy màu thương hiệu làm bằng chứng đã kiểm chứng. Không biểu diễn mức hoàn thành 80% nếu backend chưa có mẫu số đáng tin.

Nếu sau này cần streaming chữ thật, phải bổ sung giao thức delta phía backend/frontend và kiểm tra câu trả lời/bằng chứng cuối. Đây là hạng mục riêng, không được gộp vào một hiệu ứng frontend rồi gọi là đã hoàn thành.

## 6. Công nghệ và tổ chức triển khai sau này

CSS transitions/keyframes đủ cho hover, focus, pulse ngắn và cell highlight. Motion for React là ứng viên cho mount/unmount, drawer và chuyển vị trí; frontend hiện chưa có dependency này. Dùng theo vùng, tải tính năng phù hợp, đo bundle trước/sau thay vì nhập cả thư viện vào mọi trang. [Motion layout](https://motion.dev/docs/react-layout-animations), [AnimatePresence](https://motion.dev/docs/react-animate-presence), [LazyMotion](https://motion.dev/docs/react-lazy-motion).

Ưu tiên animate `transform` và `opacity`; tránh blur nền toàn màn hình, thay đổi kích thước hàng liên tục hoặc shadow lớn động trên nhiều phần tử. Profile thực tế vẫn cần thiết vì tải dữ liệu/React render cũng gây giật. [web.dev](https://web.dev/articles/animations-guide).

Tôn trọng `prefers-reduced-motion`, thay di chuyển bằng phản hồi tĩnh/fade ngắn và tắt trang trí. Không làm biến mất thông tin trạng thái. [Motion reduced motion](https://motion.dev/docs/react-use-reduced-motion). W3C giải thích khả năng tắt chuyển động tương tác không thiết yếu tại SC 2.3.3, mức AAA; đây không phải tuyên bố app đã đạt chứng nhận. [W3C](https://www.w3.org/WAI/WCAG22/Understanding/animation-from-interactions.html).

Trước khi thêm hiệu ứng, cần rà lại quyền sở hữu CSS giữa global và các file Concept A; đặt token duration/easing/elevation dùng chung, tránh tiếp tục phủ thêm các override mâu thuẫn.

## 7. Tham chiếu và cách áp dụng

- Linear 2026 nhấn mạnh căn chỉnh, phân cấp và giảm nhiễu trong thiết kế công cụ làm việc. Astro Fi nên học sự nhất quán này; vẻ đẹp phải bắt đầu từ bố cục. [Bài viết thiết kế của Linear](https://linear.app/now/behind-the-latest-design-refresh).
- Material 3 phân biệt chuyển động standard và expressive. Đề xuất dùng cách điềm tĩnh ở bảng dữ liệu, biểu cảm vừa phải ở chat/avatar; không sao chép toàn bộ giao diện Material. [Material motion](https://m3.material.io/styles/motion).
- Motion cung cấp công cụ chuyển động cho React; công cụ không tự giải quyết phân cấp nội dung hay làm mọi animation mượt trên mọi máy. Các thông số phải chốt sau xem bản mẫu và đo.

## 8. Thứ tự làm khi được người dùng gọi triển khai

1. Làm ba trạng thái mẫu: chat trống, nhiều agent chạy, kết quả kèm drawer nguồn. Bao gồm sáng/tối và mobile; clip chuyển động quan trọng hơn chỉ ảnh tĩnh.
2. Hoàn thiện typography, khoảng cách, composer và màu thương hiệu cùng token chuyển động của shell/chat.
3. Triển khai trạng thái theo sự kiện thật, drawer/dialog vào/ra; kiểm tra hủy, lỗi, kết quả đến muộn và thay đổi route khi đang chuyển động.
4. Áp dụng hệ thống đã thống nhất cho News, Market, Connections, Portfolio và các trang còn lại.
5. Kiểm tra reduced motion, bàn phím, IME/bàn phím điện thoại, scroll anchoring, light/dark và các kích thước màn hình. Quay clip ở chế độ motion bình thường để duyệt độ mượt.

Giữ nguyên API tài chính, ngày/nguồn, giới hạn bằng chứng và giá thật. Không đổi logic `EquityChart` của Backtest trong đợt làm đẹp này. Không thêm dữ liệu/ảnh/tóm tắt giả vào production. Dữ liệu giả chỉ được dùng trong preview/QA có nhãn rõ.

Hoàn thành cần cả duyệt thị giác và kiểm tra chức năng; build/test qua chưa đủ để nói thiết kế đã đẹp. Mọi mục trong tài liệu hiện vẫn là đề xuất, chưa sửa mã ứng dụng.
