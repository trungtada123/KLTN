# Kế hoạch ETL báo cáo tài chính từ CafeF

Phạm vi là tích hợp **đầu vào ETL cho luồng BCTC hiện có** trên Bản B, nhánh `phien-ban-moi`. Phần cần xây là phát hiện công bố, tải và xác minh PDF, bàn giao hồ sơ cho lệnh nhập hiện có, theo dõi kết quả và đưa phiên bản kho đã kiểm vào web. OCR LandingAI, trích bảng, lập chỉ mục và hỏi đáp là các bước sẵn có được gọi lại. Tiêu chí nghiệm thu tích hợp là web hỏi được một PDF mới và mở đúng bằng chứng. [Luồng nhập hiện có](../../docs/financial-report-demo.md#L127)

## Điểm bàn giao giữa ETL và luồng BCTC

| Bên phụ trách | Đầu vào và kết quả |
| --- | --- |
| **ETL thu thập** | Nhận danh sách mã, khoảng ngày và nguồn. Trả PDF gốc đã kiểm, SHA-256 và manifest JSONL gồm công ty, kỳ, loại tài liệu, phạm vi, nguồn phát hiện, nguồn PDF và các mốc thời gian có căn cứ. Mỗi hồ sơ lưu được trạng thái bàn giao để tiếp tục sau gián đoạn. |
| **Luồng nhập BCTC hiện có** | `publish_financial_report.py` nhận manifest, SHA-256 và catalog nền. Với PDF mới, dùng LandingAI qua `--run-parser` hoặc nhận kết quả trích xuất đã xác minh qua `--prepared-receipt`. Luồng hiện có trích bảng, chuẩn bị đoạn văn và ô nguồn, dựng chỉ mục truy xuất rồi trả `PUBLISHED` hoặc `REUSED` kèm đường dẫn catalog. |
| **Tích hợp kho với web** | Đưa catalog, chỉ mục ô và manifest khớp phiên bản vào cấu hình phục vụ. Kiểm câu hỏi và bằng chứng với worker BCTC hiện có trước khi chuyển phiên bản. Ghi nhận riêng thời điểm web dùng được dữ liệu. |

Một hồ sơ có thể ở trạng thái **PDF đã xác minh**, **đã dựng catalog** hoặc **web đang phục vụ**. Dùng trạng thái này để thử lại đúng bước. Nếu lỗi sau khi tải, giữ PDF và manifest. Nếu LandingAI đã trả kết quả có thể tái sử dụng, chuyển receipt cho bước nhập tiếp theo để tránh gọi lại. [Lệnh nhập](../../backend/scripts/publish_financial_report.py#L22) · [Luồng trích xuất và dựng catalog](../../backend/scripts/build_financial_catalog.py#L47)

## Quyết định về lập lịch

Phần chuyển từ pilot ghim PDF sang lịch dữ liệu mới được cụ thể hóa trong [kế hoạch vận hành ETL BCTC định kỳ](ke_hoach_van_hanh_etl_bctc_dinh_ky.md). Tài liệu đó ghi lịch 20:00, cách quét bù, hàng chờ OCR, kiểm phiên bản và điều kiện kích hoạt web chính.

**Chọn Prefect 3 cho lượt thử ETL BCTC trên Windows/WSL2.** Một flow gọi lại các lệnh Python hiện có. Prefect cung cấp nút chạy, lịch và log theo bước. Thử một lịch tạm trên kho riêng trước. Giờ **20:00 mỗi ngày theo giờ Việt Nam** là lịch dự kiến sau khi đạt điều kiện nghiệm thu vận hành.

- **Thử nghiệm và demo trên máy hiện có.** Chạy Prefect Server cục bộ và tiến trình `flow.serve()` trong distro WSL đang chạy BCTC. Dùng một bộ lập lịch cho mỗi kho. Windows Task Scheduler đã được kiểm trước đây với lượt tải PMS một lần. [Prefect Server cục bộ](https://www.prefect.io/docs/v3/how-to-guides/self-hosted/server-cli) · [Chạy flow trong tiến trình cục bộ](https://www.prefect.io/docs/v3/how-to-guides/deployment_infra/run-flows-in-local-processes)
- **Vận hành hằng ngày cho nhóm.** Nếu cần cập nhật cả khi máy cá nhân tắt, ưu tiên máy chủ Linux chạy thường xuyên. Có thể dùng máy ảo hoặc máy Linux đã chạy ứng dụng. Nếu điều kiện tài nguyên cho phép, đặt tiến trình ETL trên cùng máy với backend BCTC để cả hai truy cập được các phiên bản catalog, PDF và chỉ mục. Nếu chạy hai máy, cần lưu và chuyển giao bộ dữ liệu đã xác minh qua kho bền vững, rồi để backend kiểm trước khi kích hoạt. Bản B hiện đọc các đường dẫn cục bộ tới catalog và chỉ mục. [Launcher R2](../../scripts/financial-r2/launch.py#L55)

| Phương án | Dùng khi nào |
| --- | --- |
| **Windows Task Scheduler** | Phù hợp máy Windows/WSL2 đang dùng. Bật `StartWhenAvailable` để task có thể chạy khi máy hoạt động lại và dùng `IgnoreNew` để bỏ lần kích hoạt chồng nhau. Kiểm trên tài khoản sẽ vận hành thực tế, gồm kết nối mạng, PostgreSQL và quyền đọc thư mục trong WSL. Nếu cần chạy khi đã đăng xuất, nghiệm thu riêng chế độ đó. [Microsoft Learn](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset) |
| **systemd timer** | Nếu chuyển ETL lên máy chủ Linux chạy thường xuyên, dùng timer `OnCalendar` với `Persistent=true` để gọi cùng lệnh Python sau khi máy bỏ lỡ lịch. [Tài liệu systemd.timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html) |
| **APScheduler** | Có ích nếu sau này ứng dụng cần quản lý nhiều lịch động bằng Python. Lịch cần một tiến trình scheduler đang chạy và cơ chế lưu lịch qua lần khởi động lại nếu lịch phải bền vững. Một lịch BCTC cố định có thể giao trực tiếp cho bộ lập lịch của hệ điều hành. [Tài liệu APScheduler](https://apscheduler.readthedocs.io/en/3.x/userguide.html) |
| **Prefect 3** | Lựa chọn cho lượt thử hiện tại. Hiển thị trạng thái, lịch sử và log từng bước. `flow.serve()` cần tiến trình đang hoạt động và kết nối Prefect Server. Tiến trình thực thi cần truy cập được kho PDF và catalog của backend. [Chạy flow cục bộ](https://www.prefect.io/docs/v3/how-to-guides/deployment_infra/run-flows-in-local-processes) · [Retry](https://www.prefect.io/docs/v3/how-to-guides/workflows/retries) |
| **Airflow** | Cân nhắc khi có nhiều luồng phụ thuộc nhau, thường xuyên nạp bù nhiều kỳ, hoặc cần giao diện theo dõi và chạy lại từng bước cho nhiều người. Airflow cung cấp các khả năng đó cùng chi phí vận hành thêm scheduler, DAG processor, API server và cơ sở dữ liệu metadata. Khi có nhu cầu, DAG gọi lại các bước ETL đã kiểm. [Kiến trúc Airflow](https://airflow.apache.org/docs/apache-airflow/stable/core-concepts/overview.html) · [Quản lý DAG run và backfill](https://airflow.apache.org/docs/apache-airflow/stable/dag-run.html) |

**Bộ lập lịch quyết định khi nào gọi lệnh. ETL tự quyết định cần quét bù dữ liệu từ đâu.** Máy tắt nhiều ngày có thể chỉ nhận một lượt chạy bù từ bộ lập lịch. Mốc quét đã lưu giúp lượt đó đọc đủ khoảng bị lỡ. Dùng thêm khóa trong ETL cho cùng kho dữ liệu để ngăn lệnh chạy tay và lệnh theo lịch xuất bản đồng thời. Đặt giới hạn thời gian, số PDF tải và số tài liệu gửi parser theo cấu hình. Chốt các giá trị sau lượt đo trên máy thật.

## Luồng dữ liệu và cách ghi nhận

```mermaid
flowchart LR
    A[Chạy tay hoặc theo lịch] --> B[Quét công bố và xác minh PDF]
    B --> C[PDF, manifest và SHA-256]
    C --> D[Luồng nhập BCTC hiện có]
    D --> E[Catalog và chỉ mục cùng phiên bản]
    E --> F[Kiểm và kích hoạt kho]
    F --> G[Chat web và bằng chứng PDF]
```

- **Phát hiện theo ngày gửi, lưu theo kỳ tài chính.** CafeF có bộ lọc mã, ngày gửi và loại báo cáo. Quét từ mốc thành công gần nhất lùi **7 ngày** đến ngày chạy theo giờ Việt Nam. Khi khoảng bù dài, chia thành các cửa sổ nhỏ và duyệt đủ trang. Lưu mốc riêng theo nguồn và phạm vi mã được quét. Chỉ tiến mốc sau khi các hồ sơ tìm được đã lưu bền vững và đã đọc đủ cửa sổ tương ứng. Khi lỗi phân trang hoặc trang đổi cấu trúc, giữ mốc của phần chưa quét xong. Một PDF tải lỗi được lưu để thử lại riêng. Nạp dữ liệu lịch sử theo khoảng ngày chỉ định và dùng trạng thái riêng. [Trang công bố CafeF](https://cafef.vn/du-lieu/cong-bo-thong-tin.chn)
- **Lưu xuất xứ và thời điểm.** Mỗi hồ sơ giữ ID công bố hoặc URL ổn định, nguồn phát hiện, URL PDF đã tải, mã doanh nghiệp, kỳ và phạm vi. Tách ngày công bố được nguồn xác nhận, ngày CafeF ghi nhận, thời điểm tải và thời điểm kho sẵn sàng phục vụ. Khi nguồn thiếu ngày công bố, giữ trạng thái chưa xác minh. Chỉ dùng báo cáo cho truy vấn tại thời điểm quá khứ khi đã có quy tắc và căn cứ về khả năng truy cập tại thời điểm đó.
- **Xác minh PDF trước khi gửi parser.** Ưu tiên bản công bố của doanh nghiệp hoặc Sở. Nếu dùng tệp công khai do CafeF đăng lại, ghi đúng nguồn tải. Kiểm PDF hợp lệ, đúng doanh nghiệp, kỳ, phạm vi và loại tài liệu. Thông báo, giải trình và văn bản gia hạn được lưu như thông tin kèm theo. Nếu tài liệu khó xác định thì giữ để rà soát. [Công bố PMS với nhiều tệp đính kèm](https://cafef.vn/du-lieu/pms-3007115/pms-bao-cao-tai-chinh-quy-32026.chn)
- **Chống trùng theo nội dung, quản lý phiên bản theo báo cáo.** SHA-256 trùng thì dùng chung PDF và tái sử dụng phần trích xuất tương thích, đồng thời giữ các đường dẫn nguồn đã ghi nhận. Nhận diện báo cáo theo doanh nghiệp, loại kỳ, khoảng kỳ và phạm vi. Quý II và bán niên là hai loại báo cáo, tương tự quý IV và báo cáo năm kiểm toán. Bản đính chính chỉ thành bản mặc định sau khi xác minh nó thay thế đúng báo cáo. Giữ PDF gốc và phiên bản cũ cho các lượt có dẫn nguồn từ bản đó.

## Triển khai và nghiệm thu

| Mốc | Công việc | Điều kiện hoàn thành |
| --- | --- | --- |
| **1. Đọc công bố CafeF** | Tạo lệnh chạy một lượt theo danh sách mã và khoảng ngày. Lưu công bố, tệp ứng viên và trạng thái quét. Đo độ phủ và số trang trên mẫu. | So với giao diện CafeF ở cùng bộ lọc, đi qua ít nhất hai trang ở một khoảng đủ kết quả. Phân biệt nguồn lỗi, trang chưa đọc hết và kết quả rỗng đã xác nhận. |
| **2. Tải và chọn đúng tệp** | Thêm đầu vào có xác minh và xuất xứ cho nguồn mới. Dùng lại bộ kiểm PDF và kho tệp theo SHA-256. Tách công bố khỏi tài liệu đi kèm. | PMS chọn đúng PDF BCTC tiếng Việt trong bốn tệp. FPT phân biệt quý II và bán niên. Hai nguồn trỏ tới cùng PDF thì lưu cả hai liên kết và dùng lại nội dung. |
| **3. Bàn giao cho luồng nhập sẵn có** | Truyền manifest và SHA-256 vào lệnh nhập. Dùng bộ trích xuất LandingAI và lệnh dựng chỉ mục hiện có. Giới hạn số lượt xử lý mới, lưu receipt và dùng lại phần trích xuất đã xác minh. | Một báo cáo chưa có trong R2 trả `PUBLISHED` ở kho thử, chỉ mục ô khớp manifest. Chạy lại cùng PDF trả `REUSED` và số lần gọi parser mới bằng 0. |
| **4. Kiểm web, kích hoạt và quay lui** | Thêm cách để launcher chọn bộ catalog, chỉ mục và manifest cùng phiên bản. Dùng một tiến trình xuất bản cho cùng kho. Kiểm trên phiên bản thử rồi mới chuyển web, có cách quay lại R2. | Báo cáo mới trả đúng số liệu và một câu thuyết minh có nguồn. Kiểm đúng giá trị, đơn vị, kỳ, phạm vi và trang PDF. Ca SHS của R2 vẫn mở đúng trang PDF 9. Kiểm nguồn cũ sau khi đổi kho hoặc khởi động lại, và quay lui. Nếu lỗi tải, parse hoặc kích hoạt thì kho đang phục vụ tiếp tục dùng được. |
| **5. Bật lịch cho danh sách mã nhỏ** | Đăng ký deployment Prefect và thử lịch tạm trên kho riêng. Ghi tóm tắt từng lượt, mốc quét và phiên bản phục vụ. Mở rộng sau khi đo độ phủ, thời gian và số lượt parser. | Kiểm một lượt thật theo lịch, một lượt máy bỏ lỡ lịch rồi quét bù và một lượt kích hoạt chồng nhau. Thử lỗi một trang CafeF và lỗi một PDF. Các tài liệu xử lý dở tiếp tục được thử lại, kho cũ vẫn trả lời. |

**Bộ ca đối chứng đầu tiên** gồm FPT để phân biệt quý II/2026 và bán niên soát xét, PMS để phân biệt BCTC với các tệp kèm theo, PTX để tìm đính chính quý III/2025 công bố vào tháng 12. Khi một nguồn thiếu kết quả, ghi rõ nguồn nào đã kiểm và tìm được gì. Dùng số và trang đối chiếu trực tiếp từ PDF cho ca web. [Công bố FPT](https://fpt.com/vi/nha-dau-tu/thong-tin-cong-bo) · [Công bố PMS](https://cafef.vn/du-lieu/pms-3007115/pms-bao-cao-tai-chinh-quy-32026.chn) · [Lịch công bố PTX](https://cafef.vn/du-lieu/tin-doanh-nghiep/ptx/event.chn)

## Điểm tích hợp trên Bản B

Lệnh nhập nhận SSC, HNX và manifest của bộ tải CafeF. Dùng `--source cafef --verified-manifest <kho-tai>/manifest.jsonl --workspace-root <kho-tai> --pdf-sha256 <sha256>` cùng các tham số kho thử và parser như hiện có. Bộ nhập chọn hồ sơ hiện hành đã xác minh, kiểm lại PDF và SHA-256, giữ URL tải thực tế rồi dựng catalog. Nếu hồ sơ cần rà soát, có thể dùng OCR trên PDF trong kho thử và đối chiếu công bố chính thức, rồi ghi kết quả bằng `--apply-review` của bộ tải. Chỉ bàn giao khi đã đủ bằng chứng về công ty, kỳ và phạm vi. Giữ `available_at` chưa xác định khi chưa đủ căn cứ về thời điểm sử dụng lịch sử. Dùng catalog nền đúng phiên bản và chạy tuần tự trên cùng kho để tránh mất cập nhật. [Lệnh nhập](../../backend/scripts/publish_financial_report.py#L22) · [Bộ xuất bản](../../backend/app/contexts/financial/application/report_publication.py)

Launcher đang ghim catalog và checksum của chỉ mục R2. Bước kích hoạt cần kiểm hai tệp thuộc cùng phiên bản. Việc giữ PDF cũ mới bảo toàn tệp. Cần kiểm thêm tham chiếu nguồn đã lưu vì một phần trạng thái lượt BCTC hiện ở bộ nhớ tiến trình. Chỉ tự động chuyển phiên bản phục vụ khi các ca mở nguồn cũ và quay lui đều đạt. Trước đó lịch có thể chạy đến bước dựng kho thử, rồi nhóm duyệt phiên bản trước khi chuyển web. [Launcher R2](../../scripts/financial-r2/launch.py#L55) · [Bộ dựng chỉ mục ô](../../backend/scripts/build_financial_exact_lookup.py#L226) · [Trạng thái lượt BCTC](../../backend/app/integrations/financial_reports.py#L304)

Bộ dựng catalog hiện giới hạn 16 báo cáo trong một catalog. Thử tích hợp trong phạm vi này. Trước khi mở rộng theo lịch, kiểm dung lượng và thời gian lập chỉ mục rồi chốt cách tăng sức chứa của kho. [Giới hạn catalog](../../backend/scripts/build_financial_catalog.py#L107)

## Tích hợp Prefect trên kho thử Bản B

**Mục tiêu nghiệm thu.** Theo dõi trực tiếp một lượt ETL trên Prefect. Lượt đó tải một PDF thật từ CafeF, dựng kho thử và để web trả lời từ đúng PDF đó. Lượt chạy lại chứng minh tái sử dụng. Một lượt tự kích hoạt chứng minh phần lập lịch.

### 1. Chuẩn bị bản chạy và kho thử

- Chốt phiên bản mã dùng để thử, gồm bộ tải CafeF hiện còn ở checkout local, bộ nhập và launcher. Ghi lại phiên bản Prefect 3, Python chạy bộ tải, Python worker, checksum catalog nền và cổng đang dùng. Kiểm quyền đọc PDF, kết nối CafeF và LandingAI từ đúng distro WSL. Prefect dùng môi trường Python riêng, gọi các CLI bằng đường dẫn Python đã kiểm.
- Tạo thư mục lưu PDF, trạng thái thu thập, release và chỉ mục riêng cho lượt thử. Cấu hình Prefect Server và web thử trên các cổng cục bộ đã kiểm còn trống. Dùng catalog nền có ca SHS để đối chứng và còn chỗ thêm một báo cáo. Ghi lại cấu hình kho thử đang phục vụ để quay lui. Nếu dùng `run_financial_demo.py`, cấp thư mục trạng thái mới cho mỗi lần khởi động. Chạy tuần tự các worker BCTC trên máy demo nếu RAM không đủ cho hai phiên. [Launcher demo](../../backend/scripts/run_financial_demo.py#L73)
- Chọn **PMS hợp nhất quý III/2026**, PDF **17 trang**, cho ca tải và xử lý thật. Dùng khoảng ngày công bố đã đối chiếu quanh **26/10/2026** và kho thử chưa có PDF đó. Chọn đúng hồ sơ hợp nhất và so SHA-256 đầy đủ với biên nhận đã kiểm, bắt đầu bằng `9697674426d3`. Câu thuyết minh về ngày cấp đăng ký doanh nghiệp lần đầu kỳ vọng **21/10/1999**, nguồn ở **trang PDF 3**. Hai ca tra số PMS ở lần thử cũ còn vướng đơn vị, nên dùng **SHS** để kiểm hồi quy ô số và dùng một PDF khác có ô số đã đối chiếu nếu cần chứng minh ô số của báo cáo vừa nhập. [Công bố PMS theo mã](https://cafef.vn/du-lieu/tin-doanh-nghiep/pms/event.chn) · [Kết quả PMS dùng làm đối chứng](../../../cafef_etl_scheduler_pilot_20261114/pms-publication/qa-results.json)

#### Danh sách mã theo dõi

**Demo trực tiếp dùng `PMS`. Giai đoạn chạy lịch giới hạn dùng đúng ba mã `PMS`, `FPT` và `PTX`** sau khi ca demo đạt. Đây là phạm vi cần ghi rõ trong tham số deployment Prefect.

| Mã | Doanh nghiệp trong danh mục SSI đã lưu | Căn cứ chọn |
| --- | --- | --- |
| **PMS** | Công ty Cổ phần Cơ khí Xăng dầu, HNX | Trang riêng theo mã tìm được BCTC quý III/2026 mà bảng tổng hợp bỏ sót. Dùng để chứng minh tải PDF và đọc được thuyết minh trên web. |
| **FPT** | Công ty Cổ phần FPT, HOSE | Kiểm phân biệt BCTC quý II với BCTC bán niên đã soát xét cùng ngày kết thúc kỳ. |
| **PTX** | Công ty Cổ phần Vận tải và Dịch vụ Petrolimex Nghệ Tĩnh, HNX | Kiểm phát hiện bản đính chính quý III công bố muộn và lưu đúng phiên bản PDF. |

Hai danh sách có sẵn trong `COLLECTION_PROFILES` của bộ tải để chạy tay bằng `--profile demo` hoặc `--profile pilot`. Flow Prefect hiện khai báo mã tường minh trong trường `tickers` của cấu hình lượt thử rồi truyền xuống bộ tải bằng `--ticker`. Danh mục SSI là tệp dữ liệu tham chiếu có mã, tên công ty và sàn. Bộ tải tìm thông tin tương ứng trong danh mục rồi quét công bố CafeF trong phạm vi được chọn. Mỗi lượt thử bàn giao tối đa một PDF mới sang OCR và giữ trạng thái các hồ sơ còn chờ để xử lý tiếp. **SHS là ca kiểm dữ liệu cũ trên web**. Việc mở rộng danh sách cần có kết quả về độ phủ, thời gian chạy và hàng chờ của ba mã đầu. [Danh sách trong mã Python](../../backend/scripts/download_financial_disclosures.py#L30) · [Kết quả kiểm ba mã](nghiem_thu_bo_tai_bctc_cafef.md#L28)

### 2. Nối các bước thật vào một flow

| Bước Prefect | Điểm nối và kết quả kiểm được |
| --- | --- |
| **Thu thập và xác minh** | Gọi `download_financial_disclosures.py` với mã, khoảng ngày và kho thử. Ghi số công bố, URL PDF, số trang, SHA-256 và trạng thái hồ sơ từ manifest. Hệ thống chọn một hồ sơ đã xác minh đúng công ty, kỳ và phạm vi để bàn giao. Hồ sơ chờ rà soát được giữ trong kho tải để xử lý tiếp. |
| **OCR và dựng catalog thử** | Gọi `publish_financial_report.py --source cafef` với manifest, SHA-256 và catalog nền đã ghim. Ghi mốc bắt đầu, kết quả `PUBLISHED` hoặc `REUSED`, mã báo cáo, checksum catalog và số lượt gọi parser đo được. OCR và dựng catalog hiện nằm chung một lệnh. Muốn hiện tiến độ chi tiết thì bổ sung sự kiện ở mốc phần xử lý thực sự báo được. |
| **Dựng và kiểm chỉ mục ô** | Dùng `build_financial_exact_lookup.py` với catalog vừa trả về. Kiểm checksum manifest nguồn trong chỉ mục và SHA-256 của PDF. Lưu chỉ mục đã kiểm cùng phiên bản catalog. Khi chạy lại, dùng lại chỉ mục đã kiểm của đúng phiên bản hoặc dựng ra tệp mới để so khớp. |
| **Kiểm trên web thử** | Khởi động hoặc chuyển riêng web thử sang cặp catalog và chỉ mục mới. Kiểm đúng mã phiên bản sau khi worker sẵn sàng. Hỏi ca PMS, mở nguồn PDF và đối chiếu SHA-256. Hỏi lại SHS để kiểm ô số cũ. Ghi kết quả web riêng với kết quả `PUBLISHED`. |

Log theo cùng mã lượt chạy Prefect, dùng dữ liệu thật từ CLI, manifest và phản hồi web. Ghi thời điểm, trạng thái, lỗi có thể xử lý và thời lượng từng bước. Đọc cả mã thoát, JSON tổng kết và trạng thái hồ sơ trong manifest. Phân biệt cửa sổ đã quét hết nhưng không có PDF đủ điều kiện, hồ sơ cần rà soát, lượt tải được một phần và lượt nguồn lỗi. Ghi số trang đã xử lý khi có dữ liệu từ parser. [Bộ tải](../../backend/scripts/download_financial_disclosures.py#L524) · [Lệnh nhập](../../backend/scripts/publish_financial_report.py#L22) · [Bộ dựng chỉ mục ô](../../backend/scripts/build_financial_exact_lookup.py#L245) · [Log Prefect](https://www.prefect.io/docs/v3/how-to-guides/workflows/add-logging)

### 3. Xử lý xung đột và lỗi trước khi đặt lịch

- Giới hạn một lượt Prefect cho cùng kho. Dùng khóa theo kho cho cả đường chạy tay và theo lịch trước bước dựng release, bên cạnh khóa lưu trữ sẵn có của bộ tải. Pilot xử lý một PDF đã xác minh mỗi lượt. Nếu sau này nhập nhiều PDF, mỗi release nối tiếp từ catalog vừa được chấp nhận để tránh tạo hai bản song song từ cùng một catalog nền. [Khóa của bộ tải](../../backend/scripts/download_financial_disclosures.py#L281) · [Cách đặt tên release](../../backend/app/contexts/financial/application/report_publication.py#L203)
- Thử lại có giới hạn với lỗi nguồn tạm thời. Giữ SHA và `preparation_receipt.json` để tiếp tục từ kết quả OCR hợp lệ nếu bước dựng chỉ mục lỗi. Với OCR bị timeout sau khi gửi, xác định trạng thái tác vụ hoặc receipt trước khi quyết định gửi lại. Sai checksum, hồ sơ chờ xác minh hoặc sai cặp catalog và chỉ mục dừng ở bước hiện tại và ghi rõ nguyên nhân. [Biên nhận xử lý nguồn](../../backend/scripts/build_financial_catalog.py#L200) · [Thử lại theo điều kiện trong Prefect](https://www.prefect.io/docs/v3/how-to-guides/workflows/retries)
- Chỉ cho web thử dùng phiên bản đã kiểm đúng catalog, manifest và chỉ mục. Khi bước xử lý lỗi, phiên bản đang phục vụ vẫn nằm ở cấu hình trước. Phương án quay lui đổi cùng lúc catalog và chỉ mục về cặp đã lưu. Nghiệm thu lại việc mở nguồn khi khởi động lại vì một phần trạng thái nguồn hiện ở bộ nhớ tiến trình. [Cấu hình cặp catalog và chỉ mục](../../scripts/financial-r2/launch.py#L55)

### 4. Nghiệm thu theo thứ tự

| Ca kiểm | Bằng chứng phải giữ |
| --- | --- |
| **Chạy mới từ giao diện Prefect** | Cùng mã lượt chạy có log thật theo bước, tải được PDF và trả `PUBLISHED`. Web thử trả **21/10/1999**, mở được trang **3** và PDF tải từ web có cùng SHA-256 với manifest CafeF. Đo tổng thời gian và thời gian OCR trên máy demo. |
| **Hồi quy ô PDF cũ** | Trên cùng web thử sau khi thêm PMS, SHS trả **17.333.232.799.014 đồng** tại **30/06/2025** và mở đúng ô trang **9**. Kiểm trace và trạng thái khởi tạo để xác nhận API thực sự nạp chỉ mục ô khớp checksum. Backend có thể chuyển qua worker khi chỉ mục lỗi, nên cần kiểm cả đường xử lý. [Khởi tạo chỉ mục trên API](../../backend/app/integrations/financial_reports.py#L446) |
| **Chạy lại cùng hồ sơ** | Giữ cùng kho và catalog nền của ca đầu. Lượt Prefect mới trả `REUSED`, cùng SHA-256 và `parser_calls_this_run = 0`. Web vẫn mở được cùng PDF. |
| **Lịch tự kích hoạt** | Đặt lịch tạm sắp tới theo `Asia/Ho_Chi_Minh`. Ghi thời gian dự kiến, thời gian thực chạy và mã lượt Prefect. Dùng log UI xác nhận lịch tự chuyển sang chạy. Tạm dừng lịch thử khi đã lưu kết quả. [Lập lịch theo múi giờ](https://www.prefect.io/docs/v3/how-to-guides/deployments/create-schedules) |
| **Lỗi nguồn, lỗi OCR hoặc hồ sơ chờ kiểm** | Mô phỏng lỗi có kiểm soát trên kho thử. Prefect hiện đúng bước và lý do, giữ PDF hoặc receipt đã có và để lượt sau tiếp tục đúng phần còn dở. Kiểm bước đọc dữ liệu cũ trên web trong thời gian đó. |
| **Sai checksum hoặc sai cặp catalog và chỉ mục** | Dùng bản sao lỗi để kiểm. Hệ thống báo đúng lỗi trước khi chuyển kho. Quay về cặp đã ghi nhận và hỏi lại ca SHS. |
| **Hai lượt trùng giờ và một lần bỏ lỡ lịch** | Chạy một lượt tay sát giờ lịch trên cùng kho và xác nhận tại mọi thời điểm chỉ một lượt được ghi release. Sau khi tiến trình tạm dừng, chạy lại và so khoảng quét với mốc thành công đã lưu để kiểm quét bù. |

**Chốt phạm vi demo khi chạy mới, chạy lại, tự kích hoạt và kiểm web đều đạt trên chính máy bảo vệ.** Ghi mã lượt chạy, SHA-256, thời gian và nguồn web vào một bảng kết quả. Lịch hằng ngày cho nhóm mã nhỏ và việc chuyển kho phục vụ chỉ mở sau khi qua các ca lỗi, trùng lượt, quét bù và quay lui.

### 5. Chạy flow đã tích hợp

Trong WSL, dùng môi trường riêng có `prefect==3.9.3`. Mở hai terminal và giữ tiến trình server cùng tiến trình phục vụ flow hoạt động trong lúc chạy. Cấu hình các biến đường dẫn theo máy trước khi chạy lệnh.

```bash
# Terminal 1
export PREFECT_HOME="$PREFECT_STATE_DIR"
export PREFECT_SERVER_UI_API_URL=http://127.0.0.1:14200/api
"$PREFECT_BIN/prefect" server start --host 127.0.0.1 --port 14200

# Terminal 2, tại thư mục backend của dự án
export PREFECT_API_URL=http://127.0.0.1:14200/api
export SENTENCE_TRANSFORMERS_HOME="$EMBEDDING_CACHE"
export TIKTOKEN_CACHE_DIR="$TOKENIZER_CACHE"
export OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 TOKENIZERS_PARALLELISM=false
"$PREFECT_BIN/python" -m scripts.prefect_financial_etl serve --config "$PMS_QA_CONFIG" --name pilot
```

Mở [dashboard Prefect](http://127.0.0.1:14200), vào **Deployments → pilot → Run**. Config flow trỏ tới danh mục SSI, catalog nền có thể nhập thêm báo cáo, SHA-256 PDF, đường dẫn môi trường OCR và lệnh kiểm web. Config kiểm web trỏ tới credential của backend chat, cache worker và cổng thử riêng. Giữ các tệp credential trong vị trí riêng của máy. Nếu dừng sau khi OCR thành công, có thể truyền đường dẫn `prepared_receipt` của đúng SHA để tiếp tục dựng catalog. Lệnh xuất bản báo số lần gọi OCR của chính lượt chạy.

Cấu hình đã dùng trên máy thử gồm [flow PMS](/D:/experiments/prefect-bctc-pilot-20261115/pms.json), [kiểm web PMS](/D:/experiments/prefect-bctc-pilot-20261115/pms-web.json), [flow TCB](/D:/experiments/prefect-bctc-pilot-20261115/tcb.json) và [kiểm web TCB](/D:/experiments/prefect-bctc-pilot-20261115/tcb-web.json). Trong WSL, các file nằm dưới `/mnt/d/experiments/prefect-bctc-pilot-20261115`. Các cấu hình thử nhận một SHA cụ thể để đối chiếu với PDF đã chọn trước.

Mỗi lượt lưu `collection.json`, `publication.json`, `release.json` và `web-evidence.json` trong thư mục lượt chạy của kho thử, theo những bước đã hoàn tất. Chỉ khi web đạt thì flow cập nhật `last-verified.json` của kho thử. Log Prefect giữ thứ tự và lỗi từng bước. [Flow Prefect](../../backend/scripts/prefect_financial_etl.py) · [Bộ kiểm web](../../backend/scripts/verify_financial_etl_web.py)

### 6. Kết quả chạy thật trên kho thử ngày 15/11/2026

| Ca | Kết quả đo được |
| --- | --- |
| **PMS từ kho trống tới web** | Lượt bấm từ giao diện Prefect tải hai PDF CafeF và chọn bản hợp nhất đúng SHA `9697674426d3…`. LandingAI xử lý 17 trang với một lượt gọi. Catalog trả `PUBLISHED`. Web mở được cùng PDF ở trang 3 và giữ đúng ô nguồn SHS. Cả bốn bước hoàn tất trên cùng lượt **15:44:39–15:48:31** giờ Việt Nam. [Lượt PMS hoàn tất](http://127.0.0.1:14200/v2/runs/flow-run/d7dc1431-7ac3-423b-b217-2423560a1ab9?tab=Logs) · [Biên nhận dựng kho](/D:/experiments/prefect-bctc-pilot-20261115/evidence/pms-clean/publication.json) · [Kết quả web](/D:/experiments/prefect-bctc-pilot-20261115/evidence/pms-clean/web-evidence.json) |
| **PMS chạy lại sau sửa** | Prefect trả `REUSED`, 0 lượt gọi OCR mới và dùng lại hai PDF. Web trả **21/10/1999** và mở PDF trang **3** với đúng SHA. Trên cùng kho thử, SHS trả **17.333.232.799.014 đồng** tại **30/06/2025** và mở đúng ô PDF trang **9**. Đã bấm mở hai trang trên Chrome. [Log chạy lại](/D:/experiments/prefect-bctc-pilot-20261115/pms-reuse-prefect-log.json) · [Kết quả web](/D:/experiments/prefect-bctc-pilot-20261115/evidence/pms-reuse/web-evidence.json) · [Kết quả Chrome](/D:/experiments/prefect-bctc-pilot-20261115/web-browser.json) |
| **Cố tình ghép sai chỉ mục** | Flow dừng tại bước kiểm SHA-256 của manifest. Hash của `last-verified.json` trước và sau lỗi bằng nhau. Web thử và web đang phục vụ vẫn trả đúng ca SHS. [Log từ chối](/D:/experiments/prefect-bctc-pilot-20261115/wrong-index-prefect-log.json) · [Đối chứng web đang phục vụ](/D:/experiments/prefect-bctc-pilot-20261115/old-web-after-fault.json) |
| **Lượt tự kích hoạt** | Lượt `auto_scheduled` được đặt giờ **15:37:59** giờ Việt Nam, bắt đầu lúc **15:38:02** và hoàn tất lúc **15:39:02**. Các bước dùng lại PMS, dựng chỉ mục và kiểm web đều đạt. Lịch thử một lần đã tắt sau khi ghi kết quả. [Lượt tự kích hoạt](/D:/experiments/prefect-bctc-pilot-20261115/pms-schedule-completed.json) |
| **Tra số từ TCB vừa thêm vào kho thử** | Lượt tải từ CafeF và dựng mới catalog TCB dùng biên nhận OCR đã xác minh của cùng PDF. Web trả **1.037.645.395 triệu đồng** tại **30/06/2025**, ô `table_cell-216` ở trang **6**. Các lượt đầu gặp lỗi phân tích câu hỏi của dịch vụ AI. Lượt kiểm cuối đạt cả TCB, PMS và SHS trên cùng catalog. Mỗi lỗi phân tích trước truy xuất được bộ kiểm lưu dấu vết khi thử lại. [Biên nhận dựng catalog TCB](/D:/experiments/prefect-bctc-pilot-20261115/evidence/tcb-numeric-first/publication.json) · [Kết quả kiểm cả ba báo cáo](/D:/experiments/prefect-bctc-pilot-20261115/evidence/tcb-final/web-evidence.json) |

**Quyết định sau lượt thử.** Giữ Prefect cho demo và thử nghiệm. Lịch đã kiểm dùng một PDF có SHA-256 đã biết. Lịch hằng ngày cho PMS, FPT và PTX cần cơ chế chọn báo cáo mới theo manifest, lưu mốc quét bù, đo độ phủ và kiểm chuyển kho phục vụ. Web thử tại [cổng 18770](http://127.0.0.1:18770/chat) đang dùng bộ có cả TCB, PMS và SHS.

Chrome đã mở được nguồn của cả ba câu trên catalog cuối. Bộ kiểm hồi quy Python đạt **168 ca**. [Kết quả Chrome](/D:/experiments/prefect-bctc-pilot-20261115/combined-web-browser.json)

Trong lần dựng đầu, web đã tìm đúng đoạn PMS ở trang 3 nhưng chỉ hiện ở phần tham khảo. Bản sửa cho phép tìm đoạn khi ngày cuối quý khớp phiên bản đã xác minh. Bộ kiểm trích dẫn chấp nhận khác biệt xuống dòng và lấy lại nguyên văn từ đoạn đã đăng ký. [Lượt phát hiện lỗi](/D:/experiments/prefect-bctc-pilot-20261115/evidence/pms-first/web-evidence.json)

## Theo dõi sau khi bật lịch

Mỗi lượt ghi thời gian bắt đầu/kết thúc, phạm vi mã và ngày quét, số trang, công bố mới, PDF tải được, PDF dùng lại, tài liệu chờ thử lại, lỗi theo bước và phiên bản đang phục vụ. Khi đến hạn dự kiến mà kho thiếu báo cáo, hiển thị **chưa thấy báo cáo ở các nguồn đã quét**. Khi nguồn lỗi, hiển thị **lượt quét chưa hoàn tất**. Các mốc công bố dùng để ưu tiên rà soát theo kỳ tài chính của từng doanh nghiệp. Lịch hằng ngày vẫn chạy sau các mốc để bắt công bố muộn và đính chính. [Điều 10 và 14, Văn bản hợp nhất 10/VBHN-BTC](https://congbao.chinhphu.vn/van-ban/van-ban-hop-nhat-so-10-vbhn-btc-469540.htm)

## Kết quả thử nguồn và công cụ ngày 14/11/2026

- **Windows Task Scheduler gọi được Python trong WSL.** Task một lần tự kích hoạt theo giờ đã đăng ký, trả mã `0` và được gỡ sau khi chạy. Python tự tìm công bố trên trang theo mã PMS, chọn tệp BCTC tiếng Việt trong bốn tệp, kiểm PDF 17 trang và dùng lại bản lưu cùng SHA-256. File tải từ CafeF khớp từng byte với PDF HNX đã tải trước qua HTTPS trên Windows. Ca này kiểm một mã và một kỳ với tiêu đề đã xác định. [Công bố theo mã PMS](https://cafef.vn/du-lieu/tin-doanh-nghiep/pms/event.chn) · [PDF trên HNX](https://owa.hnx.vn/ftp/cims/2026/10_W4/000000016965226_VI_BaoCaoTaiChinh_Q3_2026.pdf)
- **Danh sách tổng hợp CafeF có khoảng trống.** Đường gọi của bảng tổng hợp trả hai BCTC FPT quý III/2026 trong khoảng đã kiểm. Cùng cách gọi với PMS trả rỗng quanh 26/10. Quét khoảng rộng hơn và kiểm đủ 18 dòng PMS nhận được vẫn thiếu quý III/2026. Trang tin công bố riêng của PMS có cả bản hợp nhất và công ty mẹ ngày 26/10. Cần dùng thêm trang công bố theo mã hoặc nguồn doanh nghiệp/Sở và đối chiếu độ phủ trước khi ghi nhận đã quét đủ. [Bảng tổng hợp](https://cafef.vn/du-lieu/cong-bo-thong-tin.chn) · [Công bố theo mã PMS](https://cafef.vn/du-lieu/tin-doanh-nghiep/pms/event.chn)
- **Đường nhập PDF thô đã thử trên kho cô lập.** Bộ nhập HNX của Bản B nhận bản tải chính thức và dùng lại tệp khi nhập lần hai. Bản PMS là tài liệu scan. Khi đưa qua OCR và lập chỉ mục, ca đối chiếu là tổng cộng tài sản **392.150.803.807 đồng**, dòng **280**, trang PDF **6**, cột **30/09/2026** có tiêu đề ở trang PDF **5**. Khi gọi trực tiếp HNX từ WSL ở lượt thử này, xác minh chứng thư TLS thất bại. Nguồn HNX cần được kiểm trong môi trường chạy thật với xác minh TLS bật. [PDF đã đối chiếu](https://owa.hnx.vn/ftp/cims/2026/10_W4/000000016965226_VI_BaoCaoTaiChinh_Q3_2026.pdf)

## Kết quả bàn giao PDF PMS vào kho thử ngày 14/11/2026

- **Đã gọi lệnh nhập BCTC hiện có với hồ sơ PMS đã xác minh.** Lượt đầu trả `PUBLISHED` và dựng chỉ mục truy xuất từ 63 đoạn và 2.060 đơn vị nguồn sau một lần gọi LandingAI. Lượt chạy lại với cùng hồ sơ trả `REUSED`, trỏ về đúng catalog đã dựng và không cần gọi LandingAI lần nữa.
- **Câu thuyết minh PMS đạt qua API BCTC của kho thử.** Hệ thống trả đúng ngày cấp đăng ký doanh nghiệp lần đầu là 21/10/1999. API mở được vùng trích dẫn ở trang PDF 3 và trả tệp khớp SHA-256 với PDF đã tải.
- **Ca SHS đối chứng đạt qua API BCTC của kho thử.** Tổng tài sản tại 30/06/2025 là 17.333.232.799.014 đồng. API mở được vùng ô trên trang PDF 9 và trả tệp có SHA-256 khớp catalog.
- **Hai câu tra số PMS còn vướng ở bước xác minh nguồn.** API báo chưa xác minh được đơn vị cho tổng tài sản (mã 280) và tiền và các khoản tương đương tiền (mã 110). Bản trích xuất giữ số 392.150.803.807 ở dòng 280 trang 6. Tiêu đề ngày nằm ở trang 5, còn dòng 440 trang 7 lặp lại cùng số. Chỉ mục tra số chính xác của lượt dựng này chưa có ô PMS đạt điều kiện. Kết quả `INDEX_READY` xác nhận bước lập chỉ mục truy xuất, còn nghiệm thu câu tra số cần kiểm đúng đơn vị, kỳ, dòng và ô dẫn chứng.

**Việc tiếp theo** là chạy ca PMS thuyết minh theo kế hoạch tích hợp Prefect ở trên. Các ca FPT và PTX được dùng khi mở rộng phạm vi thu thập. Giữ PMS làm ca đối chứng về đơn vị và bảng qua nhiều trang trong luồng tra số.
