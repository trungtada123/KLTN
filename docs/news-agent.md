# News Agent: vận hành và thực nghiệm

News Agent xử lý tin tức trong `POST /api/v1/query`. Với cấu hình mặc định, Gemini Semantic xếp hạng các phiên bản hợp lệ trong kho. Nếu bằng chứng đã đủ, hệ thống dùng luôn kết quả này. Nếu thiếu bài, thiếu nguồn, thiếu số liệu hoặc tin chưa đủ mới, tác vụ được phép truy cập Internet thực hiện tối đa một vòng thu thập. Hệ thống chỉ dùng nội dung đã lưu và kiểm tra lại trên snapshot. Tiêu đề và đoạn giới thiệu của công cụ tìm kiếm chỉ giúp chọn URL để tải.

### Kiểm tra Live Discovery

- Chọn `NEWS_MODE=live` để tự động bổ sung nguồn. Chọn `NEWS_LIVE_DISCOVERY_ENABLED=false` trong môi trường API để chặn mọi lượt cập nhật từ Chat, kể cả khi chọn live. Thiết lập này độc lập với lịch RSS. Yêu cầu chỉ đọc kho, snapshot đã ghim và mốc kiến thức `as_of` luôn chặn tìm web. Ngày đăng của một bài cũ chỉ giới hạn bài được chọn.
- Overlay News dùng `news-settings.yml` với Bing News và DuckDuckGo. Đặt `ASTROFI_SEARXNG_CONFIG=settings.yml` để dùng lại cấu hình cũ khi dựng dịch vụ. RSS của nhà xuất bản hoạt động độc lập. Khi SearXNG lỗi hoặc thiếu ứng viên phù hợp, hệ thống có thể tìm thêm qua Bing News RSS trong cùng ngân sách thời gian. Không tự động thử lại một engine bị khóa.
- Xem `sections[]._news_discovery` khi bật trace. `reason` cho biết lý do chọn kho hoặc tìm thêm. `archive`, `search.requests`, `collector`, `counts`, `cited_versions` và `timings_ms` cho biết kết quả từng bước. Trạng thái thu thập có thể là `partial` trong khi câu hỏi cụ thể được trả lời đầy đủ bằng một bài đã xác minh.
- Các lượt hỏi giống nhau trong cùng tiến trình chia sẻ lượt tìm đang chạy. Biên nhận tìm kiếm thành công được tái sử dụng tối đa 60 giây trong cùng khoảng thời gian truy vấn. Hệ thống đọc lại kho và kiểm tra bằng chứng, không dùng lại câu trả lời. Yêu cầu cập nhật rõ ràng bỏ qua biên nhận cũ.


## Khởi động trên Windows

Từ thư mục dự án, dùng Python của backend; không dùng Python toàn máy đã cài thiếu dependency:

```powershell
Set-Location "T:\KLTN\KLTN"
uv sync --project backend --extra dev --extra news
# Chỉ khởi động PostgreSQL; giữ nguyên các volume đang có.
docker compose -f infra/compose/docker-compose.core.yml up -d postgres
# Tìm kiếm tự host là sidecar tùy chọn, bind localhost.
docker compose -f infra/compose/docker-compose.news.yml up -d
Set-Location backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Terminal khác có thể chạy worker RSS để tích lũy lịch sử (mỗi 30 phút, ngân sách tối đa 32 bài/lượt; độ phủ không bảo đảm đầy đủ):

```powershell
Set-Location "T:\KLTN\KLTN\backend"
.\.venv\Scripts\python.exe -m app.workers --news --interval-seconds 1800
# --once chạy một lượt. Worker dùng RSS, không dùng gateway hay API tìm kiếm.
```

Terminal frontend chạy `pnpm dev:web`; mở `http://localhost:5173/chat`. Trong “Thời điểm và nguồn tin”, mặc định tự chọn agent theo câu hỏi; có thể chọn rõ cập nhật news live, dữ liệu đã lưu, thời điểm hoặc mã snapshot. Chọn rõ news cũng hỗ trợ câu hỏi ngắn chỉ có tên doanh nghiệp/chủ đề. Khi có `context.as_of` hoặc snapshot cụ thể, backend luôn tắt discovery, kể cả request ghi `news_mode=live`.

API chạy trong Docker phải đặt `NEWS_SEARXNG_URL=http://host.docker.internal:8888` để gọi sidecar trên Windows. Không dùng `--remove-orphans` khi chạy riêng compose news vì PostgreSQL có thể thuộc cùng Compose project. Image API đã có RSS, Trafilatura và PyMuPDF; không cài mô hình embedding/reranking nặng vào image mặc định.

