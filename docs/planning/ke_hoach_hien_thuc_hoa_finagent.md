
# FinAgent - Dàn ý chi tiết hiện thực hóa khóa luận

> **Mục đích:** tài liệu này là xương sống để phân tích, thiết kế, xây dựng, đánh giá và bàn giao hệ thống.
>
> **Cách kế thừa:** DataPlatforms cũ chỉ được dùng để khảo sát yêu cầu, kế thừa ý tưởng/chức năng và làm baseline tham chiếu. Hệ thống mới được thiết kế và triển khai **greenfield**, không sao chép kiến trúc, mã nguồn hay các ràng buộc lộn xộn của hệ thống cũ.
>
> **Ràng buộc:** 2 thành viên, khoảng 10 tuần (hơn 2 tháng). Làm chắc lõi trước, chỉ mở rộng sau khi các cổng nghiệm thu đạt.

---

## 0. Tóm tắt định vị

**Tên đề tài đề xuất**

> FinAgent: Thiết kế và đánh giá hệ thống Multi-Agent có bằng chứng cho phân tích dữ liệu thị trường, tin tức và báo cáo tài chính chứng khoán Việt Nam, kết hợp phân tích danh mục và backtesting point-in-time.

**Sản phẩm cuối**

Một website cho phép người dùng:

- hỏi dữ liệu thị trường, tin tức và báo cáo tài chính bằng tiếng Việt;
- đặt câu hỏi cần nhiều nguồn;
- xem claim, nguồn, thời điểm dữ liệu và trace;
- nhập danh mục mẫu bằng CSV/JSON;
- xem giá trị, PnL, tỷ trọng và mức tập trung;
- chạy backtest và so sánh benchmark;
- xem kết quả đánh giá baseline/phương pháp đề xuất.

Một Telegram bot là kênh phụ, gọi chung backend, trả lời ngắn và dẫn liên kết về website.

### 0.1. Kết luận rà soát bản kế hoạch trước

Bản trước có hướng nghiên cứu đúng, nhưng chưa đủ chặt ở bốn điểm: (a) liệt kê quá nhiều hạ tầng bắt buộc cho hai người trong 10 tuần; (b) evidence còn được mô tả theo trace nên dễ nhân bản nguồn; (c) fact BCTC còn thiên về JSONB nên khó kiểm tra kỳ/đơn vị bằng SQL; (d) portfolio ledger chưa đủ cho tiền mặt, cổ tức và corporate action. Bản này sửa theo nguyên tắc:

- một backend modular monolith, một worker Valkey + `arq` trong MVP;
- source document/span là dữ liệu chuẩn, occurrence chỉ là kết quả retrieval theo trace;
- financial cells là fact có kiểu dữ liệu, kỳ, đơn vị và `available_at`;
- portfolio transaction có thể là giao dịch chứng khoán hoặc dòng tiền;
- baseline tái lập B1/B2 là chính, DataPlatforms cũ chỉ reference-only;
- 120 case chất lượng cao trước, 240 case chỉ mở rộng khi annotation không ảnh hưởng lõi;
- mọi công nghệ mới phải có ADR, benchmark hoặc fallback, không thêm chỉ để tăng số lượng thư viện.

---

## 1. Ranh giới kế thừa và phạm vi mới

### 1.1. Chức năng kế thừa bắt buộc

Danh sách dưới đây là capability cần truy vết từ DataPlatforms cũ, nhưng sẽ được thiết kế lại thành các module sạch hơn. Mỗi capability phải được gắn tier P0a/P0b/P1/P2 trong `legacy_regression_matrix.csv`; chỉ capability thuộc tier đã cam kết mới là release blocker, phần còn lại giữ traceability và được ghi rõ future work.

1. Hỏi đáp dữ liệu thị trường có cấu trúc: giá, khối lượng, lợi suất, biến động, MA20/50/200, RSI14, MACD, market cap, foreign buy/sell và dữ liệu intraday/EOD.
2. Market Agent truy vấn dữ liệu bằng SQL chỉ đọc, có kiểm tra câu lệnh và fallback khi LLM/provider lỗi.
3. News Agent truy hồi trên corpus đã ingest/snapshot, chuẩn hóa câu hỏi/ticker, lọc theo thời gian và độ mới, ưu tiên nguồn, canonical URL, loại trùng, cache và tóm tắt. Live discovery/crawl là mode P2 tách biệt, không trộn với evaluation/backtest tái lập.
4. Financial Reports Agent lấy BCTC PDF, parse văn bản/bảng, lưu artifact, chunk, embedding, metadata filter, retrieval, rerank, exact-metric rescue, ghép ngữ cảnh bảng và citation.
5. Câu hỏi đa nguồn được phân loại, định tuyến đến các agent phù hợp, gộp context rồi tổng hợp.
6. Workflow có status, trace, lỗi, giới hạn, fallback và khả năng nói không đủ dữ liệu.
7. Có ingestion cho giá, tin và BCTC; có PostgreSQL, vector store, object storage, queue/scheduler và monitoring.
8. Có giao diện web gửi câu hỏi và xem kết quả theo từng nhánh.
9. Có Telegram làm kênh hỏi đáp phụ.
10. Có evaluation định lượng và backtest dữ liệu lịch sử để chứng minh hiệu quả.

### 1.2. Những gì không được đưa vào lõi MVP

- Đặt lệnh hoặc tự động giao dịch.
- Khuyến nghị mua/bán tuyệt đối.
- Dự báo giá bằng LLM.
- Nhận credential SSI trong Telegram.
- Kết nối tài khoản SSI thật nếu chưa có quyền API và quy trình bảo mật rõ.
- Memory hội thoại dài hạn, cảnh báo chủ động, tái cân bằng tối ưu và Kubernetes quy mô lớn.

Các mục này là hướng mở rộng P2. Không để chúng làm trễ câu hỏi nghiên cứu chính.

### 1.3. Ma trận ưu tiên và điều kiện nghiệm thu

| Mức | Phải có trong khóa luận | Điều kiện mở mức tiếp theo |
|---|---|---|
| P0a/foundation | market + portfolio trên fixture; API/web vertical slice; PIT fixture, BKT-0/BKT-1 specification + accounting smoke; regression và trace | Gate B đạt |
| P0b/core | financial/news query trên corpus nhỏ đã kiểm duyệt; evidence contract, temporal filter tối thiểu; BKT-2; API/web chat; ablation router/evidence trên 75 case frozen | Gate C, D đạt |
| P1/research | financial hybrid/rerank; validator/abstention đầy đủ; mở rộng evaluation 120 case; BKT-3 nếu PIT đạt; Telegram `/ask`/`/price` | P0b ổn định, dữ liệu có available_at chứng minh được |
| P2/extension | BKT-4 news, Airflow/RabbitMQ, SSI read-only, memory, alert, rebalancing, SSE, MLflow/DVC | chỉ làm sau Gate E hoặc ghi future work |

Nếu P1 không đạt, báo cáo P0 và nêu rõ kết quả âm/giới hạn; không đổi đề tài thành demo tính năng.

### 1.4. Câu hỏi nghiên cứu

1. Multi-Agent định tuyến theo loại nguồn có tăng độ đúng và độ bao phủ so với một pipeline RAG đơn hay không?
2. Table-aware chunking, hybrid retrieval, reranking và metadata filter cải thiện Financial RAG ở mức nào?
3. Structured evidence, claim validator và abstention có giảm unsupported claim/citation sai không?
4. Với feature thị trường point-in-time và chi phí giao dịch, chiến lược BKT-2 có hiệu quả/rủi ro lịch sử thế nào so với benchmark? Đây là validation độc lập của engine/technical strategy, **không** là bằng chứng rằng hệ Multi-Agent tốt hơn. BKT-3/BKT-4 dùng BCTC/tin là câu hỏi phụ, chỉ kích hoạt khi `available_at` có chứng cứ.
5. Phương pháp đề xuất có chấp nhận được về độ trễ và chi phí trong website nhỏ không?

### 1.5. Giả thuyết

- H1: hybrid retrieval + reranker có Recall@k/MRR cao hơn dense-only.
- H2: evidence validator giảm unsupported claim rate và tăng citation correctness.
- H3: router chuyên biệt giảm lỗi ticker, kỳ và đơn vị so với single-agent.
- H4: BKT-2 market-only có excess return tốt hơn hoặc rủi ro thấp hơn ít nhất một baseline sau khi trừ chi phí; đây là kết quả lịch sử có điều kiện của strategy, không đo H1-H3. BKT-3/BKT-4 không được dùng để kết luận nếu nguồn chưa đạt PIT gate. Không mặc định chiến lược luôn thắng.

---

## 2. Mục tiêu và tiêu chí thành công

### 2.1. Mục tiêu sản phẩm

Người dùng có thể:

- xem dữ liệu thị trường và chỉ báo;
- xem tin liên quan cùng thời điểm xuất bản và URL;
- hỏi số liệu/nội dung BCTC theo mã, kỳ, đơn vị, trang/bảng;
- hỏi tổng hợp market + news + financial;
- nhập portfolio mẫu và xem market value, PnL, weight, concentration;
- chạy backtest tái lập được;
- mở trace để biết agent, dataset, model và evidence đã dùng.

### 2.2. Đóng góp học thuật

1. Kiến trúc Multi-Agent theo chuyên môn dữ liệu với evidence contract thống nhất.
2. Financial RAG nhận biết bảng, dòng, kỳ và đơn vị, kèm thí nghiệm ablation.
3. Bộ benchmark tiếng Việt cho market/news/financial/multi-source.
4. Evaluation harness đo retrieval, fact, citation, abstention, latency và cost.
5. Backtesting engine point-in-time có phí, slippage và kiểm soát look-ahead.

### 2.3. Definition of Done

MVP chỉ được công nhận khi:

- P0a dùng fixture tái lập; P0b dùng corpus nhỏ đã kiểm duyệt, tối thiểu một nguồn hợp lệ cho mỗi agent. Corpus live rộng hơn là P1/P2;
- các câu hỏi chức năng cũ được chuyển thành regression set;
- mọi fact có as_of, nguồn, dataset snapshot và trace;
- P0b Financial RAG kiểm tra đúng kỳ, đơn vị, bảng; temporal/evidence contract tối thiểu trả `insufficient_evidence` khi không đủ bằng chứng. Validator/abstention đầy đủ là P1;
- portfolio calculation có oracle test độc lập với LLM;
- backtest chạy từ snapshot và xuất equity/trades/metrics;
- P0b có BKT-0/BKT-1/BKT-2 cùng cost model và ablation E-router/E-evidence trên 75 case frozen; Financial hybrid/rerank và mở rộng benchmark 120 case là P1;
- website là bắt buộc P0; Telegram dùng chung API là P1 và chỉ có `/ask`/`/price`;
- Docker Compose, migration, test, tài liệu và demo chạy lại được trên một profile `core`; profile `full` (Airflow/RabbitMQ/GPU) là tùy chọn.

---

## 3. Nghiên cứu trước khi viết code

### 3.1. Cách tổ chức nghiên cứu

Mỗi chủ đề có một research card trong docs/research/:

- câu hỏi cần trả lời;
- tài liệu đã đọc và độ tin cậy;
- các phương án;
- tiêu chí chọn;
- thí nghiệm nhỏ;
- quyết định cuối;
- giới hạn và việc cần kiểm chứng tiếp.

Không ghi “dùng công nghệ X vì mới” nếu chưa có tiêu chí đo.

### 3.2. Nhánh nghiên cứu và đầu ra

| Nhánh | Phải nghiên cứu | Đầu ra |
|---|---|---|
| RAG | dense/sparse/hybrid retrieval, reranker, query rewrite, grounding | sơ đồ retrieval + protocol |
| Financial table QA | layout parsing, table-to-text, FinQA/TAT-QA | quy tắc giữ dòng-cột-kỳ-đơn vị |
| Multi-Agent | router/supervisor, tool calling, structured output, retry | rule chọn một/nhiều agent |
| Structured market query | `MarketQuery` Pydantic (ticker/metric/window/as_of), allow-list, injection/timeout | repository tạo SQLAlchemy Core cố định + test cases; NL2SQL tự do là P1 experiment |
| News | entity linking, freshness, canonical URL, dedup, sentiment | relevance/freshness rubric |
| Portfolio | average cost, realized/unrealized PnL, weight, HHI | công thức + oracle test |
| Backtest | point-in-time, event time, walk-forward, cost, bias | backtest protocol |
| Evaluation | retrieval, citation correctness, faithfulness, abstention | annotation guide + scorecard |
| Hệ thống | FastAPI, PostgreSQL, Qdrant, MinIO, queue, telemetry | ADR và deployment design |
| Bảo mật | secrets, SSRF, Telegram webhook, rate limit, PII | threat model + security checklist |

