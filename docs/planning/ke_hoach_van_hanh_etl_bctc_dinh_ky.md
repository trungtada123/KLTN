# Kế hoạch vận hành ETL BCTC định kỳ

Ngày lập 15/11/2026, cập nhật nghiệm thu 16/11/2026. Luồng đã triển khai và kiểm trên máy hiện tại, tiếp nối [kế hoạch tích hợp CafeF và Prefect](ke_hoach_etl_bctc_cafef.md). Cơ sở mã đã rà là `19a9b63`, được nhập vào `main` qua `3f3bc78`.

## 1. Kết quả cần đạt

Hằng ngày lúc **20:00 theo `Asia/Ho_Chi_Minh`**, hệ thống tự tìm công bố mới, tải PDF và lưu xuất xứ. PDF đủ điều kiện đi tiếp qua OCR, lập chỉ mục và kiểm trên web. Người vận hành thấy rõ tài liệu nào đã tải, đang chờ xử lý, đã kiểm đạt và đang được web phục vụ.

Báo cáo quý I xuất hiện trên nguồn trong tháng 5 vẫn được thu trong lượt quét tháng 5 và gắn đúng kỳ quý I theo tài liệu. PDF trùng được dùng lại. Bản sửa đổi giữ được quan hệ phiên bản và nguồn gốc.

Phạm vi đầu tiên dùng **PMS, FPT, PTX** theo `COLLECTION_PROFILES["pilot"]` trong [cấu hình phạm vi thu thập](../../backend/scripts/financial_etl_scope.py). Profile trong mã xác định nhóm cần tải. Danh mục doanh nghiệp cung cấp tên, mã và thông tin đối chiếu. Mã bổ sung phải tồn tại trong danh mục và có ngày bắt đầu theo dõi rõ ràng.

## 2. Hiện trạng đã kiểm

| Phần đang có | Việc cần hoàn thiện |
| --- | --- |
| Flow `pilot` ghim ngày và SHA của một PDF PMS. | Thêm flow định kỳ nhận ngày chạy thực tế và các hồ sơ mới từ manifest. |
| Collector có cursor từng kênh, quét chồng 7 ngày, cửa sổ 7 ngày, retry và kho PDF theo SHA. | Nối các cơ chế hiện có với đầu vào ngày động và hàng chờ xử lý. |
| Exit code 1 có thể gồm nguồn lỗi hoặc pending/retry cũ. | Đọc JSON kết quả để giữ các tệp tốt và báo đúng nguyên nhân còn dở. |
| `--recheck` duyệt hồ sơ cũ theo thứ tự cố định và chịu hạn mức tải. | Thêm cách chọn URL đến hạn có luân phiên. |
| Catalog giới hạn 16 báo cáo, điều kiện được kiểm sau chuẩn bị nguồn. | Kiểm sức chứa trước OCR có phí, đo và cấu hình sức chứa cho vận hành nhiều quý. |
| Publisher bổ sung từng PDF trên một catalog nền. | Sau mỗi PDF đã kiểm, dùng release đó làm nền cho PDF tiếp theo. |
| Kiểm web pilot dùng câu hỏi, đáp án PMS đã chuẩn bị. | Thêm bộ kiểm chung cho báo cáo mới và giữ các ca đối chứng cũ. |
| `last-verified.json` thuộc kho thử. Launcher chính ghim R2 gốc. | Triển khai riêng bước kích hoạt web và kiểm phiên bản thực đang phục vụ. |
| Một phần trạng thái lượt hỏi BCTC ở bộ nhớ API. | Kiểm mở lại nguồn trong lịch sử chat khi đổi release hoặc khởi động lại. |

Các điểm tích hợp gồm [flow Prefect](../../backend/scripts/prefect_financial_etl.py), [collector](../../backend/scripts/download_financial_disclosures.py), [publisher](../../backend/app/contexts/financial/application/report_publication.py), [builder](../../backend/scripts/build_financial_catalog.py), [kiểm web](../../backend/scripts/verify_financial_etl_web.py) và [launcher chính](../../scripts/financial-r2/launch.py).

## 3. Lịch vận hành và khoảng quét

| Cấu hình ban đầu | Quyết định |
| --- | --- |
| Giờ chạy | Cron `0 20 * * *`, múi giờ `Asia/Ho_Chi_Minh`, đủ 7 ngày mỗi tuần. |
| Ngày của lượt | Chốt `run_date` khi tiến trình thực sự bắt đầu theo giờ Việt Nam. Giữ cùng ngày đó suốt lượt, kể cả khi xử lý qua nửa đêm. |
| Lần đầu và mã mới | Quét 90 ngày gần nhất tính theo ngày trên nguồn, lưu `scan_from` của từng mã. Nạp sâu hơn bằng lượt backfill có khoảng ngày tường minh. |
| Daily | Từ cursor hoàn tất của từng kênh lùi 7 ngày tới `run_date`. Giữ và thử lại các cửa sổ chưa đọc hết. |
| Rà soát tuần | Khi tới hạn 7 ngày kể từ lần rà soát hoàn tất, bổ sung quét lại 90 ngày gần nhất bằng backfill. Giữ nguyên mốc daily. |
| Kiểm lại URL | Chọn theo lần kiểm gần nhất, có hạn mức riêng. Mục tiêu ban đầu là xét các URL đủ điều kiện ít nhất một lần trong 7 ngày với nhóm ba mã. Đo số URL và hạn mức để xác nhận mục tiêu. |
| Máy hoạt động lại | Quét bù từ cursor cũ. Nhận diện các lượt lịch dồn cùng phạm vi để tránh lặp toàn bộ công việc. |

