# SSI Market Data va SSI Trading/Portfolio: nghien cuu va thiet ke

Cap nhat: 2026-09-13

## Pham vi va nguon

Kenh market dung SSI FastConnect **FCData** (read-only). Kenh portfolio dung SSI FastConnect **Trading** (account-scoped, co the tao tac giao dich neu mo rong). Tai lieu goc can doi chieu khi cap nhat SDK/API:

- SSI Developer Portal: <https://developers.ssi.com.vn/docs/>
- Cac nhom tai lieu da thay tren portal: Auth, Data, Trading, Stream; tutorial ve OHLC, securities, balance, WebSocket Market Data va WebSocket Trading.

Repository khong hard-code khoa cua SSI va khong dua khoa ca nhan vao `.env`. `.env` chi chua URL/feature flag cua server. Moi user tao mot credential profile tren UI; backend ma hoa truoc khi luu.

## Contract da chot

### FCData (market)

- Credential: `ConsumerID`, `ConsumerSecret`, `PublicKey`, `PrivateKey`.
- API server v3: `https://api.ssi.com.vn`; Auth la `POST /api/v3/auth/token`, refresh la `POST /api/v3/auth/refresh`, va OTP challenge la `POST /api/v3/auth/requestOtp`.
- Token request dung JSON `apiKey`, `apiSecret`; co the kem `otp` va `transactionId`. Portal ghi ro OTP can cho token co quyen thuc hien giao dich, con token chi truy van data/trading read-only co the khong kem OTP. Ung dung van duy tri OTP session rieng cho Trading theo chinh sach bao mat cua de tai. Token response co `accessToken`, `refreshToken`, `expiresAt`, `refreshExpiresAt`; adapter khong expose cho browser.
- REST dung cho historical OHLC, security master, index/market summary va cac truy van theo khoang thoi gian.
- WebSocket Stream dung cho latest trade/quote/order-book khi co account va entitlement tuong ung.
- Moi mau du lieu phai gan `provider`, `source_revision`, `event_time`, `available_at`, `timezone`, `adjustment_type`.
- Response SSI khong duoc ghi truc tiep vao bang canonical: `ssi_normalizers.py` chi chap nhan row hop le va chuyen sang `Instrument`, `PriceBar`, `QuoteEvent`; row thieu gia/thoigian bi tu choi de tranh snapshot khong day du.

### Portal contract audit (2026-09-13)

The official Developer Portal's generated Market Data index currently exposes
`masterData`, `securitiesByBoard`, `securitiesSummary`, `ohlc`, `indexList`, and
`indexSummary`. It does not list a separate fundamentals, advanced-fundamentals,
or technical-indicator endpoint. Fundamentals therefore remain optional and
are never fabricated. Technical indicators are derived deterministically from
the immutable OHLCV history, with a calculation version retained for
reproducibility.

`masterdata` is the daily ceiling/floor/reference-price contract and accepts
`from`, `to`, `pageIndex`, and `pageSize`; the adapter exposes it without using
it as a silent fallback because provider entitlements can reject this route.
`securitiesSummary` has a small default page. The live adapter explicitly walks
`pageIndex`/`pageSize`, deduplicates by trading date, and sorts ascending before
calculating indicators; the live smoke test confirms thousands of daily rows
for long-lived symbols rather than only the default ten rows.

### Trading (portfolio)

- Credential cung bo 4 khoa nhu FCData nhung thuoc account cua tung user.
- Trading session bat dau bang credential profile, nhung bi treo o trang thai `otp_required` cho den khi user nhap OTP trong mot form rieng.
- OTP khong luu DB, khong log, khong gui qua LLM va khong tra ve client khac. Chi metadata session (status, expiry, attempt count) duoc luu de song qua restart; session OTP co TTL ngan (mac dinh 120 giay), retry limit va bi thu hoi khi dung sai qua nguong.
- Access/refresh token chi nam trong server-side encrypted session cache; expiry duoc doc tu `expiresAt`/`expiresIn` cua token response (neu contract cung cap), khi het han phai refresh hoac xac thuc lai. Khong dat token vao localStorage.
- MVP chi doc portfolio/balance/positions/orders; khong co route dat/huy lenh.

Smoke contract check (2026-09-13): with a valid token, `GET /api/v3/account/info`
returns account objects containing `accountNo` and `accountType`. The balance
and position routes reject account numbers that do not belong to the token with
HTTP 403, so the UI now discovers accounts first and only enables live portfolio
read/import after the user selects an authorized account. This avoids shipping a
hard-coded account number or accidentally mixing users' portfolios.

