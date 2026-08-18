# Workers

Long-running ingestion, evaluation and backtest jobs enter here through `arq`. Workers call application services and never duplicate domain calculations from the API process.
