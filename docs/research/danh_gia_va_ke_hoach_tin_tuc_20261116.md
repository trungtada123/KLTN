# Đánh giá bản Tin tức và kế hoạch nâng cấp

Đây là đề xuất triển khai dựa trên bản `d7a17ff` của nhánh `feature/telegram-astro-fi`. Mục tiêu đầu tiên là trả lời đúng khi người dùng hỏi **một sự kiện doanh nghiệp đã đổi thế nào**, kèm mốc và nguồn. Dùng cùng kết quả trên web và Telegram.

## Baseline đã đo

Phát lại sáu câu H01–H06 và hai ca đối chứng bằng mã hiện tại, trên bản xuất cố định gồm 90 tài liệu. Dùng BM25 và tổng hợp theo quy tắc. Phép thử chạy cục bộ, không gọi mô hình hay nguồn tin trực tuyến. File kết quả ghi SHA của mã và kho, mốc dữ liệu, bài được chọn, nhóm sự kiện, đoạn dẫn, cảnh báo và câu trả lời. [Bản ghi phát lại](../../../news_completion_20261108/replay-baseline-d7a17ff.json)

| Quan sát | Cách hiểu |
| --- | --- |
| Năm trong sáu câu có URL nguồn cho đủ các mốc đã gắn nhãn. Tổng cộng lấy và dẫn được 12/13 URL mốc. | Phép đếm này đo độ bao phủ nguồn trên sáu chuỗi đã chuẩn bị. Từng câu, số và trạng thái vẫn cần người chấm đối chiếu. |
| H05 lấy được nguồn ĐHĐCĐ TCB thông qua cổ tức 1.000 đồng/cổ phiếu và thông báo ngày đăng ký cuối cùng 01/10/2025. Kết quả còn đưa bài về đợt cổ tức khác. | Luồng hiện tại đã nối được các mốc có ích. Cần giảm tin cùng mã nhưng ngoài câu hỏi. |
| H03 lấy tám tài liệu. Hai tài liệu thuộc ba mốc đối chứng của cổ tức HPG. Bài VnExpress ngày 08/04/2025 tường thuật nghị quyết sửa phương án có trong kho nhưng không được chọn. Danh sách có cả tin Dung Quất 2 và chăn nuôi. | Bài 08/04 qua bộ lọc và nằm trong đúng chuỗi. Với giới hạn thử 9 vẫn bị bỏ. Khi cho chọn hết 10 ứng viên, bài xuất hiện và chuỗi hết cảnh báo cắt bớt. Code đang cấp chỗ cho mốc đầu và cuối của nhiều nhóm trước khi xét mốc giữa. Sửa thứ tự ưu tiên dưới cùng ngân sách trước khi cân nhắc tăng ngân sách. [Bản ghi chọn mốc](../../../news_completion_20261108/h03-selection-d7a17ff.json) |
| Bỏ bài ngày 08/04 khỏi kho thử, H03 vẫn trả `success`. Khi có cả bài này nhưng bị cắt khỏi danh sách chọn, câu trả lời chỉ cảnh báo chung về độ đầy đủ lịch sử. | `success` hiện có thể đi cùng một câu trả lời thiếu mốc quyết định. Nghiệm thu cần kiểm từng ý người dùng hỏi. |
| H03 với mốc hệ thống biết đến 01/04/2025 trả `insufficient_evidence`, không lấy mốc tháng 4 trở đi. Các bài của chuỗi mẫu được nhập về sau. | Bảo vệ thời điểm hoạt động trong ca này. Cần thêm ca kiểm có một đề xuất khả dụng trước mốc và một sửa đổi sau mốc. |
| Lượt `/news FPT` đã ghi nhận sáu bài từ VnExpress, có bài bóng rổ học đường. Vietstock và tìm nguồn qua SearxNG gặp lỗi. Bản tổng hợp AI bị kiểm tra từ chối. Telegram hiện kết quả dài thành ba tin. | Độ phủ web, độ liên quan, cách viết dự phòng và độ dài hiển thị là bốn tiêu chí riêng. [Lượt Telegram đã lưu](../../../telegram-acceptance-20261116/verify-price-news-news.json) |