### 3.3. Tài liệu tham khảo tối thiểu

- Lewis et al., *Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks*.
- FinQA, TAT-QA và nghiên cứu table question answering.
- Tài liệu chính thức PostgreSQL, Qdrant, FastAPI, Pydantic, Docker Compose, Prometheus và OpenTelemetry.
- Tài liệu chính thức của nguồn dữ liệu/SSI về trường dữ liệu, thời gian công bố và giới hạn sử dụng.
- Tài liệu học thuật về look-ahead, survivorship, walk-forward và risk-adjusted performance.

Blog hoặc nội dung sinh bởi LLM không được là nguồn duy nhất cho quyết định học thuật.

### 3.4. Technology stack được chốt sau rà soát

Các phiên bản dưới đây được đối chiếu từ PyPI, npm, GitHub Releases và tài liệu chính thức vào **2026-08-17**. Đây là mốc nghiên cứu, không phải lời hứa giữ nguyên số phiên bản đến ngày bảo vệ. Khi bắt đầu code phải tạo lockfile (`uv.lock`, `pnpm-lock.yaml`, Docker image digest) và chỉ nâng phiên bản qua một pull request có chạy regression/performance test.

Valkey được ưu tiên cho cache/queue vì giao thức tương thích Redis và giấy phép BSD-3-Clause phù hợp hơn với một repository khóa luận muốn công khai. Core phải dùng client `redis[hiredis] < 6` vì `arq 0.28` khóa ràng buộc này; Redis 8.x chỉ là lựa chọn tương lai sau khi thay/kiểm chứng worker tương thích, không được trộn trong lockfile MVP.

| Lớp | Lựa chọn MVP | Lý do kỹ thuật | Không đưa vào lõi |
|---|---|---|---|
| Runtime | Python 3.12.x; Node.js 24 LTS; `uv` 0.12.x; `pnpm` 11.x | wheel ổn định cho ML/PDF, dễ tái lập, build frontend nhanh | chạy Python nightly hoặc Node current trong production |
| API | FastAPI 0.141.x, Pydantic 2.13.x, Uvicorn 0.52.x | type-safe contract, async I/O, OpenAPI tự sinh | GraphQL và WebSocket cho MVP |
| DB access | PostgreSQL 18.x; SQLAlchemy 2.0.x; psycopg 3.3.x; Alembic 1.19.x | relational constraints, async repository, migration rõ | dùng ORM model trực tiếp trong domain |
| Search/vector | Qdrant 1.19.x cho dense retrieval + payload filter; PostgreSQL `tsvector` + `pg_trgm` + `unaccent` cho lexical search trong MVP | phù hợp exact financial metric/Vietnamese normalization, dễ audit, ít dependency | Qdrant sparse/pgvector/Elasticsearch chỉ thêm nếu benchmark chứng minh lợi ích |
| Artifact | MinIO/S3 API, PDF/HTML/JSON/CSV bất biến bằng SHA-256 | tách blob lớn khỏi DB, reproducible snapshot | lưu toàn bộ PDF/HTML trong PostgreSQL |
| Cache/job | Valkey 9.1.x (Redis protocol) + Python `redis[hiredis]` 5.3.x + `arq` 0.28.x; APScheduler 3.11.x cho lịch nhỏ | `arq 0.28` yêu cầu `redis < 6`; một dịch vụ cho cache, rate limit, lock và worker; async native | chạy đồng thời Valkey/Redis + RabbitMQ + Airflow trong MVP |
| Data/ETL | Polars 1.43.x; NumPy tương thích Python 3.12; DuckDB 1.5.x chỉ cho phân tích offline | nhanh, ít RAM, thuận tiện xử lý snapshot/Parquet | không dùng đồng thời Pandas + Polars + DuckDB trong request path |
| PDF/table | PyMuPDF 1.28.x + fixture-table parser là baseline P0; Docling `2.120.2` chỉ trong image ingestion/ML sau parser spike | baseline nhẹ, page/text fallback chắc; Docling chỉ thêm khi benchmark layout/table tốt hơn rõ | cài Torch/Docling trong API image hoặc phụ thuộc bắt buộc vào API parser trả phí |
| Embedding/rerank | `sentence-transformers` 5.7.x; `BAAI/bge-m3` làm dense baseline; thử `bge-reranker-v2-m3` sau benchmark | đa ngôn ngữ, phù hợp BCTC; embedding batch qua worker, không chạy nặng trong API | fine-tune model trong thời gian khóa luận |
| LLM gateway | port nội bộ + provider adapters; LiteLLM 1.97.x chỉ là adapter tùy chọn khi có từ 2 provider | model/prompt/fallback/token/cost được khóa tại một chỗ | agent gọi SDK LLM trực tiếp hoặc bắt buộc phụ thuộc LiteLLM |
| SQL safety | `MarketQuery` typed + SQLAlchemy Core fixed queries; `sqlglot` 30.17.x chỉ cho experiment NL2SQL P1 | core ngăn semantic/SQL injection bằng schema enum và parameter binding | cho LLM toàn quyền thực thi SQL |
| Web | React 19.2.x, Vite 8.2.x, TypeScript 7.x, React Router 8.3.x, TanStack Query 5.101.x, Zod 4.4.x | UI typed, cache server-state, routing rõ; Router 8.3.x phù hợp React 19.2.7+ | tự viết state/cache và fetch ở từng component |
| Chart/test web | Apache ECharts 6.1.x, Playwright 1.62.x, Vitest 4.1.x | chart tài chính phong phú, E2E và unit test cùng hệ | nhúng notebook/iframe để tính số liệu |
| Telegram | aiogram 3.30.x, webhook production/long polling local | async, typed handler, dễ test adapter | viết bot bằng SDK cũ hoặc đặt nghiệp vụ trong handler |
| External data | `httpx` 0.28.x, `ddgs` 9.15.x, parser HTML allow-list qua provider port; Crawl4AI `0.9.2` chỉ là P2/spike cô lập | P0 ít dependency, dễ audit ToS/timeout; headless crawler chỉ khi nguồn thật sự cần | crawler không kiểm soát, không allow-list domain, hoặc kéo Playwright/Patchright/LiteLLM fork vào core |
| Quality/observability | Ruff 0.16.x, Pyright 1.1.x, pytest 9.1.x, Pandera 0.32.x, OpenTelemetry 1.44.x, Prometheus client 0.26.x | lint/type/data/trace có thể đo và chạy CI | Great Expectations/MLflow nếu chưa có artifact cần chúng |

**Cách dùng các công nghệ có tính điểm cộng:** công nghệ chỉ được đưa vào phần bảo vệ khi có một ADR, một benchmark hoặc một artifact chứng minh giá trị. Không biến danh sách thư viện thành mục tiêu của đề tài.

### 3.5. Công nghệ tùy chọn và điều kiện kích hoạt

| Công nghệ | Khi nào dùng | Điều kiện không đạt |
|---|---|---|
| LangGraph 1.2.x | thí nghiệm so sánh orchestration hoặc cần graph checkpoint | core vẫn chạy bằng typed state machine/`asyncio.TaskGroup` |
| Airflow 3.3.x | chỉ khi ingestion có từ 3 DAG phụ thuộc và cần UI lịch sử | dùng APScheduler + worker script |
| RabbitMQ 4.x | chỉ khi queue cần routing/retry độc lập hoặc phải tương thích nguồn cũ | giữ Valkey + arq, không thêm broker thứ hai |
| Docling 2.120.2 | parser spike trên 10 PDF cho thấy tăng độ đúng table/page/unit so với PyMuPDF baseline mà vẫn nằm trong ngân sách RAM/thời gian | giữ PyMuPDF + fixture-table parser; không ảnh hưởng financial P0b |
| Crawl4AI 0.9.2 | một domain allow-list không thể crawl bằng `httpx` parser và ADR xác nhận dependency isolation/ToS | giữ `httpx` + parser HTML; không cài vào core image |
| vectorbt 1.1.x | đối chiếu market-only với simulator tự viết | simulator của nhóm là nguồn kết quả chính |
| MLflow/DVC | khi số experiment vượt khả năng lưu manifest Git + object store | giữ YAML/config/raw artifacts có hash |

### 3.6. Tiêu chí benchmark công nghệ

Trước khi khóa stack, chạy cùng một fixture và ghi vào `reports/technology_benchmark.md`:

- API market-only P50/P95 và RSS memory;
- financial retrieval P95, Recall@5 và thời gian index;
- PDF parse: tỷ lệ bảng đúng page/row/unit trên tối thiểu 10 báo cáo;
- backtest 5 năm: runtime, peak memory, số giao dịch tái lập;
- ingestion retry/idempotency và thời gian phục hồi;
- chi phí LLM/request, cache hit và tỷ lệ fallback;
- thời gian build/deploy máy sạch.

Ngưỡng tối thiểu đề xuất: không có temporal leak; test deterministic 100% trên fixture; P95 query trong ngưỡng NFR; retry không tạo bản ghi trùng; thay implementation không làm giảm Recall@5 quá 2 điểm phần trăm. Nếu hai stack cùng đạt, chọn stack ít service và ít code vận hành hơn.

### 3.7. Quy tắc khóa phiên bản và nâng cấp

- Commit `pyproject.toml`, `uv.lock`, `package.json`, `pnpm-lock.yaml`, Dockerfile và image digest.
- Không dùng `latest` trong Docker Compose; dùng tag cụ thể và cập nhật theo tháng hoặc khi có security fix.
- Mỗi lần nâng dependency phải chạy: unit/contract/integration, parser fixture, retrieval Recall@5, backtest checksum và Playwright smoke test.
- Tách dependency theo nhóm `runtime`, `ingestion`, `ml`, `dev`; không cài GPU/ML nặng vào API image nếu API không dùng trực tiếp.
- Trước khi khóa stack phải chạy clean `uv lock` và test worker với Valkey; riêng `arq 0.28.x` chỉ đi cùng `redis[hiredis] >=4.2,<6`, không nâng độc lập client Redis lên 8.x.
- Model/embedding phải lock Hugging Face revision/hash, tokenizer, pooling, normalization và dimension trong manifest. Chỉ bật reranker khi tăng Recall@5 trên corpus frozen, không vượt budget P95/RAM đã đăng ký.
- Có lockfile và cache model offline cho demo; nếu model/provider không sẵn sàng, fixture/rule fallback phải vẫn chạy.

### 3.8. Nguồn kiểm chứng công nghệ

Các link này là nguồn kỹ thuật để nhóm đọc và trích dẫn trong ADR/báo cáo, không phải quảng cáo thư viện:

| Chủ đề | Nguồn chính thức |
|---|---|
| FastAPI/Pydantic | https://fastapi.tiangolo.com/ ; https://docs.pydantic.dev/latest/ |
| PostgreSQL/SQLAlchemy/Alembic | https://www.postgresql.org/docs/current/ ; https://docs.sqlalchemy.org/en/20/ ; https://alembic.sqlalchemy.org/ |
| Qdrant | https://qdrant.tech/documentation/ |
| Docker Compose | https://docs.docker.com/compose/ |
| uv/Polars/DuckDB | https://docs.astral.sh/uv/ ; https://docs.pola.rs/ ; https://duckdb.org/docs/current/ |
| Docling/PyMuPDF | https://docling-project.github.io/docling/ ; https://pymupdf.readthedocs.io/ |
| React/Vite/TanStack Query | https://react.dev/learn ; https://vite.dev/guide/ ; https://tanstack.com/query/latest/docs/framework/react/overview |
| aiogram | https://docs.aiogram.dev/en/latest/ |
| Valkey/Redis/arq | https://valkey.io/ ; https://redis.readthedocs.io/ ; https://arq-docs.helpmanual.io/ |
| OpenTelemetry/Prometheus | https://opentelemetry.io/docs/languages/python/ ; https://prometheus.github.io/client_python/ |
| RAG/table QA | https://arxiv.org/abs/2005.11401 ; https://github.com/czyssrs/FinQA |

Với package phát hành nhanh, báo cáo phải ghi ngày kiểm tra và lockfile version; không trích “latest” như một kết quả khoa học.

---

## 4. Kiến trúc hệ thống

### 4.1. Quyết định kiến trúc

Chọn **modular monolith + một worker bất đồng bộ dùng Valkey/Redis**:

- đủ sạch để nghiên cứu;
- triển khai được trên một máy;
- dễ debug và test;
- các bounded context có thể tách service sau này;
- Valkey/Redis + arq xử lý cache, rate limit, lock và backtest/evaluation jobs trong MVP;
- không chạy đồng thời Valkey/Redis, RabbitMQ và Airflow ngay từ đầu.

### 4.2. Sơ đồ kiến trúc tổng thể

