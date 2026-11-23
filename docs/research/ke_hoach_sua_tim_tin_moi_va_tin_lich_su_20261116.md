# Kế hoạch sửa tìm tin mới và tin lịch sử

## Kết quả chạy lại

Ngày 16/11/2026, gửi nguyên văn tám câu trên web thử, mỗi câu trong một chat mới. Bản thử dùng kho 90 tài liệu và bộ lập kế hoạch theo quy tắc. Chấm nội dung người dùng thực sự thấy và liên kết nguồn. Năm câu đáp ứng ý chính, gồm một câu báo thiếu nguồn đúng kỳ vọng. Trong năm câu đó, BSR và ORS còn lẫn tin phụ. Ba câu còn lại trả sai hoặc dừng trước khi trả lời. [Kết quả trên trình duyệt](../../../news-upgrade-20261116/eight-exact-browser.json)

| Ca | Kết quả quan sát và điều kiện đạt |
| --- | --- |
| 1 · HPG, diễn biến cổ tức | Đạt. Có đề xuất 5% tiền mặt và 15% cổ phiếu, quyết định chuyển sang 20% cổ phiếu ngày 08/04/2025 và ngày giao dịch 31/07/2025. Cả ba mốc có nguồn. |
| 2 · TCB, cổ tức 2024 | Sai đợt. Trace mở rộng 30 ngày và chat dùng cổ tức cổ phiếu 50%, chốt quyền 30/10/2026. Gắn thêm mã TCB vẫn sai. Kết quả cần có 1.000 đồng/cổ, chốt quyền 01/10/2025, lịch thanh toán 22/10/2025 và nói rõ kho chưa xác nhận đã chi trả. |
| 3 · BSR, điều chỉnh chỉ tiêu | Có đủ 2.162 và 18.579 tỷ đồng cho mục tiêu lợi nhuận sau thuế hợp nhất năm 2026. Chat dài và lẫn số ở phạm vi công ty mẹ. Cần trả trực tiếp hai mốc của cùng chỉ tiêu và dẫn nguồn. |
| 4 · TLG, tỷ lệ sở hữu của Kokuyo | Định tuyến sang Thị trường. Thử thêm TLG và chọn kho tin lưu vẫn đi sang Thị trường. Cần nêu 46,82% đã nắm gián tiếp và 65,01% phụ thuộc chào mua thành công. |
| 5 · PNJ, thoái vốn An Tín | Đạt về nội dung. Nguồn xác nhận chủ trương, dự kiến bán 3,25 triệu cổ phần tương đương 65% và còn bước trình phê duyệt. Giữ ranh giới giữa chủ trương và hoàn tất. |
| 6 · VNM, một đợt tạm ứng | Web dừng ở bước chọn chức năng. Gọi API với chế độ kho lưu vào được luồng Tin tức và thấy ngày 26/11, nhưng bỏ mức 2.500 đồng/cổ dù nguồn đúng, trong khi vẫn hiện 4.350 đồng/cổ của cả năm 2025. Cần trả đủ ba ý và phân biệt hai mức. |
| 7 · ORS, quyền tổng giám đốc | Có Nguyễn Trọng Thanh từ 05/11/2026 nhưng hiện tám bài. Khi truyền rõ mã ORS còn đúng một bài, cho thấy cần giữ mã được nhắc trong câu đến bước lọc. |
| 8 · HPG, chỉ kho tin ngày 15/11/2026 | Đạt. Báo chưa tìm thấy công bố cổ tức phù hợp trong kho ở ngày đã yêu cầu. Không gọi nguồn ngoài. |

[Lượt thử lại có chọn kho lưu và mã doanh nghiệp](../../../news-upgrade-20261116/recheck-routing.json) · [Bộ đối chứng trước đây](danh_gia_va_ke_hoach_tin_tuc_20261116.md)

Ba lượt bổ sung bật bộ lập kế hoạch AI và ghim cùng kho lịch sử. TCB trả đúng mức tiền và hai ngày, đồng thời báo thiếu bằng chứng đã thanh toán. Thiên Long và Vinamilk đều gặp lỗi dịch vụ ở bước lập kế hoạch trước khi đọc nguồn. Kết quả TCB cho thấy hai đường lập kế hoạch cho kết quả khác nhau với cùng một câu. [TCB](../../../news-upgrade-20261116/recheck-ai-history-q2.json) · [Thiên Long](../../../news-upgrade-20261116/recheck-ai-history-q4.json) · [Vinamilk](../../../news-upgrade-20261116/recheck-ai-history-q6.json)

