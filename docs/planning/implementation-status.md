# Tiến độ hiện thực FinAgent

Cập nhật: 2026-09-13

## Milestone hiện tại

Repository đã vượt qua phần khởi tạo SSC raw ingestion và đã có vertical slice P0a cho SSI market/portfolio trên fixture. Market, credential/OTP boundary, portfolio ledger, backtest controls và UI đã có; database-backed market snapshot hiện đã bootstrap được trên SQLite và API/backtest smoke chạy cùng profile. Chưa được coi là đạt Gate B cho đến khi cùng luồng đó chạy trên PostgreSQL thật và có frontend smoke với profile compose.

## Đã hoàn thành

| Hạng mục | Trạng thái | Bằng chứng |
|---|---|---|
| SSC HTTP adapter | Hoàn thành | `backend/app/contexts/ingestion/infrastructure/ssc/` chứa session adapter đã được chuyển vào project và benchmark. |
| Kiểm tra tính toàn vẹn PDF | Hoàn thành | Giữ các kiểm tra HTTP status, MIME, PDF header, EOF marker, byte length và SHA-256. |
| Lưu raw bất biến | Hoàn thành cho P0a | `FilesystemRawArtifactStore` lưu PDF theo content-addressed key `raw/financial/ssc/<sha256>.pdf`. |
| Import SSC manifest | Hoàn thành | Kiểm tra path trong workspace, định dạng PDF, kích thước và checksum trước khi lưu. |
| Ranh giới Financial | Hoàn thành | Artifact đã xác minh được map sang `SourceDocument` và `FinancialReport`, không đi thẳng vào evidence, snapshot hay backtest. |
| Regression test offline | Đã đạt | `pytest`: 16 test pass; targeted `ruff` pass ngày 2026-09-10. |
| SSI market domain + fixture | Đã có nền tảng | 50 ticker unique, OHLCV lịch sử deterministic, quote event realtime fixture, SMA20/50/200, RSI14, MACD, return, volatility và fundamental snapshot trong `backend/app/contexts/market/`. |
| SSI market SQL read adapter | Đã có, chưa bật mặc định | `SqlAlchemyMarketDataProvider` đọc universe/revision/price bars/quote events/fundamentals và feature rows versioned, lọc `available_at`, ưu tiên quote realtime; bật bằng `MARKET_DATA_MODE=database` sau khi DB được seed. |
| Market canonical ingestion | Đã có fixture adapter | `ingest_market_snapshot` + `scripts/ingest_market_fixture.py` ghi revision, historical bars, fundamentals, quote events và feature build/rows `technical-v1` idempotent; SSI live ingestion vẫn chờ contract/auth fixture. |
| Portfolio SQL read adapter | Đã có, chưa bật mặc định | `SqlAlchemyPortfolioReader` đọc latest immutable `portfolio_snapshots` + `holding_snapshots` theo user/as_of; API bật bằng `PORTFOLIO_DATA_MODE=database`, nhận `as_of` và không tự tính lại payload Trading. |
| Provider portfolio snapshot ingestion | Đã có generic adapter | `persist_provider_snapshot` nhận `ProviderPortfolio` đã normalize, lưu `provider_account_no` một lần trên portfolio, ghi snapshot/holdings idempotent với `provider-v1` calculation version; từ chối trộn hai account và không giả mạo thành transaction ledger. Chưa nối SSI live. |
| SSI Trading account discovery | Đã có contract/API boundary | `GET /api/v1/portfolio/ssi/accounts?session_id=...` dùng session/token server-side để trả danh sách `accountNo/accountType`; UI cho chọn sub-account trước khi import. Chỉ bật khi live session đã được xác minh. |
| SSI Trading credential/OTP boundary | Đã có fixture/API + repository DB; live token persistence, expiry và refresh đã nối | 4 khóa nhập qua UI, Fernet ciphertext, SQLAlchemy persistence với một credential active/user/service, session metadata OTP riêng; endpoint live exchange parse access/refresh token và expiry (`expiresAt`/`expiresIn`), lưu mã hóa và có refresh endpoint server-side. Token mapping/payload vẫn chỉ bật sau khi xác nhận SSI/SDK. |
| Trading provider normalization | Đã có port + normalizer | `TradingProvider` cho balance/positions/orders; normalizer đã hỗ trợ shape SSI Trading đã xác minh (`data.equity[]`, `symbol`, `quantity`, `costPrice`, `accountNo`) và giữ alias wire-format trong adapter boundary. |
| Realtime event boundary | Đã có fixture/test oracle | `QuoteEvent`, `RealtimeEventStore` chống duplicate event và không ghi đè `price_bars`; SSI WebSocket channel chưa xác minh. |
| Portfolio ledger + phân tích | Đã có fixture/API/UI | Append-only transaction model, average cost, realized/unrealized PnL, weight và HHI; oracle tests đã thêm. |
| Market/asset/portfolio UI | Đã có | Dashboard 50 mã, quote polling `/market/quotes` 10 giây với freshness/channel, candlestick + volume, technical/fundamental cards, portfolio allocation/PnL, responsive CSS. |
| Normalized SQLAlchemy/Alembic schema | Đã dựng, chưa nghiệm thu DB | Migration `backend/alembic/versions/0001_ssi_market_portfolio.py`; gồm quote events/fundamentals, market revisions/features và portfolio ledger/snapshots; offline SQL đã sinh thành công, chưa chạy trên PostgreSQL thật. |
| Frontend verification | Đạt trên fixture | TypeScript lint, Vitest và Vite production build đạt; browser smoke xác nhận Market 50 mã, quote channel/freshness, Asset chart, Portfolio PnL/HHI và credential/OTP UI. |
| Live session reuse regression | Đạt | FCData session cache trong `sessionStorage` được dùng chung bởi Market/Asset theo `expires_at`; frontend Vitest và production build tiếp tục đạt sau khi nối live Asset/Portfolio. |
| SSI Auth/Market/Trading v3 contract boundary | Đã cập nhật; có session live riêng cho FCData/Trading | `SsiEndpointMap` dùng API server v3 và Data/Stream paths đã xác minh; FCData có session server-side không OTP, Trading có OTP session; account discovery, balance, positions, maxBuySell, ppmmrAccount, orderBook, indexList và indexSummary đã map theo portal với contract tests. Adapter xử lý `expiresAt` theo Unix milliseconds (đồng thời tương thích seconds), OTP response SMS/Email không có `transactionId`, và FCData gửi đúng tham số/date; các lệnh mutate vẫn chủ động khóa. |
| SSI market response normalization | Đã có boundary + test | `ssi_normalizers.py` chuẩn hóa securities summary, OHLC và quote về domain model; chấp nhận response mảng thuần hoặc bọc `data`, nhận đúng tên trường OHLC trong tài liệu (`tradingDate`, `openPrice`, `highPrice`, `lowPrice`, `closePrice`) và khối lượng `totalMatch`, kiểm tra timestamp/decimal/volume, bỏ row thiếu định danh và từ chối payload malformed. Live FCData đã smoke-test với credential hệ thống. |
| SSI FCData live Market slice | Đã nối và smoke-test live | `/market` tự tạo FCData session server-side, tải security master SSI và `/market/ssi/quotes` tổng hợp đúng 50 mã cổ phiếu phổ biến cấu hình versioned với concurrency giới hạn và retry lỗi tạm thời; không yêu cầu người dùng nhập Market credential. Smoke test ngày 2026-09-13: session `authenticated`, 50 securities và 50 quotes thật. Giá summary thật được chuẩn hóa trước khi hiển thị; endpoint giờ từ chối rõ ràng nếu quote/security master không đủ 50 mã thay vì âm thầm trộn dữ liệu ngoài allow-list. Lịch sử dùng `securitiesSummary` phân trang và đã xác minh FPT/VCB từ ngày đầu dữ liệu đến phiên gần nhất. OHLC intraday vẫn giữ riêng để tiếp tục xác minh entitlement/response của SSI. |
| SSI FCData live Asset slice | Đã nối và smoke-test live | `/market/ssi/asset/{ticker}` và Asset UI dùng history từ `securitiesSummary`, vẽ candlestick/volume và tính SMA20/50/200 + return; smoke test FPT 4.919 dòng (2006/12/13–2026/09/11), VCB 4.292 dòng (2009/06/30–2026/09/11). Fundamentals không có contract portal thì hiển thị null/ghi chú, không dùng fixture giả trong live path. |
| SSI Trading live Portfolio read path | Đã nối API/UI, chờ credential/OTP người dùng | `/portfolio/ssi/overview` đọc balance/positions bằng Trading session sau OTP, truyền `clientId` từ ConsumerID server-side, chuẩn hóa và tính PnL/weight/HHI ở backend; UI có nút xem live và nút lưu snapshot tách biệt. Trading routes dùng `get_settings().ssi_live_enabled`, tránh sai trạng thái do `.env` không nằm trong `os.environ`. |
| Structured Market Query (LLM-off) | Đã có baseline P0a | `/api/v1/query` dùng rule router xác định ticker/metric, đọc qua `MarketService`, hỗ trợ `context.as_of` cho giá/indicator, từ chối fundamentals snapshot mới hơn cutoff và từ chối `dataset_snapshot_id` không phải snapshot active của provider; trả claim có `available_at`, provider và dataset snapshot; Chat hiển thị answer, claim, trace, snapshot và warnings; câu hỏi không đủ dữ liệu trả `insufficient_evidence`. News/financial routing chưa bật. |
| Gemini text-to-SQL boundary | Đã nối có kiểm soát | `.env` có `GEMINI_API_KEY`, model và giới hạn 15/phút, 500/ngày; adapter có route/planner/final-answer, chỉ chấp nhận SQL `SELECT` read-only, whitelist bảng Market và giới hạn dòng. Khi bật key + database mode, query route dùng Gemini để phân loại, lập kế hoạch và đọc DB; fixture mode vẫn deterministic. Lỗi nội bộ chỉ trả category `gemini_unavailable`/`gemini_rate_limit`, không lộ SQL hay provider detail. |
| Trace/evidence read path | API + schema + persistence boundary đã có | `QUERY_TRACE_MODE=database` ghi trace/claim/source span/occurrence/link vào PostgreSQL qua `trace_repository`; `/api/v1/traces/{trace_id}` và `/api/v1/evidence/{trace_id}` đọc database khi cần, còn fixture mặc định dùng in-process index. Migrations `0003_query_evidence` và `0004_trace_payload` chuẩn hóa dữ liệu, lưu answer/warnings và tránh nhân bản evidence; migration payload dùng batch mode tương thích SQLite. Chưa nghiệm thu trên PostgreSQL thật. |

