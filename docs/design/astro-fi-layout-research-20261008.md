# Astro Fi — nghiên cứu bố cục và hướng sửa 08/10/2026

## 1. Kết luận thiết kế

Phát triển Concept A thành một không gian nghiên cứu tài chính tinh gọn. Giữ nhận diện Astro Fi và màu teal, thay cách tổ chức nội dung: chat lấy câu trả lời làm trung tâm; nguồn mở theo nhu cầu; thị trường có mật độ dữ liệu riêng; thư viện tin đọc như danh sách bài; kết nối có hành động kế tiếp rõ.

Đợt này là nghiên cứu và bản bố cục minh họa, chưa sửa frontend/backend chính và chưa đưa demo motion vào domain. Các kích thước, màu và motion dưới đây là đề xuất cần duyệt thị giác, không phải sở thích đã được người dùng xác nhận.

## 2. Căn cứ khảo sát và giới hạn

- Đọc `AppShell.tsx`, `ChatConversationPage.tsx`, thứ tự import trong `main.tsx`, năm stylesheet chính, brief Concept A, nghiên cứu motion trước và tài liệu animation người dùng gửi.
- Xem trực tiếp giao diện dark tại `/chat`, `/news`, `/market`, `/connections` bằng trình duyệt; kiểm tra chat ở desktop 1440×900 và mobile 390×844. Ảnh chat có câu trả lời/evidence light từ đợt QA cùng ngày được dùng bổ sung; chưa chạy usability test hoặc đo toàn bộ light/dark.
- Viewport override chỉ áp dụng cho tab được điều khiển; một ảnh đầu bị clipping nên không dùng nó làm bằng chứng lỗi ứng dụng. Kích thước mobile đã xác nhận bằng DOM là 390×844; đã đóng tab khảo sát và reset override sau khi xem.
- Không mở phiên tài khoản/OTP, không thay theme hoặc khóa SSI. Không đánh giá nội dung tài chính của các giá/bài đang hiển thị.

## 3. Vì sao hiện tại chưa đẹp

| Quan sát | Ảnh hưởng | Hướng sửa |
|---|---|---|
| Chat trống có badge chế độ lớn, hero có khung, avatar, lời giới thiệu, bốn card gợi ý rồi mới tới composer | Nhiều vùng cùng là điểm nhấn; tác vụ hỏi bị đẩy xuống | Hero không khung, ngắn; composer đặt ngay dưới tiêu đề; gợi ý nhỏ dưới composer |
| Ở desktop 1440×900, textarea đầu khoảng y=773; ở mobile 390×844 khoảng y=599 | Ô hỏi vẫn thấy trên mobile cao, nhưng chiếm phần cuối màn hình và dễ bất tiện trên màn hình thấp/bàn phím mở | Mục tiêu đưa composer vào nửa đầu trạng thái trống; kiểm tra bàn phím thật thay vì chỉ resize |
| Kết quả có khung tiến trình rồi khung câu trả lời; lịch sử khôi phục lặp thông báo không lưu tiến trình | Đọc một lượt hỏi phải vượt qua phần phụ trước | Một hàng tiến trình trước nội dung, log mở theo nhu cầu; restored note một dòng |
| Nhiều nền card, viền, radius, badge và chữ semibold cùng lúc | Thiếu thứ bậc; dark mode nặng như một bảng quản trị | Dùng khoảng trắng và typography để phân nhóm; chỉ dùng card cho vùng tương tác độc lập |
| Thư viện đặt ngày đăng, ngày lưu, ngày kho cập nhật và số phiên bản ngay trong mỗi hàng | Metadata vận hành tranh chỗ với nội dung tin | Ngày đăng/nguồn/mã ở hàng chính; các mốc còn lại trong chi tiết |
| Bảng thị trường có chip ngành cuộn ngang, bảng cuộn và thanh cuộn sidebar/trang | Nhiều vùng cuộn cạnh nhau; khó tập trung vào hàng dữ liệu | Một vùng cuộn bảng có chủ đích; ngành qua select/popover; giảm tầng tiêu đề |
| Connections lặp ba ô cấu hình ở cả FCData và Trading | Người dùng phải tự suy ra việc cần làm tiếp theo | Tóm tắt trạng thái mỗi dịch vụ rồi một hành động tương ứng; chi tiết kỹ thuật thu gọn |
| `main.tsx` nạp global → concept-a → concept-pages → concept-chat → concept-connections | Thiết kế mới dễ thành thêm một lớp override và lệch các trang | Khi triển khai, tách tokens/base/components/pages, gỡ rule cũ theo từng component |

