# Nghiệm thu Thị trường, BCTC và Tin tức ngày 17/11/2026

Kết quả: **6 ca trả lời đầy đủ và 1 ca xử lý đúng khi nguồn trực tuyến hạn chế**. Không phát hiện hồi quy trong vòng kiểm này. Đây là nghiệm thu trên API thật; hai câu BCTC được gửi từ Chrome. Không dùng phản hồi giả lập thay cho nguồn SSI hoặc lượt tìm tin trực tuyến.

Nhánh kiểm là `feature/nang-cap-tin-tuc-su-kien`, nền `d7a17ff`. Mã ứng dụng không thay đổi trong vòng nghiệm thu. [Manifest phiên bản mã, kho và kết quả](nghiem_thu_lien_thong_20261117.json) được lưu cùng commit này.

| Ca | Câu hỏi và kết quả | Đối chiếu |
| --- | --- | --- |
| Thị trường 1 | Giá đóng cửa FPT phiên gần nhất: **49.400 VND/cổ phiếu**, ngày **16/11/2026**. | Khớp giá đóng cửa và ngày phiên của yêu cầu SSI FCData riêng; nguồn đã cập nhật, không phải fixture. |
| Thị trường 2 | Hỏi tiếp **“Còn VCB thì sao?”**: **53.200 VND/cổ phiếu**, cùng phiên. | Giữ yêu cầu giá đóng cửa; khớp SSI trực tiếp. |
| BCTC 1 | Chọn FPT bản riêng 6 tháng 2026 rồi hỏi tiền và tương đương tiền cuối kỳ: **2.655.261.460.729 đồng**, ngày **30/06/2026**. | Trang PDF **8**, cột **4**. Mở được ảnh có khung trích dẫn. PDF tải từ nút nguồn khớp SHA-256 của catalog. |
| BCTC 2 | Hỏi tiếp **“Còn đầu năm thì sao?”**: **1.905.249.672.046 đồng**, ngày **31/12/2025**. | Giữ đúng hội thoại và bản riêng FPT; trang **8**, cột **5**, khung khác cột cuối kỳ. |
| Tin tức 1 | HPG cổ tức 2024: từ **5% tiền mặt + 15% cổ phiếu** sang **20% cổ phiếu**; ngày giao dịch **31/07/2025**. | Ba URL nguồn mở HTTP 200, từng đoạn trích có trong bài; kiểm ngày đăng **26/03, 08/04, 22/07/2025**. |
| Tin tức 2 | Hỏi tin FPT **48 giờ qua**, tìm web thật. | Giữ đơn vị **48 hours**, báo **chưa kiểm tra đầy đủ tin trong 48 giờ qua** khi Vietstock RSS/SearxNG lỗi. Không dẫn bài ngoài cửa sổ và không khẳng định không có tin mới. **Chưa chứng minh thu nhận tin web mới thành công.** |
| Kết hợp | Giá FPT phiên gần nhất và Tin tức đã lưu. | Hai phần đều có kết quả và nguồn riêng; giá khớp SSI. Đã mở năm URL bài báo, đối chiếu 15 đoạn bằng nội dung nguồn. |

## Phiên bản và bằng chứng

- Catalog BCTC giữ **11 báo cáo / 7 doanh nghiệp**. Manifest và chỉ mục ô có SHA-256 trong tệp JSON; PDF FPT có SHA-256 `3dc51d62de06ef3883c4bd89bd4251498a8ff505aa73dd74f1bda24bc023dcea`.
- Mỗi ca Tin tức lưu riêng `dataset_snapshot_id`. Ca kết hợp giữ mã snapshot của từng phần. Đây là mốc đối chiếu, không phải bản sao database hoặc PDF trong Git.
- Bộ kiểm mã cuối trước vòng trực tiếp: **2.922 backend đạt, 15 bỏ qua; 136 frontend đạt; TypeScript/build qua**. Không có thay đổi mã ứng dụng sau các kiểm này.
- Bằng chứng đầy đủ ngoài Git: `D:/experiments/final-acceptance-20261117`. Các tệp chính: `market-live.json`, `market-verified.json`, `news-live-summary.json`, `financial-live.json`, hai ảnh nguồn FPT và `mixed-news-sources.json`. Không lưu khóa SSI, API hoặc capability vào manifest được commit.
- Một lần thiết lập Chrome ban đầu gõ khi hộp chọn báo cáo chưa đóng xong nên chưa gửi truy vấn. Bản ghi được giữ tại `financial-live-harness-attempt.json`; hai câu BCTC trong bảng là hai lượt API thực sự sau khi sửa thao tác chờ của script.
- Với đoạn trích Tin tức, 12/15 khớp nguyên chuỗi, một đoạn cần chuẩn hóa Unicode, phần còn lại được kiểm khác biệt dấu trích dẫn hoặc hai phần tiêu đề/mô tả trong cùng bài. Không thay số liệu để làm phép kiểm qua.

Lỗi nguồn ngoài còn lại là giới hạn của việc cập nhật Tin tức. Kết quả hiện tại cho phép chốt bản mã và kho đã nghiệm thu; không chứng minh mọi cách hỏi hoặc mọi nhà cung cấp luôn hoạt động.
