# Nghiệm thu bộ thu BCTC từ CafeF

## Phạm vi chạy thử

Bộ thu dùng danh mục SSI FCData v3 và khai thác hai danh sách công khai của CafeF. Một lượt quét bảng tổng hợp có thể tìm công bố của nhiều mã. Trang theo mã bổ sung công bố bị bỏ sót và các đính chính. Bộ thu ghi mốc riêng theo luồng quét, lưu công bố vào SQLite và giữ PDF theo SHA-256. Lượt thử dùng kho biệt lập trên WSL. Bước đọc PDF xác minh danh tính và loại báo cáo. Sau xác minh, khâu trích bảng và nhập kho BCTC hiện có sẽ là bước triển khai riêng.

## Chạy từ thư mục backend trong WSL

Cài nhóm phụ thuộc Python `ingestion` của backend. Để kiểm PDF scan tự động, dùng Tesseract với gói ngôn ngữ `vie` và `eng`. Môi trường đồng bộ danh mục dùng cấu hình SSI v3 của dự án.

```bash
python -m scripts.sync_financial_issuer_catalog --output /path/to/issuers.json
python -m scripts.download_financial_disclosures \
  --issuers /path/to/issuers.json --archive /path/to/financial-raw \
  --ticker FPT --ticker PMS --ticker CQN \
  --start 2026-10-22 --end 2026-10-29 --mode incremental \
  --ocr tesseract
```

Bỏ `--ticker` để quét bảng tổng hợp theo phạm vi danh mục. `--max-issuer-scans` giới hạn số mã được quét riêng mỗi lượt và luân phiên theo thời điểm thử gần nhất. Mã chưa được quét vẫn giữ ngày bắt đầu theo dõi. `--max-documents` giới hạn mục PDF xử lý mỗi lượt. Mục chưa tải xong vẫn có trạng thái để chạy tiếp. Dùng `--mode backfill` cho khoảng lịch sử tách riêng khỏi mốc định kỳ. Dùng `--recheck` khi cần kiểm lại bytes tại cùng URL. Nếu SHA-256 đổi, manifest giữ cả bản mới và bản cũ. Dùng `--reverify-local` sau khi cải thiện bộ kiểm để kiểm lại hồ sơ `review` từ PDF đã lưu.

`manifest.jsonl` ghi link công bố, URL tải thực tế, SHA-256, số trang, loại kỳ, phạm vi nếu được xác minh và kết quả kiểm. `runs.jsonl` ghi số tải mới, số dùng lại, mã chưa quét theo trang riêng và lỗi. `review` giữ PDF để đối chiếu. Có thể ghi kết quả đối chiếu bằng `--archive ... --apply-review <json>`. File JSON là một danh sách chứa `ticker`, `sha256`, `report_scope`, `report_frequency`, `fiscal_year`, `fiscal_quarter`, `period_end`, `evidence_urls` và `review_note`. Trước khi ghi kết quả, công cụ kiểm lại SHA-256 của PDF.

## Kết quả nguồn thật ngày 14/11/2026

