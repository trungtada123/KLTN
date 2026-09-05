# SSC Ingestion

Implementation status is tracked in `docs/planning/implementation-status.md`.

## P0a

Import only a manifest produced by the frozen SSC adapter after its PDF checks pass. The importer verifies SHA-256, size, PDF markers and workspace-relative paths before copying the file into the FinAgent content-addressed filesystem store.

`partial` SSC batches may import successful PDFs for research, but must not publish a complete dataset snapshot. `failed` batches must not enqueue downstream parsing.

## P0b

The financial parser receives only verified PDFs. It creates a new parse version for every parser/configuration/content combination. Do not infer `available_at` from fiscal period or publication date.

## Controlled live smoke test

Use discovery before a download. It creates no raw PDF artifact:

```powershell
uv run --project backend --extra ingestion python -c "from pathlib import Path; from app.contexts.ingestion.infrastructure.ssc import SSCSourceAdapter; root = Path.cwd(); adapter = SSCSourceAdapter(data_root=root / 'data/raw/financial/ssc', manifest_path=root / 'artifacts/ingestion/ssc-smoke-manifest.jsonl', workspace_root=root, max_pages=1); reports = adapter.search_reports(ticker='FPT', require_complete=False); print(len(reports)); adapter.close()"
```

Use a bounded one-report download only after discovery succeeds. Do not write the resulting artifact into a published dataset snapshot.