Bộ kiểm offline gồm **121 ca đạt** trên tám tệp về truy hồi diễn biến, xếp hạng, giới hạn thời điểm, nguồn lỗi và kiểm bằng chứng. Lần nghiệm thu trước **14/14 tiêu chí chức năng** gồm 12 ca Tin tức và hai ca hồi quy Giá/BCTC, có cả dữ liệu được kiểm soát và lượt API thật. Hai con số này chưa đo tỷ lệ trả lời đúng cho người dùng ngoài bộ thử. [Biên bản cũ](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/news-completion-20261108.json)

Ví dụ câu hỏi tự nhiên cho ca H03 là *“Hồi đó Hòa Phát tính chia một phần tiền mặt, cuối cùng đổi ra sao?”* Khi đã xác định được người dùng hỏi cổ tức năm 2024, câu trả lời cần nói rõ đề xuất ban đầu là **5% tiền mặt và 15% cổ phiếu**. Bài đăng **08/04/2025** dẫn nghị quyết chuyển sang **20% bằng cổ phiếu**. Thông báo giao dịch tháng 7 bổ sung mốc triển khai. Nếu bỏ mốc tháng 4, người đọc thấy hai đầu diễn biến nhưng thiếu căn cứ xác nhận quyết định thay đổi. [Các mốc đối chiếu](../demo-news-history-20261108.json#L101)

## Thứ tự triển khai

1. **Khóa bộ đối chứng trước khi sửa.** Lưu câu hỏi, kho và mốc dữ liệu cố định. Mỗi câu ghi rõ doanh nghiệp, kỳ, mốc bắt buộc, nguồn, đoạn chứng minh và những kết luận nguồn chưa hỗ trợ. Dùng sáu chuỗi đã có để kiểm hồi quy. Giữ riêng ít nhất một doanh nghiệp và một nhóm sự kiện chưa dùng để chỉnh logic. Hai người đối chiếu các mốc quyết định trước khi chạy, dùng lại trình đánh giá offline có sẵn cho phần truy hồi. [Bộ chấm hiện có](../../backend/scripts/evaluate_news.py)
2. **Sửa truy hồi đúng sự kiện trước.** Bắt đầu với câu hỏi cổ tức đã đổi thế nào. Dùng doanh nghiệp, năm cổ tức/đợt và liên kết nguồn để chọn chuỗi. Dành chỗ cho bài chứng minh thay đổi phương án trước bài nền hoặc bài lặp. Giữ ngân sách tài liệu hiện tại ở phép thử đầu. Nguồn có cùng doanh nghiệp nhưng chưa có bằng chứng cùng sự kiện được giữ riêng. Nếu thiếu mốc quan trọng, thử tìm đúng văn bản hoặc đoạn cần thiết một lượt. [Luồng truy hồi hiện có](../../backend/app/contexts/news/infrastructure/retrieval.py#L1288)
3. **Chấm câu trả lời và hiển thị.** Hiện kết luận có căn cứ trước, rồi 2–3 mốc với link theo từng ý. Nếu mốc quyết định chưa đủ căn cứ, trạng thái và câu trả lời đều cần nói rõ còn thiếu gì. Dùng cùng nội dung ở web và Telegram. Kiểm cả nhánh AI tổng hợp và nhánh dự phòng. Thu gọn phần lặp nguồn sau khi kiểm câu trả lời chính.
4. **Kiểm nguồn thật và tích hợp trên nhánh riêng.** Phát lại cùng câu/kho trước và sau, rồi chạy các ca web thật có giới hạn. Lưu nguồn nào đọc được, độ trễ, số lượt gọi AI và lý do thiếu dữ liệu. Hồi quy một câu tra giá và một câu BCTC mở đúng PDF. Lượt này chỉ lập kế hoạch và đo baseline.

Đợt đầu dùng metadata sự kiện, nguồn và phiên bản đã có. Chỉ bổ sung xử lý khi thu bài nếu đo thấy các bài mới thường thiếu liên kết hoặc trích đoạn lưu làm mất dữ kiện quan trọng. Sau khi cổ tức đạt, mới thử kế hoạch kinh doanh so với BCTC, với điều kiện cùng chỉ tiêu, kỳ, phạm vi và đơn vị trước khi tính.

## Ca nghiệm thu trước khi đưa lên bot

| Ca | Đạt khi |
| --- | --- |
| HPG đầy đủ nguồn, có bài cùng mã chen vào | Dẫn cả ba mốc và nêu đúng thay đổi 08/04/2025. Kết luận gắn với câu nguồn trực tiếp. Tin Dung Quất và chăn nuôi vắng mặt trong câu trả lời cổ tức. |
| HPG bỏ nguồn 08/04 hoặc đoạn xác nhận phương án | Trả mốc vẫn có căn cứ. Nói rõ phần sửa phương án chưa xác minh được nếu các nguồn còn lại không đủ. |
| TCB có ngày chốt nhưng chưa có bằng chứng đã chi | Giữ đúng ngày, tỷ lệ hoặc số tiền. Trạng thái chỉ đi đến mốc nguồn xác nhận. |
| Hai đợt gần giống và nhiều bài đăng lại | Giữ hai đợt riêng. Bài chép cùng công bố được tính là một nguồn gốc của mốc. |
| Mốc thời gian và nhập bài cũ về sau | Có ca một đề xuất khả dụng trước mốc và một sửa đổi đến sau. Chế độ mô phỏng điều hệ thống đã biết tại mốc chỉ dùng bài khả dụng khi đó. |
| FPT lẫn bài thể thao, hoặc nguồn web lỗi | Loại bài lệch chủ đề. Nếu web gián đoạn, dùng nguồn còn đọc được hoặc nguồn lưu và ghi đúng phạm vi. |
| Hỏi tin mới trong khoảng ngày cụ thể | Nêu ngày công bố theo mốc yêu cầu. Nếu chỉ còn tin lưu cũ, ghi rõ ngày của tin và tình trạng truy cập nguồn mới. |
| Tài liệu đúng nhưng trích đoạn đã lưu thiếu dữ kiện | Truy vết được dữ kiện mất lúc thu bài hay lúc lấy đoạn. Nếu không phục hồi được câu nguồn từ tài liệu, trả phần có căn cứ và nêu đúng thông tin còn thiếu. |
| Câu mới ngoài bộ dùng để sửa | Cùng cách chấm nguồn, mốc và trạng thái. Ghi cả câu dễ nhầm, câu đủ nguồn và câu thiếu nguồn. |

Chấm mốc quyết định theo ba nấc: đã chọn đúng tài liệu, đã lấy đúng câu nguồn, và câu trả lời đã nêu chính xác nội dung nguồn. Chấm riêng số bài lệch/trùng, kết luận thiếu nguồn, độ trễ và số lượt gọi nguồn. Mốc đạt cho đợt đầu là **H03 đủ 3/3 mốc dưới giới hạn 8 tài liệu**, ca thiếu mốc báo đúng phần thiếu, ca TCB và giới hạn thời điểm giữ kết quả đúng. Trước khi đưa lên bot, chạy thêm nhóm câu giữ riêng và ghi số mẫu, kết quả trước/sau cùng giới hạn của phép đo.

Khi một ca trượt, ghi bước đầu tiên có dữ liệu sai hoặc mất. Nguồn có bài mà kho chưa lưu thì kiểm thu nhận. Bài vào danh sách ứng viên nhưng bị cắt thì kiểm xếp hạng. Đã đưa đúng câu nguồn vào nhưng câu trả lời sai hoặc thiếu thì kiểm tổng hợp. API đúng mà Telegram lặp hoặc thiếu nguồn thì kiểm cách trình bày của bot.

## Kết quả trên nhánh nâng cấp

Nhánh `feature/nang-cap-tin-tuc-su-kien` ưu tiên mốc điều chỉnh trong đúng sự kiện. Câu hỏi về thay đổi cổ tức đi qua luồng diễn biến ngay cả khi AI phân loại thành tin mới. Hệ thống khôi phục thân bài khi nguồn chèn danh sách bài liên quan vào giữa nội dung. Với câu hỏi cụ thể cần thêm ngữ cảnh của một bài ngắn, hệ thống có thể giữ các đoạn liền kề cùng vị trí gốc trong bài để câu dẫn không bỏ mất quyết định, điều kiện hoặc thời điểm.

- Trên kho cố định, bộ chính tăng từ **11/19 lên 19/19**. Bộ bổ sung về các đợt cổ tức và phát hành đạt **2/2**. Bốn câu bổ nhiệm, giải ngân, bầu HĐQT và đổi tên lấy được đúng nguồn và hiện đoạn đáp án. Phép đo cục bộ của bộ chính ghi trung vị khoảng **0,32 giây trước sửa và 0,73 giây sau sửa**, với 0 lượt gọi mô hình. [Bản gốc](../../../news-upgrade-20261116/gold-baseline-verified.json) · [Bản nâng cấp](../../../news-upgrade-20261116/acceptance-final.json) · [Hai ca bổ sung](../../../news-upgrade-20261116/acceptance-supplement-final.json) · [Bốn câu mới](../../../news-upgrade-20261116/acceptance-independent-final.json)
- HPG dẫn đủ ba nguồn trong giới hạn tám tài liệu. Khi bỏ bài ngày 08/04/2025, cả hai kênh giữ phần có nguồn và báo kết quả một phần. Chrome hiển thị đúng liên kết nghị quyết được bài báo tường thuật. Một lượt lập kế hoạch bằng AI thật cho cùng câu hỏi trả lời và dẫn nguồn giống nhau trên API web và bộ xử lý tin nhắn Telegram. Phiên nghiệm thu ghi lại tin nhắn bot định gửi. [Kiểm trên Chrome](../../../news-upgrade-20261116/news-web-hpg.json) · [Kết quả thiếu mốc](../../../news-upgrade-20261116/channels-missing-final.json) · [Lượt AI thật](../../../news-upgrade-20261116/channels-ai-history-grounded.json)
- Lượt lấy tin FPT trực tuyến trên hai kênh loại bài bóng rổ học đường. RSS Vietstock và SearxNG gặp lỗi, kết quả giữ ba bài có nguồn và hiện trạng thái một phần. Lượt đo này gọi mô hình ba lần trên web và bốn lần qua bộ xử lý Telegram. Số lần gọi và độ trễ có thể đổi theo kết quả lập kế hoạch, nguồn truy cập và nhánh tổng hợp. [Truy vết tin FPT](../../../news-upgrade-20261116/channels-live-upgrade-final.json)
- Hồi quy Market trả dữ liệu FPT của bộ thử. BCTC công ty mẹ HPG đọc đúng ô 228.767.090.411 đồng tại 30/06/2025 và mở PDF trang 7. SHA-256 của PDF khớp danh mục. [Ca hồi quy](../../../news-upgrade-20261116/market-financial-regression.json)

Ba câu được chọn thêm sau khi chốt mã đạt **2/3 ở bước chọn nguồn và đoạn** trên cả hai bản. Câu VIFC đưa phần đáp án ra màn hình nhưng còn kèm bài lệch chủ đề. Câu REE có đoạn đúng trong bằng chứng nhưng phần hiển thị chỉ lấy tiêu đề. Bài Akabot có nội dung phù hợp trong kho và thiếu ngày công bố đã xác minh. Câu trả lời hiện vẫn đưa tin FPT khác chủ đề khi bài đó bị loại. Đây là ba giới hạn ghi nhận ở phép kiểm ngoài các ca dùng để sửa. [Đối chứng trước sửa](../../../news-upgrade-20261116/final-holdout-baseline.json) · [Đối chứng sau sửa](../../../news-upgrade-20261116/final-holdout-upgrade.json)

## Chạy lại baseline cục bộ

Từ bản làm việc `D:/experiments/KLTN-telegram`, trên máy đã cài môi trường WSL của dự án:

```powershell
$sha = git rev-parse HEAD
$run = Get-Date -Format 'yyyyMMdd-HHmmss'
wsl.exe -d FinAgentFinalV1 -- /root/.local/finagent-kltn-runtime/host-venv/bin/python /mnt/d/experiments/news_completion_20261108/replay_baseline_d7a17ff.py $sha "/mnt/d/experiments/news_completion_20261108/news-replay-$run.json"
```

Thư mục `D:/experiments/news_completion_20261108` lưu bản xuất `final_corpus.json`, `history_queries.json`, script phát lại và đầu ra theo từng ca. Dùng bản ghi đã chốt gắn với `d7a17ff` làm đối chứng, lưu đầu ra lần sau riêng để so sánh.