## Chưa hiện thực

| Hạng mục | Cổng dự kiến | Lý do |
|---|---|---|
| API/worker chạy SSC collection | P0b | Adapter đã có, nhưng orchestration cần ghi `ingestion_runs` và xử lý đúng `complete`/`partial`/`failed`. |
| PostgreSQL persistence chạy thật | P0a/P0b | ORM, migration, cached engine/session factory và SQLite integration checks đã có; vẫn cần dựng PostgreSQL thật, chạy upgrade và kiểm thử constraint trên đúng engine production. |
| MinIO object store | P0b | P0a dùng filesystem port; MinIO sẽ thay implementation này trong profile `full`. |
| Parser PDF và financial tables, rows, columns, cells | P0b | Chưa có mã parser trong milestone hiện tại. Sẽ bắt đầu bằng PyMuPDF sau khi hoàn tất ingestion orchestration và migration. |
| Qdrant, embeddings và retrieval | P1 | Cần parser output và evaluation data đã freeze. |
| Publish dataset snapshot | Đã có nền tảng P0a | `publish_market_snapshot` tạo manifest bất biến, hash/idempotency và liên kết revision/feature build không sao chép rows; đã có regression tests và bootstrap script. Còn thiếu nghiệm thu PostgreSQL và mở rộng manifest cho news/financial ở P0b. |
| Dùng BCTC cho backtest | Chưa đủ policy | Artifact SSC chưa có `available_at` được xác minh, nên chưa thể làm input PIT chính. |
| BKT-0/BKT-1/BKT-2 | Đã có trên fixture + database snapshot | Domain simulator, phí/thuế/slippage, config hash, equity curve, trade audit, API `POST /api/v1/backtests` và UI `/backtest`; BKT-2 dùng tín hiệu MA20 + RSI14 + volatility, chỉ đọc đến phiên trước và khớp ở open phiên kế tiếp. API/UI trả benchmark BKT-0 và excess return khi chạy BKT-1/BKT-2; test có cả trường hợp chưa đủ 20 phiên và fallback equal-weight. Database snapshot scope, checksum/idempotency tests và SQLite bootstrap smoke đã đạt. Còn thiếu benchmark report và PostgreSQL/full-profile E2E. |