## Hợp đồng và thời gian

```json
{
  "question": "Tin tức FPT gần đây và sự kiện cũ nào còn ảnh hưởng?",
  "context": {"ticker": "FPT"},
  "options": {"include_trace": true, "top_k": 8, "news_mode": "live"}
}
```

Response giữ envelope cũ: `trace_id`, `status`, `answer`, `claims`, `warnings`, `dataset_snapshot_id`. News claim thêm `claim_type`, `statement`, `support_status`, `evidence`, metadata nguồn/sự kiện. Claim dạng `fact` là thông tin do nguồn đưa tin; `hypothesis` là dự báo trong nguồn hoặc diễn giải có điều kiện. Không đổi trạng thái thành confirmed chỉ vì nhiều tên miền nhắc cùng tin.

Mốc mặc định “gần đây” là 7 ngày. Khi thiếu tin và khoảng ngày chưa được chỉ định rõ, có thể mở rộng tới 30 ngày, kèm warning. Khoảng ngày người dùng chỉ định được giữ nguyên. Một bài cũ chỉ được dùng cho tác động tiếp diễn khi có khoảng hiệu lực được dẫn rõ hoặc quan hệ với cập nhật trạng thái gần thời điểm phân tích; trạng thái hủy/rút lại được xét theo as-of. Bài cũ đơn lẻ không chứng minh ảnh hưởng hiện tại. Link sự kiện dùng số/năm/cơ quan của chính sách hoặc tham chiếu cụ thể tới tài liệu gốc đã đọc; không gộp mọi bài cùng ticker/chủ đề. Trạng thái được xét theo trình tự công bố, nên backfill bài active cũ không mở lại sự kiện đã bị hủy mới hơn. “Chưa hủy”, “dự kiến hủy” và “đề nghị hủy” không là trạng thái terminal.

`published_at` không lấy từ thời gian crawl hay snippet search. Ngày không biết giữ null và không được dùng trong lane tin có thời hạn. Thời gian lưu UTC, giao diện hiển thị giờ Việt Nam. Khi publisher chỉ cung cấp ngày mà không có giờ, mốc lưu là đầu ngày Việt Nam; giờ 00:00 này không chứng minh giờ đăng thực tế. Các mốc publication/update/first-seen/ingestion/available đều bị kiểm tra trước as-of; ngày sự kiện hoặc hiệu lực trong tương lai được phép nếu thông báo đã có sẵn trước as-of.

Bài tải hôm nay nhưng công bố sáu tháng trước không đủ điều kiện cho snapshot sáu tháng trước. Snapshot chốt hash đoạn lưu, hash phiên bản nguồn, annotation hash, phiên bản sự kiện cùng thời điểm annotation được biết, nguồn và các mốc thời gian. Phiên bản annotation mới không ghi đè bản mà snapshot cũ đã chốt. Đổi nội dung hoặc metadata đã pin làm snapshot không hợp lệ; không âm thầm đọc bản mới thay bản cũ.

## Nguồn và lưu trữ

Danh mục nguồn nằm trong `backend/app/contexts/news/infrastructure/sources.py`: RSS VnExpress/CafeF/Vietstock, cơ quan quản lý/sở giao dịch, IR doanh nghiệp đã được duyệt. FPT Corporation và FPT Telecom là hai thực thể khác nhau; không dùng domain của công ty thành viên làm nguồn gốc của công ty mẹ.

RSS/search chỉ phát hiện URL. HTTPX phải đọc nội dung bài gốc, Trafilatura lấy phần chính, PDF nguồn chính thức đi qua giới hạn byte/page/character. Snippet thiếu toàn bài không trở thành claim. Backfill theo tham chiếu gốc tối đa hai URL/hai lớp trong ngân sách thu thập, đối chiếu tiêu đề và anchor cụ thể; link menu hoặc anchor chung không được theo. Fetch giới hạn scheme/domain/DNS/redirect/robots/timeout/size. Nội dung trang luôn là dữ liệu không đáng tin; không thực thi chỉ dẫn trong nguồn.