| Hạng mục | Kết quả đã kiểm |
| --- | --- |
| Danh mục SSI | 1.517 cổ phiếu được SSI gắn loại `Stock`, gồm HOSE 409, HNX 299, UPCoM 809. 44 mã có tên nhưng thiếu loại được ghi riêng. |
| Phân trang | Đọc 1.741 hồ sơ của 984 mã trong khoảng 27/07–22/08/2026. Bảng tổng hợp có dấu hiệu dừng ở 300 kết quả nên bộ thu chia khoảng ngày. Đây là số hồ sơ phát hiện được trên CafeF. |
| FPT, PTX, PMS | FPT có hai PDF hợp nhất riêng cho quý II và bán niên. PTX tìm được hai công bố đính chính tháng 12. Trang theo mã PMS tìm được cả bản hợp nhất và bản công ty mẹ dù bảng tổng hợp thiếu. |
| Ca kiểm độc lập | CQN và CFV được tải qua cả hai đường CafeF. Mỗi mã dùng chung một PDF theo SHA-256. Hai PDF khớp bản công bố chính thức. Phạm vi báo cáo riêng được xác minh qua thông báo công bố, rồi ghi kết quả rà soát có link và hash. |
| Quét bù và dùng lại | Lượt đầu 22–23/10 lưu 5 hồ sơ. Lượt tiếp đến 29/10 tìm thêm 4 và dùng lại 5. Chạy lại kho 9 hồ sơ không gửi yêu cầu tải PDF. |
| Tải theo danh mục | Lượt 29/10 thu 56 PDF của 29 mã, 439.022.135 byte. Không có PDF lỗi tải sau khi bổ sung CDN dự phòng. Kiểm mở lại và hash đủ 56. 40 hồ sơ được bộ kiểm nhận diện, 16 vào hàng chờ rà soát. Chạy lại dùng lại cả 56 PDF. |
| Liên kết lỗi và phục hồi | DMX hợp nhất quý III trả 404 trên CDN chính, cùng đường dẫn tải thành công trên CDN còn lại của CafeF. Manifest giữ cả URL công bố và URL tải thực tế. Kiểm thử mô phỏng 503, lỗi trang giữa lượt, đổi nội dung tại cùng URL và hỏng tệp đã lưu. |
| Kiểm lại bản sửa | Kho trống, sáu mã, 22–30/10. Tải 11 hồ sơ, xác minh tự động 6, giữ 5 để rà soát, không có lỗi tải. Bộ kiểm yêu cầu bằng chứng doanh nghiệp, kỳ và phạm vi ở cùng trang. 10 kiểm thử hồi quy và Ruff đều đạt. |

## Kết luận triển khai

Đạt thử nghiệm cho phạm vi thu PDF đã kiểm. Kết quả hiện tại **chưa đủ để chốt production trên toàn danh mục**. Lượt tải theo danh mục chỉ đọc một ngày. Trong lượt đó 4 mã được quét riêng và 1.513 mã còn chờ. Mã thoát thành công xác nhận lượt đã xử lý phần được giao. Dùng số mục chờ quét riêng và số mục chờ rà soát để đánh giá độ phủ. Nguồn tổng hợp có khoảng trống đã biết. Cần chạy qua đủ một vòng danh mục, đo thời gian xử lý hết hàng chờ và đối chiếu báo cáo theo từng sàn. Sau đó mới quyết định bật lịch hoặc bàn giao tự động vào luồng BCTC.

## Đối chiếu đường tải và giảm hàng chờ xác minh

