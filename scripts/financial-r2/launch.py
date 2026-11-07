"""Run the main repository with opt-in financial R2, preserving its .env modes."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from bootstrap import EXPECTED, config, digest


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


def configure(repo: Path, runtime: Path, financial: bool) -> dict:
    backend = repo / "backend"
    if not (backend / "app/main.py").is_file():
        raise ValueError("Main backend source is missing")
    os.chdir(backend)
    sys.path.insert(0, str(backend))
    os.environ["PYTHONPATH"] = str(backend)
    from app.core.config import Settings

    base = Settings()
    cfg = config(runtime)
    os.environ.update(
        TELEGRAM_ENABLED="false",
        NEWS_ARTIFACT_DIR=linux_artifacts(base.news_artifact_dir, cfg["distro"]),
        FINANCIAL_REPORTS_ENABLED=str(financial).lower(),
        FINANCIAL_REPORTS_UNIFIED_CHAT_ENABLED=str(financial).lower(),
        FINANCIAL_REPORTS_PREWARM=str(financial).lower(),
        FINANCIAL_REPORTS_EXPLICIT_FAST_PATH=str(financial and cfg["explicit_fast_path"]).lower(),
    )
    if financial:
        home = cfg["home"]
        exact = home / "assets/exact-lookup.json"
        if not exact.is_file() or digest(exact) != EXPECTED["exact-lookup.json"]:
            raise ValueError("Pinned exact index is missing; run Start.ps1/preflight first")
        os.environ.update(
            FINANCIAL_REPORTS_BUNDLE=str(home / "catalog"),
            FINANCIAL_REPORTS_EXACT_INDEX=str(exact),
            FINANCIAL_REPORTS_EXACT_INDEX_SHA256=EXPECTED["exact-lookup.json"],
            FINANCIAL_REPORTS_PYTHON=str(home / "worker-python"),
            SENTENCE_TRANSFORMERS_HOME=str(cfg["embedding_cache"]),
            TIKTOKEN_CACHE_DIR=str(cfg["tokenizer_cache"]),
        )
        explicit = getattr(base, "financial_reports_gemini_api_key", None)
        key = explicit.get_secret_value().strip() if explicit is not None else ""
        if not key and cfg["gemini_env"] and cfg["gemini_env"].is_file():
            from dotenv import dotenv_values
            private = dotenv_values(cfg["gemini_env"], interpolate=False)
            key = private.get("GEMINI_API_KEY") or ""
        key = key or base.gemini_api_key
        if not key:
            raise ValueError("Financial Gemini credentials are not configured")
        os.environ["FINANCIAL_REPORTS_GEMINI_API_KEY"] = key
    effective = Settings()
    for field in ("market_data_mode", "news_mode", "news_retrieval", "news_use_qdrant", "news_llm_ranking", "llm_enabled", "gemini_model"):
        if getattr(base, field) != getattr(effective, field):
            raise ValueError("A non-financial service mode changed")
    return {
        "repo": str(repo), "source": "main repository", "financial_reports_enabled": financial,
        "market_data_mode": effective.market_data_mode, "news_mode": effective.news_mode,
        "news_retrieval": effective.news_retrieval, "news_use_qdrant": effective.news_use_qdrant,
        "llm_enabled": effective.llm_enabled, "gemini_model": effective.gemini_model,
        "telegram_enabled": False, "public_tunnel_started": False,
        "periodic_workers_started": False, "env_file_written": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve", "check"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--financial", choices=("true", "false"), required=True)
    args = parser.parse_args()
    runtime = Path(__file__).resolve().parent
    report = configure(args.repo.resolve(), runtime, args.financial == "true")
    if args.mode == "check":
        from app.core.config import Settings
        from sqlalchemy import create_engine, text
        with create_engine(Settings().database_url, connect_args={"connect_timeout": 5}).connect() as connection:
            report["postgresql_version"] = connection.execute(text("show server_version")).scalar_one()
            heads = connection.execute(text("select version_num from alembic_version")).scalars().all()
        if heads != ["0015_conversation_history"]:
            raise ValueError("Unexpected database schema; migrate separately after review")
        report["migration_heads"] = heads
        print(json.dumps(report, ensure_ascii=False))
    else:
        import uvicorn
        uvicorn.run("app.main:app", host="127.0.0.1", port=8000, workers=1,
                    access_log=False, use_colors=False)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Main runtime failed (" + type(error).__name__
              + "). Check dependencies and local configuration; no credentials are printed.", file=sys.stderr)
        raise SystemExit(1) from None
