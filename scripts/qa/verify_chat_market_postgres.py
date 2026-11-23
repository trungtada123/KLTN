"""Run chat SQL acceptance against fresh QA schemas without printing credentials."""
import argparse
import os
import sys
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings

os.environ["FINAGENT_ETL_TEST_DATABASE_URL"] = Settings().database_url
os.environ.update(SSI_LIVE_ENABLED="false", LLM_ENABLED="false", TELEGRAM_ENABLED="false",
                  ALLOWED_HOSTS="localhost,127.0.0.1,testserver")
import pytest

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output", type=Path, default=Path("artifacts/qa/chat-market-postgres"))
args = parser.parse_args()
output = (repo / args.output).resolve()
assert output.is_relative_to((repo / "artifacts/qa").resolve())
output.mkdir(parents=True, exist_ok=True)
raise SystemExit(pytest.main([
    str(repo / "backend/tests/integration/test_market_agent_pipeline.py"),
    "--basetemp", str(output / "tmp"), "--junitxml", str(output / "tests.xml"), "-q",
]))