Các stylesheet được đọc có tổng khoảng 181 KB nguồn CSS. Đây là dấu hiệu cần tổ chức lại, không phải bằng chứng riêng rằng CSS đang gây chậm hoặc rằng mọi rule đều thừa.

## 4. Hướng thị giác và design system

### Palette đề xuất

| Vai trò | Light | Dark |
|---|---|---|
| Canvas | `#F5F7F6` | `#0D1419` |
| Surface | `#FFFFFF` | `#152027` |
| Surface phụ / sidebar | `#EFF3F1` | `#19272E` |
| Chữ chính | `#172B35` | `#EAF0ED` |
| Chữ phụ | `#586B73` | `#B0C1C6` |
| Teal tương tác | `#17675E` | `#8DDBC6` |
| Chữ trên nút teal | `#FFFFFF` | `#10231D` |
| Teal nền nhẹ | `#EAF2EE` | `#1B352D` |
| Viền | `#DDE5E0` | `#304149` |
| Gold nhận diện | `#98752E` | `#D5B976` |

Teal dùng cho hành động chính, lựa chọn đang hoạt động và citation. Gold chỉ là điểm nhấn nhỏ của nhận diện. Màu tăng/giảm/tham chiếu/trần/sàn giữ vai trò dữ liệu chứng khoán, không tái sử dụng làm màu chọn menu. Nhãn trạng thái luôn có chữ/icon, không chỉ dựa vào màu.

Đặt mục tiêu chữ thường tối thiểu 4.5:1, chữ lớn 3:1 theo [WCAG Contrast Minimum](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html). Các token vẫn cần đo theo cặp màu thực và các trạng thái hover/disabled; chưa tuyên bố toàn bộ giao diện đạt WCAG.

Đã tính sáu cặp màu đặc đề xuất cho chữ chính, chữ phụ và nút ở light/dark: tỷ lệ từ 5,18:1 đến 14,65:1, đều qua ngưỡng chữ thường. Kết quả ở `artifacts/design/astro-fi-layout-research-20261008/token-contrast.json`; phép tính này chưa bao gồm blur/opacity/gradient hoặc mọi control thực tế.

### Chữ, khoảng cách và hình khối

- Chốt **Be Vietnam Pro** cho UI/tiêu đề/nội dung tiếng Việt trong bản mẫu; tránh đổi font giữa các tầng card. Không coi lựa chọn hiện tại Inter + Be Vietnam Pro là lỗi chức năng.
- Weight 400 nội dung, 500 control, 600 heading; hạn chế 700 ở mọi hàng và tiêu đề phụ.
- UI 14 px / 1.5; câu trả lời 16 px / 1.65; metadata 12–13 px; heading trang 28–32 px, heading câu trả lời 22–24 px. Trên mobile câu trả lời giữ 16 px.
- Số tài chính dùng tabular numerals, căn phải. Monospace chỉ cho ID/mã kỹ thuật trong chi tiết; tên doanh nghiệp và số tiền không mang cảm giác terminal.
- Spacing theo 4/8/12/16/24/32/48 px. Một mục nội dung dùng khoảng cách lớn hơn khoảng cách giữa label và value.
- Radius: control 8 px, panel 12 px, composer 16 px. Bỏ radius 28 px cho hero lớn và pill không cần thiết.
- Shadow nhẹ cho composer/popover nổi; nội dung câu trả lời và danh sách không cần bóng riêng từng phần. Hero không cần glow/quỹ đạo chạy lúc idle.

## 5. Bố cục cụ thể

### Shell