### Tin trực tuyến và mốc thời gian

- **FPT trong 48 giờ qua.** Lượt qua API của web bật AI và tìm trực tuyến. Hệ thống thêm 10 URL trong kho thử riêng, nhưng kế hoạch chuyển 48 giờ thành 48 ngày. Câu trả lời dùng bài đăng 03–13/11/2026. Vietstock RSS và hai lượt tìm qua SearxNG báo lỗi. Lượt này xác nhận có thu nhận ngoài kho và có sai phạm vi. [Truy vết FPT](../../../news-upgrade-20261116/recheck-live-fpt-48h.json)
- **HPG đăng đúng 15/11/2026, cho phép tìm web.** Lượt qua API dừng vì dịch vụ lập kế hoạch gián đoạn, chưa gọi nguồn tin. Trạng thái này cần tách khỏi trường hợp đã tìm và chưa có kết quả. [Truy vết HPG](../../../news-upgrade-20261116/recheck-live-hpg-15nov.json)
- **Bài đăng và bài sửa vào hai ngày khác nhau.** Dữ liệu kiểm thử tái hiện bài đăng 10/11, cập nhật 15/11 bị tính là bài ngày 15/11. Bài đăng 15/11, cập nhật 16/11 lại bị loại khỏi cùng truy vấn. Bộ lọc dùng ngày cập nhật ưu tiên cả khi câu hỏi đang xét ngày đăng. [Mốc ngày trong bộ truy hồi](../../backend/app/contexts/news/infrastructure/retrieval.py#L460)

Hệ thống đã có kho phiên bản, đường thu RSS, tìm kiếm và đối chiếu đoạn trích. Giới hạn quan sát được nằm ở việc giữ ý người hỏi khi lập kế hoạch, chọn đúng bài và đúng phiên bản, rồi trả đủ từng ý từ bài đó. Bộ nghiệm thu cũ chủ yếu đo bằng chứng tìm được trên kho cố định. Với bộ mới, trạng thái kỹ thuật hoàn thành và bài nguồn hợp lệ vẫn có thể đi cùng đáp án sai đợt hoặc thiếu số.

## Phạm vi và thứ tự sửa

### 1. Khóa bộ đối chứng và chấm theo từng ý

Giữ tám câu nguyên văn, kho đã chốt, mốc thời gian và đoạn nguồn chuẩn. Kiểm mỗi câu từ điểm vào chung của web, sau đó chạy cùng bộ qua bộ xử lý Telegram. Ghi riêng lựa chọn chức năng, mã, sự kiện, khoảng ngày và loại ngày, nguồn nào đã truy cập, bằng chứng vào tổng hợp và từng ý hiện trên chat. Chấm đủ ý, đúng tình trạng sự kiện và nguồn, kể cả đáp án thiếu nguồn đúng kỳ vọng của câu 8. Dùng vài câu giữ riêng từ doanh nghiệp hoặc sự kiện chưa dùng trong lúc sửa để đo khả năng xử lý cách hỏi khác.

### 2. Giữ ý người hỏi qua hai đường lập kế hoạch

- Cho bộ lập kế hoạch nhận ra yêu cầu về cổ tức, giao dịch sở hữu, thoái vốn, bổ nhiệm hoặc nghị quyết bằng ngữ nghĩa của cả câu. Dùng danh mục mã và bí danh hiện có để giữ chủ thể, đối tác và mã người dùng đã nói. Đối chiếu cả chế độ AI và chế độ theo quy tắc. Tách yêu cầu hỏi tỷ lệ sở hữu ra khỏi yêu cầu tra giá hoặc chỉ số giao dịch.
- Giữ kỳ thuộc **sự kiện** riêng với ngày **bài đăng**. Câu “cổ tức 2024” phải tìm nguồn cho đúng chương trình năm 2024, kể cả bài công bố lịch chi trả năm 2025. Câu “bài đăng ngày 15/11” dùng ngày nhà xuất bản đăng. Câu “vừa đính chính” dùng thời điểm cập nhật cùng nội dung thay đổi. Câu “tính đến ngày X” kiểm phiên bản đã khả dụng ở mốc đó.
- Lưu đơn vị thời gian được hỏi. “48 giờ qua” là cửa sổ trượt 48 giờ đến lúc truy vấn. “Hôm nay” dùng ngày lịch Việt Nam, từ đầu ngày đến lúc truy vấn. Khi có giới hạn rõ, kiểm thời gian trước khi xếp hạng. Khi người dùng chỉ nói “mới nhất”, chọn cửa sổ mặc định bảy ngày và hiện rõ phạm vi đã kiểm. [Bộ lập kế hoạch News](../../backend/app/contexts/news/application/planner.py#L517) · [Cách chuyển yêu cầu sang khoảng ngày](../../backend/app/contexts/query/application/domain_requests.py#L93)
- Khi dịch vụ AI gián đoạn, thử đường theo quy tắc cho yêu cầu Tin tức đã có đủ mã hoặc chủ đề, giới hạn thời gian và chế độ nguồn từ câu gốc hoặc giao diện. Kiểm lại các ràng buộc đó trước khi chạy. Nếu thiếu thông tin làm đổi kết quả, giữ trạng thái gián đoạn hoặc hỏi đúng trường còn thiếu. Đo tỷ lệ đường dự phòng thực sự trả đúng cùng với độ trễ.

### 3. Thu nhận tin mới và tra lịch sử theo quyền người dùng chọn

| Cách hỏi | Cách xử lý |
| --- | --- |
| “Chỉ xem kho đã lưu” hoặc dữ liệu được ghim | Đọc đúng kho, phiên bản và mốc biết được. Nghiệm thu với 0 lượt truy cập nguồn ngoài cho câu hỏi đó. |
| “Tìm trên web xem có tin mới không” | Dùng kho, RSS, tìm kiếm và công bố doanh nghiệp đã tích hợp. Ghi nguồn nào truy cập được, ngày bài đăng, thời điểm hệ thống tìm thấy, và nguyên nhân các bài bị loại. |
| “Tra lại sự kiện cũ” và người dùng cho phép web | Tìm trong kho theo sự kiện. Nếu thiếu mốc, tìm bổ sung theo doanh nghiệp và khoảng phù hợp trên kho lưu trữ của nhà xuất bản hoặc trang công bố. Tin mới thu nhận hôm nay vẫn mang ngày đăng gốc. |

Xác nhận SearxNG bằng truy vấn tìm kiếm thật và kiểm tình trạng truy cập RSS. Dùng bộ thu hiện có, giới hạn lượt truy cập và lưu phiên bản như hiện tại. Mở rộng thêm nguồn lịch sử khi phép đo cho thấy đang thiếu một mốc cần thiết. Kết quả tìm kiếm là ứng viên để tải bài và kiểm thời điểm, chủ thể, sự kiện. Nếu chỉ lấy được tiêu đề hoặc mô tả, ghi tình trạng truy cập và giữ kết luận trong phạm vi bằng chứng đọc được. [Luồng tìm nguồn hiện tại](../../backend/app/api/v1/news_query.py#L133) · [API tìm kiếm SearxNG](https://docs.searxng.org/dev/search_api.html) · [Ngày xuất bản và ngày cập nhật](https://developers.google.com/search/docs/appearance/structured-data/article)

### 4. Trả lời theo từng ý và đưa thông báo theo trạng thái thực tế

Tìm riêng các ý cần chứng minh, chẳng hạn mức cổ tức, ngày chốt quyền, ngày dự kiến thanh toán và xác nhận đã thanh toán. Lấy các đoạn đúng chương trình, gộp bài đăng lại cùng sự kiện và giữ mốc sửa đổi riêng. Ưu tiên đoạn nguồn chứng minh đúng ý. Dùng công bố gốc nếu có, cùng bài báo xác thực được mốc công bố khi cần. Phần tổng hợp phải trả thẳng từng ý và giữ đúng ý nghĩa của các từ “dự kiến”, “đã thông qua” và “đã thực hiện”. Các bài có chủ thể hoặc kỳ khác ra khỏi đáp án chính.

| Kết quả xử lý | Ví dụ hiển thị |
| --- | --- |
| Có đủ bằng chứng | “Đợt tạm ứng là 2.500 đồng/cổ, dự kiến thanh toán 26/11/2026. Mức 4.350 đồng/cổ là tổng cổ tức tiền mặt năm 2025.” Dẫn đoạn hỗ trợ từng ý. |
| Đã tìm trong phạm vi được yêu cầu, chưa có bài phù hợp | “Trong kho tin đã lưu, chưa tìm thấy công bố cổ tức của HPG đăng ngày 15/11/2026.” |
| Đọc được nguồn nhưng còn thiếu một ý | “Nguồn xác nhận lịch thanh toán ngày 22/10/2025. Kho tin hiện có chưa xác nhận việc chi trả đã hoàn tất.” |
| Nguồn tìm kiếm lỗi hoặc bài không đọc được | “Đã đọc được các nguồn A và B. Nguồn C chưa truy cập được. Trong các nguồn đã đọc, chưa tìm thấy bài FPT đăng trong 48 giờ qua.” Nếu có kết quả đã kiểm, giữ các kết quả đó. |
| Dừng trước bước tìm | “Bước phân tích câu hỏi bị gián đoạn. Lượt này chưa tìm tin.” |

Mục tiêu là trả được dữ kiện liên quan, hữu ích và đúng thời điểm. Chỉ tăng số bài ứng viên khi bộ kiểm cho thấy thiếu dữ kiện vì số lượng hiện tại. [Cách chấm thông tin cập nhật theo NIST TREC](https://pages.nist.gov/trec-browser/trec24/tempsumm/overview/)

### 5. Nghiệm thu trước khi đưa vào bản dùng chung

1. Chạy tám câu trên cùng kho ở hai cấu hình lập kế hoạch. Cả tám phải đáp ứng kết quả kỳ vọng ở phần trên. Với mỗi khẳng định kiểm được, mở đúng nguồn và tìm thấy đoạn chứng minh. Câu 8 phải đạt khi trả đúng trạng thái thiếu nguồn.
2. Kiểm tin mới với dữ liệu kiểm soát gồm giờ thứ 47 và 49, hai phía mốc 00:00 theo giờ Việt Nam, bài cũ vừa tìm thấy, bài được đăng rồi sửa hôm sau, ngày đăng thiếu, hai báo đăng lại một sự kiện và công bố có bản đính chính. Kiểm riêng truy vấn theo ngày đăng, theo ngày cập nhật và truy vấn lịch sử có mốc biết được.
3. Kiểm nguồn khỏe trả rỗng, một nguồn lỗi nhưng nguồn khác còn kết quả, URL đúng mà thân bài không đọc được và dịch vụ AI gián đoạn trước khi tìm. Thử thêm một ca live có bài đúng cửa sổ được đối chiếu độc lập trên trang nguồn, rồi ghi thời điểm kiểm. Không dùng số bài thu nhận làm bằng chứng đã tìm được tin mới.
4. Kiểm cùng nội dung trên web và Telegram, gồm câu hỏi nối tiếp. Chạy hồi quy câu giá, câu BCTC mở đúng PDF và một câu thật sự cần hai chức năng. So thời gian chờ và số lượt gọi mô hình trước và sau sửa.

## Bằng chứng trước khi triển khai

Hai bản thử chỉ thay đổi cách xử lý trong tiến trình kiểm tra. Kho và mã ứng dụng dùng chung vẫn ở phiên bản chạy tám câu ban đầu.

| Phép thử cùng dữ liệu | Bản hiện tại | Bản thử và giới hạn |
| --- | --- | --- |
| **Lọc giờ, ngày đăng và ngày cập nhật** | **7/12 ca đạt**. Phát lại kế hoạch AI thật của câu FPT 48 giờ, hệ thống dẫn cả bài 47 giờ và 49 giờ tuổi trong bộ dữ liệu giả lập. | **11/12** khi sửa riêng mốc thời gian. Câu 12 giờ còn rớt vì bộ tìm đòi chữ “giờ” xuất hiện trong bài. Khi bỏ từ chỉ thời gian khỏi điều kiện khớp nội dung, đạt **12/12**. Chấm theo cửa sổ thời gian, mã tài liệu được trích dẫn và trạng thái trả lời. Ca ngày cập nhật, ca sát nửa đêm và ca phiên bản xuất hiện sau mốc lịch sử đều được giữ đúng. |
| **TCB 2024, cùng API và kho ghim 90 tài liệu** | Hiện đợt cổ phiếu 50%, chốt quyền năm 2026. | Tuyến tìm lịch sử lấy được đúng mức 1.000 đồng/cổ, chốt quyền 01/10/2025, lịch thanh toán 22/10/2025 và báo chưa xác nhận đã trả. Ngày thanh toán vẫn xuất hiện trong đoạn nguồn, cần trả thành một ý rõ ràng. |
| **TCB 2023, thiếu đợt tương ứng** | Vẫn hiện đợt 2026. | Thiếu nguồn đúng kỳ, 0 trích dẫn từ đợt khác. Thông báo vẫn hiện một khoảng gần đây dễ hiểu nhầm, cần sửa câu chữ. |
| **HPG, hỏi theo cách khác về ngày giao dịch cổ phiếu nhận thêm** | Truy hồi bỏ sót thông báo đúng. | Tìm được đúng thông báo và đoạn ghi 31/07/2025, nhưng câu trả lời nhầm sang lịch thanh toán và bỏ ngày giao dịch. Ca này chưa đạt từ đầu đến cuối. |

[Kết quả A/B thời gian](../../../news-upgrade-20261116/news-time-before-after.json) · [Mã chạy lại A/B](../../../news-upgrade-20261116/prove_news_time_scope.py) · [Lượt API TCB và HPG](../../../news-upgrade-20261116/proof_dividend_scope.json) · [Ca TCB thiếu đúng đợt](../../../news-upgrade-20261116/proof_dividend_absent.json)

### Điều kiện quyết định sau mỗi đợt

1. **Đợt đầu trên nhánh Telegram.** Tích hợp phần giữ đơn vị giờ, loại mốc thời gian và kỳ sự kiện đã có đối chứng. Chạy lại 12 ca thời gian, TCB 2024, TCB thiếu đúng đợt và các ca đã đạt trên web. Nếu còn sai phạm vi, sửa tại bước lập kế hoạch hoặc truy hồi trước khi mở rộng.
2. **Đợt trả lời đầy đủ.** Kiểm ngày giao dịch HPG, tỷ lệ sở hữu TLG và mức cổ tức VNM ở phần chat. Dùng dữ liệu hay câu diễn đạt giữ riêng để tránh chỉ đạt những ca đã dùng lúc sửa. Kết quả cần đúng từng ý và có đoạn nguồn hỗ trợ. Ghi lỗi còn tồn tại theo khâu để quyết định có tiếp tục sửa phần đó.
3. **Đợt đưa vào bản dùng chung.** Cần đủ tám câu đạt theo kỳ vọng, giữ các ca cũ, qua các câu giữ riêng, có lượt trực tuyến dẫn bài đúng cửa sổ có thể mở và đối chiếu độc lập, đồng thời xử lý đúng một lượt nguồn gián đoạn. Chạy cùng nội dung trên web và Telegram, kiểm hồi quy Thị trường và BCTC. Chọn giữ bản đang dùng nếu đợt sửa làm sai doanh nghiệp, kỳ, đợt hoặc trạng thái sự kiện.

Số đo A/B xác nhận các thay đổi hẹp có tác dụng trên dữ liệu đã kiểm. Nguồn trực tuyến, định tuyến TLG, nội dung đầy đủ của VNM và việc hiển thị trên Telegram còn chờ nghiệm thu.

## Nghiệm thu bản mã triển khai

- **Thời gian.** Chạy lại trên mã ứng dụng, cùng 12 ca và cùng dữ liệu với phép thử đầu. Kết quả **12/12**. Ca hỏi 48 giờ giữ bài 47 giờ tuổi và loại bài 49 giờ tuổi. Ngày đăng, ngày cập nhật và mốc dữ liệu khả dụng được kiểm riêng. [Kết quả trên mã triển khai](../../../news-upgrade-20261116/news-time-production.json)
- **Tám câu gốc.** Chrome đạt **8/8** khi chấm những ý hiện trên chat và liên kết. Khi bật cấu hình lập kế hoạch AI, cả tám câu và hai ca TCB 2023, HPG hỏi ngày giao dịch đạt trên mỗi kênh. TCB còn thiếu xác nhận đã thực trả là phản hồi đúng theo nguồn. HPG hỏi kho đã lưu đúng ngày 15/11 báo chưa tìm thấy. Một số lượt AI trả 503 và đã đi qua đường dự phòng có ràng buộc. [Chrome](../../../news-upgrade-20261116/release-browser-final.json) · [API web và bộ xử lý Telegram với cấu hình AI](../../../news-upgrade-20261116/release-ai-final-recheck.json)
- **Câu giữ riêng.** Kiểm REE hỏi lý do muốn sáp nhập và VIFC hỏi trạng thái thành lập ngân hàng con. REE hiện đoạn giải thích số lời mời vượt khả năng nhận việc. VIFC hiện chín ngân hàng và trạng thái chủ trương hoặc lấy ý kiến cổ đông. Cùng bộ chạy theo quy tắc đạt **24/24 kết quả** gồm 12 câu trên hai kênh. Các ca REE và VIFC đã được chạy lại với cấu hình AI sau khi sửa khâu chọn đoạn và xử lý kế hoạch. [Theo quy tắc](../../../news-upgrade-20261116/release-rules-verified.json) · [REE với AI](../../../news-upgrade-20261116/release-ree-holdout-ai-fixed.json) · [VIFC với AI](../../../news-upgrade-20261116/release-vifc-holdout-ai-fixed.json)
- **Nguồn thật.** Lượt tìm FPT đăng đúng **13/11/2026** dẫn hai bài VnExpress có ngày đăng đúng. Mở riêng bài kinh doanh để xác nhận **19:00, 13/11/2026 giờ Việt Nam**. Lượt FPT **48 giờ** giữ đúng đơn vị giờ, không dẫn các bài ngoài cửa sổ và báo rõ độ phủ còn thiếu. Vietstock RSS và SearxNG báo lỗi trong lượt kiểm. [Ngày 13/11](../../../news-upgrade-20261116/release-live-fpt-exact.json) · [Trong 48 giờ](../../../news-upgrade-20261116/release-live-fpt-48h-final.json) · [Bài VnExpress](https://vnexpress.net/fpt-tiep-tuc-vao-top-50-cong-ty-niem-yet-kinh-doanh-hieu-qua-nam-2026-5144457.html)
- **Hỏi tiếp và hồi quy.** Web và bộ xử lý Telegram giữ chủ đề HPG trong câu hỏi tiếp “So với lần xem trước có gì mới?”. Yêu cầu kết hợp giá và tin FPT hoàn tất cả hai phần. Ca hồi quy riêng mở đúng PDF BCTC HPG trang 7 và khớp SHA-256. Bộ backend sau lần sửa cuối đạt **2.862 kiểm thử**, bỏ qua 15. [Hỏi tiếp và câu kết hợp](../../../news-upgrade-20261116/release-mixed-and-continuation-final.json) · [Giá và PDF](../../../news-upgrade-20261116/market-financial-regression.json) · [Log backend](../../../news-upgrade-20261116/release-backend-verified.log)
- **Độ trễ quan sát.** Tám lượt Chrome chạy theo quy tắc có trung vị khoảng **2,44 giây** trước sửa và **3,25 giây** ở lượt sau. Cấu hình AI trên API có trung vị khoảng **5,18 giây** cho tám câu, với 11 lượt gọi mô hình ở lần chạy đó. Số đo này mô tả các lượt nghiệm thu đã lưu. [Chrome trước sửa](../../../news-upgrade-20261116/eight-exact-browser.json) · [Kết quả đo sau sửa](../../../news-upgrade-20261116/release-browser-final.json)

Tổng hợp sau các lượt đối chứng và chạy lại, cấu hình AI đạt **24/24 kết quả** gồm 12 câu trên hai kênh. [Kết quả cấu hình AI đã đối chiếu](../../../news-upgrade-20261116/release-ai-verified-selected.json)

Nghiệm thu Telegram ở đây chạy qua bộ xử lý tin nhắn thực của bot và ghi lại nội dung gửi đi bằng HTTP giả lập. Vòng này dùng kho thử riêng và chưa đưa vào nhánh dùng chung.