### Endpoint mapping

Portal SSI cung cap API reference va SDK wrappers; adapter trong code luu endpoint mapping trong mot cho va khong tu dong thu cac path khac. Da xac minh v3 co cac Data REST path `securitiesByBoard`, `securitiesSummary`, `indexList`, `indexSummary`, `ohlc` duoi `/api/v3/data`; OHLC dung `symbol`, `from`, `to`, `timeFrame` (co `pageIndex`, `pageSize` tuy chon). Developer Portal cong bo stream host `wss://stream.ssi.com.vn`; SDK co the provision them path phien ban, vi vay adapter cho phep override `SSI_STREAM_URL` thay vi tu dong doan path. Can access token truoc khi ket noi. Khi cap nhat portal, sua mapping + contract test, khong sua domain/UI.

Portal cung mo ta ro ba nhom kenh streaming: `F:STOCK` cho du lieu co phieu,
`F:INDEX` cho chi so va `F:DERIVATIVE` cho phai sinh; trading streaming dung
`T:ORDER`, `T:ACCOUNT`, `T:POSITION`. Server gui heartbeat moi 30 giay va client
phai tra `pong`. Vì envelope subscribe/version SDK chua co fixture wire trong
repository, `SsiRealtimeClient` nhan envelope da xac minh tu caller va khong tu
doan payload; day la chu y co tinh de khong ghi sai contract SSI.

REST response headers can duoc theo doi cho rate limit: `X-RATELIMIT-LIMIT`,
`X-RATELIMIT-REMAINING`, `X-RATELIMIT-RESET`. Worker live nen gioi han dong
thoi, retry co backoff va khong retry vo han khi SSI tra 401/403.

| Nhom | Capability | Adapter method | Persistence |
|---|---|---|---|
| Auth | token | `SsiAuthClient.issue_token` | token cache, khong phai business fact |
| FCData | security master | `MarketDataProvider.list_instruments` | `instruments` + revision |
| FCData | historical OHLC | `MarketDataProvider.history` | `market_data_revisions`, `price_bars` |
| FCData/Stream | realtime quote | `MarketDataProvider.latest` / stream consumer | append quote events, latest la view |
| Trading | OTP challenge | `TradingProvider.start_session` | session status, khong luu OTP |
| Trading | account info / balance | `SsiTradingClient.account_info` / `TradingProvider.balance` | snapshot tai thoi diem |
| Trading | positions | `TradingProvider.get_positions` | raw snapshot + normalized holdings |
| Trading | orders/fills | `TradingProvider.get_orders` | append-only external events |

## Universe 50 ma

MVP pin mot universe 50 ma thanh mot versioned config. Day khong phai tuyen bo "50 ma pho bien nhat" vinh vien; moi lan cap nhat phai co `universe_version`, tieu chi, ngay hieu luc va hash. FCData security master la nguon chinh de kiem tra ma dang active.

Universe hien tai trong code gom cac ma thanh khoan/lon pho bien tren HOSE/HNX/UPCOM: FPT, VCB, VIC, VHM, HPG, SSI, VND, VCI, HCM, MBB, ACB, TCB, VPB, CTG, BID, STB, VRE, MSN, MWG, PNJ, SAB, GAS, PLX, POW, VNM, GMD, REE, KDH, NVL, PDR, DIG, CEO, DXG, KBC, BCM, DGC, DPM, DCM, VIX, SHB, EIB, OCB, TPB, VIB, HDB, LPB, VCG, VHC, BVH.

Lich su va realtime khong duoc tron vao mot cot "current_price": lich su la append-only bar/event co event time; latest la view/materialized cache co the rebuild tu event. UI doc cung mot response contract nen khong biet nguon la fixture hay SSI.

## Mo hinh du lieu khong du thua

Nguyen tac:

1. `instruments` la danh muc duy nhat cho ticker/exchange/company. Moi bang khac dung `instrument_id`, khong lap ticker.
2. `market_data_revisions` la provenance/revision. `price_bars` chi giu gia tri cua mot revision; unique `(revision_id, instrument_id, timeframe, ts)`.
3. `market_features` la output co version cua mot build; khong tinh MA/RSI/MACD tai tung agent hay luu lai trong quote.
4. `quote_events` la event log realtime append-only. Moi event co `provider`, `event_id`, `instrument_id`, `event_time`, `available_at`; unique key ngan duplicate khi reconnect. Gia hien tai trong UI la projection tu event/bar, khong phai mot cot su that ghi de. `RealtimeEventStore` trong fixture la test oracle cho quy tac nay.
5. `market_fundamentals` la snapshot revision theo `(provider, instrument_id, as_of, revision_hash)`. Chi so co the thay doi theo lan cong bo nen khong ghi de snapshot cu; ten cong ty/nganh van chi nam o `instruments`.
6. Portfolio la ledger: `portfolio_transactions` la source of truth; `holding_snapshots` va `portfolio_snapshots` chi la ket qua tinh tai `as_of`, pin `ledger_hash`. `provider_account_no` nam mot lan tren `portfolios`; snapshot/holding chi tham chieu portfolio de khong lap so tai khoan.
7. Credential profile chi giu ciphertext va metadata; khong lap secret trong session, audit log hay request JSON.
8. Raw SSI payload neu can audit nam trong object store theo hash; DB chi giu hash/URI/status, khong nhan ban JSON payload vao nhieu bang.

### Schema chinh

```text
users 1--n provider_credentials 1--n auth_sessions
users 1--n portfolios 1--n portfolio_transactions
instruments 1--n price_bars
market_data_revisions 1--n price_bars
portfolios 1--n portfolio_snapshots 1--n holding_snapshots
```

`provider_credentials` co `service = fcdata|trading`, `ciphertext`, `key_version`, `fingerprint`, `last_validated_at`, `revoked_at`; unique `(user_id, service, fingerprint)` va unique partial `(user_id, service)` khi `revoked_at IS NULL`. Khong co cot plaintext cho bat ky khoa nao; credential cu chi ton tai de audit o trang thai revoked.

`auth_sessions` co `service`, `status`, `expires_at`, `access_token_ciphertext`, `refresh_token_ciphertext`, `otp_attempts`, `last_error`; OTP chi la input tam thoi trong memory cua request handler/worker, con token neu co chi luu ciphertext.

`portfolio_transactions` co `external_id` unique theo portfolio, `sequence_no` tang dan, `type`, cac cot nullable co check theo type. Sua giao dich bang correction entry, khong update lich su.

## Realtime va historical ingestion

- Historical job chay theo `(universe_version, timeframe, start, end)`, idempotent theo revision/hash va co data-quality checks OHLC.
- Realtime stream chi cap nhat event store/cache; `SsiRealtimeClient` giu token server-side, gui subscription envelope do deployment cau hinh, reconnect voi exponential backoff va subscribe lai sau mat ket noi; khong tu dien gia khi co gap. Khong bat stream production cho den khi co fixture wire tu SSI/SDK.
- `available_at` khac `event_time`; bar chi duoc dung cho query/backtest khi `available_at <= as_of`.
- Market feature build phai ghi input revision set hash, config hash, code commit; output cu khong bi ghi de.
- Quote stream phai ghi `event_id` bat bien theo provider; projection latest co the rebuild tu event log, nen reconnect khong tao ban ghi trung va khong ghi de OHLC lich su.
- Quote polling FCData gio gioi han concurrency va retry toi da hai lan cho loi tam thoi; neu van thieu bat ky ma nao trong allow-list 50, API tra loi ro rang thay vi tra bo du lieu khong day du.

## Bao mat va van hanh

Cap nhat doi soat 2026-10-04: xem [bao cao SSI thuc te](portfolio-ssi-contract-audit.md) va [runbook Danh muc](../runbooks/portfolio-data-accuracy.md). Capture debug hien luu financial/account data rieng tu (chi loai credential/token), khong phai full payload da an danh. Cash/Margin khong duoc gop ngầm; PPMMR co `clientId` tuy chon va cac tong quan sat khac nhau theo tieu khoan.

- Browser chi gui credential qua HTTPS toi backend; backend xoa credential khoi object request sau khi encrypt.
- Production dung KMS/secret manager cho master key. Local phai co `CREDENTIAL_ENCRYPTION_KEY` ngoai repository; neu thieu thi endpoint luu credential bi tu choi.
- Khong log header Authorization, request body co secret, OTP, token hay full portfolio.
- Trading read-only scope la mac dinh. Orders/fills chi duoc doc de audit danh muc; dat/huy lenh la capability khac, can confirmation va audit rieng, chua nam trong MVP.
- Metrics can co: auth success/fail, OTP challenge/verify, provider latency, quote freshness, stream reconnect, snapshot age; khong gan user secret vao labels.