Báo chí mặc định lưu tối đa 2.000 ký tự được trích cùng link nguồn. `content_hash` là SHA-256 chính xác của phần được lưu; `source_content_hash` chốt toàn bộ nội dung đã đọc kèm tiêu đề, ngày đăng, ngày sửa và phiên bản quy tắc thu thập để nhận diện cả sửa metadata. Trang chủ đề, tag và kết quả tìm kiếm không đủ điều kiện làm bài báo. Nguồn chính thức chỉ giữ toàn văn khi policy của registry cho phép. UI cung cấp đoạn nguồn và URL. Không coi RSS miễn phí là quyền phân phối toàn văn; kiểm tra policy trước khi thêm nguồn hoặc mở rộng sử dụng.

DB giữ `news_sources → source_documents → news_documents`, phiên bản sự kiện và membership snapshot. Evidence dùng `source → exact span → occurrence trong trace → claim`; persistence kiểm tra đoạn và hash với source đã lưu. Claim/news/market giữ nguồn riêng khi trả lời đa nguồn. Mức kiểm chứng nằm trong từng occurrence; dùng lại cùng span không lấy nhầm trạng thái của trace trước. Khi pin snapshot news hoặc hỏi lịch sử, nhánh giá trả thiếu bằng chứng nếu chưa có snapshot thị trường cùng thời điểm, và không gọi SSI hiện tại để ghép vào. Trace có thể mở lại sau khi backend restart.

Trên máy hiện tại (03/10/2026), Vietstock RSS bị robots.txt chặn; warning được giữ và không vô hiệu hóa chính sách fetch. VnExpress/CafeF đã thu thập được bài thật.

RSS chỉ phủ vài ngày; lịch sử dài hơn phải thu thập dần hoặc backfill qua nguồn được duyệt. SearXNG phụ thuộc các engine upstream, nên kết quả có thể rỗng/giới hạn. Hệ thống báo thiếu độ phủ, không suy ra “không có tin”.

## Cấu hình

Các biến `NEWS_*` có trong `.env.example`. Mặc định `NEWS_RETRIEVAL=semantic` dùng Gemini xếp hạng các bài đã lưu. Truy vấn thường lọc theo nguồn, mã cổ phiếu và mốc thời gian trước khi xếp hạng, không loại bài theo từ khóa chủ đề. Lượt xếp hạng lấy tối đa 32 bài đủ điều kiện, ưu tiên bài mới khi vượt giới hạn và ghi rõ số ứng viên trong trace. Gateway chỉ trả ID đã có. Khi xếp hạng không khả dụng, hệ thống báo giới hạn và yêu cầu có bằng chứng trước khi trả lời. Có thể đặt `NEWS_RETRIEVAL=bm25` để chạy đối chứng cũ. `NEWS_SEARXNG_URL` có thể để trống nếu chỉ muốn RSS.

Adapter nâng cao hỗ trợ `dense`, `hybrid` (BM25 + dense qua RRF), `hybrid_reranker`; `NEWS_USE_QDRANT=true` dùng Qdrant của profile full. Qdrant query luôn hạn chế vào ID đã qua bộ lọc thời gian và truy vấn. Mô hình chỉ đọc cache local; không tự tải weights khi người dùng hỏi. Cài `uv sync --project backend --extra research --extra news --extra dev`, chuẩn bị model cache riêng và benchmark trước khi bật. CPU là mặc định; GPU 4 GB cần batch nhỏ và không giữ nhiều mô hình nặng đồng thời.