- Sidebar desktop khoảng 216 px, có nút tạo hội thoại; nghiên cứu và công cụ phân nhóm rõ. Lịch sử gần đây xuất hiện gọn trong ngữ cảnh Chat, không chiếm sidebar của mọi trang.
- Header 56–64 px: tên ngữ cảnh, tìm mã, trạng thái dữ liệu, theme. Tránh cả breadcrumb lớn, page heading lớn và service badge lớn cùng một màn hình.
- Chat dùng vùng đọc 720–800 px; Market/News dùng chiều rộng lớn hơn khoảng 1120–1280 px. Không ép mọi trang vào một width/card template.
- Sidebar dùng cùng luồng layout và chỉ cuộn khi thực sự vượt chiều cao. Giữ nút cài đặt dưới, giảm slogan/helper thường trực.
- Breakpoint là đề xuất: desktop ≥1200; tablet 768–1199 có rail nhỏ hoặc menu; mobile <768 dùng bottom nav hiện có. Panel nguồn chỉ dock bên phải khi còn đủ vùng đọc; ở màn hình hẹp dùng drawer/modal.

### Chat trống

Thứ tự: ngữ cảnh rất nhỏ → logo/tiêu đề ngắn → composer → 3–4 gợi ý nhỏ → một dòng ghi chú. Tiêu đề đề xuất “Bạn muốn nghiên cứu điều gì?”. Bỏ card hero lớn và khối “Chế độ dựa trên dữ liệu” thường trực; chế độ nằm trong control của composer hoặc header.

Composer trạng thái trống nằm cạnh lời chào, không ghim tận đáy sau một hero cao. Khi có hội thoại, nó chuyển thành vùng sticky ở đáy vùng chat với khoảng bù để không che nội dung cuối. Nút gửi icon có accessible name; nút Dừng xuất hiện rõ khi xử lý. Không chuyển layout bằng scale làm méo textarea/chữ.

### Chat đang chạy và kết quả

- Một hàng trạng thái: avatar nhỏ + thao tác hiện tại + agent đang hoạt động + thời gian + Dừng. Chọn thao tác/agent từ sự kiện backend; không dựng phần trăm hoặc chọn agent giả.
- Mở “Xem tiến trình” mới thấy log/timeline đầy đủ. Không cho người dùng phải đọc tất cả bước trước khi thấy kết quả.
- Khi hoàn tất, câu trả lời nằm trên nền đọc chính, không thêm một khung AI lớn bao quanh mọi heading/bullet. Avatar/tên chỉ là dấu mở lượt.
- Cấu trúc thị giác hỗ trợ: trả lời trực tiếp → diễn biến → tác động có điều kiện → điều cần theo dõi → giới hạn/nguồn. Chỉ render các mục có dữ liệu; không tạo nhận định để đủ bố cục. Bản UI đơn thuần không tự viết lại ý nghĩa tài chính.
- Citation nhỏ ngay cạnh nhận định; nguồn đầy đủ ở panel. Nhận định mâu thuẫn/thiếu căn cứ có nhãn tại chỗ, không giấu trong một accordion chung.
- Lượt khôi phục hiển thị một dòng “Đã khôi phục · Nhật ký xử lý chưa được lưu”, không lặp cùng thông báo hai lần. Kết quả, nguồn và trạng thái không thay đổi.

### Nguồn và bằng chứng

Panel bên phải 320–380 px, chỉ mở khi người dùng chọn citation/Nguồn. Chọn citation mở đúng tài liệu/đoạn, highlight ngắn và giữ vùng đọc đủ rộng. Thứ tự: tên nguồn/ngày → tiêu đề → đoạn hỗ trợ → trạng thái xác minh → bài gốc → thông tin phiên bản/thu thập.

Ở mobile, sheet cao hoặc trang nguồn đầy đủ có nút đóng rõ; focus đi vào panel, Escape/đóng trả về citation, không để scroll background cạnh tranh. Các thông tin quan trọng về mâu thuẫn vẫn xuất hiện trong câu trả lời.

### Thư viện tin