- Hướng dẫn CafeF có tải từng báo cáo theo mã. Excel quý III/2026 trả 1.282 dòng, Excel quý III/2025 trả 1.663 dòng. Cả hai không chứa liên kết PDF. Bản năm 2026 thiếu PMS, bản năm 2025 thiếu hai đính chính PTX công bố tháng 12. Mục Tài liệu theo doanh nghiệp cũng bỏ sót các công bố này trong ca kiểm. Duy trì bảng tổng hợp để phát hiện theo ngày và trang theo mã để lấy thêm tệp. [Hướng dẫn CafeF](https://cafef.vn/du-lieu/huong-dan-su-dung.chn) · [Bảng công bố](https://cafef.vn/du-lieu/cong-bo-thong-tin.chn) · [Trang công bố PMS](https://cafef.vn/du-lieu/tin-doanh-nghiep/pms/event.chn)
- Khi quét một ngày vẫn chạm ngưỡng trả kết quả, bộ thu chia theo sàn và đối chiếu mã công bố. Kiểm lại ngày 26/10/2026 bằng cách kích hoạt nhánh chia sàn với ngưỡng thử. Hai đường trả cùng tập 35 mã công bố. Ngày hoặc sàn vẫn chạm ngưỡng được ghi lỗi, giữ mốc để kiểm tiếp.
- Bộ kiểm xử lý thêm tiêu đề Báo cáo tình hình tài chính, lỗi OCR đọc số La Mã III và chạy lại tối đa ba trang bìa ở 220 DPI khi thiếu bằng chứng. Đối chiếu trên cùng 56 PDF, cả 40 hồ sơ đạt trước đó vẫn đạt và có thêm 10 hồ sơ được xác minh tự động. Sáu hồ sơ còn chờ trước khi rà soát thủ công. Bốn báo cáo FPT thử riêng đều được bộ kiểm nhận diện.
- Tên pháp lý theo thời điểm cần đối chiếu nguồn. Hai bản GEE mang tên Điện lực GELEX ở công bố 28/10, trước thời điểm đổi tên 29/10. Đã đọc bìa, đối chiếu PDF công ty và ghi kết quả duyệt hai hồ sơ theo hash. Đã kiểm thêm bìa ASP và bản HPX khớp SHA-256 với tài liệu HOSE. Kết quả cuối là **54/56 hồ sơ có doanh nghiệp, kỳ, ngày kết thúc và phạm vi đã xác minh**, gồm 50 tự động và 4 thủ công. GHC và SC5 chờ thêm căn cứ gắn phạm vi với đúng tệp. [Thông báo đổi tên GEE](https://gelexindustries.com/wp-content/uploads/2026/10/20261030_-_GEE_-_TB_thay_doi_ten_cong_ty.pdf)
- Để kiểm độ phủ ngoài CafeF, HNX có RSS công bố dùng cho các tin vừa đăng và kho công bố theo sàn dùng để rà các khoảng lịch sử. Lượt nghiên cứu kiểm được nguồn công khai này trên Windows. Tích hợp thành nguồn tự động trong WSL vẫn cần kiểm lại chuỗi chứng chỉ và đường đọc kho lịch sử. [RSS HNX](https://hnx.vn/vi-vn/rss.html) · [Kho công bố UPCoM](https://hnx.vn/vi-vn/thong-tin-cong-bo-up-hnx.html)

## Đối chiếu đề xuất tải qua bảng CafeF

- HTML trả về ban đầu chưa có link PDF. Bảng trên trình duyệt lấy dữ liệu từ `ajaxcongbothongtin.ashx`. Bản B đã dùng JSON của chính bảng, gồm mã CK, loại báo cáo, kỳ, thời gian gửi và link PDF trực tiếp. Trên FPT, PMS, PTX, HPG và DMX, thêm User-Agent trình duyệt cùng Referer cho cùng tập mã công bố như yêu cầu mặc định. Giữ trang theo mã để bắt hai báo cáo PMS và hai đính chính PTX bị bỏ sót trong cửa sổ kiểm. [Bảng công bố CafeF](https://cafef.vn/du-lieu/cong-bo-thong-tin.chn)
- Nhãn CafeF là metadata nguồn, còn kỳ xác minh lấy từ bằng chứng PDF. HPG có PDF năm 2023 mang tên tệp không theo quy ước và có nhãn quý II đã soát xét. Chạy thử trên dữ liệu thật đã nhận đúng BCTC bán niên kết thúc 30/06/2023. Quy tắc yêu cầu nhãn quý II có soát xét, đúng doanh nghiệp, năm, phạm vi và kỳ sáu tháng ghi rõ trong PDF.
- Bộ thu ghi luồng trực tiếp vào tệp tạm, dùng SHA-256 theo nội dung, kiểm đầu và cuối PDF, rồi mở tệp để xác minh trước khi lưu. Cơ chế thử lại giới hạn áp dụng cho lỗi nguồn tạm thời, gồm phân trang và PDF. Thời gian chờ có điều chỉnh theo `Retry-After`. Nhịp yêu cầu của lệnh CLI mặc định từ 0,3 đến 0,375 giây và chỉnh được qua `--delay`. Lượt thử DMX mới tải được hai PDF, giữ URL CDN thực tế, rồi chạy lại dùng lại hai tệp. [Quy tắc Retry-After](https://www.rfc-editor.org/rfc/rfc9110#name-retry-after)
