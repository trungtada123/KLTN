# Local Development

1. Copy `.env.example` to `.env`; keep secrets local.
2. Run `./scripts/check_structure.ps1`.
3. Backend: `uv sync --project backend --extra dev`, then `uv run --project backend uvicorn app.main:app --reload --app-dir backend`.
4. Backend tests must run from `backend/` so pytest cannot collect the ignored reference repository: `Push-Location backend; uv run pytest; Pop-Location`.
5. Frontend: install dependencies in `frontend/`, then run `pnpm --dir frontend dev`. The Vite dev server proxies `/api/v1` to `http://127.0.0.1:8000`, so the normal browser URL is `http://localhost:5173` and no cross-origin API URL is needed in fixture mode. Set `VITE_API_BASE_URL` only when the API is hosted elsewhere.
6. Use fixture mode until the first snapshot/migration is reviewed. No provider key is required for unit tests.

Do not run a live crawl into `data/fixtures`. Save downloaded material to an ignored path and create a reviewed manifest before promoting it.
