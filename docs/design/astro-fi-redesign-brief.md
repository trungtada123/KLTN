# Astro Fi — Bản ngữ cảnh và yêu cầu thiết kế lại giao diện

Ngày lập: 06/10/2026. Đối tượng nhận: LLM hỗ trợ Product Design/UI/UX hoặc lập trình frontend.

## 1. Nhiệm vụ dành cho LLM nhận tài liệu

Bạn là Product Designer kiêm chuyên gia thiết kế giao diện ứng dụng dữ liệu. Hãy đọc toàn bộ tài liệu, khảo sát mã nguồn và giao diện nếu có quyền truy cập, rồi đề xuất thiết kế lại Astro Fi. Người dùng hiện chưa hài lòng với giao diện nhưng chưa chọn phong cách mới.

Đầu ra đầu tiên là phương án thiết kế có thể đánh giá: hướng mỹ thuật, cấu trúc thông tin, design system, bố cục từng trang, tương tác, trạng thái dữ liệu và cách triển khai. Chưa viết lại toàn bộ ứng dụng trước khi trình bày phương án. Nếu được giao triển khai ở bước sau, giữ đúng hợp đồng dữ liệu và nghiệp vụ hiện tại.

Thông tin trong phần “hiện trạng” được đọc từ mã nguồn. Phần “đề xuất” là hướng tham khảo, không phải sở thích đã được người dùng phê duyệt. Không mặc định phải giữ bố cục hoặc palette hiện tại.

Bản brief được đối chiếu lại với mã nguồn ngày 06/10/2026. Lần rà soát này chưa kiểm tra giao diện render trực tiếp. Những đánh giá về cảm giác thị giác cần được xác nhận trên màn hình thực; không trình bày chúng như kết quả usability test.

## 2. Sản phẩm và người dùng

- Tên sản phẩm: **Astro Fi**. Tên đề tài/kiến trúc: **FinAgent**.
- Website: https://app.trungai.io.vn. Local: http://localhost:5173.
- Đây là không gian nghiên cứu chứng khoán Việt Nam bằng hệ thống nhiều AI agent, dữ liệu thị trường, tin tức, báo cáo tài chính, danh mục và backtest.
- Giá trị cốt lõi: hỏi bằng tiếng Việt, hiểu nguồn và thời điểm dữ liệu, xem bằng chứng cho nhận định, biết hệ thống đang chọn agent nào và thực hiện thao tác gì.
- Người dùng chính: nhà đầu tư cá nhân, người nghiên cứu thị trường và người đánh giá khóa luận. Kỹ năng tài chính và kỹ năng kỹ thuật khác nhau.
- Các tác vụ chính: hỏi và đọc phân tích; tra một mã; theo dõi thị trường; đọc tin đã lưu; xem danh mục; kiểm chứng nguồn; xác thực SSI khi cần.
- Giao diện ưu tiên tiếng Việt tự nhiên. Mã cổ phiếu, chỉ số và tên nguồn có thể giữ thuật ngữ chuyên ngành khi cần.
- Phạm vi sản phẩm không bao gồm đặt lệnh tự động. Không thêm giao diện mua/bán, cam kết lợi nhuận hoặc dự báo chắc chắn.

## 3. Hiện trạng xác minh từ mã nguồn

### 3.1. Stack và cấu trúc

- React + TypeScript + Vite; React Router; TanStack Query; Zod.
- Apache ECharts cho biểu đồ; Lucide React cho icon.
- CSS thuần trong `frontend/src/styles/global.css`, hiện khoảng 1.845 dòng; có CSS variables, light/dark và một số alias token cũ.
- Chưa có dependency Tailwind hoặc thư viện component như shadcn/ui trong `frontend/package.json` hiện tại.
- Backend FastAPI cung cấp query, stream tiến trình, trace, dữ liệu thị trường, danh mục và kết nối SSI. Telegram gọi chung backend.

### 3.2. Các trang đã có

| Route | Vai trò |
|---|---|
| `/`, `/chat` | Hỏi đáp, kết quả tổng hợp, tiến trình agent và bằng chứng |
| `/market` | Bảng giá, lọc mã/ngành, trạng thái SSI và thời điểm cập nhật |
| `/asset/:ticker` | Hồ sơ mã, biểu đồ và thông tin liên quan |
| `/news` | Thư viện bài và phiên bản nguồn đã lưu, tìm theo tiêu đề/nguồn/mã |
| `/portfolio` | Danh mục, dữ liệu SSI, các loại tiểu khoản và đối soát |
| `/connections` | Cấu hình/trạng thái SSI và xác thực OTP |
| `/backtest` | Cấu hình, chạy và đọc kết quả kiểm thử chiến lược |
| `/evidence/:traceId` | Câu trả lời đầy đủ, nhận định, nguồn và dữ liệu truy vết |

