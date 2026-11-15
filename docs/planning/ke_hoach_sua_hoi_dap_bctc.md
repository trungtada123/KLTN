# Kế hoạch sửa luồng hỏi đáp báo cáo tài chính trên Bản B

## 1. Quyết định và phạm vi

Bản sửa bắt đầu từ **lượt AI hiểu câu hỏi và chọn chức năng**, kết thúc ở **câu trả lời có nguồn PDF**. Bản B đã có AI lập kế hoạch, câu diễn giải `interpreted_question` và danh mục tên chỉ tiêu gợi ý. Việc cần làm là xác định rõ đầu ra nào giữ ý người dùng, đầu ra nào phục vụ tìm kiếm và cách nối chúng tới dữ liệu đã lập chỉ mục. [Định nghĩa câu diễn giải](../../backend/app/contexts/query/infrastructure/query_interpreter.py#L187) · [Ngữ cảnh AI đã nhận](../../backend/app/contexts/query/infrastructure/public_query_context.py#L159)

Các thay đổi tập trung vào lập kế hoạch, chọn báo cáo, tìm bằng chứng, soạn câu và dẫn nguồn. Dùng lại PDF, bảng OCR, chỉ mục ô, bộ tìm đoạn và trình xem nguồn hiện có. ETL, OCR và dựng chỉ mục thuộc luồng chuẩn bị dữ liệu. Kiểm hồi quy Thị trường, Tin tức và câu kết hợp vì chúng dùng chung bước chọn chức năng.

## 2. Luồng đích

```mermaid
flowchart TD
    A["Câu gốc và ngữ cảnh hội thoại"] --> B["AI chọn chức năng, hiểu từng ý và tạo truy vấn tìm"]
    B --> C["Chọn báo cáo ứng viên theo công ty, kỳ và phạm vi"]
    C --> D["Tra ô chính xác nếu yêu cầu phù hợp"]
    D -->|"Ô duy nhất, đủ căn cứ"| F["Chuẩn bị ô và ngữ cảnh bảng hoặc đoạn nguồn"]
    D -->|"Ô chưa khớp, nhiều ô hoặc câu thuyết minh"| E["Tìm từ khóa và vector trong báo cáo ứng viên"]
    E --> F
    F --> G["AI đọc bằng chứng, chọn nguồn và đề xuất câu trả lời"]
    G --> H["Backend đối chiếu nguồn theo từng ý và tính từ các ô đã kiểm"]
    H --> I["Hiện kết quả, phần còn thiếu và nút mở nguồn tương ứng"]
```

### 2.1. AI hiểu câu hỏi và viết lại để tìm

Trong cùng lượt lập kế hoạch, AI đọc **câu nguyên văn**, những lượt hội thoại cần thiết và gợi ý từ danh mục báo cáo. Kế hoạch giữ ba đầu ra sau.

| Đầu ra | Nội dung | Dùng ở đâu |
|---|---|---|
| **Câu nguyên văn** | Cách người dùng viết, yêu cầu trình bày và các lượt liên quan | Lập kế hoạch, kiểm lại ý định, viết câu trả lời và truy vết |
| **Ý định theo từng ý** | Chức năng, công ty, chỉ tiêu cùng các cụm đổi nghĩa, ngày hoặc khoảng kỳ, phạm vi, loại báo cáo, thao tác cần làm và nguồn người dùng chỉ định nếu có | Giới hạn báo cáo cần tìm và đối chiếu bằng chứng |
| **Truy vấn tìm kiếm** | Câu hoặc cụm từ ngắn bổ sung để sửa lỗi gõ, mở rộng chữ viết tắt và dùng tên gần với PDF | Bộ tìm từ khóa và vector, cùng câu gốc khi cần đối chiếu |

Ví dụ, với **“tiền gửi NHNN 31/12/2025 TCB”**, AI chọn BCTC, hiểu `TCB` là Techcombank, nhận ra đây là câu tra số tại một ngày và tạo truy vấn **“Tiền gửi tại Ngân hàng Nhà nước Việt Nam”**. Ngày `31/12/2025` và doanh nghiệp được giữ trong kế hoạch. Phạm vi vẫn là *chưa nêu* nếu người dùng chưa nói riêng hay hợp nhất. Nếu dùng bản hợp nhất phù hợp đang có trong kho, câu trả lời ghi rõ phạm vi đó.

**Quyết định sau phản biện.** Viết lại giúp tìm đúng cách gọi nhưng có thể làm mất ý. Chẳng hạn, sửa lỗi gõ trong *“chứng khoản đầu tư sẵn sàng để bán”* là hợp lý. Rút thành *“chứng khoán đầu tư”* làm đổi chỉ tiêu. Kiểm các ràng buộc người dùng nêu rõ và giữ nguyên những cụm đổi nghĩa. Nếu truy vấn viết lại bị lệch hoặc không có, dùng câu gốc trong phạm vi đã xác định. Bắt đầu với tối đa một truy vấn bổ sung cho mỗi ý và đo giá trị của nó. [Nghiên cứu Rewrite–Retrieve–Read](https://aclanthology.org/2023.emnlp-main.322/)

### 2.2. Chọn PDF và tìm nguồn

- Ưu tiên PDF phù hợp với công ty, loại báo cáo và phạm vi đã nêu. Giữ riêng **ngày công bố**, **kỳ báo cáo** và **kỳ trên cột số liệu**. Báo cáo quý II và bán niên soát xét có thể cùng ngày kết thúc.
- Dùng lại kết quả tra ô chính xác khi có một ô đáp ứng yêu cầu và đủ bằng chứng. Nếu tên dòng chưa khớp, có nhiều ô hoặc câu hỏi cần đọc thuyết minh, dùng bộ tìm từ khóa và vector trong các PDF ứng viên. Cho báo cáo đúng công ty có metadata chưa đầy đủ vào tập ứng viên giới hạn để kiểm trên tài liệu. Bìa nằm sau công văn vẫn có thể cung cấp bằng chứng kỳ báo cáo.
- Bắt đầu bằng Top 5 theo từng ý cần nguồn. Khi biết chính xác còn thiếu gì, cho phép một lượt tìm bổ sung có mục tiêu trong ngân sách thời gian của lượt hỏi. Truy vết ghi rõ PDF nào được xét và đường tìm nào đã chạy.

**Quyết định sau phản biện.** Điểm khớp tên giúp tìm nhanh và một ô đã xác minh là bằng chứng có giá trị. Phép so tên vẫn có thể trượt vì cách PDF ghi chữ viết tắt. Với ca NHNN của TCB, bước đó trượt rồi đường dự phòng yêu cầu bìa ở trang 1, dù bìa thật ở trang 3. Mở đường tìm dự phòng sớm. Chỉ xác nhận số khi đã có bằng chứng đúng dòng, cột và báo cáo. [Chọn báo cáo](../../backend/app/integrations/financial_query_tasks.py#L121) · [Đường tra ô](../../backend/app/integrations/financial_query_tasks.py#L785) · [Điều kiện bìa hiện tại](../../backend/app/integrations/financial_reports.py#L1002)

### 2.3. Đưa dữ liệu đúng cấu trúc cho AI

Các bảng đã kiểm của TCB, HPG và SAWACO giữ nguyên cấu trúc trong kho. Dùng mã bảng hoặc mã đoạn từ kết quả tìm kiếm để lấy lại dữ liệu đã lưu. Bảng vừa dung lượng thì đưa nguyên bảng. Với bảng dài, đưa trọn các dòng ứng viên, đủ các tầng tiêu đề cột, đơn vị, kỳ, phạm vi và mã từng ô. Nếu đơn vị ở khối văn bản đi kèm hoặc bảng tiếp trang, dùng quan hệ nguồn đã kiểm trong dữ liệu hiện có. Giữ cả giá trị theo cách PDF in và giá trị số để tính, ví dụ `(44.072.180.824)` biểu thị số âm.

**Quyết định sau phản biện.** Top 5 chọn nơi cần đọc. Việc gửi cả năm bảng có thể tăng thời gian và đưa thêm nhiều dòng dễ nhầm. Cắt một số ký tự cố định lại có thể bỏ mất nguyên hàng cần đọc. Trong dữ liệu đã kiểm, ngưỡng 700 ký tự bỏ mất dòng lợi nhuận SAWACO và dòng lãi vay HPG, còn ngưỡng 1.800 ký tự bỏ mất dòng Tổng tài sản cuối bảng TCB. Đường tra chính xác TCB vẫn có thể trả đúng vì đã gửi riêng dữ kiện của ô. Khi nghiệm thu cần kiểm **nội dung thật mà AI nhận**, bên cạnh chất lượng câu trả lời. Các phát hiện này xác nhận giới hạn của cách trích đoạn. Nguyên nhân các lượt chat SAWACO và HPG cũ vẫn cần phân biệt theo trace từng lượt. [Đoạn 700 ký tự](../../backend/app/integrations/financial_reports.py#L182) · [Đoạn 1.800 ký tự](../../backend/app/integrations/financial_reports.py#L809) · [Cách gửi ô đã xác minh](../../backend/app/integrations/financial_ai_dialogue.py#L183) · [TAT-QA về bảng, văn bản và phép tính](https://aclanthology.org/2021.acl-long.254/)

### 2.4. Chọn bằng chứng, đối chiếu và hiển thị

- **AI đọc nguồn và chọn mã ô hoặc đoạn cho từng ý.** Nó có thể nhận ra hai cách gọi của cùng chỉ tiêu. Một mã ô tồn tại vẫn có thể chỉ nhầm dòng tổng, dòng thành phần hoặc một chỉ tiêu gần nghĩa.
- **Backend đối chiếu trước khi công bố.** Tra mã ô AI đã chọn trong tập bằng chứng của lượt hỏi. Xác nhận đúng PDF đã đăng ký, bảng, dòng, cột và các điều kiện đã nêu như mã dòng, kỳ và phạm vi. Lấy số, dấu và đơn vị từ ô nguồn. Với phép tính, kiểm từng ô và tính từ dữ liệu gốc. Với câu thuyết minh, gắn từng kết luận với đoạn hỗ trợ cụ thể. [Bước xác nhận số hiện tại](../../backend/app/integrations/financial_query_tasks.py#L249) · [Bộ kiểm vị trí trích dẫn](../../backend/app/integrations/financial_publication_validator.py#L280) · [Nghiên cứu ALCE về chất lượng trích dẫn](https://aclanthology.org/2023.emnlp-main.398/)
- **Sửa cả đường xác nhận sau khi tìm dự phòng.** Hiện kết quả tìm dự phòng vẫn qua `_certified_numeric`, rồi qua `row_matches`. Nếu giữ nguyên điều kiện khớp tên ở bước đó, một ô đúng vẫn có thể bị chặn lần thứ hai. Giữ phép so tên để tra nhanh. Khi tìm dự phòng, AI chọn mã ô kèm nhãn dòng và ngữ cảnh bảng để giải thích vì sao ô đó đáp ứng câu hỏi gốc. Backend kiểm địa chỉ nguồn và các ràng buộc đã xác định. Chênh lệch do `<br>` hoặc chữ viết tắt có căn cứ trong PDF được xử lý theo bằng chứng đó. Với hai dòng gần nghĩa, chẳng hạn *tiền gửi tại NHNN* và *tiền gửi của khách hàng*, yêu cầu căn cứ phân biệt từ bảng. Nếu vẫn mơ hồ, tìm thêm có mục tiêu hoặc giữ riêng ý chưa xác nhận. [Xác nhận kết quả từ worker](../../backend/app/integrations/financial_query_tasks.py#L925) · [Phép so tên hiện tại](../../backend/app/integrations/financial_publication_validator.py#L192)
- **Chat giữ phần có căn cứ.** Nếu thiếu nguyên nhân, vẫn đưa số liệu và phép tính đã kiểm. Nếu AI soạn lỗi sau khi kiểm ô, hiện số liệu đã đối chiếu cùng nguồn và ghi rõ tình trạng diễn đạt. Phân biệt lỗi khiến bước tìm chưa chạy, đã tìm nhưng thiếu bằng chứng, và có nhiều nguồn phù hợp dẫn tới các đáp án khác nhau.
- **Chỉ hỏi lại khi lựa chọn ảnh hưởng đến đáp án.** Nếu người dùng nói *“cái nào cũng được”* khi được hỏi kỳ, hệ thống tự chọn kỳ phù hợp gần nhất có nguồn. Giữ phạm vi đã nêu như *hợp nhất* và nói rõ kỳ đã dùng.
- **Nút “Mở nguồn PDF”** dùng mã nguồn đã chọn để mở đúng ô hoặc đoạn. Khi nguồn hỗ trợ câu trả lời nhưng mới xác định được trang, mở trang và ghi rõ mức định vị. Tài liệu mới chỉ liên quan được gắn nhãn tham khảo. [Cách web vẽ vùng nguồn](../../frontend/src/features/chat/FinancialReportChat.tsx#L116)

## 3. Ví dụ kết quả trên chat

Các câu trả lời dưới đây là **kết quả kỳ vọng để nghiệm thu**, dựa trên các ô đã đối chiếu trong kho thử.

| Câu người dùng hỏi | Hệ thống xử lý gì | Kết quả kỳ vọng |
|---|---|---|
| **“tiền gửi NHNN 31/12/2025 TCB”** | Mở rộng NHNN. Khi tên dòng trượt, tìm bảng, chọn ô thuộc cột 2025 và kiểm phạm vi. | “Tiền gửi tại Ngân hàng Nhà nước Việt Nam của Techcombank tại 31/12/2025 là **82.162.772 triệu đồng**, theo BCTC hợp nhất.” Mở đúng ô trang PDF 11. Đổi sang 2024 phải trả **54.353.153 triệu đồng** và mở cột 2024. |
| **“Tiền gửi NHNN TCB cuối 2025 tăng bao nhiêu so với cuối 2024? Có phải do tăng dự trữ bắt buộc?”** | Tách ý so sánh và ý nguyên nhân. Tính từ hai ô, tìm thuyết minh cho ý thứ hai. | “Tăng **27.809.619 triệu đồng**.” Có nguồn cho từng số gốc. Nếu thuyết minh được tìm chỉ mô tả chính sách, ghi “Nguồn đã đọc chưa xác nhận mức tăng này là do tăng dự trữ bắt buộc.” |
| **“Lợi nhuận sau thuế SAWACO riêng quý III/2025 và lũy kế chín tháng?”** | Lấy trọn dòng và đủ hai tầng tiêu đề. Kiểm cả khoảng kỳ vì hai cột cùng kết thúc 30/09. | Một câu trả lời có **349.658.628.491 đồng** cho riêng quý III và **883.528.215.713 đồng** cho lũy kế. Hai nút mở đúng hai ô ở trang PDF 8. |
| **“Tiền lãi vay đã trả của HPG trong báo cáo riêng sáu tháng đầu 2025. Giữ dấu theo bảng.”** | Chọn mã 14 trong báo cáo lưu chuyển tiền tệ, cột Kỳ này. Dùng nguyên chuỗi ô khi trích. | “Tiền lãi vay đã trả kỳ này là **(44.072.180.824) đồng**.” Dấu ngoặc biểu thị số âm. Nút mở đúng ô trang PDF 10. |
| **“Tổng tài sản hợp nhất TCB” → “cái nào cũng được”** | Nếu hệ thống đã hỏi kỳ, hiểu người dùng giao quyền chọn kỳ. Giữ yêu cầu hợp nhất. | “Theo kỳ gần nhất có số liệu phù hợp trong kho thử, tổng tài sản hợp nhất tại **31/12/2025** là **1.192.344.137 triệu đồng**.” Mở đúng dòng cuối bảng ở trang PDF 11. |

## 4. Thứ tự triển khai và điều kiện nghiệm thu

| Mốc | Việc làm | Kiểm để qua mốc |
|---|---|---|
| **1. Đo Bản B hiện tại** | Cố định phiên bản kho PDF. Ghi đáp án, kỳ, đơn vị và ô hoặc đoạn nguồn từ PDF gốc. Dành một nhóm câu mới để kiểm sau khi sửa. | Lưu trace trước sửa, gồm ý định, báo cáo đã xét, đường tìm, nguồn chọn, trạng thái kiểm và thời gian. |
| **2. Nối AI hiểu và viết lại với đường tìm** | Hoàn thiện đầu ra theo mục 2.1. Sửa chọn PDF và nối truy vấn vào bộ tìm đang có. | Buộc tra ô trượt trong ca NHNN. Trace phải có câu gốc, ý định, truy vấn đã dùng và bước tìm thực sự chạy. Thử đổi năm và thử một câu có chỉ tiêu gần nghĩa. |
| **3. Đưa bảng có cấu trúc tới bước đọc nguồn** | Lấy bảng, dòng và ô theo mã từ kết quả tìm kiếm. Nối kiểm chứng và trình xem PDF vào cùng bằng chứng. Sửa đường xác nhận sau khi tìm dự phòng theo mục 2.4. | Kiểm đầu vào AI với dòng cuối bảng TCB, tiêu đề quý/lũy kế SAWACO và dấu âm HPG. Đối chiếu mã ô backend chọn với vùng khoanh khi bấm nút trên web. Chạy đủ ba ca kiểm đối chiếu trước khi qua mốc. |
| **4. Sửa trả lời một phần và làm rõ** | Hoàn thiện phép tính, câu nhiều ý, chọn kỳ khi được giao quyền và thông báo lỗi theo từng bước. | Câu hỏi nguyên nhân vẫn giữ phần phép tính có nguồn. Lượt *“cái nào cũng được”* kết thúc vòng hỏi kỳ. Giả lập gián đoạn ở bước tìm và bước soạn để kiểm trạng thái và dữ kiện còn dùng được. |
| **5. So trước và sau trên web** | Chạy lại bộ đối chứng và nhóm câu mới trên cùng kho. Bổ sung câu riêng/hợp nhất, quý II/bán niên, dòng tổng/thành phần, nguồn chỉ đến trang và báo cáo chưa có. Thử lại các ca đại diện và kiểm một câu mỗi loại Thị trường, Tin tức, kết hợp. | Có thêm ca đủ nguồn được trả đúng, các ca vốn đúng tiếp tục đúng, **0 số sai được công bố trong bộ nghiệm thu** và liên kết nguồn mở đúng ô hoặc trang đã hứa. Ghi số lần hỏi lại, tỷ lệ trả một phần và thời gian chờ điển hình cùng p95 trên đủ số lượt, theo đường tra trực tiếp và đường tìm dự phòng. So trên cùng cấu hình và tách lượt khởi động worker với lượt worker đã sẵn sàng. |

### Các ca kiểm đối chiếu bắt buộc

| Tình huống | Kết quả phải thấy |
|---|---|
| **Đúng ô dù tra tên trượt.** Buộc tra ô chính xác trượt. Cho đường tìm dự phòng đọc bảng và chọn dòng NHNN ở cột 31/12/2025 dù nhãn nguồn có `<br>` và chữ viết tắt. | Chat trả **82.162.772 triệu đồng**, mở đúng ô năm 2025. Trace đi qua cả bước tìm dự phòng và bước công bố. |
| **Ô thật nhưng sai kỳ.** Với cùng yêu cầu 2025, đưa ô NHNN **54.353.153 triệu đồng** của cột 31/12/2024 vào bước kiểm. | Phát hiện sai kỳ và loại ô đó khỏi kết quả năm 2025. Nếu tìm lại được đúng ô, chat trả đúng số năm 2025. |
| **Ô thật, đúng kỳ nhưng sai chỉ tiêu.** Với câu hỏi về tiền gửi tại NHNN, buộc đầu ra AI chọn ô *Tiền gửi của khách hàng* vốn đúng PDF, kỳ và đơn vị. Tiêm lựa chọn này vào bước đối chiếu cuối. | Bước đối chiếu phát hiện sai chỉ tiêu. Chat có thể trả ô NHNN sau khi tìm lại và xác minh, hoặc ghi rõ phần này chưa xác nhận. Nếu câu có ý khác đã xác minh, giữ số và nguồn của ý đó. |

**Điều kiện mở rộng.** Bất kỳ ca nào xuất bản số từ sai chỉ tiêu, sai kỳ, sai đơn vị, sai dấu hoặc sai phạm vi đều cần sửa và chạy lại trước khi bật cho người dùng. Báo cáo hai kết quả riêng gồm **độ đúng khi tìm được bằng chứng** và **số câu đủ nguồn mà hệ thống thực sự trả được**. Nhờ đó có thể phát hiện một bản sửa vừa tăng số câu trả lời vừa tăng lỗi công bố, hoặc giữ độ đúng bằng cách từ chối quá nhiều câu.

## 5. Nghiệm thu đợt sửa đầu trên kho thử

Đã nối truy vấn viết lại với đường tìm PDF và sửa bước kiểm cuối trong cùng bản. Câu gốc bảo toàn phiên bản báo cáo đã yêu cầu, kể cả khi câu diễn giải của AI bỏ mất cụm *“bán niên đã soát xét”*. Nếu AI chọn sai ô, bước đối chiếu loại ô đó. Hệ thống chỉ dùng ô thay thế khi kiểm lại PDF và xác nhận được duy nhất một ô phù hợp.

- Bộ đối chứng trước sửa có **6/8 ca đạt**. Hai ca NHNN dừng dù kho có đúng ô. Bản thử sau sửa đã trả đủ cả tám ca trên cùng catalog, gồm **82.162.772 triệu đồng** cho năm 2025 và **54.353.153 triệu đồng** cho năm 2024. Bộ web mở rộng đạt **16/16**, gồm ba ca trả một phần đúng kỳ vọng vì thiếu căn cứ nguyên nhân hoặc thiếu đúng báo cáo.
- Hai ca ép AI chọn ô sai dùng ô có thật trong cùng PDF. Bộ kiểm nhận diện ô năm 2024 và ô *Tiền gửi của khách hàng* khi câu hỏi yêu cầu NHNN năm 2025. Trace ghi lại mã ô bị bác và số công bố đến từ đúng ô năm 2025.
- Câu hỏi kết hợp phép trừ với nguyên nhân trả **27.809.619 triệu đồng** kèm hai ô nguồn và ghi rõ chưa tìm thấy đoạn thuyết minh xác nhận nguyên nhân. Chrome đã mở đúng khung ô ở hai cột NHNN và dòng Tổng tài sản.

Hồ sơ ở `D:/experiments/bctc-plan-acceptance-20261115`. Kết quả bản cuối nằm trong `edition-regression.json`, `edition-forced-reject-*-proof.json` và `browser-edition.json`. Backend đạt **2.508 kiểm thử** với cấu hình mặc định và bỏ qua 13 ca cần thư viện hoặc dữ liệu thử bổ sung. Ba tệp kiểm thử giao diện liên quan đạt **53 ca**.

Đợt này nghiệm thu trên kho thử. Một số lượt vẫn trả trạng thái một phần khi phần diễn đạt của AI chưa qua kiểm tra, đồng thời giữ số và nguồn đã đối chiếu. Worker thử dùng CPU và môi trường đối chứng trước đó dùng GPU, nên thời gian ghi trong từng lượt dùng để quan sát. Đo p95 trên cùng cấu hình thuộc bước kiểm trước khi mở rộng.

## 6. Giữ đoạn tham khảo và báo đúng lý do khi chưa đủ căn cứ

### 6.1. Vấn đề và quyết định

Bản B đã có `candidate_sources` và giao diện mở các đoạn liên quan. Nhánh đọc thuyết minh dự phòng có thể đã lấy đoạn rồi trả kết quả thiếu bằng chứng mà bỏ các đoạn đó. Nhánh tra số dự phòng cũng có thể chỉ trả lý do bác ô. Khi kết quả thiếu cả `financial` lẫn `source_turns`, chat hiển thị nó như kết quả chung và không nhận được danh sách đoạn PDF. [Đọc thuyết minh dự phòng](../../backend/app/integrations/financial_reports.py#L1235) · [Tra số dự phòng](../../backend/app/integrations/financial_query_tasks.py#L1116) · [Cách chat nhận kết quả BCTC](../../frontend/src/features/chat/ChatConversationPage.tsx#L416)

**Giữ Top 5 cho bước đọc nguồn. Hiện từ 0 đến 3 đoạn tham khảo khi chúng giúp ích cho phần chưa trả lời được.** Chọn theo yêu cầu còn thiếu và tài liệu thực sự đã đọc. Cùng chủ đề có thể chưa đủ để kết luận. Câu hỏi nguyên nhân cần đoạn nêu nguyên nhân của chính biến động đó. Đoạn mô tả quy định dự trữ vẫn có ích để đọc thêm khi được gắn nhãn rõ. Azure AI Search cũng có thể trả đoạn trích liên quan riêng với câu trả lời trực tiếp. [Tài liệu Azure AI Search](https://learn.microsoft.com/en-us/azure/search/semantic-answers) · [Tài liệu Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-how-retrieval.html)

| Trạng thái thực tế | Phản hồi trên chat |
|---|---|
| **Kho thiếu đúng báo cáo** | Nêu doanh nghiệp, kỳ và phiên bản đã yêu cầu. Ví dụ “Kho hiện chưa có BCTC hợp nhất Techcombank năm 2035.” Nếu danh mục xác nhận đang có bản 2025, có thể hiện lựa chọn “Xem BCTC hợp nhất TCB năm 2025” để người dùng chủ động đổi kỳ. Lựa chọn này nằm ngoài các đoạn tham khảo cho năm 2035. |
| **Đã đọc đúng báo cáo, thiếu căn cứ cho một ý** | Giữ những ý đã xác minh. Nêu phần còn thiếu theo chỉ tiêu, kỳ hoặc nguyên nhân. Hiện đoạn tham khảo đúng chủ đề nếu có. |
| **Ô được đề xuất không phù hợp** | Nếu ô đúng chỉ tiêu nhưng sai kỳ, có thể nêu “Ô tìm được thuộc cột 31/12/2024. Mình chưa xác minh được cột 31/12/2025.” Chỉ nêu khi kỳ được xác nhận từ nguồn. Bỏ ô sai khỏi số công bố. Loại các đoạn sai chỉ tiêu, chẳng hạn *tiền gửi của khách hàng* trong câu hỏi *tiền gửi tại NHNN*. |
| **Chưa đọc được PDF hoặc bước phân tích bị gián đoạn** | Nêu bước gặp sự cố. Nếu đã thu được đoạn hữu ích, giữ chúng. Nếu chưa lấy được đoạn nào, hiển thị lý do và cách thử lại phù hợp. |
| **Đã đối chiếu ô, phần diễn đạt gặp lỗi** | Hiện số, đơn vị, kỳ và nút mở ô PDF đã kiểm. Báo riêng rằng phần diễn đạt chưa hoàn tất. |

### 6.2. Thứ tự triển khai

1. **Ghi lại bộ đối chứng và xác định trạng thái ở backend.** Tái hiện ca đọc thuyết minh và tra số đã tìm được đoạn nhưng kết quả rỗng, ca thiếu báo cáo năm 2035 và ca lỗi dịch vụ. Ghi riêng kết quả chọn báo cáo, kết quả truy xuất PDF, kết quả đối chiếu từng ý và lỗi diễn đạt. Dùng sự kiện từ từng bước để chọn thông báo. `not_queried` chỉ là giá trị mặc định cho mã bộ dữ liệu. Khi báo cáo đã đăng ký có thể đọc và metadata chỉ mục ô chưa đầy đủ, thử đường đọc đoạn trong PDF ứng viên rồi xác nhận phạm vi trước khi công bố. Giữ ràng buộc phiên bản mà người dùng nêu rõ. [Mã bộ dữ liệu mặc định](../../backend/app/contexts/query/infrastructure/ai_query_runtime.py#L721) · [Điều kiện phạm vi khi đọc thuyết minh](../../backend/app/integrations/financial_reports.py#L1131)
2. **Giữ đoạn ngay sau khi tìm.** Dùng các đoạn thực sự trả về từ lần truy xuất hiện có. AI đánh giá liên quan trong lượt đọc bằng chứng. Nếu AI gián đoạn, dùng lại các đoạn đã xác định được tài liệu và có dấu hiệu liên quan rõ từ nhãn bảng hoặc tiêu đề. Áp dụng ràng buộc công ty, kỳ, phạm vi và phiên bản trước khi hiện đoạn. Xếp ưu tiên theo ý người dùng còn thiếu, bỏ đoạn trùng, giữ phần văn bản nguyên gốc. Đoạn từ bảng phải giữ ngữ cảnh đủ để đọc được dòng và kỳ của cột. Nếu chưa xác nhận được tính liên quan, để danh sách rỗng.
3. **Đưa đoạn qua cấu trúc kết quả BCTC hiện có.** Dùng `candidate_sources` cho đoạn tham khảo và `citations` cho bằng chứng đã dùng để trả lời. Giữ mã đoạn, báo cáo và trang cùng lượt hỏi đã lưu để nút mở PDF dùng cơ chế phân quyền hiện có. Tái dùng khối giao diện sẵn có với nhãn **“Đoạn tham khảo trong PDF”**. Hiện tên báo cáo, kỳ, trang và đoạn ngắn. Chỉ khoanh vùng nếu nguồn có tọa độ đã đối chiếu. Với câu nhiều ý hoặc nhiều nhánh, giữ nguồn của từng phần đã xác minh ngay cả khi phần khác chỉ có đoạn tham khảo. [Khối đoạn tham khảo](../../frontend/src/features/chat/FinancialReportChat.tsx#L378) · [API mở nguồn theo lượt hỏi](../../backend/app/integrations/financial_reports.py#L1821)
4. **Nghiệm thu trên web và lịch sử chat.** Chạy các ca dưới đây trên cùng bộ PDF trước và sau sửa. Kiểm lời giải thích, dữ kiện đã giữ, các đoạn tham khảo thực sự hữu ích và nút mở đúng PDF. Mở lại cuộc trò chuyện và kiểm quyền từ một tài khoản khác. Khi lượt mở nguồn đã hết hạn theo cơ chế hiện có, hiện rõ tình trạng đó và cho người dùng thử lại từ chat. Ghi thời gian chờ riêng cho các ca cần đường tìm dự phòng. [Kiểm quyền mở nguồn](../../backend/app/api/v1/financial_reports.py#L121) · [Vòng đời lượt BCTC](../../backend/app/integrations/financial_reports.py#L611)

### 6.3. Ca nghiệm thu bắt buộc

| Ca kiểm | Điều kiện đạt |
|---|---|
| **TCB hỏi chênh lệch NHNN và nguyên nhân dự trữ bắt buộc** | Giữ **27.809.619 triệu đồng** cùng hai ô gốc ở phần có căn cứ. Hiện đoạn về quy định ở **trang 47** nếu truy xuất được đoạn hữu ích. Ghi rõ báo cáo chưa xác nhận nguyên nhân từ các đoạn đã đọc. |
| **Tra số và thuyết minh đều có kết quả gần đúng** | Khi AI chọn ô NHNN 2024 cho câu 2025 hoặc chọn nhầm dòng tiền gửi khách hàng, bước kiểm xử lý đúng như ca đối chứng. Khi một đoạn đúng chủ đề còn thiếu điều kiện để trả lời, giữ nó ở mục tham khảo. Nếu Top 5 đều lệch hoặc trùng phần đã dẫn, mục tham khảo không xuất hiện. |
| **Thiếu báo cáo 2035 hoặc bản bán niên đã soát xét** | Thông báo nêu đúng công ty, năm hoặc phiên bản thiếu. Các số từ báo cáo khác không xuất hiện như đáp án. Lựa chọn báo cáo khác, nếu có, dùng kỳ trong danh mục và chờ người dùng chọn. |
| **Gián đoạn ở các thời điểm khác nhau** | Kiểm riêng khi chưa đọc PDF, khi đã truy xuất đoạn nhưng AI chưa đánh giá được, và khi chỉ lỗi diễn đạt sau xác minh. Mỗi trường hợp hiện đúng trạng thái và giữ phần dữ liệu đã có. |
| **Câu trả lời đầy đủ và mở lại trên web** | Ca NHNN 2025, SAWACO quý và lũy kế cùng các ca cũ vẫn đúng số và nguồn. Ca trả một phần giữ được đoạn và nút mở khi xem lại lịch sử. Các đoạn tham khảo dùng cùng cơ chế phân quyền mở nguồn. |

**Điều kiện hoàn tất đợt sửa.** Hai đường dự phòng giữ được đoạn phù hợp cho người dùng đọc. Hai ca thiếu báo cáo trả đúng lý do. Các ca trả một phần giữ được giá trị đã kiểm. Bộ nghiệm thu không công bố số sai.

### 6.4. Kết quả nghiệm thu trên kho thử

- Trên cùng bộ PDF, câu hỏi mức tăng tiền gửi NHNN của TCB giữ **27.809.619 triệu đồng** và hai ô gốc ở cả hai lượt. Bản sửa thêm đoạn thuyết minh trang **47** vào mục **Đoạn tham khảo trong PDF** và báo rõ phần nguyên nhân còn thiếu căn cứ. [Lượt trước sửa](../../../bctc-plan-acceptance-20261115/section6-before.json) · [Lượt sau sửa](../../../bctc-plan-acceptance-20261115/section6-after-first.json)
- Ca thiếu BCTC TCB năm **2035** hiện lựa chọn bản **2025**. Chrome xác nhận hệ thống chỉ truy vấn bản 2025 sau khi người dùng bấm chọn. Đoạn trang 47 vẫn mở được sau khi tải lại lịch sử chat. Yêu cầu mở nguồn bằng khóa hội thoại khác trả `404`. Ca giao diện hết hạn được kiểm bằng phản hồi `404` mô phỏng. [Lượt kiểm Chrome](../../../bctc-plan-acceptance-20261115/section6-browser.json)
- Ba ca lỗi được mô phỏng ở đúng bước xử lý. Lỗi đọc PDF báo thử lại. Gián đoạn phân tích vẫn giữ đoạn đã lấy. Lỗi diễn đạt vẫn giữ số và ô đã xác minh. Bài kiểm tra số mô phỏng thêm ô sai kỳ để kiểm rằng chi tiết sai không được dùng làm đáp án và đoạn liên quan vẫn đi tới bước lưu.
- Hồi quy trên API web đạt **16/16**, gồm các ca BCTC, Thị trường, Tin tức và câu kết hợp. Ca hỏi mức tăng và nguyên nhân mất **12,7–17,4 giây** ở hai lượt sau sửa. Đây là số đo của hai lượt trên kho thử. Backend có **2.514 ca đạt, 13 ca bỏ qua**. Frontend có **104 ca đạt** và qua kiểm tra kiểu TypeScript. [Hồi quy qua API](../../../bctc-plan-acceptance-20261115/section6-regression.json) · [Nhật ký kiểm thử backend](../../../bctc-plan-acceptance-20261115/section6-backend.log)
- Sau khi khởi động lại backend ở chế độ chạy thường và đợi trình đọc PDF sẵn sàng, ba ca mức tăng và nguyên nhân, đọc thuyết minh, và thiếu báo cáo 2035 đều đạt. [Lượt kiểm sau khởi động](../../../bctc-plan-acceptance-20261115/section6-live-final.json)

## 7. Sửa bốn lỗi hỏi đáp trên báo cáo PMS vừa nhập qua Prefect

Phạm vi đợt này là đường từ câu hỏi đến câu trả lời có nguồn trong kho thử. Lượt Prefect đưa PDF PMS vào kho và web đã truy xuất được đúng PDF. Bốn ca dưới đây kiểm thêm khả năng sử dụng đoạn và ô trong báo cáo mới.

### 7.1. Đối chứng từ lượt lỗi và PDF

| Câu hỏi | Bước dừng đã xác nhận | Đáp án đối chiếu |
|---|---|---|
| Phương pháp lập và khoảng thời gian của báo cáo lưu chuyển tiền tệ | Hai lượt cùng chọn đúng bản hợp nhất và lấy được đoạn trang 9 chứa cả hai ý. Đường đọc đoạn chỉ công bố khi chọn được một trích dẫn hợp lệ. Trace cũ thiếu mã lý do của bước chọn hoặc đối chiếu trích dẫn. Cả lượt có và lượt bỏ tiêu đề dán đều lỗi. [Đường chọn đoạn](../../backend/app/integrations/financial_reports.py#L1391) | Phương pháp **gián tiếp**, từ **01/01/2026 đến 30/09/2026**. Trang PDF **9**. Quý III xác định phiên bản báo cáo, còn khoảng thời gian của bảng lấy từ tiêu đề bảng. |
| Tài sản cố định hữu hình được dùng làm gì liên quan đến khoản vay? | Bộ kiểm kế hoạch báo `Unconfirmed material proposal cannot execute`. Lượt dừng trước khi truy vấn và log cũ thiếu tên trường bị đánh dấu đề xuất. [Điều kiện kiểm kế hoạch](../../backend/app/contexts/query/infrastructure/query_interpreter.py#L1618) | Tài sản cố định hữu hình dùng để **thế chấp, cầm cố cho các khoản vay ngân hàng**. Trang PDF **13**. |
| Mục V.26 liệt kê loại thuế nào và thuế suất TNDN bao nhiêu? | Đã lấy đoạn trang 17. Bộ kiểm phát hiện `20%` trong kết quả rồi yêu cầu chứng minh bằng ô bảng. Danh sách và đoạn có thuế suất chỉ còn ở mục tham khảo. Kế hoạch cũng gắn `V.26` vào `row_code`, dù đó là mã mục thuyết minh. [Bộ kiểm công bố](../../backend/app/integrations/financial_query_tasks.py#L1416) | **Thuế TNDN với thuế suất 20%, thuế GTGT và các loại thuế khác theo quy định hiện hành**. Trang PDF **17**. Đây là nội dung PMS công bố trong báo cáo này. |
| Mục V.24, phí lãi vay ngân hàng lũy kế chín tháng 2026 tăng bao nhiêu so với 2025? | Hai lượt có hai khoảng so sánh và phép trừ, nhưng thiếu thứ tự toán hạng, nên dừng trước bước chọn PDF. Hàm phục hồi thứ tự hiện hữu chỉ nhận các mốc ngày, nên bỏ qua hai khoảng lũy kế. Khi kiểm dữ liệu riêng, bảng đã lưu có hai ô và hai khoảng chín tháng. Hai ô vắng trong chỉ mục tra số chính xác và chưa có bằng chứng về đơn vị. `V.24` cũng bị đưa vào `row_code`. [Phục hồi thứ tự hiện tại](../../backend/app/contexts/query/infrastructure/query_interpreter.py#L1461) · [Vị trí dừng](../../backend/app/integrations/financial_query_tasks.py#L1510) · [Bộ dựng chỉ mục](../../backend/scripts/build_financial_exact_lookup.py#L124) | **3.683.561.615 − 2.453.557.705 = 1.230.003.910** theo số in ở dòng *Phí lãi vay NH*, trang PDF **16**. Bảng không ghi đơn vị và lượt soát 17 trang chưa tìm thấy dòng công bố đơn vị áp dụng chung. Khi chưa có thêm bằng chứng, ghi rõ tình trạng đơn vị và dẫn cả hai ô. |

### 7.2. Thứ tự triển khai

1. **Ghi bộ đối chứng và phân biệt bốn điểm dừng.** Giữ bản PDF, catalog và chỉ mục như lúc người dùng hỏi. Ghi mã lỗi theo bước lập kế hoạch, tìm ứng viên, kiểm trích dẫn và kiểm toán hạng. Với ca trang 9, thêm lý do có thể kiểm lại như AI chọn rỗng, sai mã đoạn, hoặc trích dẫn nằm ngoài đoạn. Ưu tiên ghi mã nguồn và mã lỗi để kiểm tra hành vi.
2. **Sửa đầu vào dựa trên nghĩa câu gốc.** Giữ riêng loại báo cáo, khoảng thời gian cần trả lời, mã mục thuyết minh và mã dòng chỉ tiêu. Cho kế hoạch dựa trên câu gốc và danh mục để sửa một lượt khi một trường chưa có căn cứ. Câu hỏi so sánh cần nêu phép tính, kỳ được so và kỳ đối chiếu. Chỉ suy ra thứ tự khi quan hệ rõ từ câu hỏi và hai khoảng thời gian đã xác định. Hỏi một lần nếu thiếu thông tin từ người dùng và thông tin đó làm đổi kết quả. Khi lượt chưa tìm nguồn, giao diện báo ở bước lập kế hoạch thay vì báo thiếu căn cứ PDF.
3. **Đọc và kiểm bằng chứng theo từng ý.** AI nhận Top 5, cấu trúc bảng còn nguyên khi có, và chọn đoạn, tiêu đề hoặc ô cho từng ý. Với câu về phương pháp, ngày hoặc thuế suất được viết trong văn bản, backend lấy trích dẫn theo mã đoạn và vị trí trong nguồn, giữ nguyên chữ gốc. Xác nhận mỗi dữ kiện nằm trong đoạn thực sự hỗ trợ nó. Với số tra bảng và phép tính, lấy giá trị có dấu từ ô, kiểm dòng, cột, kỳ, đơn vị và phiên bản trước khi hiển thị. Nếu AI trả trích dẫn không hợp lệ, cho sửa có mục tiêu một lượt. Câu trả lời giữ các ý đã qua kiểm tra và chỉ đưa đoạn liên quan còn lại vào mục tham khảo.
4. **Nối nguồn bảng thuyết minh vào đường xác minh toán hạng.** Dùng bảng và chỉ mục đã đăng ký để lấy lại trọn dòng *Phí lãi vay NH* cùng tiêu đề các cột. Dùng mã mục V.24 để chọn đúng bảng. Đối chiếu hai ô, xác nhận hai khoảng có cùng cơ sở lũy kế, và dẫn riêng từng ô. Chỉ gắn đơn vị nếu có bằng chứng áp dụng cho bảng. Khi chưa xác minh được đơn vị, hiển thị hai số như in trong bảng. Nếu hai cột so sánh trực tiếp của cùng dòng có cùng thang đo, có thể ghi chênh lệch theo số in và nêu rõ đơn vị chưa xác minh. Nếu thiếu một ô hoặc chưa chắc hai cột so được, giữ phần số gốc đã xác nhận và nói rõ thiếu gì. Web phải phân biệt thiếu căn cứ về đơn vị với thiếu toán hạng trong kế hoạch.

### 7.3. Điều kiện nghiệm thu

- Chạy đủ bốn câu gốc và biến thể chưa dùng lúc sửa, gồm đảo thứ tự so sánh, bỏ tên đầy đủ, và hỏi phương pháp cùng khoảng thời gian. Web phải mở đúng đoạn hoặc từng ô trên cùng PDF PMS đã dùng khi đối chiếu.
- Buộc ba ca gần đúng gồm chi phí lãi vay **3.674.561.615** ở trang 9, cột năm 2025 cho câu hỏi năm 2026, và chi tiết thuế sai gắn với một trích dẫn có thật. Chặn cả ba trước khi công bố. Thử thêm ca thiếu đơn vị và ca hai thang đo khác nhau để kiểm việc hiển thị số gốc và điều kiện tính chênh lệch.
- Chạy lại câu thuyết minh và phép tính ở một báo cáo khác, câu gộp phần đủ và thiếu căn cứ của TCB, câu tra số cũ của SHS và ca kho thiếu báo cáo năm 2035. Khi một ý có nguồn, người dùng vẫn nhận được ý đó. Các lượt dừng báo đúng khâu và giữ đoạn tham khảo hữu ích đã tìm.
- So trước và sau trên cùng kho. Ghi số câu có nguồn được trả đúng, số công bố sai trong bộ nghiệm thu, lần yêu cầu làm rõ, và thời gian chờ. Ưu tiên kiểm trình tự bằng đầu ra kế hoạch và nguồn cố định, rồi chạy lại bằng AI thật trên web.

### 7.4. Kết quả triển khai trên kho thử

- **Giữ câu gốc đến bước mở nguồn.** Khi AI viết lại câu hỏi và bỏ cụm chỉ phiên bản, backend vẫn dùng câu gốc để nhận diện báo cáo. Khoảng ngày từ 01/07 đến 30/09 dùng để xác định phiên bản quý III. Thời gian 01/01 đến 30/09 của báo cáo lưu chuyển tiền tệ lấy từ tiêu đề bảng. Kiểm thử bao gồm dạng `calendar_period`, dạng `date_range`, và kế hoạch diễn giải bỏ phiên bản đã ghi trong câu gốc. [Đối chiếu phiên bản và kỳ](../../backend/app/integrations/financial_reports.py#L1294)
- **Kiểm đoạn và ô theo từng yêu cầu.** AI chọn dòng trong đoạn đã truy xuất. Backend lấy lại nguyên văn từ PDF đã đăng ký, lưu lý do đối chiếu và giữ phần đã có nguồn. Ca kiểm trên PDF thật công bố `20%` ở trang 17 và bác `21%` khi phát hiện nội dung bị sửa hoặc trích dẫn đổi trang. [Bằng chứng đoạn thuyết minh](../../../pms-section7-acceptance-20261115/narrative-actual-source-negatives.json)
- **Tra bảng thuyết minh và thực hiện phép trừ.** Mã mục lọc đúng bảng và ngày của cột xác định từng toán hạng. Với V.24, hai ô trang 16 xác nhận được chênh lệch **1.230.003.910** theo số in. Khi đảo kỳ, kết quả là **−1.230.003.910**. Ca ép chọn ô lãi vay ở trang 9 vẫn bị bác, kể cả ô có cùng giá trị in. Khi hỏi riêng đơn vị VND, hệ thống giữ hai số gốc và báo chưa có căn cứ về đơn vị. [Bằng chứng kiểm sai ô và đơn vị](../../../pms-section7-acceptance-20261115/note-actual-source-negatives.json)
- **Hồi quy trên báo cáo khác.** TCB trả được các thành phần tiền gửi tại NHNN, và giữ mức tăng **27.809.619 triệu đồng** khi các đoạn đã đọc chưa xác nhận nguyên nhân. ACB mục 6.1 dùng hai ô trang 42 để tính **3.655.744 triệu đồng**. [Nghiệm thu trên báo cáo TCB](../../../pms-section7-acceptance-20261115/tcb-acceptance.json)
- **So trước và sau trên kho thử.** Sáu lượt cũ cho bốn câu PMS đều trả trạng thái một phần. Lượt sau đã kiểm đủ bốn đáp án, hai biến thể PMS, ACB, SHS và ca TCB thiếu đúng phiên bản năm 2035. Mỗi nguồn đã dùng được mở qua API và đối chiếu SHA-256 với báo cáo được đăng ký. Ca tài sản thế chấp hoàn tất trong lượt chạy lại sau khi dịch vụ AI gián đoạn. [Lượt trước sửa](../../../pms-section7-acceptance-20261115/before.json) · [Lượt nghiệm thu](../../../pms-section7-acceptance-20261115/web-acceptance-final.json) · [Lượt kiểm lại trang 13](../../../pms-section7-acceptance-20261115/web-collateral-recheck.json)
- **Kiểm thử mã.** Backend đạt **2.561 ca**, bỏ qua **14 ca** theo cấu hình mặc định. Frontend đạt **62 ca** liên quan và qua kiểm tra kiểu TypeScript. [Nhật ký backend](../../../pms-section7-acceptance-20261115/backend-unit-final.log)
- **Kiểm giao diện Chrome.** Đã mở nguồn của cả bốn câu. Trang **9, 13, 17** mở đúng đoạn của từng câu thuyết minh. Hai nút trang **16** mở riêng **cột 1 và cột 2**. Một số lượt phải thử lại vì dịch vụ AI gián đoạn. Giao diện báo đúng bước dừng trong các lượt đó. [Ca trang 9 và 17](../../../pms-section7-acceptance-20261115/browser.json) · [Ca trang 13 và hai cột trang 16 chạy lại](../../../pms-section7-acceptance-20261115/browser-recheck.json)

### 7.5. Kiểm câu rút gọn và lượt làm rõ trong cùng cuộc trò chuyện

- Lượt đầu thiếu doanh nghiệp nên hệ thống hỏi công ty. Khi người dùng gửi mã khớp duy nhất với danh mục BCTC, backend điền mã vào yêu cầu do AI đã lập, giữ truy vấn và phần còn lại. Lượt gọi AI lỗi trước khi có kế hoạch không xóa câu hỏi đang chờ làm rõ. [Khôi phục lượt làm rõ](../../backend/app/contexts/query/application/clarification_reply.py#L16)
- `V.26` là tham chiếu hợp lệ cả khi viết riêng hoặc đứng sau từ *mục*. Câu hỏi thuyết minh chỉ nêu số mục có thể dùng báo cáo duy nhất vừa được dẫn trong chat. Nếu người dùng nêu công ty hoặc kỳ khác, hệ thống giữ điều kiện mới. [Nhận mã mục và lọc theo ngữ cảnh](../../backend/app/contexts/query/infrastructure/query_interpreter.py#L960)
- Lượt thử lại tạm thời của dịch vụ AI đi theo số lần thử và thời hạn có sẵn, đồng thời ghi loại lỗi và mã HTTP nếu có. Bộ kiểm tra câu hỏi tiếp tục phân biệt lỗi dịch vụ với kế hoạch bị bác. [Cách thử lại khi dịch vụ lỗi](../../backend/app/core/gemini_pool.py#L162)
- Cùng một cuộc trò chuyện, lượt kiểm API tái hiện đủ năm tin nhắn. Câu đầu hỏi mã công ty. Bốn lượt có ngữ cảnh trả lời đúng từ PMS, và endpoint nguồn trả đúng trang **9** hoặc **17** với SHA-256 khớp catalog. [Lượt gửi ban đầu](../../../pms-section7-acceptance-20261115/followup-before.json) · [Lượt gửi sau sửa](../../../pms-section7-acceptance-20261115/followup-final.json)
- Chrome kiểm nút **Gửi làm rõ**, mở PDF trang **9**, sau đó hỏi câu rút gọn chứa `V.26` và mở trang **17** trong cùng cuộc trò chuyện. Backend có **2.572 ca đạt** và **14 ca bỏ qua**. [Kiểm trên Chrome](../../../pms-section7-acceptance-20261115/followup-browser.json) · [Kiểm thử backend](../../../pms-section7-acceptance-20261115/followup-unit-final.log)

### 7.6. Giữ đúng tên dòng khi AI viết lại phép so sánh

Trace `aq_d22aa300fe064be090ec13b8e76603cb` xác nhận hai kỳ và mục V.24 đã được lập đúng. Trường chỉ tiêu lại đổi từ *phí lãi vay ngân hàng* thành *chi phí lãi vay*. Ô năm 2025 `table_cell-1886` được tìm thấy rồi bị bộ kiểm bác. Bước chọn ô 2026 gián đoạn, nên tác vụ trừ không có hai số đã xác minh.

Khi người dùng nêu rõ mục và tên hàng, backend đối chiếu câu gốc với tên hàng trong bảng đã đăng ký. Một ô chỉ được giữ khi đúng mục, dòng, kỳ, phạm vi và các điều kiện nguồn. Ca mơ hồ hoặc câu loại trừ một dòng không tự thay chỉ tiêu. Hai toán hạng được kiểm lại trước khi tính. [Chạy lại đúng kế hoạch lỗi](../../../pms-section7-acceptance-20261115/interest-saved-plan-replay.json)

Đã hỏi lại nguyên văn trên web và mở hai ô ở trang 16 trên Chrome. Kết quả **1.230.003.910** theo số in. Ca đảo thứ tự kỳ và phép tính ở mục 6.1 của ACB cũng đạt. Backend có **253 ca kiểm tập trung đạt**. [Kết quả API](../../../pms-section7-acceptance-20261115/interest-user-live.json) · [Mở nguồn trên Chrome](../../../pms-section7-acceptance-20261115/interest-user-browser.json)

### 7.7. Bộ câu hỏi người dùng kiểm trước khi chốt BCTC

Lượt đầu đạt **4/9 câu khác nhau**. Ba câu trả đúng từ SAWACO, TCB và HPG. Câu thiếu BCTC hợp nhất HPG bán niên 2025 báo đúng phạm vi. Câu thuyết minh HPG được hỏi hai lần trong cùng cuộc trò chuyện và cùng lỗi. [Mười lượt hỏi của người dùng](../../../pms-section7-acceptance-20261115/holdout-before.json)

| Ca trượt | Dữ kiện trong trace và nguồn cần khôi phục |
|---|---|
| SHS hao mòn lũy kế hữu hình | Đã chọn đúng ô `table_cell-194` trang 9. Nhãn *Giá trị hao mòn luỹ kế* dùng cho cả dòng hữu hình và vô hình. Quan hệ hàng cha xác định dòng mã `223a`, cho giá trị **−40.823.924.070 đồng** tại 30/06/2025. |
| ACB mục 9.3 nợ nhóm 3 | Đã chọn đúng hai ô `table_cell-1135` và `table_cell-1136` trang 45. Thứ tự chữ *Nợ dưới tiêu chuẩn nhóm 3* khác nhãn *Nhóm 3 - Nợ dưới tiêu chuẩn*. Bộ kiểm giữ cả hai số trước khi phép trừ chạy. Hai số in là **1.026.285** và **917.308 triệu đồng**, chênh lệch **108.977 triệu đồng**. |
| HPG khấu hao bất động sản đầu tư, ACB quy tắc phân loại nợ | Mã lỗi `FINANCIAL_REPORT_PLANNED_PROTOCOL_UNAVAILABLE` xảy ra trước khi tìm đoạn. HPG có câu về **phương pháp đường thẳng và 20 năm** ở trang 18. ACB hướng dẫn chọn **nhóm rủi ro cao hơn** ở trang 17. |
| PMS V.19 mệnh giá cổ phiếu | Đã tìm đoạn `c1_p016_text_002` trang 16. Kế hoạch `lookup` đòi mã ô bảng dù **10.000 đồng mỗi cổ phiếu** được ghi nguyên văn ngay sau bảng V.19. |

Sau sửa, chỉ mục giữ nhãn hàng cha cho nguyên giá và hao mòn lũy kế. Cách đọc nhãn *Nhóm N* cho phép đảo thứ tự cụm từ và giữ nguyên số nhóm. Khi worker thiếu giao thức lập yêu cầu thuyết minh, nhánh trả lời dùng đoạn văn trong đúng PDF đã đăng ký và bổ sung ứng viên theo từ khóa. Câu hỏi mệnh giá có thể dùng dòng văn bản ghi rõ loại chứng khoán và giá trị. Bộ kiểm vẫn đối chiếu nội dung và trang nguồn trước khi hiện kết quả.

**Kết quả trên bản thử** đạt **9/9 câu** qua API chat ở cùng một cuộc trò chuyện, gồm hai lượt độc lập cho câu thuyết minh HPG. Cả tám câu có đáp án đều mở được trang nguồn với SHA-256 khớp PDF đã đăng ký. Câu thiếu phiên bản HPG vẫn báo đúng. Hai kế hoạch lỗi SHS và ACB lưu từ lượt đầu cũng đạt khi thực thi lại trực tiếp bằng ô đã đăng ký. **351 kiểm thử tập trung đạt**. [Lượt chạy sau sửa](../../../pms-section7-acceptance-20261115/holdout-final.json) · [Chạy lại hai kế hoạch từ trace](../../../pms-section7-acceptance-20261115/holdout-numeric-replay.json)