Các tác vụ LLM (NL2SQL, rewrite, tóm tắt, synthesis) chỉ đi qua `LLM Gateway`/port để khóa model/prompt, retry, fallback và ghi token/cost; agent không gọi SDK provider trực tiếp. Backtest/evaluation chạy worker qua Valkey/Redis + arq, API trả 202 và website poll trạng thái (SSE chỉ thêm sau khi polling ổn định). Airflow/RabbitMQ là adapter P2, không phải dependency bắt buộc của MVP.

~~~mermaid
flowchart TB
    U["Web User"] --> WEB["React Web App"]
    TG["Telegram User"] --> BOT["Telegram Adapter"]
    WEB --> API["FastAPI API v1"]
    BOT --> API

    API --> AUTH["Session + Rate Limit"]
    API --> ORCH["Query Orchestrator"]
    ORCH --> CLASS["Classifier + Entity Resolver"]
    ORCH --> ROUTER["Router + Execution Plan"]
    ORCH --> LLMGW["LLM Gateway / Provider Ports"]
    ROUTER --> MARKET["Market Agent"]
    ROUTER --> NEWS["News Agent"]
    ROUTER --> FIN["Financial Reports Agent"]
    ROUTER --> PORT["Portfolio Engine"]

    MARKET --> PG[("PostgreSQL")]
    NEWS --> PG
    NEWS --> OBJ[("MinIO / S3")]
    FIN --> PG
    FIN --> QD[("Qdrant")]
    FIN --> OBJ
    PORT --> PG

    MARKET --> VERIFY["Evidence + Claim Validator"]
    NEWS --> VERIFY
    FIN --> VERIFY
    PORT --> VERIFY
    VERIFY --> SYN["Answer Composer + Insufficient-evidence response"]
    SYN --> TRACE["Trace + Audit"]
    TRACE --> API

    SCH["APScheduler / cron"] --> ING["Ingestion Workers"]
    ING --> PG
    ING --> OBJ
    ING --> QD
    REDIS[("Valkey/Redis cache + arq queue")] --> JOBW["Backtest + Evaluation Workers"]
    JOBW --> BT
    JOBW --> EVAL

    SNAP["Dataset Snapshot Registry"] --> BT["Backtest Engine"]
    BT --> PG
    BT --> ART["Backtest Artifacts"]
    EVAL["Evaluation Harness"] --> PG
    EVAL --> EXP["Experiment Artifacts"]

    OBS["Prometheus + Grafana + Logs"] -.-> API
    OBS -.-> ING
    OBS -.-> BT
    OBS -.-> JOBW
~~~

### 4.3. Luồng dữ liệu

~~~mermaid
flowchart LR
    SRC["SSI / News / Vietstock"] --> FETCH["Fetch + Retry + Checksum"]
    FETCH --> RAW["Immutable Raw Artifact"]
    RAW --> PARSE["Parse + Normalize"]
    PARSE --> VALID["Schema + Time + Unit Validation"]
    VALID --> SQL["PostgreSQL Canonical Data"]
    VALID --> CHUNK["Table-aware Chunks"]
    CHUNK --> EMB["Dense Embedding + Lexical Index"]
    EMB --> QDR["Qdrant Payload Index"]
    SQL --> MAN["Snapshot Manifest"]
    QDR --> MAN
    MAN --> QUERY["Query-time"]
    MAN --> BACK["Backtest-time"]
    MAN --> EVAL["Evaluation-time"]
~~~

### 4.4. Bounded contexts

| Context | Trách nhiệm | Không làm |
|---|---|---|
| Identity | user, session, Telegram mapping, role | không lưu secret provider |
| Query | normalize, classify, route, parallel execution, merge, synthesis | không truy cập bảng DB trực tiếp |
| Market Agent | market repository, feature calculation, SQL guard | không crawl news/BCTC |
| News Agent | snapshot retrieval, URL, dedup, cache, summary | không tự suy luận lợi nhuận; live crawl là P2 |
| Financial Agent | report ingest, table chunk, retrieval, rerank, citation | không lấy giá realtime |
| Evidence | Claim/Evidence, validation, support status, abstention | không quyết định portfolio |
| Portfolio | import, ledger, PnL, weight, HHI, snapshot | không gọi LLM để tính số |
| Dataset | immutable snapshot, manifest, available_at, version | không sửa snapshot đã publish |
| Backtesting | signal interface, simulator, cost, metrics, artifacts | không lấy dữ liệu tương lai |
| Evaluation | benchmark, scorer, baseline, ablation, report | không dùng backtest thay QA eval |
| Ingestion | connector, normalize, retry, idempotency, status | không chứa UI logic |
| LLM Gateway | provider adapter, model/prompt registry, budget, retry, cache, token/cost | không chứa domain answer hoặc portfolio calculation |
| Telegram | parse command, gọi API, format, rate limit | không chứa business logic |

Quy tắc phụ thuộc:

~~~text
API -> application -> domain <- infrastructure
domain không import FastAPI, ORM, Qdrant hoặc provider
shared kernel chỉ gồm Ticker, DateRange, Money, PageRef và lỗi chung
~~~

### 4.5. Query sequence

~~~mermaid
sequenceDiagram
    actor User
    participant UI as Web / Telegram
    participant API as FastAPI
    participant O as Orchestrator
    participant A as Agents
    participant DB as PostgreSQL / Qdrant / MinIO
    participant V as Evidence Contract / Validator
    participant L as LLM Gateway

    User->>UI: Question + as_of + context
    UI->>API: POST /api/v1/query
    API->>O: QueryCommand
    O->>O: normalize, resolve ticker/period, classify
    O->>A: Execution plan
    A->>DB: Point-in-time read
    A->>L: Rewrite/summarize only when necessary
    DB-->>A: Facts + source references
    A-->>O: AgentResult + Evidence
    O->>V: Claims + Evidence
    V-->>O: supported/partial/unsupported/abstained
    O->>L: Compose with validated context
    L-->>O: Answer draft
    O->>O: Final contract + trace
    O-->>API: QueryResponse
    API-->>UI: Answer + claims + sources + trace
~~~

### 4.6. LLM Gateway contract

Mọi lần gọi LLM đi qua một port duy nhất:

~~~text
LLMRequest(task_type, model_policy, prompt_version, input, budget, trace_id)
  -> cache lookup
  -> provider adapter + timeout/retry/fallback
  -> structured output validation
  -> LLMCall metadata (provider/model/tokens/cost/latency/status)
~~~

Gateway không quyết định số liệu nghiệp vụ. `task_type` tối thiểu: `classify`, `rewrite`, `summarize`, `synthesize`; `nl2sql` chỉ là P1 experiment. Mỗi task có model policy, token budget, timeout và fallback được version hóa. Evaluation phải khóa provider/model/revision/prompt/temperature và tắt fallback; nếu có fallback bắt buộc, ghi riêng case đó thay vì trộn vào metric.

### 4.7. Ingestion sequence

~~~mermaid
flowchart LR
    SOURCE["External source"] --> RAW["Raw artifact + checksum"]
    RAW --> PARSE["Parser"]
    PARSE --> NORMAL["Normalize ticker/period/unit/time"]
    NORMAL --> QUALITY["Data quality gate"]
    QUALITY --> REL["Relational tables"]
    QUALITY --> VECTOR["Chunks + embeddings"]
    VECTOR --> QDR["Qdrant"]
    REL --> MAN["Manifest"]
    QDR --> MAN
    MAN --> SNAP["Immutable dataset snapshot"]
~~~

---

## 5. Use case và yêu cầu

### 5.1. Sơ đồ use case

~~~mermaid
flowchart LR
    USER["Investor / User"]
    RESEARCHER["Researcher"]
    ADMIN["Admin / Operator"]
    TELEGRAM["Telegram"]
    SCHEDULER["Scheduler"]
    PROVIDER["Data providers"]

    UC01(("UC-01 Ask market question"))
    UC02(("UC-02 Ask news question"))
    UC03(("UC-03 Ask financial report question"))
    UC04(("UC-04 Ask multi-source question"))
    UC05(("UC-05 Import and analyze portfolio"))
    UC06(("UC-06 Run point-in-time backtest"))
    UC07(("UC-07 Inspect claims and evidence"))
    UC08(("UC-08 Compare methods"))
    UC09(("UC-09 Manage and freeze evaluation dataset"))
    UC10(("UC-10 Run or monitor ingestion/system"))
    UC11(("UC-11 Send Telegram command"))
    UC12(("UC-12 Re-run or reproduce run"))
    UC13(("UC-13 Export artifacts/report"))

    USER --> UC01
    USER --> UC02
    USER --> UC03
    USER --> UC04
    USER --> UC05
    USER --> UC06
    USER --> UC07
    RESEARCHER --> UC08
    RESEARCHER --> UC09
    ADMIN --> UC10
    RESEARCHER --> UC12
    RESEARCHER --> UC13
    TELEGRAM --> UC11
    UC11 -. same API .-> UC01
    UC11 -. same API .-> UC02
    UC11 -. same API .-> UC03
    SCHEDULER --> UC10
    PROVIDER --> UC10
~~~

### 5.2. Use case acceptance matrix

Thêm UC-12 `Re-run/reproduce evaluation/backtest` và UC-13 `Export artifacts/report`; đây là chức năng bắt buộc để chứng minh tính tái lập, không chỉ là tiện ích UI.

| ID | Use case | Điều kiện đạt | Minh chứng |
|---|---|---|---|
| UC-01 | Market QA | đúng ticker, kỳ, range; SQL chỉ đọc; có as_of | 20 regression cases + trace SQL |
| UC-02 | News QA | đúng entity, đủ mới, không trùng, URL hợp lệ | 20 cases + annotation |
| UC-03 | Financial QA | đúng report/period/unit/table/row; citation mở được | 35 cases + page/table labels |
| UC-04 | Multi-source | router chọn đúng agent; merger không lẫn kỳ; claim có evidence | workflow test + trace |
| UC-05 | Portfolio | total value/PnL/weight khớp oracle | golden CSV + property tests |
| UC-06 | Backtest | snapshot immutable; next-bar; cost/slippage/tax; benchmark; universe frozen | manifest + result JSON |
| UC-07 | Evidence | support status đúng; thiếu bằng chứng thì abstain | validator test + error report |
| UC-08 | Compare methods | cùng dataset, seed, hardware; raw output lưu | experiment registry + comparison report |
| UC-09 | Manage/freeze evaluation dataset | version, gold labels, manifest và publication state được review/freeze | annotation log + immutable manifest |
| UC-10 | Run/monitor ingestion/system | operator được quyền trigger ingest; health, freshness, queue, error và worker status có thể xem | ops smoke + metric snapshot |
| UC-11 | Telegram | `/ask` và `/price`; link website; rate limit | bot log + contract test |
| UC-12 | Reproduce run | cùng manifest/config/commit tạo ra checksum tương thích hoặc ghi rõ khác môi trường | reproduce log + diff report |
| UC-13 | Export artifact | tải raw result, metrics, chart data và assumptions | checksum + export test |

### 5.3. Yêu cầu phi chức năng

- **Tái lập:** run phải truy ra code commit, dataset snapshot, model/prompt, embedding và config.
- **Temporal correctness:** không dùng fact có `available_at` sau `as_of`/`decision_time`; quyết định và khớp lệnh phải dùng cut-off phiên giao dịch đã khóa.
- **An toàn:** SQL allow-list/read-only, secrets ngoài git, SSRF protection, webhook secret, rate limit.
- **Dữ liệu và pháp lý:** ghi license/ToS/source attribution, retention và quyền xóa dữ liệu người dùng; không coi output là tư vấn đầu tư.
- **Quan sát:** request, agent, retrieval, LLM, queue và backtest đều có latency/status/error.
- **Độ trễ mục tiêu tham khảo trên fixture/core profile:** market-only P95 dưới 5 giây; portfolio dưới 2 giây; financial/news cache hit dưới 10 giây; multi-source dưới 30 giây. Với provider thật/cold model, báo cáo thêm P95 riêng và không dùng ngưỡng fixture để che khuất cold start.

Website là delivery channel xuyên suốt của UC-01 đến UC-10 và UC-12/13, không phải một use case nghiệp vụ độc lập. Website phải có loading, empty và error state; Playwright smoke test và screenshot là minh chứng giao diện.

---

## 6. Database design

### 6.1. Nguyên tắc

1. PostgreSQL là system of record; Qdrant chỉ lưu vector và payload; MinIO/S3 lưu PDF, HTML, JSON, CSV.
2. Dữ liệu gốc, dữ liệu dẫn xuất, snapshot và kết quả thí nghiệm tách riêng.
3. Transaction ledger là nguồn của holdings; snapshot là bản đóng băng audit.
4. Tất cả timestamp dùng UTC; ngày giao dịch giữ timezone thị trường trong metadata.
5. UUID cho khóa kỹ thuật, natural key có unique constraint.
6. JSONB chỉ dùng cho config/extra; trường cần lọc hoặc join phải là cột thật.
7. Snapshot, strategy, evaluation dataset và raw artifact đã publish là immutable.