## Luồng dữ liệu hiện tại

```text
SSC adapter hoặc SSC manifest
-> kiểm tra PDF và SHA-256
-> filesystem artifact store theo content-addressed key
-> RawArtifact
-> SourceDocument và FinancialReport
-> (P0b kế tiếp) triển khai và nghiệm thu parser PDF
```

Các liên kết sau cố ý chưa có trước P0b: financial facts, evidence spans, dataset snapshots, vector indexes và backtest inputs.

## Quy tắc vận hành SSC

- Giữ concurrency bằng một.
- Không lưu cookies, ViewState, ADF window IDs hoặc row keys.
- Dùng `require_complete=True` khi tuyên bố collection đầy đủ.
- `partial` vẫn là partial: PDF thành công có thể dùng cho nghiên cứu, nhưng không được publish complete snapshot.
- `failed` phải dừng việc enqueue parser phía sau.
- Không suy diễn `available_at` từ fiscal period hoặc `published_at`.

## Nhật ký kiểm thử

| Kiểm tra | Kết quả | Ngày |
|---|---|---|
| Backend unit/integration-style tests | 72 passed, 2 warnings deprecation | 2026-09-13 |
| Targeted Ruff | Passed | 2026-09-10 |
| SQLite database bootstrap | Seed 50 instruments, ingest fixture, publish snapshot, `/market/universe` 50 mã và database backtest thành công | 2026-09-10 |
| Frontend lint/test/build | Passed (`vitest`, TypeScript, Vite); build có cảnh báo bundle ECharts > 500 kB | 2026-09-12 |
| PostgreSQL/Compose Gate B | Chưa chạy được trong môi trường hiện tại vì Docker CLI không có trong PATH | 2026-09-12 |
| Browser smoke | Passed trên `http://localhost:5173` với backend fixture | 2026-09-10 |
| SSC live benchmark trong research bundle | Conditional go: 47/49 PDF được xác minh; 2 attachment HPG rỗng tại nguồn | 2026-08-29 |
| Live smoke test từ repository này | Passed: discovery 15 bản ghi FPT ở trang đầu giới hạn và tải 1 PDF hợp lệ, 4,196,933 bytes | 2026-09-05 |

