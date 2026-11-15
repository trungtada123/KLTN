"""Run a local thesis demo with a fresh database and one sample news snapshot."""

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dotenv import dotenv_values


def seed_demo(database_url: str, artifact_dir: Path) -> str:
    from app.contexts.market.infrastructure.fixture_provider import FixtureMarketDataProvider
    from app.contexts.news.domain.models import NewsDocument
    from app.contexts.news.infrastructure.repository import SqlAlchemyNewsRepository
    from app.db.models import Base, InstrumentRecord
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    as_of = datetime(2026, 10, 2, 12, tzinfo=UTC)
    engine = create_engine(database_url)
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            db.add_all(InstrumentRecord(
                ticker=item.ticker, exchange=item.exchange, company_name=item.company_name,
                currency=item.currency, sector=item.sector,
            ) for item in FixtureMarketDataProvider().list_instruments())
            repo = SqlAlchemyNewsRepository(db, artifact_root=artifact_dir)
            repo.save_documents([
                NewsDocument(
                    id="kltn_demo_hpg_sample", source_id="cafef", source_name="Bản tin mẫu KLTN",
                    source_type="media", origin_group="kltn-fixture",
                    canonical_url="https://cafef.vn/kltn-offline-fixture-hpg.htm",
                    title="Bản tin minh họa: HPG công bố kết quả",
                    text="HPG công bố doanh thu 100 tỷ đồng trong ví dụ giả lập. "
                    "Đây là dữ liệu mẫu để trình diễn, không phải tin thị trường thật.",
                    published_at=as_of - timedelta(hours=2),
                    first_seen_at=as_of - timedelta(hours=1),
                    ingested_at=as_of - timedelta(hours=1),
                    available_at=as_of - timedelta(hours=1),
                    tickers=["HPG"], retention="excerpt",
                ),
            ])
            snapshot = repo.freeze_snapshot(as_of)
            db.commit()
            return snapshot
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "worker-python", "embedding-cache", "tokenizer-cache", "state"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--credential-env", type=Path)
    parser.add_argument("--port", type=int, default=18762)
    args = parser.parse_args()
    bundle, python, embeddings, tokenizer = (
        p.resolve() for p in (args.bundle, args.worker_python, args.embedding_cache,
                              args.tokenizer_cache)
    )
    if not (bundle / "integration/worker.py").is_file() or not python.is_file():
        parser.error("Research bundle or Python 3.11 worker not found")
    if not embeddings.is_dir() or not tokenizer.is_dir():
        parser.error("Local model or tokenizer cache not found")
    key = os.environ.get("FINANCIAL_REPORTS_GEMINI_API_KEY")
    if not key and args.credential_env is not None:
        key = dotenv_values(args.credential_env, interpolate=False).get("GEMINI_API_KEY")
    if not isinstance(key, str) or not key.strip():
        parser.error("Configure the Gemini credential in a private environment")
    state = args.state.resolve()
    try:
        state.mkdir(parents=True)
    except FileExistsError:
        parser.error("Choose a new directory for this rehearsal's demo data")
    backend = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(backend))
    database = f"sqlite:///{(state / 'demo.sqlite3').as_posix()}"
    news = state / "news"
    snapshot = seed_demo(database, news)
    (state / "profile.json").write_text(json.dumps(
        {"api_port": args.port, "news_snapshot": snapshot, "demo_fixtures": True}, indent=2,
    ) + "\n", encoding="utf8")
    print(f"News snapshot for rehearsal: {snapshot}", flush=True)
    os.environ.update(
        FINANCIAL_REPORTS_ENABLED="true", FINANCIAL_REPORTS_PREWARM="true",
        FINANCIAL_REPORTS_UNIFIED_CHAT_ENABLED="true",
        FINANCIAL_REPORTS_BUNDLE=str(bundle), FINANCIAL_REPORTS_PYTHON=str(python),
        FINANCIAL_REPORTS_GEMINI_API_KEY=key.strip(),
        SENTENCE_TRANSFORMERS_HOME=str(embeddings), TIKTOKEN_CACHE_DIR=str(tokenizer),
        DATABASE_URL=database, NEWS_ARTIFACT_DIR=str(news), NEWS_ENABLED="true",
        NEWS_MODE="snapshot", NEWS_RETRIEVAL="bm25", NEWS_LLM_RANKING="false",
        NEWS_USE_QDRANT="false", MARKET_DATA_MODE="fixture", QUERY_TRACE_MODE="fixture",
        QUERY_ROUTER_MODE="ai", QUERY_MIXED_FINANCIAL_ENABLED="true",
        MARKET_QUERY_ENGINE="text_to_sql",
        CREDENTIAL_STORAGE_MODE="memory", LLM_ENABLED="true", SSI_LIVE_ENABLED="false",
        TELEGRAM_ENABLED="false", GEMINI_API_KEY=key.strip(), GOOGLE_API_KEY="",
    )
    os.chdir(backend)
    os.execv(sys.executable, [
        sys.executable, "-B", "-m", "uvicorn", "app.main:app",
        "--host", "127.0.0.1", "--port", str(args.port), "--workers", "1", "--no-access-log",
    ])


if __name__ == "__main__":
    main()