Financial Agent chưa có luồng hỏi đáp BCTC hoàn chỉnh. Có thể đưa vào định hướng mở rộng, nhưng phải ghi rõ phần chưa triển khai. Không dựng giao diện như tính năng này đã hoạt động.

### 3.3. Shell hiện tại

- Desktop: sidebar 240px, topbar sticky, vùng nội dung chính.
- Sidebar: Hỏi đáp, Thị trường, Thư viện tin, Cổ phiếu, Danh mục; nhóm Công cụ gồm Kết nối SSI và Kiểm thử chiến lược.
- Menu “Cổ phiếu” hiện trỏ thẳng `/asset/FPT`; cần đánh giá lại ý nghĩa điều hướng này.
- Mobile dưới 840px ẩn sidebar, dùng bottom bar 5 mục: Hỏi đáp, Thị trường, Cổ phiếu, Danh mục, Kết nối.
- Bottom bar chưa có đường vào News và Backtest trực tiếp. Thiết kế mới cần giải quyết khả năng tìm thấy các trang này.
- Theme lưu bằng localStorage `astrofi_theme`, nếu chưa lưu thì theo thiết lập hệ điều hành.
- Shell hiện có chấm pulsing cạnh nhãn SSI. Đây là cách render trong shell, không tự chứng minh phiên SSI hoặc dữ liệu realtime đang hoạt động.

### 3.4. Màu đang khai báo

| Vai trò | Light | Dark |
|---|---|---|
| Primary UI | `#4F46E5` | `#6366F1` |
| Primary hover | `#4338CA` | `#818CF8` |
| Canvas | `#F8FAFC` | `#090D16` |
| Surface | `#FFFFFF` | `#111827` |
| Surface phụ | `#F1F5F9` | `#1F2937` |
| Text chính | `#0F172A` | `#F9FAFB` |
| Text phụ | `#334155` | `#E5E7EB` |
| Text muted | `#64748B` | `#9CA3AF` |
| Border chính | `#E2E8F0` | `#2D3748` |
| Giá tăng | `#16A34A` | `#22C55E` |
| Giá giảm | `#DC2626` | `#EF4444` |
| Tham chiếu | `#CA8A04` | `#EAB308` |
| Giá trần | `#9333EA` | `#A855F7` |
| Giá sàn | `#0284C7` | `#38BDF8` |

Radius hiện có: 4, 6, 10, 14, 20px và pill. UI có card/panel, badge, shadow nhẹ, topbar nền bán trong suốt và các hiệu ứng pulse/spin.

### 3.5. Font đang khai báo

- Nội dung UI: **Inter**.
- Tiêu đề: **Be Vietnam Pro**.
- Mã/monospace: **JetBrains Mono**.
- Ba họ font được nạp từ Google Fonts trong `frontend/index.html`.
- Body hiện 14px, line-height 1.55; heading mặc định weight 700, letter-spacing -0.02em.
- Đã có quy tắc `font-variant-numeric: tabular-nums` cho số tài chính.

### 3.6. Nhận diện đang có

Logo là ngôi sao điều hướng bốn cánh, một vòng quỹ đạo và điểm vàng nhỏ. Avatar có khối teal; biểu tượng nhỏ dùng silhouette phẳng trên nền navy. Palette trong tài liệu thương hiệu: navy `#102B35`, jade `#0C837B`, mint `#CBEEE7`, gold `#C98A1F`. SVG component còn dùng mint `#D4F5EA`, teal `#42CFC1`/`#168F91`, gold `#E7BE68`.

Tài sản: `frontend/public/brand/astro-fi-avatar-v1.png`, favicon SVG/ICO, icon PNG 16/32/48/180/512px; component `AstroFiLogo.tsx`. Avatar được dùng ở welcome/chat, vector dùng trong navigation/progress. Giữ khoảng an toàn khi crop; không làm mất cánh sao hoặc vòng quỹ đạo.

Chưa có yêu cầu đổi logo. Có thể điều chỉnh cách đặt, kích thước và nền; đề xuất thay logo phải có lý do riêng.

## 4. Những vấn đề cần LLM đánh giá