Smoke test ngày 2026-09-05 dùng `max_pages=1` và chỉ tải một báo cáo. PDF và manifest runtime đã được xóa, không được commit thành fixture hoặc published snapshot.

## Thứ tự triển khai tiếp theo

1. Chạy PostgreSQL thật bằng `infra/compose/docker-compose.core.yml`; init service hiện đã có migration + seed/ingest/publish nhưng chưa thể chạy trong môi trường thiếu Docker. Core profile giữ portfolio fixture cho tới khi có snapshot SSI theo user.
2. Kiểm thử `/ready` ở cả trạng thái chưa migrate và đã publish; sau đó kiểm thử `/market/universe`, `/market/quotes` (freshness/channel), `/market/{ticker}`, `/market/{ticker}/history`, `/portfolio/overview` và credential/OTP redaction trên PostgreSQL.
3. Chốt Gate B: chạy BKT-0/BKT-1 từ database-backed snapshot, checksum/oracle accounting smoke và frontend smoke cùng profile compose.
4. Bổ sung response fixtures/serializer từ SSI portal/SDK, xác nhận mapping bốn khóa vào `apiKey`/`apiSecret`, rồi mới bật live FCData/Trading; không đổi domain schema.
5. Financial PDF parsing/retrieval, MinIO/Qdrant và ingestion worker giữ ngoài nhánh này; không làm chúng chặn SSI market/portfolio vertical slice.