## Cach kiem chung voi SSI

Truoc khi bat live:

1. Tao contract fixture tu response mau trong portal/SDK va test serializer.
2. Dung sandbox/entitlement cua SSI de xac minh token, OTP challenge, balance, positions va stream.
3. Chay 50-ma historical smoke va so sanh row count/checksum.
4. Chay reconnect stream va kiem tra khong duplicate event.
5. Xac minh UI khong nhan token va DB khong co plaintext secret.

Neu endpoint/payload tren portal khac mapping hien tai, chi can sua `SsiEndpointMap` va provider serializer; schema/domain contract giu nguyen.

## Trang thai xac minh portal (2026-09-12)

### Kiem tra SDK Python chinh thuc (2026-09-13)

Package `ssi-sdk` 3.2.1 tren Developer Portal xac nhan `TokenRequest` chi gui
`apiKey` va `apiSecret` (kem `otp` hoac `transactionId` khi can); `client_id`
duoc dung cho cac request Trading/Portfolio nhu tham so `clientId`, khong phai
la truong thay the cho `apiKey`. SDK `Config` nhan `client_id`, `api_key`,
`api_secret`, `private_key`; `public_key` khong duoc dung trong luong Auth v3.
Vi vay adapter khong tu dong map `ConsumerID` vao `apiKey` khi da co cap API
key rieng; cac truong Consumer/Public/Private chi duoc giu de tuong thich voi
ho so legacy va phai co xac nhan tu SSI neu dung thay cho SDK profile.
Voi Portfolio, `client_id` duoc truyen rieng trong query cua `accountBalance`
va `position` (tham so `clientId`); adapter da truyen gia tri nay tu
`ConsumerID` cua credential Trading.

Da xac minh contract Auth/Market v3 va host Stream tu SSI Developer Portal. Trang API Keys cho biet token Market dung JSON `apiKey` + `apiSecret`, response co `expiresAt` dang Unix milliseconds (adapter van tuong thich seconds); token Trading co the them `otp` hoac `transactionId`. `requestOtp` co hai dang response hop le: SMS/Email co the chi tra `message`, con Mobile Approval tra them `transactionId` (hieu luc 30 giay). Adapter da ho tro ca hai dang OTP va ca ISO/Unix expiry.

Portal van dung ten `apiKey`/`apiSecret` trong khi profile duoc cap cho ung dung dung bon truong `ConsumerID`, `ConsumerSecret`, `PublicKey`, `PrivateKey`; tai lieu dang co chua xac nhan truong nao map vao `apiKey`/`apiSecret`, cung chua noi ro PublicKey/PrivateKey co dung de ky request hay khong. Adapter mac dinh dung contract `apiKey`/`apiSecret` khi profile da co hai truong nay; voi profile legacy, server phai khai bao mapping ro rang sau khi SSI/SDK xac nhan. Khong gui live neu mapping/entitlement chua duoc xac nhan.

Da xac minh cac contract Trading read-only sau tren portal:

- `GET /api/v3/account/info`: tra danh sach `{accountNo, accountType}`; dung de discovery cac tieu khoan CASH/MARGIN/DERIVATIVE.
- `GET /api/v3/trading/position`: `accountNo` bat buoc, `clientId` va `querySummary` tuy chon. Response gom `data.equity[]` (cac truong vi the/so luong nhu `symbol`, `quantity`, `costPrice`, `sellableQuantity`) va nhanh `data.derivative` cho phai sinh.
- `GET /api/v3/trading/accountBalance`: `accountNo` bat buoc, `clientId` tuy chon. Response gom `equity.accountNo`, `accountBalance`, `totalDebt`, `withdrawable`, cac khoan T0/T1/T2 va nhanh `derivative` voi P/L, margin va tien co so.

Adapter da map `accountNo` dung theo portal; balance (bao gom `clientId` tuy chon) va account-info da co contract tests. FCData security master da co endpoint normalized theo board; securities summary dung `symbol/from/to`, OHLC dung date `YYYY/MM/DD` va chi chap nhan timeframe `1m`, `3m`, `5m`, `15m`, `30m`, `1h`, `1d` theo portal. Orders van bi khoa cho den khi co exact request/response fixture. `marketPrice`/`marketValue` khong duoc coi la truong SSI position da xac minh; normalizer se bo sung gia thi truong tu FCData khi phan tich danh muc. Fixture mode van la default; khong co fallback thu path SSI khac.