1. Làm rõ liên hệ giữa nhận diện teal/navy và accent indigo của UI; có thể giữ cả hai nhưng cần quy tắc vai trò rõ.
2. Hệ thống font cần nhất quán hơn; kiểm tra ba họ font có tạo giá trị đủ để giữ hay không.
3. Chat cần đọc như một cuộc nghiên cứu có câu trả lời rõ ràng. Các panel/card/nhãn không nên lấn át nội dung.
4. Market cần mật độ dữ liệu hợp lý; Connections cần hướng dẫn từng bước. Không áp một bố cục card chung cho mọi trang.
5. Agent progress cần giúp người dùng hiểu tiến độ nhanh, còn nhật ký chi tiết nên mở theo nhu cầu.
6. Thuật ngữ kỹ thuật như claim, snapshot ID, trace ID cần được diễn giải hoặc đặt trong phần chi tiết.
7. Mobile cần truy cập được News, nguồn trích dẫn và nút Dừng; composer không bị bottom bar hoặc bàn phím che.
8. Trạng thái SSI phải phân biệt đã cấu hình, đã xác thực, phiên hết hạn, chờ OTP, stream hoạt động và dữ liệu đã lưu.
9. Giao diện không được dùng một chấm xanh hoặc một badge chung để diễn đạt mọi mức độ “sẵn sàng”.

Đây là các điểm cần khảo sát, không phải kết luận rằng mọi trang đang có lỗi thị giác hoặc tương tác.

## 5. Hướng thiết kế đề xuất: một không gian nghiên cứu tài chính tinh gọn

Từ khóa: **calm, precise, readable, evidence-first, professional, distinctive**.

Đề xuất ưu tiên: nền trung tính sáng, chữ navy rõ, phân cấp kiểu biên tập cho câu trả lời dài, khu vực dữ liệu có mật độ vừa phải. Dark mode dùng navy/slate nhiều lớp, không dùng nền đen và neon cho mọi yếu tố. Ngôi sao Astro Fi là điểm nhận diện; chuyển động quỹ đạo chỉ là chi tiết nhỏ khi thật sự xử lý.

Học cách chat giữ vùng đọc rõ và composer thuận tiện từ các trợ lý AI; học cách phân cấp và tổ chức công cụ từ ứng dụng nghiên cứu. Không sao chép nguyên giao diện ChatGPT, Claude, Grok hoặc một terminal chứng khoán.

Tránh: gradient tràn khắp, glassmorphism ở bảng dữ liệu, card lồng nhiều lớp, shadow đậm, badge ở mọi dòng, font rất mảnh, hero marketing lớn trong ứng dụng, chart trang trí và hiệu ứng “AI” không gắn với hành động thật.

Yêu cầu LLM trình bày hai concept khác nhau trước, ví dụ:

- **Concept A — Research Notebook:** sáng, chữ dễ đọc, thông tin có thứ bậc, nội dung nghiên cứu là trung tâm.
- **Concept B — Focused Financial Workspace:** navy, dữ liệu gọn, panel công cụ có cấu trúc, chat và nguồn nằm cạnh nhau khi đủ chiều rộng.

Chọn một hướng và giải thích trade-off. Các concept là gợi ý, không phải giới hạn phương án.

## 6. Palette tham khảo cho concept đề xuất

Đây là token khởi điểm; LLM có thể thay bằng palette khác sau khi giải thích và kiểm tra contrast. Mục tiêu là mỗi màu có vai trò, không tạo thêm nhiều accent cạnh tranh.

| Token / vai trò | Light | Dark |
|---|---|---|
| `canvas` | `#F6F7F9` | `#0B111A` |
| `surface` | `#FFFFFF` | `#121C2A` |
| `surface-subtle` | `#EEF1F5` | `#192638` |
| `text-primary` | `#17263B` | `#E8EDF5` |
| `text-secondary` | `#47566D` | `#BBC6D6` |
| `text-muted` | `#5F6F85` | `#94A3B8` |
| `border` | `#DCE3EC` | `#2A3A50` |
| `action-primary-bg` | `#223B56` | `#C7D2FE` |
| `action-primary-hover` | `#182C44` | `#E0E7FF` |
| `action-primary-text` | `#FFFFFF` | `#142033` |
| `accent-focus-link` | `#4F46E5` | `#A5B4FC` |
| `accent-soft` | `#EEF2FF` | `#242A49` |
| `brand-navy` | `#102B35` | `#102B35` |
| `brand-jade` | `#0C837B` | `#42CFC1` |
| `brand-gold` | `#C98A1F` | `#E7BE68` |
| `price-up` | `#15803D` | `#4ADE80` |
| `price-down` | `#B91C1C` | `#FB7185` |
| `price-reference` | `#854D0E` | `#FACC15` |
| `price-ceiling` | `#7E22CE` | `#C084FC` |
| `price-floor` | `#0369A1` | `#38BDF8` |
| `warning-text` | `#92400E` | `#FBBF24` |
| `warning-bg` | `#FEF3C7` | `#332812` |

