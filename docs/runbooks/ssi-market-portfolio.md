# Chạy SSI Market và Portfolio

## Local fixture (không cần credential)

1. Cài backend từ `backend/pyproject.toml` và frontend từ `frontend/package.json`.
2. Chạy API tại `http://localhost:8000` và web tại `http://localhost:5173`.
3. Mở `/market`, `/asset/FPT` hoặc `/portfolio`.

Fixture được cố định theo `as_of=2026-09-09T08:00:00Z`, có 50 mã và có thể chạy lặp lại. Dữ liệu fixture phải luôn hiển thị nhãn `fixture`; không dùng fixture để tuyên bố dữ liệu SSI live.

API dùng fixture mặc định. Sau khi migration, seed và ingestion đã hoàn tất, đặt `MARKET_DATA_MODE=database` ở backend để các route Market đọc từ `instruments`, `price_bars`, `quote_events` và `market_fundamentals`. Không bật cờ này trước khi database đã có published universe/revision.

Profile Compose `infra/compose/docker-compose.core.yml` chạy `market-init` một lần
(`alembic upgrade head` rồi seed/ingest/publish snapshot) trước khi khởi động API.
API database profile cố định `MARKET_DATA_SNAPSHOT_ID` để mọi market read và
backtest dùng cùng manifest; `/api/v1/ready` chỉ trả 200 sau khi DB, universe và
published snapshot đều tồn tại.

`POST /api/v1/query` có rule-based Market Query ở LLM-off mode. Ví dụ
`{"question":"RSI của FPT là bao nhiêu?"}` trả `claim` kèm ticker, metric,
`available_at`, provider và `dataset_snapshot_id`. Câu hỏi không xác định được
mã hoặc thuộc news/financial khi provider chưa có sẽ trả `insufficient_evidence`.

Portfolio cũng mặc định ở fixture. Sau khi đã có portfolio snapshot immutable cho user, đặt `PORTFOLIO_DATA_MODE=database`; route `/portfolio/overview` sẽ đọc snapshot/holdings mới nhất theo `X-User-ID` và `as_of`, không gọi Trading action và không tính lại từ raw payload.

Market dashboard đọc metadata từ `/market/universe` và polling `/market/quotes` mỗi 10 giây. Response phải có `channel` và `freshness`; `events` là quote event mới nhất theo từng ticker. Realtime SSI thật chỉ được bật sau khi capture/kiểm thử WebSocket fixture, còn fixture mode dùng `realtime_fixture`.

Snapshot provider từ Trading phải đi qua `normalize_trading_portfolio` rồi `persist_provider_snapshot`. Bản ghi này dùng calculation version `provider-v1:*` và `ledger_through_sequence=0`, nhằm phân biệt dữ liệu account snapshot với transaction ledger nội bộ; không được dùng snapshot provider để suy diễn lịch sử giao dịch.

## Bật lưu credential

Tạo một Fernet key bên ngoài repository và đặt biến môi trường server-side:

```text
CREDENTIAL_ENCRYPTION_KEY=<fernet-key>
CREDENTIAL_STORAGE_MODE=memory
```

UI `/connections` gửi credential theo đúng contract token v3: `API Key`, `API Secret` và `Private Key` cho từng profile `fcdata` hoặc `trading`. Backend chỉ trả fingerprint/trạng thái; không trả secret. Các profile cũ gồm `ConsumerID`, `ConsumerSecret`, `PublicKey`, `PrivateKey` vẫn được đọc tương thích ở server-side. Nếu thiếu master key, API từ chối lưu với `503`.

Credential được mã hóa thành payload JSON version `v2` trong một ciphertext duy nhất; không tách secret thành các bản sao ở session, audit hay request log. Bộ giải mã vẫn đọc payload delimiter `v1` để hỗ trợ xoay phiên bản mà không mất profile cũ.

Trong Compose production-like, đặt `CREDENTIAL_STORAGE_MODE=database` để dùng
`provider_credentials`/`provider_auth_sessions`; local fixture mặc định dùng
memory để không phụ thuộc PostgreSQL chưa migrate.

Trading session:

1. Lưu profile Trading.
2. Bấm bắt đầu phiên OTP. Ở live mode backend gọi `auth/requestOtp` và giữ
   `transactionId` chỉ ở server-side; browser chỉ nhận session ID và trạng thái.
   Đây là policy của ứng dụng; SSI chỉ bắt buộc OTP khi token cần quyền thực
   hiện giao dịch, còn truy vấn read-only có thể không cần OTP.
3. Nhập OTP ở modal riêng.
4. Backend giữ metadata session ngắn hạn trong DB khi bật persistence; OTP không lưu DB/log/response.

Khi access token SSI hết hạn, client gọi endpoint refresh server-side:

```text
POST /api/v1/connections/ssi/trading/sessions/<session_id>/refresh
X-User-ID: <user-id>
```

Refresh token được giải mã chỉ trong backend, token mới được mã hóa lại và
session expiry được cập nhật theo response SSI. Nếu refresh token hết hạn hoặc
SSI từ chối, session phải bắt đầu lại bằng OTP; không gửi token qua browser.

FCData live session không dùng OTP Trading. Khi live mode đã được SSI xác nhận,
khởi tạo token bằng credential FCData đã lưu:

```text
POST /api/v1/connections/ssi/fcdata/sessions
X-User-ID: <user-id>
```

Asset live (lịch sử ngày và chỉ báo tính từ dữ liệu SSI) dùng:

```text
GET /api/v1/market/ssi/asset/FPT?session_id=<session_id>&days=260
X-User-ID: <user-id>
```

Route này không tự suy diễn fundamentals. Khi SSI chưa cấp/không xác minh
contract fundamentals, response trả `fundamentals: null` kèm ghi chú để UI
không hiển thị số liệu giả.

Sau đó dùng `session_id` server-side cho dữ liệu Market, ví dụ:

```text
GET /api/v1/market/ssi/securities-summary?session_id=<session_id>&symbols=FPT,VCB
X-User-ID: <user-id>
```

Frontend lưu riêng `session_id` FCData trong `sessionStorage` cùng thời hạn
nhận từ backend; các trang Market/Asset dùng lại session còn hạn và chỉ xin
session mới khi sắp hết hạn. Token SSI không được lưu ở browser.

Response này chỉ là boundary đọc SSI; dữ liệu chuẩn hóa/persist vào snapshot
Market cần đi qua ingestion pipeline, không ghi raw payload lặp lại vào nhiều bảng.

Import portfolio SSI read-only (chỉ dùng sau khi đã xác minh mapping credential và
được cấp quyền sandbox/production):

Nếu chỉ cần xem dữ liệu hiện tại mà chưa muốn ghi PostgreSQL, dùng route đọc
live dưới đây. Route này đọc balance/positions song song, tính PnL/tỷ trọng/HHI
ở backend và trả cùng shape `PortfolioOverview`; không tạo snapshot hay ledger:

Đính chính 2026-10-04: không ghi snapshot tài khoản/ledger vào DB khi chỉ xem,
nhưng có thể ghi capture debug cục bộ chứa dữ liệu tài chính riêng tư.
Cash/Margin được đọc riêng; phái sinh giữ trường nguồn riêng và không áp phép
định giá cổ phiếu. Quy tắc nguồn, thời gian, phép tính và lưu snapshot mới ở
[runbook đối soát Danh mục](portfolio-data-accuracy.md).

```text
POST /api/v1/portfolio/ssi/overview
X-User-ID: <user-id>
{
  "session_id": "<authenticated-session>",
  "account_no": "003C123888"
}
```

Chỉ sau khi người dùng xác nhận mới gọi `/portfolio/import/ssi` để lưu một
snapshot bất biến. Snapshot provider không được dùng như lịch sử giao dịch.

Sau khi OTP session ở trạng thái `authenticated`, có thể khám phá các tiểu khoản
trước khi import:

```text
GET /api/v1/portfolio/ssi/accounts?session_id=<authenticated-session>
X-User-ID: <user-id>
```

Response chỉ gồm `account_no` và `account_type`; access token vẫn chỉ ở server.
Chọn một `account_no` từ response rồi gọi import bên dưới.