Giờ 20:00 phù hợp nhu cầu cập nhật theo ngày hiện tại. Tài liệu xuất hiện sau giờ chạy được lượt kế tiếp xem xét. Máy, Prefect Server và tiến trình `serve` cần hoạt động để thực thi đúng giờ.

Rà soát tuần chạy trong cùng lượt điều phối và cùng khóa với daily. Mốc rà soát chỉ tiến khi phạm vi đến hạn đã được đọc hết. Khi máy bỏ lỡ lượt tuần, lần chạy sau vẫn nhận ra phần đến hạn từ trạng thái đã lưu. Kiểm hành vi pause lịch khi dừng `serve` và cách khôi phục lúc khởi động lại. [Lịch và múi giờ](https://www.prefect.io/docs/v3/how-to-guides/deployments/create-schedules) · [Tiến trình serve](https://www.prefect.io/docs/v3/how-to-guides/deployment_infra/run-flows-in-local-processes)

Mốc công bố được dùng để theo dõi kỳ dự kiến còn thiếu theo niên độ từng doanh nghiệp. Tiếp tục quét sau mốc dự kiến để thu công bố muộn và đính chính. Lưu riêng kỳ báo cáo, ngày trên CafeF, ngày công bố chính thức khi có căn cứ, thời điểm tải và thời điểm web phục vụ. [Điều 10 và 14, Văn bản hợp nhất 10/VBHN-BTC](https://congbao.chinhphu.vn/van-ban/van-ban-hop-nhat-so-10-vbhn-btc-469540.htm)

Ví dụ giả định, doanh nghiệp công bố BCTC quý I ngày 24/04 và CafeF đưa lên ngày 25/04. Lượt 20:00 ngày 25/04 phát hiện, tải và lưu tài liệu với kỳ kết thúc 31/03. Lượt 26/04 gặp cùng nội dung sẽ dùng lại. Nếu máy dừng 10 ngày, lần chạy sau tính khoảng thiếu từ cursor, đồng thời xét các công việc OCR còn chờ. Bản sửa đổi xuất hiện ở tháng sau được xét như một phiên bản mới khi SHA thay đổi.

## 4. Luồng định kỳ

```mermaid
flowchart TD
    A[20 giờ hoặc chạy tay] --> B[Chốt ngày, nhóm mã và lấy khóa kho]
    B --> C[Quét daily và phần rà soát đến hạn]
    C --> D[Lưu ứng viên, PDF, manifest và cursor từng kênh]
    D --> E[Đối chiếu manifest với hàng chờ bền vững]
    E --> F{Có PDF đủ điều kiện đến lượt?}
    F -->|Có| G[Kiểm sức chứa và receipt trước OCR]
    G --> H[OCR hoặc dùng lại nguồn đã chuẩn bị]
    H --> I[Bổ sung vào release đã kiểm gần nhất]
    I --> J[Dựng chỉ mục và kiểm web thử]
    J --> K[Lưu release đã kiểm và tiến độ PDF]
    K --> F
    F -->|Hết việc hoặc hết hạn mức| L[Ghi kết quả và phần còn chờ]
    K --> M[Kích hoạt web theo mốc nghiệm thu]
```

### 4.1. Flow và cấu hình

Thêm flow/deployment riêng, dự kiến `financial-etl-recurring/daily`. Tái sử dụng các lệnh tải, nhập, dựng chỉ mục và kiểm cặp release. Giữ flow `financial-etl/pilot` cùng hợp đồng `config_path`, `fault` làm ca hồi quy PMS.

Cấu hình recurring chứa profile mã, archive, thư mục release, catalog nền ban đầu, giới hạn tải, giới hạn OCR mới, thời gian chờ và interpreter worker. Ngày kết thúc lấy từ lúc chạy. SHA cụ thể chỉ dùng trong ca kiểm có chủ đích. Thông tin bí mật tiếp tục được truyền qua cơ chế cấu hình phía server hiện có.

Tệp mới dự kiến là `backend/scripts/prefect_financial_recurring.py` cho điều phối và một mô-đun trạng thái ETL thuộc ingestion để chia sẻ với CLI chạy tay. Chỉ tách helper từ flow pilot khi cả hai nơi dùng và kiểm được hợp đồng hiện tại.

### 4.2. Mốc quét và hàng chờ

`cursor.through` ghi nhận cửa sổ nguồn đã đọc hết và ứng viên đã lưu bền vững. PDF chờ tải lại, chờ xác minh hoặc OCR giữ tiến độ riêng. Một tệp chậm vẫn nằm trong hàng chờ khi việc phát hiện công bố mới tiếp tục tiến triển.

Giữ hai kênh danh sách tổng hợp và trang công bố theo mã. Kênh lỗi phân trang giữ cursor cửa sổ chưa hoàn tất. Khi đổi nhóm mã, aggregate có định danh phạm vi tương ứng, còn từng issuer được kiểm theo enrollment của mã đó.

Sau mỗi lượt, đối chiếu toàn bộ manifest hiện hành với hàng chờ để bổ sung hồ sơ còn thiếu. Nếu tiến trình dừng giữa việc collector ghi dữ liệu và flow tạo công việc nhập, lần chạy sau phục hồi được công việc đó.

Lưu điều phối trong SQLite theo kho, tách với cursor collector. Có schema version và giao dịch khi nhận hoặc hoàn tất việc. Khóa công việc bản đầu là doanh nghiệp đã xác minh và SHA PDF. Một PDF được thấy ở nhiều kênh giữ các xuất xứ và quy về một công việc nhập cho doanh nghiệp đó. Cache OCR gắn SHA cùng phiên bản parser và cấu trúc đầu ra tương thích.

Các trạng thái cần phân biệt gồm `ready`, `waiting_review`, `retry_after`, `ocr_submitted`, `prepared`, `indexed`, `verified`, `pending_capacity`, `served`. Lưu thời điểm, lần thử, lý do, receipt, release và phiên bản xử lý. Chỉ ghi `served` sau khi API web chính xác nhận đúng release.

Xét nhập hồ sơ hiện hành đã xác minh. Hồ sơ review tiếp tục được thống kê và xử lý qua đường xác minh hiện có. Chọn việc đến hạn theo thứ tự có xét lần thử gần nhất. Một PDF lỗi được hẹn thử lại để PDF khác vẫn có cơ hội xử lý trong hạn mức.

### 4.3. Bản thay thế và kiểm lại URL

Mở rộng collector để chọn URL đến hạn theo lần kiểm gần nhất với ngân sách riêng. Ghi mốc đã thử cả khi thành công và thất bại, giữ thời điểm retry. Tệp không đổi được ghi `rechecked_unchanged`. Tải kiểm lại lỗi vẫn giữ PDF tốt và xuất xứ trước đó.

Bản triển khai phải định nghĩa tập URL đến hạn theo các mã còn được theo dõi, lưu số URL chờ và tuổi lần kiểm cũ nhất. Khi lượng URL vượt ngân sách của mục tiêu 7 ngày, hiển thị độ phủ và điều chỉnh hạn mức từ số đo.

Bổ sung mốc recheck cho dữ liệu SQLite cũ bằng migration tương thích. Khi nguồn thay tiêu đề hoặc metadata cho cùng identity, giữ lịch sử và thông tin mới thu được thay cho việc cố định toàn bộ provenance bằng `INSERT OR IGNORE`.

SHA mới được lưu thành phiên bản mới và xác minh lại metadata. Gắn quan hệ thay thế khi có căn cứ về đúng doanh nghiệp, kỳ, loại tài liệu và phạm vi. Quý II với bán niên soát xét, quý IV với năm kiểm toán, riêng với hợp nhất tiếp tục là các loại phân biệt.

### 4.4. OCR và sức chứa

Trước mỗi OCR mới, kiểm PDF, metadata, sức chứa catalog, hạn mức parser và receipt có thể dùng lại. Nguồn đã chuẩn bị tương thích đi qua `--prepared-receipt`. Xử lý PDF tuần tự trên máy hiện tại, có giới hạn số OCR mới và thời gian mỗi lượt theo cấu hình.

Khi CUDA báo hết bộ nhớ trong bước dựng chỉ mục, publisher dùng receipt OCR đã lưu để thử một lần bằng CPU trong tiến trình và thư mục dựng mới. Cả hai lần sử dụng cùng model FP32, tokenizer và cửa sổ token. Receipt làm rõ thiết bị đã dùng, lý do thử lại và số lần thực sự gửi OCR. Nếu CPU cũng hết bộ nhớ, giữ PDF và receipt trong hàng chờ để lần sau chỉ dựng lại chỉ mục.

Khi OCR đã được gửi nhưng timeout, lưu trạng thái chưa biết kết quả và định danh job hoặc attempt. Đối chiếu phía dịch vụ hoặc receipt trước lần gửi tiếp. OCR hoàn tất nhưng dựng chỉ mục lỗi phải được thử lại từ nguồn đã chuẩn bị. Ghi số lần gửi parser thực tế.

Đường hiện tại gọi `prepare_sources` của bundle. Khả năng tự chọn chế độ nền Standard cho PDF dài cần được tích hợp và kiểm ở chính entry point định kỳ. Lượt Standard từng chạy bằng công cụ thử riêng được ghi nhận đúng phạm vi bằng chứng của nó.

Kiểm giới hạn 16 báo cáo trước OCR có phí. Khi đầy, ghi `pending_capacity`, giữ tài liệu đã tải và báo backlog. Trước khi xác nhận vận hành nhiều quý, đo catalog ít nhất 17 tài liệu và chốt sức chứa cấu hình theo RAM, khởi động worker, thời gian truy xuất và mở nguồn. Mọi thay đổi giới hạn đi cùng kiểm worker thật.

Chốt hạn mức tải, recheck, OCR mới và thời gian từ số đo nhóm ba mã. Mỗi lượt cho thấy số việc bị hoãn và tuổi công việc cũ nhất. Chạy tay giải quyết backlog dùng cùng khóa và receipt.

## 5. Chống xung đột và tiếp tục sau lỗi

| Tình huống | Cách thực hiện |
| --- | --- |
| Chạy tay trùng lịch hoặc hai deployment cùng kho | Prefect concurrency bằng 1 và cùng khóa archive/release root. CLI recheck lấy khóa archive hiện có. Lượt bận ghi lý do và giữ hàng chờ. |
| Hai PDF mới cùng lượt | Catalog đã kiểm sau PDF thứ nhất là nền cho PDF thứ hai. Release cuối có cả hai và các tài liệu cũ. |
| Dừng sau OCR, sau publish hoặc trước ghi trạng thái | Đối chiếu receipt, SHA và release có định danh xác định để phục hồi bước đã hoàn tất. |
| PDF A lỗi kiểm web, PDF B đã nhập trước khi thử lại A | Dùng lại receipt OCR của A, ghép A lên release đã kiểm hiện tại có B. Chỉ dùng lại nguyên release đã dựng nếu catalog nền còn phù hợp. |
| Nguồn lỗi, một PDF lỗi hoặc AI kiểm web bị 503 | Ghi lỗi theo bước. Các tệp tốt có receipt tiếp tục trong hạn mức. Retry phần còn dở từ checkpoint. |
| Nguồn đọc hết, hàng chờ rỗng | Hoàn tất `no_new_reports`, số OCR mới bằng 0 và có thời điểm quét. |
| Còn review, retry hoặc hết hạn mức | Ghi số lượng backlog và nguyên nhân qua log/artifact. Lỗi nguồn làm quét chưa xong hoặc lỗi kỹ thuật làm bước thất bại được đánh dấu Failed sau khi giữ receipt. |
| Catalog và chỉ mục khác phiên bản | Chặn kích hoạt, ghi mismatch, giữ release đã kiểm gần nhất. |

SQLite dùng giao dịch. Descriptor ghi file tạm rồi đổi tên cùng filesystem. Receipt là căn cứ tiếp tục thay cho việc coi mỗi lần Prefect retry phải thực hiện lại toàn bộ tác dụng phụ.

Lưu `base_manifest_sha256` của từng release đã dựng. Trước cập nhật con trỏ release, so với nền đã kiểm hiện tại. Nếu nền đã tiến thêm, dựng và kiểm lại bản ghép từ nền hiện tại, dùng lại nguồn OCR của PDF. Đối chiếu tập tài liệu hiện hành trước khi đổi con trỏ để giữ các báo cáo đã nhập trong lúc một hồ sơ khác còn lỗi.

## 6. Kiểm web và đưa dữ liệu vào khai thác

Kiểm mỗi release bằng PDF thực tế đúng SHA, manifest đúng checksum, exact index đủ tài liệu trong manifest, nguồn và tọa độ hợp lệ. Gọi web thử để xác nhận catalog nạp đúng phiên bản, PDF trả về đúng SHA và nguồn mở được theo quyền của lượt hỏi.

Giữ các ca đã có đáp án đối chiếu từ PDF để kiểm số, dấu, kỳ, đơn vị và thuyết minh. Với báo cáo chưa biết trước, chọn ô hoặc đoạn đủ rõ từ nguồn đã đăng ký, tạo câu hỏi theo nhãn nguồn và đối chiếu đầu ra cùng vị trí. Lưu việc chọn mẫu. Kiểm hash và nguồn chứng minh tính nhất quán kỹ thuật. Kiểm nội dung tài chính cần đáp án từ tài liệu và các ca dễ nhầm dòng, cột.

Giữ một ca SHS và một ca thuyết minh cũ làm đối chứng. Mỗi cấu hình nền chọn các ca thực sự có nguồn trong catalog của nó. Gate mới phải dùng được với PDF chưa từng có trong cấu hình PMS.

Descriptor release gồm catalog, SHA manifest, đường dẫn và SHA exact index, PDF mới, run ID và kết quả kiểm. `last-verified.json` trỏ tới bản đã qua web thử. Launcher cần nhận descriptor đã kiểm, kiểm cả cặp khi khởi động và giữ mặc định R2 khi cấu hình máy chưa chọn descriptor.

Tự động đưa lên web chính cần bước kích hoạt và rollback được nghiệm thu. Kiểm việc phục hồi hoặc định tuyến nguồn chat cũ theo chủ sở hữu, revision, document ID và SHA. Một lần restart đơn thuần chưa chứng minh nguồn lịch sử được bảo toàn. Sau chuyển phiên bản, đọc catalog thực từ web chính rồi mở nguồn mới và cũ.

## 7. Thứ tự thực hiện

Thực hiện trên nhánh phát triển ETL từ `main`, kiểm và ghi diff theo từng mốc. Cấu hình máy, archive, SQLite, receipt và khóa bí mật ở vùng runtime được Git bỏ qua.

| Mốc | Phần triển khai tập trung | Điều kiện hoàn tất |
| --- | --- | --- |
| **1. Cấu hình và trạng thái** | Thêm recurring config, SQLite điều phối và descriptor. Dùng profile và `load_issuers` hiện có. | Kiểm cấu hình cũ/mới, mã lạ, nhóm rỗng, ngày/múi giờ, đường dẫn và schema cũ. Pilot PMS vẫn đạt. |
| **2. Ngày động và rà soát** | Nối collector incremental, bootstrap, audit đến hạn, recheck luân phiên và đọc JSON summary. | Đạt các ca rỗng, muộn, quét bù, phân trang lỗi, thêm mã, đổi SHA và hết hạn mức recheck. |
| **3. Hàng chờ và OCR** | Nối manifest, gộp trùng, receipt/parser job, sức chứa trước OCR, PDF dài. Tái sử dụng lệnh nhập và builder. | Crash hoặc lỗi index tiếp tục đúng bước. Nguồn đã chuẩn bị hợp lệ có 0 OCR mới khi retry. PDF lỗi vẫn cho tệp khác được xử lý. |
| **4. Release và sức chứa** | Publisher nối release tuần tự, dựng index, kiểm cặp, đo mức vượt 16. | Hai PDF mới cùng lượt còn trong release cuối. Sai cặp bị phát hiện. Có sức chứa đã đo và backlog trước OCR có phí. |
| **5. Web và rollback** | Bộ kiểm báo cáo mới, descriptor cho launcher, nguồn lịch sử khi đổi phiên bản. | Hỏi được báo cáo mới, nguồn đúng SHA, nguồn cũ còn truy cập đúng quyền, quay về release trước đạt. |
| **6. Bật lịch thật** | Đăng ký một lịch recurring `0 20 * * *`, múi giờ Việt Nam. Kiểm server, UI API và runner. | Quan sát tự kích hoạt, restart, bỏ lỡ lịch, chạy trùng và phiên bản web phục vụ. |

Các tệp chính sẽ chạm gồm collector và test, mô-đun recurring mới và test, publisher/builder khi cần, `verify_financial_etl_web.py` và launcher ở mốc 5. Thay đổi API BCTC cho nguồn lịch sử được giới hạn vào đúng mốc đó. Các bước 1 tới 4 kiểm qua web thử. Hồi quy phần dùng chung có cả BCTC, Thị trường và Tin tức.

## 8. Bộ nghiệm thu

| Ca | Bằng chứng cần lưu |
| --- | --- |
| **A. Ngày rỗng hợp lệ** | Đọc hết cửa sổ, `no_new_reports`, 0 PDF mới, 0 OCR, hàng chờ rỗng. |
| **B. Công bố khác tháng của quý** | Quý III xuất hiện tháng 12 được tải theo ngày nguồn và lưu đúng quý III. |
| **C. Nguồn cập nhật trễ** | Trong overlap 7 ngày được daily tìm thấy. Ngoài overlap trong 90 ngày được audit tìm thấy. |
| **D. Máy dừng 10 ngày** | Khoảng quét và cursor trước/sau chứng minh đủ phần bỏ lỡ. Audit đến hạn được làm lại. |
| **E. Trang 2 lỗi hoặc chạm trần nguồn** | Giữ cursor cửa sổ chưa đầy đủ, giữ dữ liệu đã commit ở phần tốt. |
| **F. Trùng qua hai kênh** | Hai xuất xứ, một nội dung, một công việc nhập và một OCR mới. |
| **G. Cùng URL thay PDF** | Hai SHA và phiên bản, bản cũ mở được, bản mới xác minh lại. |
| **H. URL không đổi và giới hạn recheck** | `rechecked_unchanged`, 0 OCR. Sau đủ lượt mọi URL đến hạn đều được xét. |
| **I. Thêm mã** | Enrollment đúng phạm vi ban đầu, mã mới được quét, mốc mã cũ còn nguyên. |
| **J. Review hoặc hết ngân sách** | Backlog có lý do/thời điểm. Tệp đủ điều kiện khác vẫn được xử lý. |
| **K. Dừng giữa pipeline** | Thử sau OCR, sau publish, trước ghi hàng chờ. Phục hồi đúng bước, đo parser calls. |
| **L. Parser timeout và PDF dài** | Có job/attempt để đối chiếu trước gửi lại. PDF dài đi qua đúng entry point định kỳ. |
| **M. Hai PDF mới** | Release cuối có cả hai và mọi tài liệu nền. |
| **M2. Retry từ nền cũ** | A lỗi kiểm web, B đạt, A thử lại. Release cuối có A, B và tài liệu nền. OCR của A được dùng lại. |
| **N. Đầy catalog** | Giữ `pending_capacity` trước gọi OCR. Kiểm riêng catalog vượt 16 bằng worker thật. |
| **O. Sai hash hoặc lỗi web/AI** | Release đang phục vụ giữ nguyên. Retry web/index dùng receipt, 0 OCR mới. |
| **P. Chạy trùng** | Daily, audit, chạy tay cùng root chỉ có một writer và một kết quả được chấp nhận cho mỗi công việc. |
| **Q. Chuyển web và rollback** | API khớp descriptor, mở nguồn mới/cũ, thử sai quyền trước/sau chuyển. |
| **R. Lịch và restart** | Giờ dự kiến/thực tế, timezone, run ID, server/runner, lịch sau dừng và khởi động lại. |
| **S. Hồi quy** | Pilot PMS, SHS, thuyết minh và ca Thị trường/Tin tức trên bộ dữ liệu kiểm. |

Dùng fixture và nguồn giả cho phần lớn ca lỗi có thể tái hiện. Lượt tải thật, OCR thật, web và lịch thật có bằng chứng riêng. Ghi cả lượt thất bại và lượt thử lại.

## 9. Theo dõi, hoàn tất và demo

Mỗi lượt có ngày/giờ, nhóm mã, khoảng quét từng nguồn, cursor trước/sau, số cửa sổ hoàn tất, PDF mới/dùng lại/kiểm lại, số OCR thực tế, hồ sơ chờ và release đã kiểm. Theo dõi tuổi công việc cũ nhất, số tài liệu catalog và thời lượng xử lý.

Tóm tắt phân biệt được “không có báo cáo mới”, “nguồn chưa quét xong”, “đã tải và chờ xác minh”, “đã chuẩn bị nguồn”, “release đã kiểm trên web thử” và “web chính đang phục vụ”. Kỳ dự kiến còn thiếu ghi “Chưa tìm thấy trên nguồn đã quét”, kèm nguồn và thời điểm đã kiểm.

Sau mốc 2 nghiệm thu được tự thu PDF. Sau mốc 4 nghiệm thu được tự nhập và dựng release. Sau mốc 5 và 6 mới xác nhận dữ liệu mới tự đi tới web chính đúng lịch. Sức chứa hoặc kích hoạt còn dở được báo đúng trong kết quả.

Demo dùng deployment recurring mới, đặt một lịch tạm gần giờ trình bày, quan sát nó tự bắt đầu, mở log phạm vi ngày rồi hỏi tài liệu vừa nhập và mở nguồn PDF. Chạy lại để chứng minh dùng lại kết quả. Kết thúc lịch tạm sau khi lưu bằng chứng, kiểm daily chỉ có một bản đăng ký.

Quay lui bằng cách dừng nhận lượt recurring mới và đưa web về descriptor tốt trước đó. Giữ archive, hàng chờ và receipt để tiếp tục sau này. Tiến trình đang xử lý được dừng tại checkpoint hoặc có trạng thái phục hồi rõ ràng.

Kế hoạch này là cơ sở thực thi. Bật lịch recurring và chuyển catalog phục vụ thuộc các mốc triển khai nêu trên.

## 10. Vận hành luồng định kỳ

Tạo môi trường Python 3.12 riêng cho Prefect bằng `uv venv /path/to/prefect-venv --python 3.12`, sau đó cài `uv pip install --python /path/to/prefect-venv/bin/python -r backend/requirements-etl.txt`. Phiên bản đã kiểm là Prefect 3.9.3. Prefect yêu cầu `websockets<17`, trong khi backend dùng `websockets>=17`. Flow gọi bộ tải và bộ nhập bằng `backend_python` từ cấu hình, còn `research_python` thực hiện OCR và embedding.

Luồng `financial-etl-recurring/daily` đọc danh sách mã từ `COLLECTION_PROFILES` trong `backend/scripts/financial_etl_scope.py`. Profile `pilot` gồm **PMS, FPT và PTX**. Danh mục issuer cung cấp tên doanh nghiệp và bí danh để xác minh PDF. Collector tính ngày cần đọc theo cursor của từng kênh. Đồng hồ ở Việt Nam cung cấp ngày kết thúc mỗi lần chạy.

Chạy các lệnh dưới đây từ thư mục `backend` bằng Python có Prefect 3 và `PREFECT_API_URL` trỏ đến server của máy demo. `daily.json` là cấu hình máy riêng với các đường dẫn tuyệt đối và `web_case` chứa các câu kiểm đã đối chiếu. Dùng `serve` để đăng ký deployment, rồi mở **Deployments → financial-etl-recurring/daily → Run** để chạy tay. Cờ `--schedule` đăng ký lịch **20:00 theo Asia/Ho_Chi_Minh**.

```bash
python -m scripts.prefect_financial_recurring serve --config /path/to/daily.json
python -m scripts.prefect_financial_recurring run --config /path/to/daily.json
python -m scripts.prefect_financial_recurring serve --config /path/to/daily.json --schedule
```

| Xem ở đâu | Ý nghĩa |
| --- | --- |
| `runs/<run-id>/collection.json` | Khoảng quét, cursor trước và sau, số lần tải mới, số lần kiểm lại URL và phần nguồn chưa đọc hết. |
| `recurring.sqlite3` và `runs/<run-id>/summary.json` | Công việc chờ, trạng thái, lý do và thời gian thử lại từng PDF, số OCR và kết quả cả lượt. `work_pending` có thể là hồ sơ review, đang chờ OCR hoặc hết sức chứa. Thử lại cùng run ID giữ biên nhận lượt cũ và ghi vào thư mục `attempt-*`. |
| `preparation/recurring-v1/<sha>/` | Receipt chuẩn bị nguồn và trạng thái OCR. Khi có `job.json`, lần thử sau đọc đúng job đã gửi. Với `OCR_SUBMISSION_UNKNOWN`, đối chiếu lượt gửi trên dịch vụ trước khi mở đường gửi mới. |
| `runs/<run-id>/<ticker>-<sha>/web-evidence.json` | Câu kiểm đã chạy, đáp án, vị trí và SHA của PDF tải qua web thử. |
| `last-verified.json` | Catalog mới nhất đã qua kiểm web thử. Chỉ khi lệnh `activate_command` thành công thì summary mới ghi `served_manifest` và chuyển công việc sang `served`. |

Để kích hoạt tự động, cấu hình `activate_command` gọi `scripts/financial-r2/manage.py activate --repo <repo> --release`. Flow đính kèm đường dẫn descriptor đã kiểm vào cuối lệnh. Trình quản lý xác nhận API đã nạp đủ tài liệu trước khi ghi phiên bản đang phục vụ. Có thể quay lại bằng `manage.py rollback --repo <repo>` sau khi tạm dừng lượt recurring mới.

Khi kiểm một báo cáo lần đầu, bộ kiểm chọn một ô đã đăng ký của đúng kỳ và phạm vi. Nếu báo cáo có mẫu thuyết minh đã đối chiếu theo SHA, bộ kiểm có thể dùng mẫu đó. Báo cáo chưa có ô dùng được có thể kiểm từ đoạn ghi phương pháp lập báo cáo lưu chuyển tiền tệ khi chỉ mục lưu đủ câu và vị trí. Hồ sơ thiếu cả hai cần một câu đối chiếu từ PDF trước khi lên web chính.

`expected_reports` khai báo doanh nghiệp, loại báo cáo, kỳ, phạm vi khi cần và ngày bắt đầu theo dõi. Lượt quét đủ phạm vi mà vẫn thiếu hồ sơ đã xác minh ghi `not_found_on_scanned_source` cùng mốc quét. `prepared_receipts` cho phép nhập lại nguồn đã chuẩn bị theo SHA và kiểm lại các tệp đã lưu. Máy có tùy chọn `main_start_command` gọi launcher chính để phục hồi catalog đã chọn khi API chưa chạy.

Khi LandingAI trả HTTP 402, kiểm tra tài khoản đang dùng cho OCR. Sau khi API hoạt động lại, lượt kế tiếp đọc các job đã có mã trước khi gửi mới. Với `OCR_SUBMISSION_UNKNOWN`, cần đối chiếu chính xác PDF bằng chứng từ phía LandingAI. Thời điểm trên `submission.json` là lúc ghi dấu chuẩn bị gửi. Nếu có receipt `PREPARED` hợp lệ từ đúng PDF, có thể khai báo trong `prepared_receipts`. Bộ nhập kiểm SHA của PDF, phiên bản bộ xử lý và bốn tệp nguồn trước khi dùng.

Nếu khóa hiện tại đọc job đã lưu và nhận HTTP 403 hoặc 404, hàng chờ ghi mã HTTP cụ thể rồi tiếp tục các PDF khác. Job cũ vẫn được lưu để đối chiếu với tài khoản ban đầu hoặc dùng receipt đã xác minh.

## 11. Kết quả chạy trên máy hiện tại

Ngày 15/11/2026, nhóm PMS, FPT và PTX đã quét qua danh sách tổng hợp và ba trang công bố theo mã. Lượt kiểm quét bù trên kho sao chép lùi cursor từ 15/11 về 05/11. Cả bốn kênh đọc lại từ 29/10, cập nhật cursor đến 15/11 và hoàn tất cửa sổ rà soát tuần.

| Ca | Kết quả ghi từ hệ thống |
| --- | --- |
| Tải và nhập FPT | Bản riêng bán niên 2026 qua OCR Standard thật, 42 trang. Lượt chạy lại dùng release đã dựng với 0 yêu cầu OCR mới. Web kiểm tài sản ngắn hạn **10.502.674.315.841 đồng**, trang 8, và đối chiếu được SHA cùng khung nguồn. |
| Tiếp tục với hồ sơ khác | Bản hợp nhất PMS quý III/2026 dùng receipt OCR cũ, kiểm đoạn trang 3 trên web. Release giữ FPT và bốn tài liệu nền. Hai ca đối chứng SHS trang 9 và thuyết minh ACB trang 16 cùng đạt. |
| Chuyển web và quay lui | Thử với FPT. Nguồn SHS đã tạo trước chuyển kho mở được sau chuyển. Nguồn FPT mở được sau khi quay lui, cùng SHA và tọa độ. Khóa sở hữu và revision sai đều trả 404. Sau đó luồng định kỳ kích hoạt release gồm FPT và PMS, và API chính trả đúng SHA cặp catalog và chỉ mục. |
| Sức chứa | Worker thực khởi động với 17 mục, gồm 8 PDF khác nhau và 9 mục nhân bản để đo tải. Khởi động và nạp mô hình mất 103,6 giây, truy xuất 5 đoạn mất 2,34 giây, đoạn đúng PMS ở hạng 1. RSS đỉnh khoảng 2,39 GiB. Giữ giới hạn vận hành 16 tài liệu trong đợt này. |
| Lịch và khóa | Một lượt chạy tay trùng nhận lỗi khóa trước khi ghi kho. Lịch thử dự kiến 22:13:12 tự bắt đầu 22:13:14 giờ Việt Nam sau khi khởi động lại server và runner. Lịch chính dùng `0 20 * * *` và `Asia/Ho_Chi_Minh`. |

Trong lượt tự chạy, CafeF hoàn tất quét và web xác nhận release đang phục vụ. LandingAI trả HTTP 402 ở nhánh OCR mới. Luồng ghi lý do riêng, giữ hồ sơ chờ và dừng gửi thêm trong lượt. Với yêu cầu trước đó chưa nhận được mã job hoặc phản hồi từ nguồn, luồng giữ checkpoint để đối chiếu trước lần gửi sau.

Thử lại sau khi khởi động cho thấy web có thể báo đúng SHA trong lúc worker vẫn đang nạp mô hình. Launcher hiện nạp trước worker cho catalog mới, dùng hai luồng CPU như web thử và chỉ xác nhận kích hoạt khi worker báo `ready`. Sau chỉnh sửa, web chính mở đúng nguồn PMS trang 3 và FPT trang 8. Hai lượt Thị trường và Tin tức trên cùng web cũng trả kết quả.

Lượt kiểm ngày rỗng chạy với kho riêng và cursor đặt tại ngày hiện tại. Cả bốn kênh CafeF đọc hết cửa sổ chồng lại 7 ngày. Kết quả `no_new_reports`, hàng chờ rỗng và 0 yêu cầu OCR.

Ca M chạy thật trên kho thử riêng, từ catalog nền 4 tài liệu. Cùng một lượt Prefect `bed66c2c-dcc8-41c8-a9af-850aec4ea54f` nhập FPT rồi ghép PMS vào catalog vừa kiểm. Bản cuối có đủ 6 tài liệu, hai nguồn mới mở đúng trang, ca SHS và ACB vẫn đạt. Hai PDF dùng receipt đã kiểm, tổng 0 yêu cầu OCR mới. Lượt này thử việc ghép catalog, không kích hoạt lại web chính.

Xác minh lại hai tệp PMS bán niên 2026 từ dòng “giữa niên độ” và ngày 30/06 in trên trang PDF 3. BCTC PTX quý III/2026 được duyệt theo SHA của tệp CafeF. Mục 4.1 trang PDF 9 ghi báo cáo **tổng hợp** văn phòng, trung tâm và các chi nhánh, với ngày kết thúc 30/09/2026. Cả ba PDF vào hàng chờ OCR. Ca hỏi thuyết minh PTX trên web chờ tệp được OCR và lập chỉ mục. [Công bố của doanh nghiệp](https://ptsnghetinh.petrolimex.com.vn/nd/tt-codong/bao-cao-tai-chinh-quy-iii-2026.html)

Chạy lại deployment Pilot PMS sau bản sửa. Lượt `0de7ef0d-ad62-4776-97dd-9e67c2e97126` hoàn tất với `REUSED`, 0 yêu cầu OCR và hai nguồn đúng ở trang 3 PMS, trang 9 SHS. Luồng định kỳ tự chạy thêm một lần trên kho thử rỗng vào 23:04 giờ Việt Nam. Lượt `01a1dff3-02f4-740f-9a27-540b09e70164` hoàn tất `no_new_reports`, 0 PDF và 0 OCR. Lịch thử đã được gỡ, giữ duy nhất lịch hằng ngày 20:00.

## 12. Nghiệm thu trước khi commit ngày 16/11/2026

[Biên bản và nguồn đối chiếu từng câu](https://github.com/trungtada123/KLTN/blob/3a6946e6a158b2d5d8bf9257ef2bbd5a86af7040/docs/acceptance/bctc-etl-recurring-20261116.json) giữ SHA của PDF, catalog, chỉ mục, mã trace, vị trí nguồn và thời gian phản hồi. Tệp đầy đủ của lượt thử nằm tại `D:/experiments/astrofi-etl-commit-acceptance-20261116`.

| Phần kiểm | Kết quả đã quan sát |
| --- | --- |
| Phục hồi OCR PMS | Hai bản riêng và hợp nhất bán niên 2026 được dựng bằng CPU từ receipt đã lưu, tổng 0 OCR mới. Catalog thử giữ đủ 8 PDF. Web đọc đúng hai số Tổng tài sản 196.288.713.702 và 384.155.264.379 đồng trên trang 6. |
| Tải và nhập PTX mới | Tải lại PDF quý III/2026 từ CafeF, kiểm SHA và phạm vi tổng hợp, gọi OCR một lần cho 33 trang. Sau khi sửa đoạn tiếp nối của mục thuyết minh, lượt retry dùng lại chỉ mục và có 0 PDF mới, 0 OCR mới. Câu trả lời dẫn đúng ba nhóm đơn vị ở trang 9. |
| Lịch và quét bù | Lượt `01a1e22c-f5ef-7745-b46f-69420bd1162e` tự chạy lúc 09:26:19, chậm khoảng 0,14 giây so với lịch. Cả bốn kênh đọc từ cursor lùi 10 ngày, chồng thêm 7 ngày. Lượt thử hoàn tất `no_new_reports` và 0 OCR. Lịch thử đã gỡ, lịch vận hành là `0 20 * * *`, `Asia/Ho_Chi_Minh`. |
| Web chính và quay lui | Chuyển từ 6 lên 9 PDF, quay về 6, mở được nguồn SHS cũ và PTX mới sau quay lui với cùng SHA và khung khoanh. Thử sai chủ hội thoại hoặc revision đều trả 404. Sau đó kích hoạt catalog 9 PDF vào đường dẫn do ETL vận hành quản lý. |
| Câu hỏi mới | Lượt đầu đạt 11/14. Hai câu so sánh sai kế hoạch và một câu ACB thiếu khung khoanh đã được phân tích, sửa và chạy lại. Bản sau đạt 14/14 gồm 10 lượt BCTC mới, một lượt Thị trường, một lượt Tin tức và hai lượt lặp PTX/SHS. Câu hỏi tiếp PMS giữ đúng kỳ và chuyển từ hợp nhất sang riêng. |
| Kiểm mã | 2.678 kiểm thử unit backend đạt, 12 bài được bỏ qua theo điều kiện của bộ kiểm. 11 bài kiểm launcher đạt. |
| Hàng chờ cũ | Lượt kiểm trên hàng chờ vận hành có ngân sách 0 OCR ghi rõ `PARSER_SAVED_JOB_HTTP_404` cho FPT và vẫn xét các PDF tiếp theo. Tác vụ PMS chưa xác nhận lần gửi trước ghi `PARSER_SUBMISSION_NEEDS_RECONCILIATION`. Catalog 9 PDF vẫn phục vụ đúng. |

Hai lỗi được sửa từ chính bộ câu mới là mất đoạn OCR tiếp nối trong cùng mục và thiếu khung khoanh khi một trích dẫn bao gồm hai khối văn bản liền nhau. Phần chọn đoạn dùng đủ nội dung của mục trên cùng trang. Phần khoanh nguồn nối các đơn vị văn bản liền nhau đã có SHA và tọa độ, đồng thời dừng ở ranh giới bảng hoặc trang. Phản hồi sửa kế hoạch so sánh đưa rõ lỗi thời gian và các khóa ngày hợp lệ cho AI tự sửa.

Giới hạn vận hành hiện tại là 16 tài liệu trong một catalog. Bốn PDF còn trong hàng chờ, gồm job FPT cần quyền đọc từ tài khoản ban đầu, lần gửi PMS cần đối chiếu và hai PDF FPT chưa nhập. Ca PTX của đợt này kiểm phần thuyết minh. Tra ô số trên báo cáo tổng hợp còn cần mở rộng bằng chứng phạm vi, đơn vị và các cột trên bảng. Bộ câu và số đo trong biên bản xác nhận phạm vi đã kiểm trên bản mã này.
