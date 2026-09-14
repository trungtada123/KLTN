# Backend

The backend is a modular monolith. It exposes the public API and owns all domain calculations. A context is a business boundary, not a deployable microservice.

## Dependency direction

```text
api -> application -> domain
                  ^
infrastructure ----+
```

`domain/` is framework-free. `application/` contains use cases and ports. `infrastructure/` contains PostgreSQL, Qdrant, object-store and provider adapters. API routers only translate HTTP DTOs to application commands.

## Context ownership

| Context | Owner | First responsibility |
|---|---|---|
| market | Member A | typed market query and read-only repository |
| portfolio | Member A | append-only ledger and deterministic PnL |
| backtesting | Member A | snapshot reader and next-session simulator |
| financial | Member B | report parse, table facts and retrieval |

## SSI market/portfolio vertical slice

The fixture implementation is available without external SSI access:

- `GET /api/v1/market/universe`, `/market/{ticker}`, `/market/{ticker}/history`
- `GET /api/v1/portfolio/overview`
- `PUT/GET/DELETE /api/v1/connections/ssi/credentials/{fcdata|trading}`
- `POST /api/v1/connections/ssi/trading/sessions` then `POST .../{session_id}/otp`

The production database schema is defined in `app/db/models.py` and migration
`alembic/versions/0001_ssi_market_portfolio.py`. User SSI keys are accepted only
by the credential API, encrypted with `CREDENTIAL_ENCRYPTION_KEY`, and never
returned to the browser. The Auth/Market v3 endpoint map is recorded from the
official portal. The UI accepts the four SSI-issued fields `ConsumerID`,
`ConsumerSecret`, `PublicKey` and `PrivateKey`; the API also accepts documented
`apiKey`/`apiSecret` aliases for compatibility. Trading account paths remain
read-only and live activation still requires portal/SDK response fixtures.

When both `CREDENTIAL_ENCRYPTION_KEY` and an explicit `DATABASE_URL` are set,
the API uses `SqlAlchemyCredentialVault`: ciphertext and short-lived session
metadata are persisted, while OTP values remain request-only. Without the
master key, credential writes fail with `503`; the fixture UI cannot silently
fall back to plaintext storage.
| news | Member B | snapshot news retrieval and deduplication |
| evaluation | Member B | gold dataset and scoring harness |
| query/evidence/datasets | Both | shared contracts and review required |

Do not import another context's infrastructure package. Cross-context calls go through a port in `application/ports.py` or an API contract.

## Gemini chat (optional)

The chat layer can use Gemini for agent routing and answer wording while the
MarketService remains the data authority. Configure locally (never commit the
key):

```env
LLM_ENABLED=true
GEMINI_API_KEY=...
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_REQUESTS_PER_MINUTE=15
GEMINI_REQUESTS_PER_DAY=500
```

One question reserves up to three provider calls. Generated SQL is restricted
to a single bounded, read-only `SELECT` over the published Market tables.
When the key is absent or the provider is unavailable, the deterministic query
path is used automatically.