```text
POST /api/v1/portfolio/import/ssi
X-User-ID: <user-id>
{
  "session_id": "<authenticated-session>",
  "account_no": "003C123888"
}
```

Route yêu cầu `SSI_LIVE_ENABLED=true`, session phải có access token trạng thái
`authenticated`, và database phải được seed instrument. Token không bao giờ đi
qua browser response; fixture session (`authenticated_fixture`) bị từ chối.

## Persistence

```powershell
cd backend
alembic upgrade head
python scripts/seed_market_universe.py --apply --database-url "$env:DATABASE_URL"
python scripts/ingest_market_fixture.py --database-url "$env:DATABASE_URL" --ticker FPT --start 2026-09-01T08:00:00+00:00 --end 2026-09-09T08:00:00+00:00
```

Migration `0001_ssi_market_portfolio` và `0002_dataset_snapshots` tạo các nhóm bảng chuẩn hóa:

- `instruments` và `universe_*`: metadata/inclusion một lần;
- `market_data_revisions` → `price_bars`: lịch sử append-only theo revision;
- `market_feature_builds` → `market_features`: chỉ báo versioned;
- `portfolios` → `portfolio_transactions` → `portfolio_snapshots`/`holding_snapshots`: ledger là nguồn sự thật;
- `provider_credentials`/`provider_auth_sessions`: ciphertext và session metadata,
  gồm transaction ID OTP (không phải OTP), không có plaintext key/OTP. Mỗi
  user/service chỉ có một credential active; bản cũ được revoke. Migration
  `0005_otp_transaction_id` bổ sung trường này cho database đã tồn tại.
- `dataset_snapshots` + association tables: manifest/hash và liên kết revision/feature build, không sao chép lại bars hoặc feature rows.

Seed chỉ tạo `popular-50` version 1 khi hash khớp; không cập nhật ngầm instrument hoặc revision đã tồn tại. Thử seed lặp lại phải trả `0` insert. Nếu metadata provider thay đổi, tạo universe/revision version mới thay vì sửa bản published.

`ingest_market_fixture.py` ghi historical bars, fundamentals snapshot và quote event theo revision/hash; chạy lại cùng khoảng thời gian là idempotent. Khi thay fixture bằng SSI FCData, giữ nguyên ingestion port và thay provider/serializer sau khi contract fixture được SSI xác nhận.

## Chuyển sang SSI live

Chỉ bật live sau khi có contract fixture response từ SSI Developer Portal/SDK, mapping bốn khóa được SSI xác nhận và có quyền sandbox/entitlement. Auth/Market v3 và Stream host (`wss://stream.ssi.com.vn`) đã được ghi trong `SsiEndpointMap`; nếu SSI cấp path phiên bản cho SDK thì đặt `SSI_STREAM_URL` đúng giá trị đó. Account-info, balance và positions đã có endpoint/serializer contract, còn orders vẫn bị khóa cho tới khi có schema fixture. Cập nhật mapping cùng serializer/contract test; không thay đổi domain hoặc schema canonical.

Cấu hình live chỉ gồm cờ bật và tùy chọn override mapping legacy, không chứa credential người dùng. Mặc định adapter dùng `api_key -> apiKey` và `api_secret -> apiSecret` theo tài liệu v3. Chỉ đặt hai biến mapping khi SSI/SDK xác nhận profile legacy cần ánh xạ khác:

```text
SSI_LIVE_ENABLED=false
SSI_FCDATA_API_KEY=
SSI_FCDATA_API_SECRET=
SSI_API_BASE_URL=https://api.ssi.com.vn
SSI_STREAM_URL=wss://stream.ssi.com.vn
SSI_API_KEY_FIELD=
SSI_API_SECRET_FIELD=
```

Để trống mapping sẽ dùng contract mặc định; live vẫn bị khóa nếu
`SSI_LIVE_ENABLED=false` hoặc chưa có entitlement/contract fixture. Không đặt
`ConsumerID` hoặc secret cụ thể vào `.env`; các giá trị đó phải được nhập tại `/connections` theo
từng user và mã hóa ở backend.