Navy làm khung và hành động chính, indigo dùng chọn/focus/link, jade/gold gắn nhận diện ở mức tiết chế. Không dùng jade làm mọi trạng thái tích cực vì dễ lẫn với giá tăng. Không dùng màu giá để gán “đúng/sai” cho tin tức. Biến động giá có dấu +/− hoặc mũi tên; giá tham chiếu/trần/sàn có nhãn cột hoặc chú giải riêng. Nhãn và icon cần hỗ trợ ý nghĩa màu, không gắn dấu biến động vào mọi giá tuyệt đối.

Kiểm tra sơ bộ theo công thức WCAG: text-muted đề xuất #5F6F85 đạt khoảng 5,12:1 trên trắng, 4,78:1 trên canvas và 4,52:1 trên surface-subtle ở opacity 100%. Token hiện tại #64748B không đạt 4,5:1 trên hai nền đề xuất sau; vì vậy không sao chép nguyên token này. Palette toàn bộ chưa được nghiệm thu accessibility. Khi chốt cần kiểm tra từng cặp foreground/background, opacity, trạng thái hover/disabled và chart. Tham chiếu [W3C contrast minimum](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html): text thường 4.5:1, text lớn đủ điều kiện 3:1; các yếu tố tương tác và đồ họa cần kiểm tra theo tiêu chí liên quan.

## 7. Typography, kích thước và mật độ

Đề xuất thử **Be Vietnam Pro** cho nội dung tiếng Việt và heading, **Inter** cho bảng/số tài chính; dùng system monospace cho ID kỹ thuật ít xuất hiện. Một phương án khác là Inter thống nhất toàn UI. LLM cần so sánh mẫu render tiếng Việt, số và đoạn phân tích trước khi chọn, không giữ ba font chỉ vì đã có.

