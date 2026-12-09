"""Run the integrated web query and financial R2 from this checkout."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from bootstrap import config
from releases import default_release, load_release, serving_environment


def linux_artifacts(value: str, distro: str) -> str:
    normalized = value.replace("\\", "/")
    folded = normalized.casefold()
    if folded.startswith("//wsl.localhost/") or folded.startswith("//wsl$/"):
        parts = normalized.lstrip("/").split("/", 2)
        if len(parts) != 3 or not parts[2]:
            raise ValueError("Invalid WSL artifact path")
        if parts[1].casefold() != distro.casefold():
            raise ValueError("News artifacts belong to another WSL distro; configure a local path")
        return "/" + parts[2]
    if normalized.startswith("//"):
        raise ValueError("Unsupported network artifact path; configure a Linux path")
    if len(normalized) >= 3 and normalized[1:3] == ":/" and normalized[0].isalpha():
        return "/mnt/" + normalized[0].lower() + normalized[2:]
    return value


def configure(repo: Path, runtime: Path, financial: bool, descriptor: Path | None = None) -> dict:
    backend = repo / "backend"
    if not (backend / "app/main.py").is_file():
        raise ValueError("Main backend source is missing")
    os.chdir(backend)
    sys.path.insert(0, str(backend))
    os.environ["PYTHONPATH"] = str(backend)
    from app.core.config import Settings, split_csv

    base = Settings()
    cfg = config(runtime)
    frontend_port = cfg["frontend_port"]
    os.environ.setdefault(
        "OPERATIONS_STATUS_DIR", str(base.operations_status_dir or repo / ".runtime/operations-status")
    )
    os.environ.update(
        QUERY_ROUTER_MODE="ai",
        MARKET_QUERY_ENGINE="text_to_sql",
        API_PORT=str(cfg["backend_port"]),
        CORS_ORIGINS=",".join(dict.fromkeys((
            *split_csv(base.cors_origins),
            f"http://127.0.0.1:{frontend_port}",
            f"http://localhost:{frontend_port}",
        ))),
        QUERY_SYNTHESIS_ENABLED="true",
        QUERY_MIXED_FINANCIAL_ENABLED=str(financial).lower(),
        TELEGRAM_ENABLED="false",
        NEWS_ARTIFACT_DIR=linux_artifacts(base.news_artifact_dir, cfg["distro"]),
        FINANCIAL_REPORTS_ENABLED=str(financial).lower(),
        FINANCIAL_REPORTS_UNIFIED_CHAT_ENABLED=str(financial).lower(),
        FINANCIAL_REPORTS_PREWARM=str(financial and cfg["prewarm"]).lower(),
        FINANCIAL_REPORTS_EXPLICIT_FAST_PATH=str(financial and cfg["explicit_fast_path"]).lower(),
        FINANCIAL_REPORTS_TARGETED_RETRY=str(financial).lower(),
    )
    if financial:
        home = cfg["home"]
        release = load_release(home, descriptor)
        baseline = default_release(home)
        # A newly activated catalog must be ready when its first user asks a
        # financial question. The original cold-start option remains for R2.
        if release != baseline:
            os.environ["FINANCIAL_REPORTS_PREWARM"] = "true"
            if base.financial_reports_worker_cpu_threads is None:
                os.environ["FINANCIAL_REPORTS_WORKER_CPU_THREADS"] = "2"
        os.environ.update(
            FINANCIAL_REPORTS_BUNDLE=release["bundle"],
            FINANCIAL_REPORTS_EXACT_INDEX=release["exact_index"],
            FINANCIAL_REPORTS_EXACT_INDEX_SHA256=release["exact_index_sha256"],
            FINANCIAL_REPORTS_SOURCE_HISTORY=str(home / "state/report-sources.sqlite3"),
            FINANCIAL_REPORTS_LEGACY_BUNDLE=baseline["bundle"],
            FINANCIAL_REPORTS_LEGACY_EXACT_INDEX=baseline["exact_index"],
            FINANCIAL_REPORTS_LEGACY_EXACT_INDEX_SHA256=baseline["exact_index_sha256"],
            FINANCIAL_REPORTS_PYTHON=str(home / "worker-python"),
            SENTENCE_TRANSFORMERS_HOME=str(cfg["embedding_cache"]),
            TIKTOKEN_CACHE_DIR=str(cfg["tokenizer_cache"]),
        )
        os.environ.update(serving_environment(release))
        explicit = getattr(base, "financial_reports_gemini_api_key", None)
        key = explicit.get_secret_value().strip() if explicit is not None else ""
        if not key and cfg["gemini_env"] and cfg["gemini_env"].is_file():
            from dotenv import dotenv_values
            private = dotenv_values(cfg["gemini_env"], interpolate=False)
            key = private.get("GEMINI_API_KEY") or ""
        key = key or base.gemini_api_key
        if not key and base.gemini_pool_enabled:
            key = next((getattr(base, f"gemini_pool_key_{i}").get_secret_value().strip()
                        for i in range(1, 6)
                        if getattr(base, f"gemini_pool_key_{i}").get_secret_value().strip()), "")
        if not key:
            raise ValueError("Financial Gemini credentials are not configured")
        os.environ["FINANCIAL_REPORTS_GEMINI_API_KEY"] = key
    effective = Settings()
    for field in ("market_data_mode", "news_mode", "news_retrieval", "news_use_qdrant", "news_llm_ranking", "llm_enabled", "gemini_model"):
        if getattr(base, field) != getattr(effective, field):
            raise ValueError("A non-financial service mode changed")
    return {
        "repo": str(repo), "financial_reports_enabled": financial,
        "backend_port": effective.api_port,
        "query_router_mode": effective.query_router_mode,
        "query_synthesis_enabled": effective.query_synthesis_enabled,
        "market_query_engine": effective.market_query_engine,
        "query_mixed_financial_enabled": effective.query_mixed_financial_enabled,
        "financial_reports_prewarm": effective.financial_reports_prewarm,
        "market_data_mode": effective.market_data_mode, "news_mode": effective.news_mode,
        "news_retrieval": effective.news_retrieval, "news_use_qdrant": effective.news_use_qdrant,
        "llm_enabled": effective.llm_enabled, "gemini_model": effective.gemini_model,
        "gemini_turn_timeout_seconds": effective.gemini_pool_turn_timeout_seconds,
        "telegram_enabled": False, "public_tunnel_started": False,
        "periodic_workers_started": False, "env_file_written": False,
        "market_collector_autostart": effective.market_auto_enabled and effective.market_data_mode in {'live','database'},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve", "check"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--financial", choices=("true", "false"), required=True)
    parser.add_argument("--release", type=Path)
    args = parser.parse_args()
    runtime = Path(__file__).resolve().parent
    descriptor = args.release.resolve(strict=True) if args.release is not None else None
    report = configure(args.repo.resolve(), runtime, args.financial == "true", descriptor)
    if args.mode == "check":
        from app.core.config import Settings
        from alembic.config import Config
        from alembic.migration import MigrationContext
        from alembic.script import ScriptDirectory
        from sqlalchemy import create_engine

        scripts = ScriptDirectory.from_config(Config("alembic.ini"))
        expected = set(scripts.get_heads())
        engine = create_engine(Settings().database_url, connect_args={"connect_timeout": 5})
        with engine.connect() as connection:
            report["postgresql_version"] = connection.exec_driver_sql("show server_version").scalar_one()
            heads = set(MigrationContext.configure(connection).get_current_heads())
        if heads != expected:
            print("Database schema differs from this checkout. Run alembic upgrade head on the configured database.",
                  file=sys.stderr)
            raise SystemExit(1)
        report["migration_heads"] = sorted(heads)
        print(json.dumps(report, ensure_ascii=False))
    else:
        import uvicorn
        uvicorn.run("app.main:app", host="127.0.0.1", port=report["backend_port"], workers=1,
                    access_log=False, use_colors=False)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Main runtime failed (" + type(error).__name__
              + "). Check dependencies and local configuration; no credentials are printed.", file=sys.stderr)
        raise SystemExit(1) from None