- Header gọn, tìm kiếm nổi bật, thanh lọc mã/nguồn/thời gian. Chỉ bổ sung control khi API hỗ trợ hoặc ghi rõ đang lọc trong danh sách đã tải; không dựng bộ lọc giả.
- Dòng bài 96–120 px desktop tùy tiêu đề; nguồn + ngày đăng ở trên, tiêu đề 16 px semibold ở giữa, mã liên quan ở dưới. Ngày crawl/phiên bản ở chi tiết.
- Không tạo ảnh thumbnail giả khi nguồn không có quyền/asset. Thiết kế danh sách vẫn đẹp khi không có ảnh.
- Mã trong metadata lưu không tự trở thành badge “đã xác minh”. Nhiều phiên bản không phải nhiều nguồn độc lập.
- Giới hạn 50 bài đã tải phải được ghi rõ; không hứa tìm toàn kho nếu API/UI chưa làm điều đó. Tải tiếp từ server là hạng mục chức năng riêng.

### Thị trường và hồ sơ mã

- Trang dùng nhịp compact: heading + status → tóm tắt dữ liệu thật → tìm/lọc → bảng. Không cần lời giới thiệu dài và nhiều lớp card.
- Thay hàng chip ngành cuộn bằng dropdown hoặc popover; vài lựa chọn nhanh có thể giữ khi đủ rộng.
- Bảng dùng header sticky và hàng 44–48 px, chỉ số căn phải, tên doanh nghiệp ít weight hơn mã. Desktop tránh đồng thời hai lớp cuộn dọc bảng/trang nếu không cần.
- Giữ `—` cho dữ liệu thiếu. Tình trạng “49 thiếu” là thông tin độ phủ, không thêm số thị trường giả cho đẹp. Thời điểm truy vấn khác thời điểm báo giá; tách đúng ngữ nghĩa.
- Mobile ưu tiên mã/giá/biến động/khối lượng, tên dài xem ở chi tiết. Cột tùy chọn phải bảo đảm thông tin không biến mất khỏi khả năng truy cập.
- Hồ sơ mã: header mã/doanh nghiệp → chart → tab dữ liệu/tin. Chart không bị panel trang trí lấn; tránh thay logic biểu đồ trong đợt layout.

### Connections, Portfolio, Backtest

- Connections có hai vùng FCData/Trading vì nghiệp vụ khác nhau. Mỗi vùng hiển thị trạng thái cấu hình, trạng thái phiên riêng và hành động tiếp theo; gộp ba ô cấu hình thành hàng detail hoặc accordion. Không biến “đã cấu hình” thành “đang realtime”.
- Portfolio giữ tổng quan → holdings → đối soát/nguồn; phân biệt tài sản không có dữ liệu và số 0. Không dùng animation số làm người dùng nhầm dữ liệu mới vừa nhận.
- Backtest chia cấu hình và kết quả rõ; desktop có thể dùng cột cấu hình gọn bên trái, mobile xếp dọc. Không thay chiến lược, dataset hoặc EquityChart để phục vụ mỹ thuật.

## 6. Motion và công nghệ