### 6.2. ERD

~~~mermaid
erDiagram
    USERS ||--o{ SESSIONS : has
    USERS ||--o{ PORTFOLIOS : owns
    USERS ||--o{ QUERY_TRACES : starts
    USERS ||--o{ TELEGRAM_ACCOUNTS : maps

    INSTRUMENTS ||--o{ PRICE_BARS : has
    MARKET_DATA_REVISIONS ||--o{ PRICE_BARS : supplies
    MARKET_FEATURE_BUILDS ||--o{ MARKET_FEATURES : produces
    INSTRUMENTS ||--o{ MARKET_FEATURES : has
    INSTRUMENTS ||--o{ NEWS_INSTRUMENTS : mentioned
    NEWS_ARTICLES ||--o{ NEWS_INSTRUMENTS : contains
    SOURCE_DOCUMENTS ||--o| NEWS_ARTICLES : may_be

    INSTRUMENTS ||--o{ FINANCIAL_REPORTS : files
    FINANCIAL_REPORTS ||--o{ FINANCIAL_REPORT_PARSES : has
    FINANCIAL_REPORT_PARSES ||--o{ FINANCIAL_TABLES : contains
    FINANCIAL_TABLES ||--o{ FINANCIAL_ROWS : contains
    FINANCIAL_TABLES ||--o{ FINANCIAL_COLUMNS : contains
    FINANCIAL_ROWS ||--o{ FINANCIAL_CELLS : has
    FINANCIAL_COLUMNS ||--o{ FINANCIAL_CELLS : has
    FINANCIAL_REPORT_PARSES ||--o{ FINANCIAL_CHUNKS : chunks
    SOURCE_DOCUMENTS ||--o| FINANCIAL_REPORTS : may_be
    SOURCE_DOCUMENTS ||--o{ EVIDENCE_SPANS : contains
    QUERY_TRACES ||--o{ EVIDENCE_OCCURRENCES : retrieves
    EVIDENCE_SPANS ||--o{ EVIDENCE_OCCURRENCES : observed

    PORTFOLIOS ||--o{ PORTFOLIO_TRANSACTIONS : has
    PORTFOLIOS ||--o{ PORTFOLIO_SNAPSHOTS : produces
    PORTFOLIO_SNAPSHOTS ||--o{ HOLDING_SNAPSHOTS : contains
    INSTRUMENTS ||--o{ HOLDING_SNAPSHOTS : represents

    DATASET_SNAPSHOTS ||--o{ QUERY_TRACES : pins
    DATASET_SNAPSHOTS ||--o{ SNAPSHOT_FINANCIAL_PARSES : pins
    FINANCIAL_REPORT_PARSES ||--o{ SNAPSHOT_FINANCIAL_PARSES : included
    DATASET_SNAPSHOTS ||--o{ SNAPSHOT_MARKET_REVISIONS : pins
    MARKET_DATA_REVISIONS ||--o{ SNAPSHOT_MARKET_REVISIONS : included
    DATASET_SNAPSHOTS ||--o{ SNAPSHOT_FEATURE_BUILDS : pins
    MARKET_FEATURE_BUILDS ||--o{ SNAPSHOT_FEATURE_BUILDS : included
    DATASET_SNAPSHOTS ||--o{ BACKTEST_RUNS : input
    STRATEGIES ||--o{ BACKTEST_RUNS : uses
    BACKTEST_RUNS ||--o{ EQUITY_POINTS : yields
    BACKTEST_RUNS ||--o{ BACKTEST_UNIVERSE : freezes
    BACKTEST_RUNS ||--o{ BACKTEST_ORDERS : yields
    BACKTEST_UNIVERSE ||--o{ BACKTEST_ORDERS : permits
    BACKTEST_RUNS ||--o{ BACKTEST_METRICS : measures

    QUERY_TRACES ||--o{ AGENT_RUNS : contains
    QUERY_TRACES ||--o{ CLAIMS : produces
    QUERY_TRACES ||--o{ EVIDENCE_OCCURRENCES : retrieves
    EVIDENCE_SPANS ||--o{ EVIDENCE_OCCURRENCES : observed
    CLAIMS ||--o{ CLAIM_EVIDENCE : supported_by
    EVIDENCE_OCCURRENCES ||--o{ CLAIM_EVIDENCE : cited_by

    EVALUATION_DATASETS ||--o{ EVALUATION_QUESTIONS : contains
    EVALUATION_QUESTIONS ||--o{ EVALUATION_GOLD_CLAIMS : has
    EVALUATION_QUESTIONS ||--o{ EVALUATION_GOLD_EVIDENCE : has
    EVALUATION_DATASETS ||--o{ EVALUATION_RUNS : used
    EVALUATION_RUNS ||--o{ EVALUATION_RUN_QUESTIONS : freezes
    EVALUATION_QUESTIONS ||--o{ EVALUATION_RUN_QUESTIONS : included
    EVALUATION_RUN_QUESTIONS ||--o{ EVALUATION_RESULTS : yields
~~~

### 6.3. Bảng canonical

#### Identity và hội thoại

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| users | id, email, display_name, role, status, created_at | email unique; MVP cho phép anonymous |
| sessions | id, user_id, expires_at, created_at | index user/expiry |
| portfolios | id, user_id, name, provider_account_no, base_currency, created_at | unique user/name; account provider lưu một lần ở portfolio, không lặp trên từng snapshot/holding |
| conversations | id, user_id, channel, created_at | channel: web/telegram |
| messages | id, conversation_id, role, content, trace_id, created_at | index conversation/time |
| telegram_accounts | id, user_id, chat_id, username, verified_at | chat_id unique; không lưu bot token |

#### Market

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| instruments | id, ticker, exchange, company_name, sector, currency, active | unique exchange/ticker |
| market_data_revisions | id, provider, source_hash, retrieved_at, availability_policy, status, content_hash | append-only; unique provider/source hash; published revision cannot update |
| price_bars | market_data_revision_id, instrument_id, timeframe, ts, OHLCV, value, timezone, adjustment_type, available_at | unique revision/instrument/timeframe/ts; OHLC checks |
| market_feature_builds | id, feature_set_version, input_revision_set_hash, config_hash, code_commit, status, published_at | append-only; unique feature version/input hash/config hash |
| market_features | feature_build_id, instrument_id, timeframe, ts, MA/RSI/MACD/cap/foreign, available_at | unique build/instrument/timeframe/ts; FK build pin giá revision |

Không tính MA/RSI nhiều lần ở nhiều agent. Feature canonical có version và available_at.

#### News

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| news_sources | id, domain, priority, is_allowed | domain unique |
| news_articles | id, source_document_id, source_id, title, summary, status | `source_document_id` unique, FK chỉ chấp nhận source_type `news`; index source/status |
| news_instruments | article_id, instrument_id, mention_score, mention_type | primary key article/instrument |

`source_documents` là nguồn duy nhất cho URL chuẩn, hash, artifact URI, thời gian công bố/sẵn sàng và license. `news_articles` chỉ giữ metadata nghiệp vụ; một article là đúng một subtype của một source document. Nội dung dài ở object storage, database chỉ giữ metadata, hash và URI.

#### Financial reports

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| financial_reports | id, instrument_id, source_document_id, report_type, fiscal_year, fiscal_quarter, period_end, unit, status | `source_document_id` unique, FK chỉ chấp nhận source_type `financial_report`; unique instrument/period/type/document |
| financial_report_parses | id, report_id, parser_name, parser_version, parser_config_hash, status, content_hash, created_at, published_at | append-only; unique report/parser/config/content hash; parse lỗi vẫn audit được |
| financial_tables | id, parse_id, table_key, title, page, unit | unique parse/table key |
| financial_rows | id, table_id, row_key, label, display_order | unique table/row key |
| financial_columns | id, table_id, column_key, period_start, period_end, fiscal_year, fiscal_quarter, unit | unique table/column key; period/unit ở header, không lặp theo cell |
| financial_cells | id, table_id, row_id, column_id, value_numeric, raw_value, available_at | unique row/column; FK `(table_id,row_id)` và `(table_id,column_id)` bảo đảm cùng table/parse; numeric/unit checks |
| financial_chunks | id, parse_id, table_id, row_id, chunk_type, page, text, content_hash, qdrant_point_id, embedding_version | index parse/page/table/row; không ghi đè chunk của parse cũ |

Qdrant payload tối thiểu: chunk_id, report_id, parse_id, instrument_id, period, published_at, available_at, table_id, row_id, page, unit, chunk_type, source_hash, embedding_version. PostgreSQL vẫn là nơi kiểm tra quan hệ. Qdrant collection name và embedding dimension phải nằm trong manifest; không sửa vector collection rồi vẫn dùng snapshot cũ.

#### Snapshot, trace, evidence

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| dataset_snapshots | id, name, as_of, published_at_max, timezone, availability_policy, manifest_uri, manifest_hash, schema_version, code_commit, status, published_at, created_at | manifest hash unique; `draft/published/superseded`; published row immutable |
| snapshot_sources | snapshot_id, source_type, source_key, max_available_at, source_hash, license_ref, selection_predicate, artifact_or_parquet_hash | primary key snapshot/source/key; manifest tái dựng được row set, không chỉ giữ max timestamp |
| snapshot_financial_parses | snapshot_id, parse_id | primary key snapshot/parse; pin parse BCTC bất biến |
| snapshot_market_revisions | snapshot_id, market_data_revision_id | primary key snapshot/revision; pin bản giá/adjustment |
| snapshot_feature_builds | snapshot_id, feature_build_id | primary key snapshot/build; pin feature và input-revision hash |
| query_traces | id, user_id, dataset_snapshot_id, question, normalized_query, intent, as_of, model, prompt_version, status, latency_ms, cost, started_at, finished_at | FK snapshot `ON DELETE RESTRICT`; index status/time |
| agent_runs | id, trace_id, agent_type, status, request_json, response_json, latency_ms, error | index trace |
| claims | id, trace_id, ordinal, statement, claim_type, support_status, confidence, validator_version | unique trace/ordinal; support enum |
| source_documents | id, source_type, canonical_url, source_ref, source_hash, published_at, available_at, availability_rule_id, ingested_at, artifact_uri, content_hash, license_ref, status | unique source_type/source_hash; immutable identity; rule giải thích `available_at` |
| evidence_spans | id, source_document_id, page, table_id, row_id, char_start, char_end, quote, locator_hash | unique source_document/locator; immutable span |
| evidence_occurrences | id, trace_id, evidence_span_id, as_of, retrieval_rank, retrieval_score, selected_by | query-specific retrieval metadata |
| claim_evidence | trace_id, claim_id, evidence_occurrence_id, relation, support_score | primary key trace/claim/occurrence; composite FK `(trace_id,claim_id)` -> claims và `(trace_id,evidence_occurrence_id)` -> occurrences |

Không tự sinh page/table/row. Nếu không xác định được vị trí thì để null và giảm support status.

`source_documents` và `evidence_spans` là canonical. `evidence_occurrences` chỉ lưu việc một span được lấy trong một trace; như vậy cùng một đoạn nguồn không bị nhân bản theo mỗi câu hỏi. Nếu API cần response nhanh, có thể tạo view `evidences_for_trace` thay vì thêm bảng sự thật thứ hai.

#### Portfolio

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| portfolio_transactions | id, portfolio_id, sequence_no, correction_of_id nullable, instrument_id nullable, type, quantity nullable, unit_price nullable, cash_amount nullable, action_ratio nullable, fee, occurred_at, external_id | append-only; correction bằng entry mới; unique portfolio/sequence và external id; conditional checks theo type; index portfolio/time |
| portfolio_snapshots | id, portfolio_id, as_of, cash, market_value, total_value, realized_pnl, unrealized_pnl, calculation_version, dataset_snapshot_id, ledger_through_sequence, ledger_hash | FK snapshot; unique portfolio/as_of/version; pin chính xác trạng thái ledger |
| holding_snapshots | snapshot_id, instrument_id, quantity, avg_cost, market_price, market_value, pnl, weight | primary key snapshot/instrument |

Holdings hiện tại được dựng từ transaction ledger; không duy trì hai nguồn sự thật.

#### Backtest

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| market_rules | id, exchange, version, calendar_id, lot_size, tick_rule_json, price_limit_rule_json, suspension_policy, participation_limit, config_hash, status, published_at | unique exchange/version; published config immutable; market microstructure rules explicit |
| cost_models | id, name, version, fee_rule_json, tax_rule_json, slippage_rule_json, fill_price_rule, adjustment_policy, market_rules_id, config_hash, status, published_at | unique name/version; FK market rules; published config immutable; tax basis/side và execution rule explicit |
| strategies | id, slug, name, version, config_json, signal_code_hash, cost_model_id, status, published_at, config_hash, created_at | unique slug/version; FK cost model; published row immutable |
| backtest_runs | id, dataset_snapshot_id, strategy_id, start_at, end_at, benchmark_instrument_id, initial_cash, seed, status, code_digest, resolved_config_hash, universe_hash | start < end; benchmark/snapshot/strategy FK; run ghi resolved immutable policy |
| equity_points | run_id, ts, equity, cash, exposure, daily_return, drawdown | primary key run/time |
| backtest_orders | id, run_id, decision_time, execution_time, instrument_id, side, quantity, requested_price, reason | composite FK `(run_id,instrument_id)` -> universe; execution >= decision; eligibility/rule calendar được validator kiểm tra |
| backtest_universe | run_id, instrument_id, inclusion_reason, eligible_from, eligible_to | primary key run/instrument; frozen with run; audit survivorship |
| backtest_fills | id, order_id, fill_time, quantity, price, fee, tax, slippage | quantity > 0; tax tách riêng theo cost model; hỗ trợ partial fills |
| backtest_metrics | run_id, metric_name, value, unit, ci_low, ci_high | unique run/metric |

#### Evaluation

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| evaluation_datasets | id, name, version, manifest_uri, split_rule, annotation_hash, status, published_at, content_hash | unique name/version; published dataset immutable |
| evaluation_questions | id, dataset_id, question, intent, as_of, difficulty | unique dataset/id; immutable after freeze |
| evaluation_gold_claims | id, question_id, ordinal, statement, claim_type | unique question/ordinal; expose `(question_id,id)` for composite FK |
| evaluation_gold_evidence | id, question_id, source_document_id nullable, source_ref, page, table_id, row_id, locator_hash | unique question/source/locator; expose `(question_id,id)` for composite FK |
| evaluation_gold_links | question_id, gold_claim_id, gold_evidence_id, relation | primary key question/claim/evidence; composite FKs giữ claim/evidence cùng question |
| evaluation_runs | id, dataset_id, methods_json, seed, hardware, status, code_commit, config_hash | reproducible; dataset phải published |
| evaluation_run_questions | run_id, question_id | primary key run/question; tạo từ dataset đã freeze, không sửa khi run bắt đầu |
| evaluation_results | run_id, question_id, method, retrieval_metrics, fact_metrics, citation_metrics, latency_ms, cost, error_type | primary key run/question/method; FK -> evaluation_run_questions, không thể lẫn question ngoài dataset |

#### Ingestion

| Bảng | Cột chính | Ràng buộc/index |
|---|---|---|
| ingestion_runs | id, source, job_type, requested_at, started_at, finished_at, status, records_ok, records_failed, error_json | status queued/running/succeeded/failed |
| ingestion_events | id, run_id, entity_type, entity_id, event_type, payload_json, occurred_at | index run/time |
| data_quality_issues | id, ingestion_run_id, entity_type, entity_id, rule_code, severity, details_json, status, created_at, resolved_at | index run/severity/status |
| llm_calls | id, trace_id, agent_run_id nullable, provider, model, task_type, prompt_version, input_tokens, output_tokens, latency_ms, cost, retry_count, cache_hit, status, created_at | index trace/provider/task; no prompt secrets |

### 6.4. Migration và data quality

- Mọi FK phải có chính sách `ON DELETE` rõ (RESTRICT cho dữ liệu audit, CASCADE chỉ cho bảng phụ thuộc thuần túy). `source_documents`, `evidence_spans`, traces, claims và backtest artifacts không xóa vật lý trong MVP.
- Bản ghi `published` của snapshot, strategy, cost model, evaluation dataset, raw artifact và parse không được `UPDATE`/`DELETE`: database role chỉ insert và trigger chặn sửa. Sửa dữ liệu tạo ID/version mới, chuyển bản cũ sang `superseded`; manifest/hash giữ nguyên.
- Enforce subtype: `news_articles.source_document_id` và `financial_reports.source_document_id` là `UNIQUE`; trigger/constraint bảo đảm source type tương ứng. URL/hash/artifact/provenance chỉ nằm ở `source_documents`, không lặp trong subtype.
- `claim_evidence` bắt buộc mang `trace_id`; composite foreign key bắt claim và occurrence thuộc cùng trace. `evaluation_gold_links` bắt claim/evidence thuộc cùng question; `evaluation_results` chỉ tham chiếu `evaluation_run_questions` đã freeze.
- BCTC parse append-only: `financial_report_parses` là version độc lập của raw report; tables/rows/columns/cells/chunks tham chiếu `parse_id`. Snapshot pin `parse_id`, không pin một `parser_version` có thể bị ghi đè.
- Kiểm tra có điều kiện cho `portfolio_transactions`: BUY/SELL có instrument + quantity + unit_price; DEPOSIT/WITHDRAW/DIVIDEND/FEE có cash_amount và không có instrument; SPLIT có instrument + action_ratio; fee >= 0.
- Ledger danh mục append-only và có `sequence_no`; mọi điều chỉnh là transaction bù. Portfolio snapshot lưu `ledger_through_sequence` + `ledger_hash`, nên không bị thay đổi ngầm bởi giao dịch back-date.
- Dùng `available_at` thống nhất cho lọc theo thời gian; `published_at` chỉ là provenance. Mỗi source có availability rule đã version hóa và `ingested_at`; `available_at` phải tái suy ra được từ timestamp nguồn + delay đã khai báo/quan sát. Nếu không chứng minh được rule, fact không dùng trong backtest chính.
- `price_bars` phải có `timezone`, `adjustment_type`, revision ID và `available_at`; khóa tự nhiên không phụ thuộc riêng `source_hash` vì một nguồn có thể sửa dữ liệu. `market_features` chỉ hợp lệ khi `available_at >= max(available_at)` của tất cả input bar và thuộc `feature_build_id` đã pin input revisions.
- `dataset_snapshots` phải có `as_of`, `published_at_max`, `availability_policy`, timezone thị trường, manifest hash, danh sách universe, row-selection predicate/hash, revision ID giá, feature build, financial parse, vector collection/model/dimension.
- `backtest_orders` dùng composite FK `(run_id,instrument_id)` đến `backtest_universe`; validator từ chối decision/execution ngoài `[eligible_from, eligible_to]`, ngoài lịch giao dịch, hoặc vi phạm lot/participation limit.

- Dùng Alembic hoặc migration tool tương đương; không sửa schema trực tiếp.
- Mỗi migration có test trên database rỗng.
- Dùng foreign key, enum, check constraint và unique index cho lỗi DB bắt được.
- Dùng validator Python/Pandera hoặc Great Expectations cho ticker, period, unit, OHLC, published_at.
- Chỉ publish snapshot sau data quality gate.
- Snapshot manifest bao gồm source hash, row counts, missingness, parser/feature version, parse/revision/build IDs, selection predicate/artifact hash và code commit.
- Dùng decimal/numeric cho tiền, giá và quantity; không dùng binary float để lưu số tiền trong PostgreSQL.
- `financial_cells` không được có đồng thời hai giá trị numeric cho cùng row/column; period/unit nằm ở `financial_columns`, và composite FK buộc row/column thuộc một table/parse.
- `claims.ordinal` unique theo trace; `evidence_occurrences` unique theo `(trace_id, evidence_span_id, retrieval_rank)`.
- `llm_calls` chỉ lưu token/cost/metadata, không lưu secret hoặc prompt đầy đủ nếu không có policy retention.

---

## 7. API và hợp đồng dữ liệu

### 7.1. Versioning

API mới đặt dưới /api/v1. Có thể giữ alias /query và /ask chỉ để tương thích thử nghiệm, nhưng application layer chỉ dùng contract mới. Các job dài trả `202 Accepted` với `run_id`; client poll status trước, SSE là tối ưu hóa sau. Response lỗi thống nhất:

~~~json
{
  "error": {
    "code": "FINANCIAL_EVIDENCE_INSUFFICIENT",
    "message": "Không đủ bằng chứng cho kỳ được hỏi",
    "details": {}
  },
  "request_id": "req_..."
}
~~~

### 7.2. Endpoint

| Method | Endpoint | Mục đích |
|---|---|---|
| POST | /api/v1/query | hỏi đáp đa nguồn |
| GET | /api/v1/assets/{ticker}/overview | tổng quan mã |
| GET | /api/v1/assets/{ticker}/prices | giá và feature |
| GET | /api/v1/assets/{ticker}/news | tin đã chuẩn hóa |
| GET | /api/v1/assets/{ticker}/financials | chỉ tiêu/citation |
| POST | /api/v1/portfolios | tạo portfolio |
| POST | /api/v1/portfolios/{id}/imports | nhập CSV/JSON |
| GET | /api/v1/portfolios/{id} | holdings/PnL/weight |
| POST | /api/v1/backtests | tạo run, trả 202 |
| GET | /api/v1/backtests/{id} | status/progress/result |
| GET | /api/v1/backtests/{id}/artifacts | tải CSV/JSON |
| POST | /api/v1/evaluations | chạy experiment |
| GET | /api/v1/evaluations/{id} | metrics/kết quả |
| POST | /api/v1/backtests/{id}/reproduce | chạy lại từ manifest/config đã khóa |
| POST | /api/v1/evaluations/{id}/reproduce | chạy lại evaluation từ manifest/config đã khóa |
| GET | /api/v1/runs/{id}/artifacts/{name} | xuất JSON/CSV/report; chỉ cho phép loại artifact đã allow-list |
| GET | /api/v1/traces/{id} | trace/claims/evidence |
| GET | /api/v1/evidence/{id} | evidence chi tiết |
| GET/POST | /api/v1/ingestion/runs | chạy/xem ingest |
| POST | /api/v1/integrations/telegram/webhook | Telegram webhook |
| GET | /health, /ready, /metrics | vận hành |

`/api/v1/ingestion/*`, `/api/v1/evaluations/*`, `/ops`, `/metrics` và artifact/raw export là internal/admin-only; anonymous MVP chỉ được query công khai và portfolio của chính session. RBAC/ACL có contract test riêng. `POST /api/v1/portfolios/{id}/imports`, `POST /api/v1/backtests` và `POST /api/v1/query` có rate limit/input size limit; export dùng allow-list và signed/short-lived access khi đưa lên môi trường public.

### 7.3. Query contract

`dataset_snapshot_id` là optional. Nếu client không gửi, API resolve snapshot `published` mới nhất thỏa `as_of` và channel policy, rồi persist ID đã resolve vào `query_trace`; không được truy vấn nguồn “current” mơ hồ. Benchmark/evaluation luôn truyền snapshot ID rõ ràng.

~~~json
{
  "question": "LNST quý 2/2025 của FPT là bao nhiêu?",
  "context": {
    "ticker": "FPT",
    "period": "2025-Q2",
    "as_of": "2025-09-01T00:00:00Z",
    "portfolio_id": null
  },
  "dataset_snapshot_id": null,
  "options": {
    "include_trace": true,
    "top_k": 8
  },
  "channel": "web"
}
~~~

~~~json
{
  "trace_id": "tr_...",
  "status": "success",
  "answer": "...",
  "claims": [
    {
      "claim_id": "cl_1",
      "statement": "...",
      "support_status": "supported",
      "confidence": 0.96,
      "evidence_ids": ["ev_1"]
    }
  ],
  "sources": [
    {
      "evidence_id": "ev_1",
      "source_type": "financial",
      "page": 87,
      "table_id": "income_statement_01",
      "source_hash": "..."
    }
  ],
  "warnings": [],
  "agent_runs": [],
  "as_of": "2025-09-01T00:00:00Z",
  "dataset_snapshot_id": "snapshot_...",
  "versions": {
    "code_commit": "...",
    "dataset_manifest_hash": "...",
    "feature_version": "...",
    "embedding_version": "...",
    "model_version": "...",
    "prompt_version": "..."
  }
}
~~~

### 7.4. Backtest request

~~~json
{
  "dataset_snapshot_id": "snap_2025",
  "start": "2020-01-01",
  "end": "2025-12-31",
  "strategy_slug": "market_only_ma_rsi",
  "strategy_version": "1.0.0",
  "benchmark": "VN30",
  "initial_cash": 1000000000,
  "seed": 42
}
~~~

API tra đúng `(strategy_slug, strategy_version)` published, lấy `strategy_id`, universe, rebalance, fee/tax theo side+basis, slippage, lot size, tick size, price-limit/suspension policy, participation/liquidity limit, fill-price rule, exchange calendar/timezone, missing-data và corporate-action policy từ immutable `strategy_spec`/`cost_model`/`market_rules_version`. MVP là long-only, không margin/short; lệnh vi phạm rule bị defer hoặc cancel theo policy và luôn log. Client không override từng bps để tránh một run mơ hồ. Server persist `resolved_config_hash`, `universe_hash`, market-rules và cost-model version trong run artifact. Strategy không được gọi repository “current”; simulator chỉ nhận SnapshotReader có điều kiện `available_at <= decision_time`.

### 7.5. Telegram boundary

Bot chỉ nhận update, xác thực chat, parse command, gọi service, format và dẫn website. Không đặt SQL, retrieval, portfolio calculation hoặc LLM prompt trong bot handler.

Webhook phải ACK Telegram nhanh rồi enqueue công việc; `/ask` P1 chỉ nhận query within timeout/budget hoặc trả link trạng thái, không giữ webhook chờ multi-source. `/price` là read-only cached API call.

---

## 8. Thiết kế agent và engine

### 8.0. Chế độ deterministic và LLM-off

P0 phải chạy được khi không có provider LLM: rule router chọn agent theo intent/ticker/period, `MarketQuery` typed đi vào repository fixed query, và template composer chỉ ghép fact/evidence đã kiểm tra. LLM chỉ nâng chất lượng classify/rewrite/summarize/synthesis; mọi fallback được ghi vào trace. Điều này giữ demo và benchmark không bị phụ thuộc mạng/model, đồng thời cho phép đánh giá chính xác component LLM.

### 8.1. Market Agent

**Input:** ticker, interval, date range, as_of, feature version. `as_of` là bắt buộc với query lịch sử; nếu bỏ trống chỉ được trả dữ liệu hiện tại và phải gắn `as_of=now` cùng freshness.

**Pipeline:** validate ticker -> read-only repository -> feature service -> normalize value/unit -> facts/evidence -> result.

**SQL policy:**

- allow-list bảng/cột;
- chỉ SELECT;
- cấm DDL/DML/multi-statement;
- parameter binding;
- timeout và row limit;
- log query hash, không log secret.

**Metrics:** SQL validity, result accuracy, ticker/date accuracy, invalid SQL rate, latency.

### 8.2. News Agent

**P0b pipeline:** normalize -> snapshot retrieval -> canonical URL/content hash dedup -> `available_at <= as_of` -> cache -> summarize -> entity linking -> source document/span -> evidence occurrence. **P2 live mode:** discovery -> allow-list domain -> fetch/crawl qua provider port -> ingest thành raw artifact -> quality gate -> snapshot mới; không đưa artifact vừa crawl thẳng vào evaluation/backtest.

**Quy tắc:** summary không được xóa thời điểm và URL; sentiment chỉ là tín hiệu thử nghiệm; một bài crawl lỗi không được làm hỏng cả query.

**Metrics:** relevance@k, freshness precision, crawl success, dedup rate, citation validity, cache hit.

### 8.3. Financial Reports Agent

**Ingest:** PDF -> checksum -> raw object -> parse layout -> table/cell/row -> normalize period/unit -> table-aware chunk -> dense + lexical index -> Qdrant/PostgreSQL.

**Query:** query rewrite có kiểm soát -> metadata filter -> dense baseline -> hybrid lexical/dense -> rerank (chỉ sau khi baseline đã đo) -> exact metric rescue -> parent-table assembly -> fact extraction -> citation -> validator.

**Quy tắc chunk:** tên dòng, giá trị, kỳ, đơn vị, page và table ID phải đi cùng nhau.

**Metrics:** Recall@k, MRR, nDCG, đúng kỳ/đơn vị/dòng, table reconstruction, citation correctness, abstention precision. So sánh dense baseline trước; hybrid/reranker chỉ được gọi là cải thiện khi tăng metric trên cùng corpus và không vượt budget latency đã đăng ký.

### 8.4. Portfolio Engine

Portfolio Engine là code deterministic:

~~~text
transactions + prices at as_of
  -> holdings ledger
  -> average cost / realized PnL
  -> market value / unrealized PnL
  -> weight / HHI / top concentration
  -> immutable portfolio snapshot
~~~

Transaction type tối thiểu: `BUY`, `SELL`, `DEPOSIT`, `WITHDRAW`, `DIVIDEND`, `FEE`, `SPLIT`. BUY/SELL cập nhật quantity và cost basis; tiền mặt/cổ tức/fee cập nhật cash ledger; SPLIT là corporate action không được giả làm BUY. Phải có oracle test cho mua nhiều lần, bán một phần, phí, cổ tức, nạp/rút, split và thiếu giá. LLM chỉ giải thích snapshot đã tính.

**Policy phải khóa trước khi tính:**

- cost basis MVP dùng FIFO hoặc moving average, chọn đúng một policy và áp dụng nhất quán cho realized/unrealized PnL;
- dividend ghi `cash_amount` và ngày được nhận, không tự cộng vào giá vốn nếu chưa có policy;
- split điều chỉnh quantity/cost basis theo `action_ratio`, không tạo lợi nhuận giả;
- fee/tax tách khỏi price và hiển thị riêng trong snapshot;
- giá thiếu tạo warning/partial snapshot, không tự lấy giá tương lai hoặc giá cuối cùng không có timestamp.

### 8.5. Evidence/Claim Validator

Rule tách nhỏ:

- entity: ticker/company khớp;
- temporal: `available_at` không vượt `as_of`; `published_at` chỉ provenance và availability rule phải truy xuất được;
- period: kỳ báo cáo khớp;
- unit: VND, triệu VND, %, shares không lẫn;
- numeric: phép tính khớp tolerance;
- citation: evidence có source hash/page/table/row khi cần;
- completeness: claim quan trọng thiếu evidence thì abstain.

Không tự sinh page/table/row. Kết quả validator phải được lưu vào database.

---

## 9. Evaluation và chứng minh tiến bộ

### 9.1. Phương pháp so sánh

Không dùng một bảng B1/B2/M1/P chung để suy ra nguyên nhân, vì việc đổi router, retrieval và validator cùng lúc sẽ làm nhiễu kết luận. Thay vào đó, mỗi thí nghiệm giữ cố định mọi thành phần ngoài biến đang đo; báo cáo theo lát dữ liệu, macro-average chỉ là số phụ.

| Mã | Lát dữ liệu | So sánh công bằng | Thành phần giữ cố định | Tier |
|---|---|---|---|---|
| B0 | historical reference | DataPlatforms cũ/capture đóng băng | chỉ mô tả capability, không làm baseline định lượng nếu không tái lập | reference-only |
| E-router | market/news/financial/multi-source có tool output đã freeze | fixed execution plan vs rule router | cùng tool outputs, evidence contract, generator, budget và corpus | P0b, 75 cases |
| E-evidence | claim cần citation | cùng router/retriever/generator, tắt vs bật temporal evidence contract | prompt, model, top-k, corpus, budget | P0b, 75 cases |
| E-financial-1 | financial/table | dense retrieval vs hybrid lexical+dense | corpus, metadata filter, top-k, generator và scorer | P1 |
| E-financial-2 | financial/table | E-financial-1 vs + reranker | corpus, candidate set, generator, scorer và latency budget | P1 |
| E-validator | claim/evidence | cùng router/retriever/generator, evidence contract vs validator/abstention đầy đủ | dataset, model/prompt, top-k, budget | P1 |

Kết luận P0b chỉ được nói về delta của E-router/E-evidence. “Phương pháp đề xuất” chỉ được gọi là tốt hơn trong phạm vi component mà thí nghiệm cô lập; không so sánh dense retrieval với structured market/portfolio query như cùng một task. B0 chỉ là tham chiếu lịch sử. Mọi thí nghiệm khóa corpus, model, top-k, seed, hardware và budget LLM; factuality/citation dùng rubric hoặc evaluator độc lập.

### 9.2. Bộ benchmark

Không dồn annotation vào tuần 9. Từ tuần 2 đến tuần 6, B phụ trách gold labels/evidence và A review sample; mỗi tuần freeze một batch nhỏ. Trước khi tuning hybrid/reranker, khóa holdout theo document/thời gian. Tối thiểu 20% case được hai người gắn nhãn độc lập, báo cáo agreement và adjudication log.

P0b dùng **75 case core đã freeze trước Gate C**: 20 market, 15 news, 20 financial/table, 10 multi-source, 5 portfolio, 5 thiếu dữ liệu/mơ hồ. P1 mở rộng thành **120 case** được kiểm duyệt kỹ; chỉ mở rộng lên khoảng 240 nếu annotation không ảnh hưởng final runs:

- 25 market;
- 20 news;
- 35 financial/table;
- 20 multi-source;
- 10 portfolio;
- 10 thiếu dữ liệu, mơ hồ hoặc adversarial.

Bộ 240 case đầy đủ là mục tiêu P2 cho báo cáo mở rộng; không được trì hoãn implementation để đạt một con số đẹp.

Mỗi case gồm: question, intent, ticker, as_of, expected period/unit, gold evidence, gold answer hoặc rubric, difficulty và error category.

Chia theo document/thời gian để tránh leakage. Hai người annotate độc lập một phần, tính agreement, adjudicate rồi freeze dataset version. Không sửa gold label sau khi đã xem kết quả của phương pháp trên test/holdout; sửa lỗi tạo dataset version mới.

### 9.3. Metrics

**Retrieval:** Recall@1/3/5/10, Precision@k, MRR, nDCG.

**Fact:** entity accuracy, period accuracy, unit accuracy, numeric accuracy, table-row accuracy.

**Evidence:** citation correctness, citation coverage, claim support rate, unsupported claim rate, abstention precision/recall.

**System:** P50/P95 latency, error/timeout, token/request, cost/request, cache hit, tool success.

**Backtest:** total return, CAGR, volatility, Sharpe (nêu rõ risk-free và tần suất), Sortino, max drawdown, Calmar, turnover, trade count, fee, tax, slippage, benchmark excess return. Không gọi một chiến lược “tốt hơn” chỉ vì total return cao hơn.

### 9.4. Protocol

1. Freeze dataset, prompt, model, top-k, seed, hardware và code version.
2. Chạy mọi phương pháp trong **một thí nghiệm** trên cùng input/snapshot; không macro-average lẫn structured market/portfolio với retrieval QA nếu không ghi rõ sample/method.
3. Lưu raw output, trace, per-case score và lỗi.
4. Báo cáo mean, median, standard deviation và bootstrap 95% CI.
5. Dùng paired bootstrap/Wilcoxon trên cùng case cho QA/RAG; với chuỗi return backtest dùng moving-block bootstrap hoặc Newey-West cho daily excess return, không giả định IID.
6. Có ablation: bỏ hybrid, reranker, validator, temporal filter và cache.
7. Phân tích lỗi theo taxonomy.
8. Kết luận cả cải thiện lẫn trade-off latency/cost; nếu không có gold label đủ tin cậy thì đánh dấu metric là `not_scored`.

Citation correctness và claim support phải được chấm từ gold evidence/annotation guide bởi evaluator độc lập hoặc rule kiểm tra locator/ticker/period/unit; không dùng cùng LLM sinh câu trả lời để tự chấm chính nó. Với câu trả lời mở, báo cáo thêm một mẫu được hai người chấm và Cohen's kappa hoặc tỷ lệ đồng thuận.

Ngưỡng kết luận định trước trong `docs/acceptance-thresholds.md`: báo cáo delta tuyệt đối/tương đối theo E-router/E-evidence/E-financial; chỉ gọi là cải thiện khi CI của delta không chứa 0 hoặc đạt ngưỡng tối thiểu đã đăng ký trước. Nếu không đạt, ghi `inconclusive` thay vì điều chỉnh ngưỡng sau khi thấy kết quả. Gate B/C/D có ngưỡng rõ: zero temporal/SQL/repro failure trên fixture, denominator, sample, hardware và raw artifact bắt buộc.

### 9.5. Artifact

~~~text
experiments/
  datasets/qa_v1.jsonl
  datasets/annotation_guide.md
  snapshots/snapshot_2025.manifest.json
  configs/baseline_b1.yaml
  configs/proposed_p.yaml
  runs/<run_id>/raw_results.jsonl
  runs/<run_id>/metrics.json
  runs/<run_id>/errors.csv
reports/evaluation_report.md
~~~

---

## 10. Backtesting point-in-time

### 10.1. Mục tiêu và ranh giới

Backtest **ước lượng hiệu năng/rủi ro lịch sử có điều kiện theo protocol đã khóa**, không chứng minh lợi nhuận tương lai hay là tư vấn đầu tư. Evaluation Lab đo chất lượng QA/RAG. Hai kết quả báo cáo độc lập, không dùng lợi nhuận backtest làm bằng chứng duy nhất cho citation hay factuality.

### 10.2. Dataset bắt buộc

- OHLCV có `bar_start_at`, `bar_end_at`, timezone, `available_at`, revision ID và chính sách điều chỉnh giá; benchmark phải là instrument có chuỗi dữ liệu riêng, không phải chuỗi giả trong strategy;
- VN-Index/VN30 benchmark;
- BCTC/tin có `published_at`, `ingested_at` và availability rule cấp nguồn đã version hóa; chỉ dùng feature nếu suy ra được `available_at` có thể audit, không dùng `published_at` đơn độc;
- universe và quy tắc survivorship;
- cost model + market-rules version đã publish: fee/tax theo side và basis, slippage, liquidity/participation, lot/tick size, price-limit/suspension, fill-price rule, exchange calendar và missing-data policy; MVP long-only, không margin/short;
- một chính sách corporate action đã pin: **P0 chọn raw execution prices + cash dividend/split event ledger**; total-return-adjusted series chỉ dùng đối chiếu valuation, tuyệt đối không đồng thời credit dividend; snapshot lưu `adjustment_type` và corporate-action hash;
- snapshot manifest, parser/feature/model/strategy version.

Nếu không có availability rule đáng tin, feature không dùng trong backtest chính. `published_at` chỉ là provenance, tuyệt đối không thay cho `available_at` hoặc `period_end`.

### 10.3. Luồng simulator

~~~mermaid
flowchart TD
    S["Snapshot + Strategy + Cost model version"] --> T["Session t: decision cutoff sau close"]
    T --> A["Lọc available_at <= signal_at"]
    A --> F["Feature: available_at >= max input availability"]
    F --> G["Sinh signal deterministic"]
    G --> O["Tạo target weights/orders"]
    O --> E["Khớp open của session kế tiếp khả dụng"]
    E --> C["Trừ fee + tax + slippage"]
    C --> P["Cập nhật cash/holdings/equity"]
    P --> N{"Còn ngày?"}
    N -->|Có| T
    N -->|Không| M["Metrics + CI + benchmark"]
~~~

### 10.4. Strategy versions

1. BKT-0: buy-and-hold equal-weight trên đúng frozen universe, vốn và execution/cost rules của các strategy còn lại.
2. BKT-1: equal-weight tái cân bằng định kỳ trên cùng universe/cost rules.
3. BKT-2: market-only với MA/RSI/volatility.
4. BKT-3: market + financial với BCTC đã công bố.
5. BKT-4: proposed market + financial + news, có confidence/evidence filter, turnover/risk limit.

BKT-0/BKT-1 là benchmark/accounting controls. BKT-2/BKT-3/BKT-4 phải dùng cùng universe, lịch tái cân bằng, vốn, cost model và policy thiếu dữ liệu; chỉ khác feature/strategy. Nếu BCTC/tin không có `available_at` đáng tin, BKT-3/BKT-4 chỉ là thí nghiệm phụ, không dùng kết luận H4.

Mỗi chiến lược phải có `strategy_spec` gồm universe rule + historical eligibility, rebalance frequency/timing, signal formula, missing-data policy, max position/turnover, `long_only`, leverage/cash-interest, rounding, forced-liquidation/delist policy, benchmark return convention và cost model. Không đổi các tham số này giữa các baseline sau khi nhìn thấy kết quả test. VN-Index/VN30 là external reference riêng và phải ghi price-return hay total-return; không thay BKT-0 bằng index có universe khác.

Tín hiệu nằm trong code/config versioned. LLM không tự viết signal trong lúc chạy.

### 10.5. Kiểm soát bias

- Look-ahead: mọi fact qua `available_at`; daily bar chỉ sẵn sàng sau `bar_end_at`/session close theo calendar đã pin. `signal_at` là close của session t, execution là open của session khả dụng kế tiếp; news/BCTC sau close chỉ vào signal session kế tiếp.
- Survivorship: lưu universe theo run với `eligible_from/eligible_to`, mã không còn giao dịch hoặc nêu rõ giới hạn.
- Selection: không chọn giai đoạn chỉ vì kết quả đẹp.
- Overfitting: train/validation/test theo thời gian.
- Execution: quyết định tại `signal_at`, khớp tại open của bar/session khả dụng kế tiếp theo `fill_price_rule`; holiday, suspension, missing bar và partial fill được log theo policy, không suy diễn giá.
- Missing data: ghi log và xử lý theo policy, không nội suy im lặng.
- Corporate action: raw-price run tạo cash dividend/split ledger event đúng effective date; total-return-adjusted run không được credit cash dividend lần hai. Có oracle tests cho split, dividend, after-close release, boundary trước/sau close, holiday/suspension, lot/tick rounding, price-limit/defer, participation cap và tax theo side.

### 10.6. Walk-forward

Ví dụ dữ liệu 2019-2025:

- train 2019-2021, validation 2022;
- train mở rộng 2019-2022, validation 2023;
- train mở rộng 2019-2023, validation 2024;
- test cuối 2025, chỉ chạy sau khi khóa cấu hình.

### 10.7. Đầu ra

- run ID, snapshot, strategy/code commit;
- equity curve;
- orders/trades và lý do;
- fee/slippage/turnover;
- metrics và benchmark;
- data-gap/look-ahead warnings;
- JSON/CSV, biểu đồ và report có giới hạn.

Universe được chọn trước test bằng rule tái lập và lịch sử eligibility/niêm yết. Với case study chỉ gồm mã còn tồn tại, báo cáo phải ghi rõ survivorship limitation, không suy rộng kết quả ra toàn thị trường.

---

## 11. Website và Telegram

### 11.1. Website routes

| Route | Chức năng |
|---|---|
| /chat | query, as_of, intent, agent result, evidence, trace |
| /asset/:ticker | chart, technicals, news timeline, financial facts |
| /portfolio | import, holdings, PnL, allocation, concentration |
| /backtest | configure, progress, equity, trades, metrics, export |
| /evidence/:traceId | claim -> evidence -> page/table/row/source |
| /evaluation | P1 internal: baseline, ablation, CI, error samples |
| /ops | P1 internal: ingestion, queue, health, Grafana link |

P0 chỉ cam kết `/chat`, `/asset/:ticker`, `/portfolio`, `/backtest` và evidence drawer; `/evaluation`, `/ops` là P1/internal. Website không tự tính PnL/metrics; dùng API domain.

### 11.2. Telegram MVP

~~~text
/start
/help
/ask <câu hỏi>
/price <ticker>
~~~

`/news`, `/financial`, `/portfolio`, `/backtest` và `/sources` là P2/read-only candidate, không nằm trong commitment 10 tuần. Bot phải có rate limit, idempotency theo update ID, webhook secret, link website, as_of và trace. Không chứa logic nghiệp vụ riêng, không đặt lệnh hoặc tạo backtest job.

---

## 12. Kiểm thử, CI/CD và quan sát

### 12.1. Test pyramid

- Unit: parser, ticker resolver, SQL policy, chunker, validator, portfolio formulas, metrics.
- Contract: API DTO, provider adapter, Telegram formatter.
- Integration: PostgreSQL/Qdrant/MinIO bằng Docker test stack.
- Workflow: market/news/financial/multi-source/no-data/provider failure.
- E2E: website -> API -> evidence; Telegram -> API -> response.
- Regression: câu hỏi kế thừa.
- Performance: latency/throughput với fixture.

### 12.2. CI

~~~text
pre-commit
  -> lint + typecheck
  -> unit + contract
  -> integration Docker
  -> migration check
  -> security/secret scan
  -> image build
  -> smoke/E2E
  -> artifact/report
~~~

PR fast lane: lint/type/unit/contract/migration check. Main/nightly lane: Docker integration, Qdrant/MinIO, E2E, performance/benchmark và image build. Mỗi pull request phải có test report và migration nếu đổi schema. Không merge secret, test đỏ hoặc thay đổi contract không version.

### 12.3. Observability

- JSON log có trace_id, run_id, agent, dataset_version;
- metrics request/latency/error/provider/cache/retrieval/queue;
- trace event classify/router/agent/retrieval/validator/synthesis;
- dashboard freshness và ingestion failures;
- không log toàn văn portfolio hay secret nếu không cần.

---

## 13. Kế hoạch 10 tuần

Tuần 0 là 2-3 ngày đầu của **tuần 1**, không cộng thêm một tuần thứ 11. Toàn bộ bảng dưới đây được thực hiện trong đúng 10 tuần lịch; workstream annotation/PIT chạy song song, không để dồn sang tuần 9.

### 13.1. Phân công

- **Thành viên A - Market/Portfolio/Simulation:** domain model, market repository/features, ledger, PIT snapshot, simulator/backtest, migration review.
- **Thành viên B - Financial/News/Evaluation/Web:** corpus/ingest PDF-news, annotation/evaluation dataset, API integration, website, observability, E2E; Telegram chỉ sau P0b.
- **Cả hai:** review ADR/protocol, gold-label adjudication, evidence contract, final experiment và reproducibility rehearsal.
- **Agent module 1 - Market:** SQL/read-only, features, fixture.
- **Agent module 2 - News:** search/crawl/cache/dedup/freshness.
- **Agent module 3 - Financial:** PDF/table/chunk/retrieval/rerank/citation.

Ba agent module là ranh giới phần mềm, không phải ba nhân sự. A/B chịu trách nhiệm tích hợp, review và nghiệm thu.

### 13.2. Nhịp làm việc

- Giả định năng lực tối thiểu: mỗi thành viên có ít nhất 16 giờ tập trung/tuần; nếu thấp hơn, chốt P0a trước và giảm P0b corpus/case, không bù bằng overtime mơ hồ.
- WIP limit: mỗi người tối đa một hạng mục implementation và một hạng mục research/QA đang mở; P1 chỉ bắt đầu sau Gate D, không chạy song song với P0b.
- Đầu tuần: mục tiêu, issue, acceptance criteria.
- Hằng ngày: blocker và tiến độ ngắn.
- Cuối tuần: demo vertical slice, chạy test, cập nhật ADR/decision log.
- Mỗi tuần: tag artifact/version; nếu P2 ảnh hưởng P0/P1 thì cắt ngay.

### 13.3. Lịch chi tiết

| Tuần | Mục tiêu | Thành viên A | Thành viên B | Cổng và minh chứng |
|---|---|---|---|---|
| 1 (gồm 2-3 ngày khởi động) | Khởi động, data feasibility, nghiên cứu/SRS | audit chức năng + `legacy_regression_matrix.csv` theo P0a/P0b/P1/P2; chốt 3 ticker, 5-year OHLCV/universe/PIT fixture; backtest/calendar/cost/corporate-action cards | audit runtime/UI + 8 BCTC/50 tin mẫu, license/ToS/timestamp/retention; RAG/table/API/security/UI cards; parser spike PyMuPDF vs Docling và annotation guide | scope, inventory theo tier, SRS/glossary, 5 ADR, data-source + parser go/no-go |
| 2 | Kiến trúc/DB + annotation batch 1 | domain model, ERD, migration skeleton, strategy/cost specs | route map, API/OpenAPI, wireframe, 15 gold labels | architecture review, ERD review, frozen mini holdout |
| 3 | Nền tảng + vertical slice | FastAPI, domain ports, migration, trace, market/PIT fixture ingest | React shell, typed API client, 15 labels + financial fixture normalization | market fixture -> API -> UI; CI xanh; BKT data checksum |
| 4 | Market + Portfolio + BKT controls | market repository/features; ledger/oracle; BKT-0/BKT-1 accounting simulator | asset/portfolio screens, 15 labels + source drawer | Gate B; market 20 cases; portfolio oracle; BKT-0/1 smoke and read-only proof |
| 5 | Financial ingest/retrieval | snapshot/feature timing tests; financial exact fact path support | parser/chunker/cells, dense baseline, Qdrant/lexical index; 15 labels | 20 financial cases; parser/page/unit report; 60 labels frozen |
| 6 | News + financial core | PIT boundary/cost model tests; BKT-2 signal spike | search/canonical/dedup/freshness; financial citation UI; 15 labels | 20 news + 15 financial cases; cache/dedup/retrieval; 75 core labels frozen |
| 7 | Orchestration + Evidence | classifier/router, merger, source/span/occurrence, temporal evidence contract | chat, claim/evidence/trace route, annotator adjudication | Gate C; multi-source contract; unsupported/temporal report |
| 8 | Backtest integration | BKT-0..BKT-2 run, no-look-ahead/corporate-action audit | backtest config/progress/equity/trades, final P0b E2E | Gate D; raw manifest/results; BKT audit |
| 9 | P1 evaluation/Telegram only if P0b stable | E-financial/E-validator runner on 120 cases, paired CI | Telegram adapter, rate limit, evaluation page | component comparison table; bot contract/smoke; otherwise hardening P0b |
| 10 | Hardening + reproducibility | bugfix, reproduce/export, final runs, migration backup | E2E, accessibility, screenshots, deployment | release candidate, raw artifacts, report |

### 13.4. Cổng bắt buộc

- **Gate A - cuối tuần 1:** 3 ticker/5-year OHLCV, 8 BCTC, 50 tin mẫu, license/ToS/timestamps và PyMuPDF/Docling spike có kết quả; không đạt thì dùng curated static corpus và hạ claim live-data.
- **Gate B - cuối tuần 4:** market + portfolio fixture chạy end-to-end; BKT-0/BKT-1 accounting smoke và data checksum đạt; financial/news chưa là blocker vertical slice.
- **Gate C - cuối tuần 7:** ba agent trả cùng contract; source/span/occurrence, claim và temporal evidence filter tối thiểu chạy được; 75 labels core đã freeze. Full validator/abstention là P1, không chặn P0b.
- **Gate D - cuối tuần 8:** BKT-0..BKT-2 chạy độc lập với LLM, có benchmark, fee/tax/slippage và audit.
- **Gate E - cuối tuần 10:** raw artifact, config, seed và commit đủ để chạy lại.

Không gắn UC-12/UC-13 vào Telegram MVP; reproduce/export được thực hiện trên website/API của researcher. Telegram chỉ đọc kết quả đã có và dẫn link.

### 13.5. Quy tắc cắt scope theo tuần

- Nếu cuối tuần 3 migration/fixture chưa ổn: không thêm UI mới, sửa domain/API trước.
- Nếu cuối tuần 5 parser Financial chưa đạt page/unit tối thiểu: bỏ reranker và sentiment, giữ dense + exact fact.
- Nếu cuối tuần 7 validator đầy đủ chưa ổn: không chạy P; P0b vẫn chỉ cần temporal evidence contract và báo cáo B1/B2/M1 nếu P1 được mở.
- Nếu cuối tuần 8 backtest chưa qua temporal audit: không đưa BKT-3/BKT-4 vào kết luận chính.
- Telegram chỉ được chốt sau khi `/api/v1/query` và `/api/v1/traces` ổn định; bot không được kéo lùi backend.

---

## 14. Cấu trúc repository mới

~~~text
finagent/
  README.md
  CONTRIBUTING.md
  CODEOWNERS
  contracts/{openapi,json-schema}
  backend/
    app/
      main.py
      api/v1/{router.py,health.py,query.py,...}
      core/{config.py,errors.py,logging.py,security.py,types.py}
      db/{session.py,base.py}
      contexts/
        query/
        identity/
        market/
        news/
        financial/
        evidence/
        portfolio/
        datasets/
        backtesting/
        evaluation/
        ingestion/
      integrations/telegram/
      workers/
    alembic/{env.py,versions/}
    tests/{unit,contract,integration,property,backtest,evaluation}
  frontend/
    src/{app,api,components,features/{chat,asset,portfolio,backtest,evaluation,evidence,ops},lib,styles,types}
    tests/{unit,e2e}
  data/{fixtures/{market,news,financial,portfolio},manifests,seeds}
  experiments/{datasets,configs,runs}
  artifacts/{backtests,evaluations,ingestion}
  docs/{planning,architecture/adr,data-dictionary,research,runbooks}
  scripts/
  infra/{docker/{api,frontend,worker},compose,prometheus,grafana}
  package.json
  pnpm-workspace.yaml
  pytest.ini
~~~

Layer rule trong mỗi context: `domain` thuần Python; `application` chứa use case/ports; `infrastructure` chứa ORM/provider; API chỉ DTO và mapping. `contracts/` là nguồn hợp đồng dùng chung. `artifacts/`, `experiments/runs/` và raw/cache data bị ignore; chỉ commit fixture nhỏ và manifest bất biến. `_source_dataplatforms/`, `_tmp_bao/` và thư mục render tạm là reference/local-only, không thuộc repository mới.

### 14.1. Physical scope và profile triển khai

ERD mô tả đích kiến trúc đầy đủ, không đồng nghĩa phải tạo toàn bộ bảng, screen và service trong P0. Mỗi migration/bảng P0 phải được truy đến một acceptance test; bảng chưa có use case P0 giữ trong tài liệu thiết kế, không triển khai sớm.

| Tier | Dịch vụ/bảng/screen thực thi | Hoãn có chủ đích |
|---|---|---|
| P0a | FastAPI, PostgreSQL tối thiểu, React; market/portfolio/trace/snapshot/backtest core; `/chat`, `/asset`, `/portfolio`, `/backtest` | Qdrant, MinIO, Valkey worker, auth/session history đầy đủ, ops/evaluation UI |
| P0b | thêm MinIO, Qdrant, Valkey + arq worker; financial/news corpus snapshot, evidence và BKT-2 | full source history, dashboard/Grafana, evaluation admin, live crawler |
| P1 | evaluation UI/admin, Telegram, Prometheus/Grafana, hybrid/reranker và các migration cần thiết | Airflow/RabbitMQ/SSI/memory/rebalance |

`compose.core` chỉ khởi động service của tier đang active; `compose.full` là profile tùy chọn. LLM-off mode là acceptance bắt buộc của P0: rule router + template answer + fixture vẫn phải chạy khi provider/model unavailable, và trace phải ghi fallback.

---

## 15. Rủi ro và cắt phạm vi

| Rủi ro | Dấu hiệu sớm | Xử lý |
|---|---|---|
| Provider thiếu dữ liệu/lỗi | timeout hoặc missing liên tiếp | fixture + snapshot; ghi giới hạn |
| PDF/table parse kém | citation sai page/row | giảm corpus, sửa table/chunk trước khi thêm model |
| LLM rate limit/chi phí | retry và cost/request tăng | rule fallback, cache, model nhỏ cho task phụ |
| Scope creep | P1/P2 chiếm quá 20% tuần hoặc làm trễ Gate B/C/D | đóng băng Telegram/eval full/Broker/Alert/Memory/Rebalance; hoàn tất P0 trước |
| Look-ahead | available_at sau decision time | fail pipeline, không publish |
| DB dư thừa | cùng fact có nhiều nguồn canonical | review ERD, giữ source + snapshot |
| Frontend tự tính | số UI lệch API | chỉ hiển thị output domain |
| Không tái lập | thiếu manifest/version/seed | release gate không đạt thì không báo cáo |

**Luật cắt:** nếu cuối tuần 6 Financial Agent chưa ổn, bỏ news sentiment khỏi backtest chính; nếu cuối tuần 8 backtest chưa audit xong, chỉ báo cáo benchmark + market-only và coi proposed là thí nghiệm phụ.

---

## 16. Hồ sơ minh chứng và deliverables

~~~text
docs/
  scope.md
  srs.md
  architecture.md
  database.md
  api.md
  threat-model.md
  research/*.md
  adr/*.md
  diagrams/*.mmd
data/
  fixtures/
  manifests/*.json
experiments/
  datasets/*.jsonl
  configs/*.yaml
  runs/<run_id>/*
reports/
  baseline_report.md
  evaluation_report.md
  backtest_report.md
  performance_report.md
  limitations.md
screenshots/
  dashboard.png
  chat-evidence.png
  portfolio.png
  backtest.png
  telegram.png
~~~

Deliverables cuối:

- source code và migration;
- Docker Compose chạy được;
- SRS, architecture, ERD, API spec, threat model;
- use case/sequence diagrams;
- evaluation dataset + annotation guide;
- baseline/ablation report;
- backtest report;
- performance/cost report;
- Grafana/observability dashboard;
- website và Telegram demo;
- video demo và báo cáo khóa luận.

Mỗi kết luận phải trỏ đến raw JSON, test output, trace, chart, migration, screenshot hoặc commit. Screenshot không thay cho metric.

---

## 17. Dàn ý báo cáo khóa luận

### Chương 1 - Đặt vấn đề

- bối cảnh dữ liệu chứng khoán đa nguồn;
- vấn đề độ đúng, citation và dữ liệu theo thời gian;
- mục tiêu, phạm vi, câu hỏi và đóng góp;
- phân biệt hệ thống tham chiếu với hệ thống greenfield.

### Chương 2 - Cơ sở lý thuyết và công nghệ

- Multi-Agent và orchestration;
- NL2SQL an toàn;
- RAG, hybrid retrieval, reranking;
- table-aware Financial QA;
- evidence, grounding và abstention;
- portfolio metrics;
- backtest và bias;
- PostgreSQL, vector DB, object storage, queue và observability.

### Chương 3 - Phân tích yêu cầu

- chức năng kế thừa;
- use case;
- dữ liệu và ràng buộc nguồn;
- NFR, bảo mật, đạo đức và giới hạn tư vấn;
- acceptance criteria.

### Chương 4 - Thiết kế

- context/container/component;
- query/ingestion/backtest sequence;
- domain model và ERD;
- API;
- evidence contract;
- migration, index và constraint;
- website/Telegram.

### Chương 5 - Hiện thực

- ingestion;
- Market/News/Financial Agent;
- orchestration;
- evidence validator;
- portfolio;
- backtest;
- website/API/Telegram;
- CI, logging, metrics, deployment.

### Chương 6 - Thực nghiệm

- dataset, annotation, protocol;
- baseline/ablation;
- retrieval/fact/citation/abstention;
- latency/cost;
- walk-forward backtest;
- lỗi, trade-off và giới hạn.

### Chương 7 - Kết luận

- đối chiếu câu hỏi nghiên cứu;
- kết quả/đóng góp;
- hạn chế;
- hướng Broker read-only, alert, memory và rebalancing.

---

## 18. Checklist bắt đầu ngay

### Trước khi code

- [ ] Tạo repository mới và branch protection.
- [ ] Chuyển chức năng legacy thành regression matrix.
- [ ] Chốt dataset đầu tiên và điều khoản dữ liệu.
- [ ] Review SRS, ERD, API và ADR với người hướng dẫn.
- [ ] Tạo .env.example, secret policy và Docker test stack.

### Trước demo giữa kỳ

- [ ] Market vertical slice chạy end-to-end.
- [ ] Financial fixture có page/table/row citation.
- [ ] Trace/evidence mở được trên website.
- [ ] Portfolio oracle tests đạt.
- [ ] Simulator không gọi LLM.

### Trước chốt kết quả

- [ ] Dataset/evaluation snapshot immutable.
- [ ] Baseline và proposed chạy cùng điều kiện.
- [ ] Có bootstrap CI hoặc thống kê paired.
- [ ] Có look-ahead audit và missing-data report.
- [ ] Raw result, config, seed, commit, chart đã lưu.
- [ ] Telegram không có nghiệp vụ riêng.
- [ ] README chạy từ máy sạch.

### Phụ lục A - Quy ước dữ liệu thời gian

| Trường | Ý nghĩa | Dùng trong lọc |
|---|---|---|
| `published_at` | thời điểm nguồn công bố bài tin/BCTC | citation, freshness |
| `available_at` | thời điểm hệ thống cho phép sử dụng fact | bắt buộc `<= as_of` và `<= decision_time` |
| `period_end` | ngày kết thúc kỳ báo cáo | mô tả kỳ, không thay cho available time |
| `as_of` | thời điểm người dùng yêu cầu | query/evaluation boundary |

Nếu nguồn chỉ có `published_at` nhưng không xác minh được độ trễ ingest, snapshot phải ghi `availability_policy` và backtest chính không dùng fact đó; không được mặc định `available_at = period_end`.

### Phụ lục B - Bảng parity chức năng kế thừa

`legacy_regression_matrix.csv` phải có các cột: `legacy_capability`, `tier`, `greenfield_use_case`, `acceptance_test`, `fixture_or_snapshot`, `owner`, `status`, `evidence_uri`. Mỗi capability P0a/P0b phải có ít nhất một case đạt trước Gate E; P1/P2 giữ mapping và trạng thái rõ ràng, không chặn release P0.

---

## Kết luận phạm vi

Trong 10 tuần, mục tiêu cam kết là một hệ thống **hỏi đáp và phân tích có bằng chứng tối thiểu, có website, có portfolio mẫu và có backtest point-in-time market-only**. Financial/news corpus nhỏ được kiểm duyệt là P0b; Telegram và evaluation/ablation đầy đủ chỉ phát hành khi P0b ổn định. Lõi này vẫn đủ sâu cho ngành Khoa học dữ liệu: có retrieval/LLM, dữ liệu có cấu trúc và bảng, thực nghiệm định lượng và kiểm soát sai lệch thời gian.

Broker account thật, cảnh báo, memory, tái cân bằng và tối ưu hạ tầng chỉ mở sau khi Gate E đạt. Nhóm nên chứng minh tiến bộ bằng dataset, metric, trace và backtest có thể tái lập, thay vì chỉ tăng số lượng tính năng.