[Inter](https://rsms.me/inter/) có tính năng số tabular phù hợp căn cột. [Be Vietnam Pro](https://fonts.google.com/specimen/Be+Vietnam+Pro) hiện đã nằm trong nguồn font của ứng dụng.

| Thành phần | Size tham khảo | Weight | Line-height |
|---|---|---|---|
| Nội dung phân tích/chat | 16px | 400 | 1.65–1.75 |
| Văn bản UI | 14–15px | 400/500 | 1.5 |
| Metadata ít ưu tiên | 12–13px | 400/500 | 1.45 |
| Heading trang | 28–32px desktop, 24px mobile | 600/700 | 1.2–1.3 |
| Heading section | 18–20px | 600 | 1.35 |
| Số KPI | 24–32px | 600 | 1.15–1.25 |
| Bảng dữ liệu | 13–14px | 400/500 | 1.4–1.5 |

Không dùng metadata 12px cho cảnh báo quan trọng, hướng dẫn OTP hoặc thao tác chính. Không viết tiêu đề tiếng Việt bằng chữ hoa có tracking rộng tràn lan. Thử các chuỗi: “Bằng chứng”, “Lợi nhuận sau thuế”, “Chờ xác thực SSI”, số âm và phần trăm.

Spacing theo thang 4/8/12/16/24/32/48px. Radius: input/button 8–10px; card 12–16px; modal 16–20px; pill chỉ dùng cho chip nhỏ. Border 1px, shadow dành chủ yếu cho popover/modal. Không để màu nhạt và shadow là phương tiện duy nhất chia nhóm.

## 8. Bố cục và điều hướng đề xuất

- Desktop sidebar 216–240px; cân nhắc thu gọn. Header 56–64px, nội dung thay đổi theo trang; giảm nhãn lặp lại.
- Chat: vùng đọc chính khoảng 720–820px; evidence drawer bên phải khoảng 340–400px khi đủ chiều rộng. Không ép 2 cột trên laptop nhỏ. Tính breakpoint mở drawer cạnh nội dung theo tổng sidebar + vùng đọc + drawer + padding/gap; không mặc định mốc 1200px đủ chứa cả ba vùng với kích thước tối thiểu trên. Khi thiếu chỗ, nguồn mở dạng overlay hoặc sheet.
- Market/Portfolio: sử dụng chiều rộng còn lại cho bảng; sticky header, cột mã rõ; phần chi tiết mở theo nhu cầu.
- Connections: form/stepper khoảng 680–880px, tập trung tác vụ kết nối thay vì nhiều hero/card trang trí.
- Mobile: cân nhắc 5 mục Chat, Thị trường, Tin tức, Danh mục, Thêm. Cổ phiếu đi từ tìm mã/bảng giá; Connections và Backtest trong Thêm. Phải có phương án truy cập mọi route.
- Breakpoint tham khảo: desktop >=1200px; tablet 768–1199px; mobile <768px. Điều chỉnh theo nội dung thực, không thay breakpoint chỉ để đẹp số.
- Thiết kế ở 390, 768, 1440px và kiểm tra 320px/zoom 200%. Trang không tràn ngang; bảng có vùng cuộn riêng hoặc chuyển trình bày có chủ đích.
- Safe area, bàn phím điện thoại, sticky composer, bottom navigation và modal phải phối hợp đúng.

Global search, lịch sử hội thoại bền vững, chọn model, watchlist web hoặc kéo thả file chưa được xác nhận có API đầy đủ. Nếu đưa vào concept, ghi rõ cần backend hỗ trợ và không trộn với chức năng đang hoạt động.

## 9. Yêu cầu theo từng trang

### Chat — màn hình ưu tiên cao nhất

- Empty state có thương hiệu nhỏ, một câu hướng dẫn và 3–4 câu hỏi thật: tin FPT tuần này; so sánh diễn biến FPT/VCB; kiểm tra nguồn của một nhận định.
- Tin người dùng gọn; câu trả lời AI có tiêu đề, đoạn, bảng khi cần và citation dễ mở. Tránh nhốt toàn bộ phân tích trong card lớn có nhiều viền.
- Composer hỗ trợ Enter gửi, Shift+Enter xuống dòng, Dừng khi đang chạy; giữ lựa chọn thời điểm/nguồn trong phần nâng cao có nhãn rõ.
- Phân biệt “tìm tin mới” và “dùng kho đã lưu”; khi chọn as-of hoặc snapshot, giải thích ngắn hệ thống dùng dữ liệu đã có ở thời điểm đó.
- Progress gọn mặc định: thao tác đang làm, các agent thực sự được chọn, thời gian đã chạy, nút Dừng. Chi tiết có thể mở thành timeline.
- Backend có thể có nhiều thao tác đang chạy; không biến các event thành chuỗi tuyến tính giả. Citation được nối bằng claim/evidence ID thật, không tự đặt số nguồn không có mapping.
- Timeline có thể diễn đạt: hiểu câu hỏi → chọn agent → tra dữ liệu/tìm nguồn → đọc và kiểm tra bằng chứng → tổng hợp → hoàn tất. Chỉ hiển thị bước có event thực tế từ backend.
- Giữ trạng thái thiếu dữ liệu, một phần, lỗi, đã hủy. Không thay bằng spinner vô hạn hoặc thông báo thành công chung.
- Nguồn gắn với nhận định; panel nguồn hiện tên, ngày đăng, ngày thu thập, đoạn hỗ trợ, mức xác minh và link gốc.
- Không bịa phần trăm hoàn tất, ETA, token streaming hoặc nhật ký “suy nghĩ”. Tiến trình vận hành là dữ liệu SSE; không hiển thị nội dung suy luận nội bộ.

### Thị trường và Cổ phiếu

- Bảng dễ quét: mã, tên, sàn, giá, biến động, khối lượng; số căn phải/tabular, đơn vị trên header khi đã xác minh.
- Tìm mã nổi bật; lọc ngành và trạng thái rỗng dễ hiểu. Chart rõ trục, kỳ, chú giải, tooltip; không thêm chỉ số hoặc dữ liệu chưa có.
- Phân biệt “realtime”, “giá gần nhất đã lưu”, “phiên đã đóng”, “đang chờ OTP”, “chưa có dữ liệu”. Không gắn realtime chỉ vì API HTTP 200.
- Trang mã nên dẫn được sang câu hỏi nghiên cứu, tin liên quan và nguồn; các phần BCTC tương lai ghi rõ chưa hỗ trợ.

### Thư viện tin

- Ưu tiên tiêu đề, nguồn, ngày đăng, mã liên quan và đoạn trích khi backend cung cấp; không thêm thumbnail giả hoặc giả định mọi bài có ảnh.
- Ngày công bố và ngày lưu là hai mốc khác nhau. Không gọi bài cũ là mới vì được crawl hôm nay.
- Bài, phiên bản nguồn và nhóm sự kiện là khái niệm riêng. UI có thể đề xuất nhóm theo sự kiện nhưng phải ghi rõ nếu API chưa hỗ trợ.
- Bài cũ còn ảnh hưởng có nhãn bối cảnh/hiệu lực và lý do có nguồn; không mặc định mọi bài cũ vẫn tác động.
- “Làm mới thư viện” hiện đọc lại danh sách; không mô tả như crawl toàn bộ web nếu hành động không làm vậy.
- Chỉ cung cấp đoạn trích/link theo chính sách nguồn; không yêu cầu hiển thị toàn văn mặc định.

### Connections / OTP — màn hình ưu tiên cao thứ hai

- Chia rõ dữ liệu thị trường và dữ liệu tài khoản SSI, giải thích mỗi kết nối cho phép xem gì.
- Trạng thái: chưa cấu hình → đã cấu hình → cần xác thực → đang xác thực → hoạt động → hết hạn/lỗi. Ranh giới lấy từ backend, không giả lập.
- Flow dễ hiểu: kiểm tra cấu hình → mở phiên → nhập OTP khi được yêu cầu → xác nhận. Hiện trang chỉ hiển thị trạng thái/fingerprint, không nhận trường nhập API key; cấu hình khóa nằm phía server. Nếu đề xuất form quản lý khóa mới phải đánh dấu thay đổi nghiệp vụ/API, không dựng như chức năng đã có.
- OTP hỗ trợ nhập/dán, focus rõ, lỗi cụ thể và số lần thử/thời hạn từ API. UI hiện khóa ở 6 chữ số, nhưng backend chấp nhận 4–8 ký tự; xác nhận hợp đồng SSI thực tế trước khi chốt số ô. Ưu tiên một input semantic, giữ accessibility.
- Không tự nói “OTP đã gửi bằng SMS” hoặc dựng card tin nhắn nhận được: SSI Smart OTP có thể yêu cầu người dùng lấy mã trong ứng dụng. Dùng đúng cơ chế backend/SSI.
- Không cho các chữ số OTP chạy vòng quỹ đạo hoặc dùng animation dài làm chậm xác thực. Giữ hiệu ứng ở biểu tượng/trạng thái nếu cần.
- Modal cần focus trap, trả focus khi đóng, đọc lỗi bằng screen reader; Escape và đóng cần có hành vi được xác định khi request đang chạy; giới hạn thời gian chờ và có đường thoát khi mạng lỗi, tránh khóa người dùng vô hạn trong modal. Không giả định đóng modal luôn hủy xác thực phía server.

### Danh mục

- Đặt loại tiểu khoản, tài khoản hiện chọn và thời điểm dữ liệu trước các KPI.
- Cash, Margin, Derivative có cấu trúc và giới hạn khác nhau; không dùng chung một công thức hoặc chart định giá.
- Phân biệt số SSI cung cấp với số ứng dụng tính. Chênh lệch đối soát và giả định có phần xem rõ.
- Không đổi dữ liệu thiếu thành 0; không đổi sức mua thành tiền mặt; giữ số tiền âm; không gắn VND/scale khi đơn vị chưa được xác minh.
- Bảng desktop có vùng cuộn riêng trên mobile. Khi đổi tài khoản, không để dữ liệu của tài khoản trước xuất hiện như kết quả mới.

### Evidence và Backtest

- Evidence: nối câu trả lời → nhận định → đoạn nguồn → bài/tài liệu → ngày. ID/hash/offset đặt trong chi tiết kỹ thuật; không xóa khả năng đối chiếu.
- Mức xác minh có thể gồm một nguồn đưa tin, đã đối chiếu, mâu thuẫn, thiếu bằng chứng. Không gọi mọi citation là “đã xác nhận sự thật”.
- Link trace hiện công khai với người có URL; không thiết kế như liên kết portfolio riêng tư đã được bảo vệ.
- Backtest: tách cấu hình và kết quả; chỉ hiện metric có dữ liệu; biểu đồ có benchmark, thời gian, nguồn, phí/slippage/giả định. Không đưa một đường equity mẫu vào giao diện live mà thiếu nhãn.

## 10. Component và state cần có trong design system

- Button primary/secondary/ghost/destructive, icon button, tooltip, input/search/select/date field, tabs, menu, drawer, modal.
- Data table, KPI, chart container, ticker row, article row, evidence card, source citation, agent chip, operation timeline, composer.
- Loading/skeleton, refreshing, empty first-use, no search match, partial result, error retry, cancelled, expired session, stale data, conflict.
- Disabled, hover, focus-visible và selected là trạng thái khác nhau. Loading không làm layout nhảy; giữ dữ liệu cũ khi refresh nếu đúng ngữ cảnh, nhưng không giữ nhầm tài khoản/kỳ.
- Motion tham khảo: hover/focus 120–180ms; drawer/modal 180–240ms; pulse nhẹ chỉ khi xử lý thật. Hỗ trợ `prefers-reduced-motion` và hạn chế live-region thông báo quá dày.
- Mục tiêu hit area thực dụng 44x44px trên mobile; khi dùng control nhỏ phải kiểm tra khoảng cách và ngoại lệ. WCAG 2.2 AA target-size minimum là 24 CSS px hoặc điều kiện tương đương, không nhầm mục tiêu thiết kế 44px với yêu cầu AA này: [W3C target size](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html).
- Điều hướng bàn phím, accessible name, focus rõ, biểu đồ có mô tả số liệu, màu không là kênh duy nhất.

## 11. Ràng buộc kỹ thuật và dữ liệu

- Hợp đồng query hiện có: `trace_id`, `status`, `answer`, `claims`, `warnings`, `dataset_snapshot_id`. Progress từ `/api/v1/query/stream` gồm các event thực tế; giữ cancellation.
- Bảo toàn nguồn, thời điểm, chế độ live/snapshot, cảnh báo và identity tài khoản. Không “làm đẹp” bằng cách bỏ dữ liệu bất lợi hoặc che giới hạn bằng chứng.
- Ưu tiên semantic CSS variables và component dùng lại; giảm màu hardcode, inline style và alias trùng vai trò có lộ trình. Không cần ép đổi framework CSS.
- Không làm hỏng ECharts, React Query, route, safe source URL hoặc formatting số chính xác.
- Nếu muốn thêm component library, font hoặc animation dependency, nêu lợi ích, chi phí bundle và phương án không thêm dependency.
- Tránh bundle nặng và font tải thừa. Theme tôn trọng lựa chọn người dùng; có phương án tránh flash sai theme khi tải.
- Mockup dùng tên mã và số giả có nhãn minh họa. Không lấy API key, OTP, số tài khoản, số dư hay capture cá nhân thật để đưa vào prompt/thiết kế công khai.

## 12. Đầu ra yêu cầu từ LLM thiết kế

1. Tóm tắt hiểu sản phẩm và chẩn đoán hiện trạng; phân biệt điều quan sát được, giả thuyết và đề xuất.
2. Hai concept với lý do, khác biệt rõ, trade-off; chọn một hướng đề xuất.
3. Bảng tokens light/dark, font/weight/type scale, spacing, radius, shadow, icon, motion và nguyên tắc sử dụng.
4. Sơ đồ điều hướng desktop/mobile; giải quyết đường vào News/Connections/Backtest.
5. Bố cục cụ thể Chat, Connections, Market, News; mô tả Portfolio, Asset, Evidence, Backtest trong cùng hệ thống.
6. Chat ít nhất 4 state: bắt đầu, đang xử lý với agent thực tế, kết quả có nguồn, thiếu bằng chứng/lỗi. Connections có OTP và phiên hết hạn.
7. Wireframe hoặc mockup ở 390/768/1440px; nếu chỉ mô tả bằng chữ, ghi rõ vị trí, kích thước và thứ tự nội dung.
8. Danh mục component dùng lại và mapping tới API/state hiện có; đánh dấu ý tưởng cần backend mới.
9. Kế hoạch triển khai từng bước, phạm vi file và tiêu chí kiểm tra, giữ hệ thống đang chạy.
10. Các quyết định cần người dùng chọn; chỉ hỏi những điểm thực sự ảnh hưởng phương án.

Thứ tự triển khai đề xuất: tokens/shell → Chat → Connections → Market/News → Portfolio/Asset/Evidence/Backtest → QA toàn bộ. Mỗi bước phải còn dùng được luồng thật, không thay tất cả màn hình bằng demo tĩnh.

Tiêu chí đánh giá: người mới biết bắt đầu ở đâu; câu trả lời dễ đọc; thấy agent/thao tác thật; tìm được nguồn trong ít bước; phân biệt dữ liệu mới/cũ/thiếu; kết nối SSI có hướng xử lý; bảng và composer dùng được trên mobile; hai theme nhất quán; không mất chức năng hoặc bịa dữ liệu.

## 13. File nên cung cấp cho LLM nếu có quyền đọc repository

- `frontend/src/styles/global.css`
- `frontend/src/components/AppShell.tsx`, `frontend/src/components/AstroFiLogo.tsx`
- `frontend/src/app/App.tsx`, `frontend/index.html`, `frontend/package.json`
- `frontend/src/features/chat/ChatConversationPage.tsx`, `frontend/src/features/chat/queryProgress.ts`
- `frontend/src/features/connections/ConnectionsPage.tsx`
- `frontend/src/features/market/FullMarketDashboard.tsx`, `frontend/src/features/asset/AssetPage.tsx`
- `frontend/src/features/news/NewsLibraryPage.tsx`, `frontend/src/features/news/ClaimEvidence.tsx`
- `frontend/src/features/portfolio/PortfolioPage.tsx`, `frontend/src/features/portfolio/portfolioPresentation.ts`
- `frontend/src/features/evidence/EvidencePage.tsx`, `frontend/src/features/backtest/BacktestPage.tsx`
- `frontend/src/types/api.ts`, các adapter trong `frontend/src/api/`
- `frontend/public/brand/`, `docs/astro-fi-brand.md`, `docs/chat-interface.md`
- `docs/planning/ke_hoach_hien_thuc_hoa_finagent.md`, `docs/news-agent.md`

Nếu LLM không có repository, tài liệu này vẫn đủ để bắt đầu phương án. Cần bổ sung ảnh chụp hiện trạng có che dữ liệu cá nhân khi muốn nhận xét thị giác chính xác. Không gửi `.env`, token, credential store, private capture hoặc toàn bộ thư mục runtime.

## 14. Đối chiếu tính năng và dữ liệu để tránh thiết kế vượt hiện trạng

| Ý tưởng giao diện | Dữ liệu/luồng đã xác minh | Giới hạn cần giữ |
|---|---|---|
| Tiến trình và agent đã chọn | SSE có sequence, stage, state, label, detail, agents, counts, elapsed_ms | Dùng event thật; không bắt buộc mọi truy vấn phải qua mọi bước |
| Nguồn cho từng nhận định | claims/evidence có URL, quote, published_at, available_at và ID/hash | Một citation không tự tương đương tin đã được xác minh độc lập |
| Sự kiện cũ còn ảnh hưởng | Domain news đã có event_id, event_status, effective_from/to; query claim có các mốc hiệu lực | Không kết luận backend hoàn toàn chưa có sự kiện; kiểm tra adapter/API trước khi dựng danh sách sự kiện |
| Danh sách News | API frontend có title, source, URL, published_at, updated_at, available_at, version_count, tickers; tổng bài và tổng phiên bản | Chưa có excerpt, thumbnail hoặc event_status trong kiểu NewsLibraryArticle hiện tại |
| SSI | Trạng thái cấu hình riêng FCData/Trading; live-status có ready_for_fcdata/ready_for_trading; session có expiry và attempts_remaining | Sẵn sàng cấu hình khác xác thực phiên, hoạt động stream và độ mới của dữ liệu; không gộp thành một bước thành công |
| Tìm mã toàn cục | Trang Market có danh sách chứng khoán qua SSI, adapter mặc định HOSE, bảng giới hạn 50 hàng | Tìm từ danh sách đầy đủ, không chỉ 50 hàng đang hiện; xác minh HNX/UPCoM và phụ thuộc session trước khi gọi là toàn thị trường |
| Hỏi về mã đang xem | Có trang Asset và Chat | Cần kiểm tra hoặc bổ sung handshake để chuyển câu hỏi/mã sang composer; không tạo nút không có hành vi |
| Lịch sử chat, watchlist web, chọn model, kéo thả tài liệu | Chưa xác minh API đầy đủ cho web | Tách thành ý tưởng mở rộng, xác minh trước khi cam kết; tính năng Telegram không tự trở thành tính năng web |

Các bước SSE hiện có: routing, news_storage, news_discovery, news_verification, market, synthesis, trace. Trạng thái event gồm running/completed/warning; trạng thái lượt chat còn có kết nối, lỗi và hủy. Nhãn thân thiện cần lấy hoặc ánh xạ từ dữ liệu này, không suy diễn tác vụ tài chính chưa được chạy.

## 15. Gợi ý mở đầu khi gửi tài liệu cho LLM khác

Hãy dùng tài liệu này làm ngữ cảnh để đề xuất thiết kế lại toàn bộ Astro Fi. Đọc kỹ sự khác nhau giữa hiện trạng, hướng tham khảo và chức năng cần bổ sung. Tôi muốn một ứng dụng tài chính dễ đọc, có cá tính, nhất quán trên desktop/mobile, cho thấy thao tác agent thật và nguồn bằng chứng rõ ràng. Bạn có thể phản biện palette, font và bố cục đề xuất nếu có phương án tốt hơn. Trước hết hãy đưa ra hai concept, chọn hướng phù hợp nhất, rồi cung cấp design system và phương án từng màn hình có đủ trạng thái. Chưa triển khai giao diện thật trước khi tôi chọn phương án. Nếu không có quyền xem repository hoặc render, hãy nói rõ giới hạn đó và không giả vờ đã khảo sát giao diện.