Đọc [Motion layout animations](https://motion.dev/docs/react-layout-animations): `layout` dùng cho thay đổi bố cục, `layoutId` cho liên hệ shared element. Đây là công cụ triển khai, không phải bảo đảm mọi animation mượt. Nên dùng sau khi bố cục tĩnh đã được duyệt.

| Tương tác | Đề xuất ban đầu |
|---|---|
| Hover/button | 120–160 ms, màu/viền, dịch chuyển rất nhẹ |
| Panel/modal | 220–280 ms, opacity + translate 8–12 px |
| Progress row đổi bước | 160–200 ms, giữ chiều cao ổn định |
| Danh sách xuất hiện | Fade ngắn, stagger tối đa vài item đầu; không animate toàn bộ bảng |
| Avatar xử lý | SVG orbit hoặc pulse nhẹ chỉ khi thật sự đang chạy |
| Kết quả hoàn tất | Reveal một khối ngắn; không gõ giả từng chữ sau khi server đã hoàn tất |
| Citation highlight | Màu nền ngắn khoảng 500–700 ms, không flash liên tục |

React + TypeScript + CSS tokens hiện tại đủ làm bố cục. Motion là lựa chọn cho animation trong demo đã có. Chưa cần thêm đồng thời GSAP, Rive, Lottie, WebGL hoặc chuyển toàn bộ sang Tailwind/shadcn chỉ để làm đẹp. Drawer có thể phát triển từ AccessibleDialog đang dùng; giữ tính năng bàn phím/focus thay vì viết lại tùy tiện.

Respect `prefers-reduced-motion` và preference hiện có. Kiểm tra focus không bị composer/header che theo [WCAG Focus Not Obscured](https://www.w3.org/WAI/WCAG22/Understanding/focus-not-obscured-minimum.html). Không tăng lớp blur lớn hoặc chạy hiệu ứng idle trên mọi card.

## 7. Triển khai sau khi duyệt nghiên cứu

1. Chỉnh bản demo độc lập hiện có hoặc tạo một nhánh demo tiếp theo riêng: chat trống, xử lý thật được mô phỏng có nhãn, kết quả dài + panel nguồn. Chưa nối khóa, SSI hoặc lịch sử người dùng vào demo.
2. Trình bày cùng bố cục ở light/dark, desktop 1440×900, mobile 390×844 và màn hình thấp khoảng 568×604. Quay một clip normal motion; ảnh reduced motion không đủ duyệt độ mượt.
3. Duyệt typography, khoảng trắng, composer và nguồn trước khi đem hệ thống chung sang News/Market/Connections.
4. Khi người dùng duyệt demo mới đưa vào app theo từng component, cùng lúc loại CSS override cũ ở phần đã thay. Không thêm `concept-final-v2.css` để chồng thêm một lớp nữa.
5. Kiểm tra gửi/hủy, SSE, dữ liệu đến muộn, hỏi tiếp, lịch sử, citation, đổi route, nguồn bị lỗi, thiếu ngày, keyboard/IME mobile, theme, reduced motion và độ phủ dữ liệu. Giữ API và bằng chứng hiện tại.

## 8. Tiêu chí để duyệt đẹp và dùng được

- Trong màn hình chat trống đầu tiên, nhìn thấy ô nhập và thao tác gửi ở các kích thước mục tiêu; trên màn hình rất thấp vẫn có đường nhập rõ và dễ cuộn tới, không che bởi bottom nav.
- Trong 3 giây có thể thấy nơi nhập, thao tác agent hiện tại và nơi mở nguồn — cần người dùng thử, chưa phải kết quả đo của nghiên cứu này.
- Trên một lượt hỏi không có nhiều khung lớn lồng nhau; kết quả là điểm nhìn chính. Khối tiến trình không lặp thông tin.
- Panel nguồn không che nội dung đang focus; mở/đóng không làm mất vị trí đọc. Footer composer có khoảng bù cho nội dung cuối.
- Tin mới/nguồn/ngày và thông tin thiếu/mâu thuẫn vẫn rõ sau khi thu gọn metadata vận hành.
- Dữ liệu không tự nhấp nháy hoặc thay đổi màu để minh họa “live”; chỉ animate khi có dữ liệu/sự kiện tương ứng.
- Không scroll ngang toàn trang; horizontal scroll chỉ xuất hiện ở vùng được chỉ rõ như bảng.
- Fonts tiếng Việt không mất dấu, số căn cột, contrast đo theo cặp; tab focus và reduced motion hoạt động.

Wireframe: `artifacts/design/astro-fi-layout-research-20261008/layout-direction.svg` và bản PNG cùng tên. SVG đã qua kiểm tra XML và PNG đã render/kiểm tra thị giác. Hình thể hiện cấu trúc đề xuất, không phải demo tương tác hoặc ảnh xác nhận triển khai. Mọi nội dung trong hình là nhãn minh họa, không dùng làm dữ liệu tài chính; biểu tượng sao giản lược trong wireframe không phải đề xuất thay logo Astro Fi.