CrossEncoder local-cache và cấu hình được đối chiếu với [Sentence Transformers](https://sbert.net/docs/package_reference/cross_encoder/model.html). Cơ chế lọc ID của Qdrant dựa trên [tài liệu chính thức](https://qdrant.tech/documentation/search/filtering/). Relevance score không phải xác suất tin đúng.

## Kiểm tra bằng chứng cho câu hỏi định lượng

Khi câu hỏi yêu cầu nhiều dữ kiện, kiểm từng ý trong câu trả lời. Ví dụ, một bài có thể công bố số khách hàng và tỷ lệ tăng giá của năm nay nhưng chỉ nêu số khách hàng dự kiến cho năm sau. Trong trường hợp đó, trả số dự kiến và nêu rõ thiếu tỷ lệ riêng cho năm sau. Trạng thái `partial` phù hợp khi chỉ xác minh được một phần.

- Các yêu cầu chuyên biệt trong `coverage_requirements` được ưu tiên. Với câu định lượng được hỗ trợ, News nhận diện tối đa ba nhóm thông tin theo đơn vị, tách mệnh đề kế hoạch và kiểm mốc năm khi có.
- Sau xếp hạng bài, bước chọn đoạn xét tối đa ba bài đầu và gửi tối đa 32 đoạn, mỗi đoạn tối đa 1.200 ký tự. Gemini chọn ID. Khi chỉ có một ý và một đoạn ứng viên, máy chủ kiểm tra trực tiếp.
- Máy chủ đối chiếu đoạn nguyên văn, xét các đoạn còn lại cho ý thiếu và giữ chính sách Live hiện có. Nếu bước chọn đoạn gặp lỗi, máy chủ vẫn có thể xét bằng chứng trong bài đã chọn. Lỗi lập kế hoạch trước khi đến News có thể ngăn truy vấn.
- Với `include_trace`, kiểm `_news_ranking.quote_ranking_status`, `_news_answer_coverage` và `_news_discovery` khi có. Kiểm cả ngày đăng, URL và vị trí ký tự. Với câu tổng hợp theo tháng, đối chiếu khoảng thời gian trong `_news_query_context` theo giờ Việt Nam.

## Đánh giá có thể tái lập

`data/evaluation/news/cases.template.json` có 60 câu hỏi chờ gắn nhãn, gồm 15 core. Đây là template, không phải gold labels hay số đo thực nghiệm. Gắn mỗi câu với sự kiện/thời gian thật, corpus đã chốt, as-of, qrels grade 0–3, expected abstention, annotator và claim labels. Có 30 development và 30 holdout; cùng sự kiện/thời gian không được qua hai tập. Ít nhất 12/60 case cần hai người gắn nhãn độc lập. Chỉ chuyển sang locked khi đã kiểm duyệt và giải quyết bất đồng.

Xuất corpus từ snapshot, không gọi web:

```powershell
Set-Location "T:\KLTN\KLTN\backend"
.\.venv\Scripts\python.exe scripts/export_news_snapshot.py --snapshot news-<id> --out ../artifacts/news/corpus.json
.\.venv\Scripts\python.exe scripts/evaluate_news.py --corpus ../artifacts/news/corpus.json --cases ../data/evaluation/news/cases.locked.json --method bm25 --out ../artifacts/news/bm25.dev.json
# Đổi method: dense / hybrid / hybrid_reranker. Giữ nguyên corpus, labels, generator và budget.
# --no-background và --no-validator là ablation offline; API luôn bật validator.
# Holdout chỉ dùng báo cáo cuối.
.\.venv\Scripts\python.exe scripts/evaluate_news.py --baseline ../artifacts/news/bm25.dev.json --candidate ../artifacts/news/hybrid.dev.json --out ../artifacts/news/hybrid-gate.json
```

Runner kiểm tra corpus hash, nhãn đã khóa, nhóm không bị rò, số người gắn nhãn và cỡ split. Nó báo Recall@8, nDCG@8, P50/P95 warmed snapshot, cold start riêng, abstention, freshness, bằng chứng cũ và citation/temporal checks cơ học. Tính đúng sự thật, mức phù hợp ngữ nghĩa và unsupported claim theo chuẩn human evaluation vẫn cần nhãn người đánh giá; không giả các giá trị đó bằng 0.

Nhận định fact của baseline phải giữ nguyên câu trích đã lưu; paraphrase chưa có bộ kiểm chứng ngữ nghĩa sẽ bị từ chối, kể cả đủ ticker/con số nhưng đảo phủ định. API luôn bật validator.

Gate hybrid: Recall@8 tăng ít nhất 5 điểm phần trăm, nDCG không giảm, P95 warmed snapshot ≤15 giây. Gate reranker: nDCG tăng ≥0,02 với cùng giới hạn. Có lookahead, sai citation, lỗi validator, đổi corpus/cases/generator/validator/budget hoặc dùng holdout chọn cấu hình thì không được thông qua. Promotion còn yêu cầu review ngữ nghĩa đầy đủ; report chưa có human metrics giữ null và không được bật mặc định. File `--human-review review.json` gồm `run_hash` lấy từ đúng report, `reviewers`, `reviewed_claim_count`, `human_unsupported_claim_rate` và `human_semantic_citation_correctness` do người đánh giá đo. Runner chỉ chấp nhận binding và số claim trùng hoàn toàn; gate yêu cầu zero unsupported và mọi citation đúng ngữ nghĩa.

Validator có API thuần để kiểm tra candidate claim; các test bật/tắt admission trên candidate giả mạo phục vụ hồi quy, không thay thế ablation ngữ nghĩa trên corpus thật.

## Kho tin và bước tổng hợp cuối — bản sửa 03/10/2026

Trang `/news` hiển thị kho bài đã lưu, nguồn, ngày công bố, mã cổ phiếu và số phiên bản. Tìm kiếm tiêu đề/nguồn/mã chạy trên toàn bộ kho, không chỉ 50 bài đang hiển thị. API `GET /api/v1/query/news/library?limit=50&search=FPT` chỉ trả metadata và link; nội dung lưu trữ vẫn theo quyền sử dụng của từng nguồn.

Canonical source revisions, retained text, offsets/hashes và snapshot membership nằm trong PostgreSQL và artifact store hiện có. `data/raw/news/news-fetch-cache.sqlite3` là cache chia sẻ giữa API và worker, lưu metadata RSS đã parse, ETag/Last-Modified, lần kiểm tra và hash phiên bản; không lưu thêm body bài báo. Trong 5 phút, bài đã lưu và feed đã parse được tái sử dụng. Sau đó, provider kiểm tra có điều kiện; HTTP 304 không chạy extractor lại. HTTP 200 thay đổi tạo phiên bản mới, giữ thời điểm first-seen và không sửa snapshot cũ. Bài đã biết còn mới không chiếm ngân sách tải bài mới. Cache không thay thế quality gate hay ranh giới thời gian.

Retrieval mặc định chọn tối đa 8 bài, ưu tiên phủ các sự kiện và nhóm nguồn trước khi lấy bài thứ hai về cùng sự kiện. Mỗi bài cung cấp tối đa 3 đoạn nguồn nguyên văn, độc lập kiểm tra offset/hash/thời gian. Top-k là số bài, không phải giới hạn số nhận định. Không ép đủ 8 bài khi không có đủ bằng chứng liên quan. Với câu hỏi doanh nghiệp + vĩ mô, bối cảnh quốc tế cần liên hệ cụ thể với Việt Nam; claim bối cảnh không tự gắn ticker doanh nghiệp.

Route News và News + Market luôn qua `synthesize_news_result` trước khi lưu trace. Bước cuối nhóm các bằng chứng, đưa ngày/nguồn vào kết quả, phân biệt đăng ký với thực hiện, kế hoạch với kết quả, trình bày giới hạn độ phủ và các cơ chế có điều kiện. Canonical claim/evidence vẫn giữ nguyên để đối chiếu; giao diện thu gọn đoạn nguồn gốc và hiển thị chế độ tổng hợp riêng.

Nếu Gateway đã được cấu hình (`LLM_ENABLED=true` và khóa Gemini local), agent cuối có thể chọn nhận định nổi bật và nhóm/sắp xếp statement của nhiều nhánh. Cho tới khi có semantic entailment được benchmark, editor giữ nguyên câu chữ sự kiện; không chấp nhận paraphrase chỉ vì trùng vài từ hoặc con số. Validator yêu cầu ID tồn tại, phủ mọi tài liệu/sự kiện đã chọn, giữ nhận định bắt buộc về mâu thuẫn/hủy/đính chính/giả thuyết/thị trường, không đổi số/ngày/phủ định, không thêm URL hoặc nhận định nối mới. Không yêu cầu lặp lại mọi claim phụ trong câu trả lời cuối; canonical claim/evidence vẫn được lưu nguyên vẹn. Đầu ra lỗi hoặc không đủ căn cứ quay về tổng hợp theo quy tắc. Kết quả editor hợp lệ được cache trên đĩa theo câu hỏi, phiên bản prompt/model, bằng chứng/hash/ngày và bối cảnh; đổi nội dung hay trạng thái xác minh làm đổi cache key. Không dùng cache này để bỏ qua kiểm tra thời gian hoặc truy hồi tin mới.

Máy hiện tại chưa có khóa Gemini và LLM đang tắt. Vì vậy câu trả lời live dùng bước tổng hợp theo quy tắc; chưa thể coi đây là phân tích ngữ nghĩa bằng LLM. Không yêu cầu API trả phí để chạy News baseline.

Nghiệm thu bản sửa: 274 unit test backend, 10 test frontend liên quan và frontend production build đã qua. Kho có 53 bài/55 phiên bản tại lúc kiểm tra. Query tổng quan live trả 8 bài, 24 đoạn bằng chứng từ CafeF/VnExpress trong khoảng 5,14 giây; FPT riêng trả 2 bài/6 đoạn sau mở rộng cửa sổ mặc định lên 30 ngày. Query FPT + giá SSI live trả 3 bài và 1 nhận định thị trường, lưu được một trace cuối (`tr_dd87ad28cd6d`) và mở lại giống response. Tất cả đoạn nguồn của hai query News đã đối chiếu với text/offset/hash trong PostgreSQL. Đây là kiểm tra chức năng từng lượt, không phải benchmark Recall/nDCG hay P95. Vietstock RSS vẫn chưa đọc được, nên độ phủ live chưa đầy đủ.

Kiểm tra live còn phát hiện rule cũ hiểu nhầm `phát huy` thành `hủy`, hoặc hủy cổ phiếu lẻ thành hủy cả đợt phát hành. Rule sửa chỉ nhận trạng thái terminal có chủ thể sự kiện rõ ràng, không từ điều kiện/làm tròn/boilerplate. `backend/scripts/repair_news_event_status.py --apply` bổ sung annotation hiện tại với knowledge-time lúc sửa; giữ nguyên nội dung nguồn, annotation/snapshot và trace lịch sử. Không viết lại quá khứ để che lỗi. Bộ tách đoạn cũng giữ nguyên dấu phân cách thập phân/hàng nghìn thay vì biến `6.000` thành `6`.

## Giới hạn đánh giá

Bản đầu ưu tiên câu trả lời trích xuất có kiểm chứng cơ học. Entity/event/status có các rule bảo thủ; chưa chứng minh hiệu quả của semantic extraction hay mô hình dense trên benchmark tiếng Việt. Trường hợp mơ hồ không được tự nâng thành confirmed; cần nguồn hoặc annotation rõ hơn. Không cam kết loại hết fake news, không suy ra tỷ lệ biến động giá và không dùng news cho backtest giao dịch trong bản này.

Các nguyên tắc nghiên cứu được học từ [TradingAgents temporal guard](https://github.com/TauricResearch/TradingAgents/blob/8b22d43d01d9ddda5d686d093d5385884622f3de/tradingagents/dataflows/date_window.py), [ai-hedge-fund](https://github.com/virattt/ai-hedge-fund), [Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) và [FinRobot](https://github.com/AI4Finance-Foundation/FinRobot). Kiểm chứng từng nhận định/citation tham khảo [FActScore](https://aclanthology.org/2023.emnlp-main.741/) và [ALCE](https://aclanthology.org/2023.emnlp-main.398/); các phương pháp đó không bảo đảm mọi tin đều đúng.


## Xác nhận trên máy hiện tại — 03/10/2026

- Backend: 216 tests passed; frontend: 5 tests passed; production build và kiểm tra mã News Agent thành công.
- PostgreSQL ở head `0011_news_occurrence_context`; Alembic không phát hiện schema drift. Chuỗi migration từ DB mới và replay snapshot tạo trước migration đã được kiểm tra.
- Luồng HTTP live → snapshot → trace trả 8 nhận định có bài thật, URL bài báo, đoạn/offset/hash đối chiếu đúng với PostgreSQL. Trang hồ sơ cổ phiếu và trang chủ đề bị loại; historical mixed query không gọi giá hiện tại.
- Trace thực tế: `tr_888d44c3f4b0`, mở `/evidence/tr_888d44c3f4b0`; snapshot `news-c151e5be2005f7dff76a5e7a650269f2c53ca67af05a641c8351533c7bc563da`.
- Kiểm tra lại qua domain công khai ngày 03/10/2026: truy vấn tin FPT trả `success` với 2 claim; trace `tr_0829434930e1`, snapshot `news-8a004c57a1b8208dad195481ad6db8e42a92cf1de881eb66bf0c0fee4055c327`. Citation CafeF có ngày đăng 18/09/2026, ngày thu thập 03/10/2026, URL bài gốc, source hash và span ký tự `0–253`; đọc lại trace cho đúng cùng đoạn trích.
- Lượt public này vẫn báo Vietstock RSS discovery thất bại, loại bài không xác minh được ngày đăng và mở rộng cửa sổ lên 30 ngày; kết quả live có độ phủ nguồn giới hạn, không phải khẳng định toàn bộ tin đã được thu thập.
- Worker RSS đã hoàn tất lượt đầu, lưu thêm 11 phiên bản bài và chốt snapshot. Backend, frontend, PostgreSQL, SearXNG và worker đang chạy ngoài sandbox.
- Đây là xác nhận chức năng, không phải kết quả benchmark retrieval. 60 case vẫn cần human labels; BGE-M3/reranker chưa được đo trên corpus tiếng Việt và chưa bật mặc định.

Xem [Đồng bộ kho News](news-storage.md) để bật riêng SeaweedFS và chỉ mục nền BGE-M3 trên Qdrant.
