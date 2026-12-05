"""Wire the existing financial ETL flow to the Docker-mounted runtime."""

import json
import os
import sys
from pathlib import Path
from urllib.request import urlopen
from uuid import UUID

ROOT = Path(__file__).resolve().parent
STATE = Path("/var/lib/astrofi/financial-etl")
RELEASE = Path("/srv/financial/release")
BUILD_BUNDLE = Path("/srv/financial/build-bundle")
WORKER_PYTHON = "/var/lib/astrofi/financial-worker/venv/bin/python"
DEPLOYMENT_NAME = "docker"
FLOW_NAME = "financial-etl-recurring"
OPERATIONS_TAG = "astrofi-financial-ops-v1"


def ready_deployment() -> UUID:
    api = os.environ["PREFECT_API_URL"].rstrip("/")
    with urlopen(f"{api}/deployments/name/{FLOW_NAME}/{DEPLOYMENT_NAME}", timeout=3) as response:
        deployment = json.load(response)
    if deployment["status"] != "READY" or OPERATIONS_TAG not in deployment["tags"]:
        raise ValueError("The financial ETL deployment has not started polling")
    return UUID(deployment["id"])


def serve() -> None:
    from prefect.client.orchestration import get_client
    from prefect.exceptions import ObjectNotFound
    from prefect.schedules import Cron
    from scripts.prefect_financial_etl import _save_json
    from scripts.prefect_financial_recurring import VIETNAM, read_config, recurring_etl

    max_ocr = int(os.environ.get("ASTROFI_ETL_MAX_NEW_OCR", "0"))
    auto_schedule = os.environ.get("ASTROFI_ETL_AUTO_SCHEDULE", "false")
    if max_ocr < 0 or auto_schedule not in {"true", "false"}:
        raise ValueError("Set a nonnegative ETL OCR budget and true or false for the auto schedule")
    if max_ocr and not os.environ.get("LANDINGAI_API_KEY", "").strip():
        raise ValueError("Set LANDINGAI_API_KEY in the ETL env file or keep the OCR budget at 0")
    gemini_key = (
        os.environ.get("FINANCIAL_REPORTS_GEMINI_API_KEY", "").strip()
        or os.environ.get("GEMINI_API_KEY", "").strip()
    )
    if max_ocr and not gemini_key:
        raise ValueError("Set a Gemini key for release verification or keep the OCR budget at 0")
    if gemini_key:
        os.environ["FINANCIAL_REPORTS_GEMINI_API_KEY"] = gemini_key

    STATE.mkdir(parents=True, exist_ok=True)
    web = STATE / "web.json"
    _save_json(web, {
        "worker_python": str(ROOT / "preview-worker-python"),
        "embedding_cache": os.environ["SENTENCE_TRANSFORMERS_HOME"],
        "tokenizer_cache": os.environ["TIKTOKEN_CACHE_DIR"],
        "state_root": str(STATE / "web"),
        "credential_env": "/dev/null",
        "port": 18778,
        "checks": [],
    })
    config = STATE / "config.json"
    _save_json(config, {
        "qa_root": str(STATE),
        "archive": str(STATE / "archive"),
        "issuer_catalog": str(ROOT / "issuers.json"),
        "base_bundle": str(BUILD_BUNDLE),
        "reference_release": str(RELEASE / "release.json"),
        "backend_python": "/opt/venv/bin/python",
        "research_python": WORKER_PYTHON,
        "web_case": str(web),
        "profile": "pilot_extended",
        "ocr": "/usr/bin/tesseract",
        "scan_local_identity_ocr": True,
        "parser_packages": str(ROOT / "parser-packages"),
        "max_new_ocr": max_ocr,
    })
    read_config(config)

    with get_client(sync_client=True) as client:
        try:
            current = client.read_deployment_by_name(f"{FLOW_NAME}/{DEPLOYMENT_NAME}")
        except ObjectNotFound:
            current = None
    # Preserve a schedule changed in Admin when the runner is recreated.
    schedules = None if current and current.schedules else [
        Cron(
            "0 20 * * *",
            timezone=str(VIETNAM),
            active=auto_schedule == "true",
            parameters={"scan_only": max_ocr == 0},
            slug="daily-20h-vietnam",
        )
    ]
    recurring_etl.serve(
        name=DEPLOYMENT_NAME,
        parameters={"config_path": str(config)},
        schedules=schedules,
        tags=[OPERATIONS_TAG],
        global_limit=1,
        limit=1,
        pause_on_shutdown=False,
    )


def main() -> None:
    if sys.argv[1:] == ["serve"]:
        serve()
    elif sys.argv[1:] in (["health"], ["admin"]):
        try:
            deployment = ready_deployment()
        except (OSError, ValueError, KeyError) as error:
            raise SystemExit("Waiting for the financial ETL deployment") from error
        if sys.argv[1] == "admin":
            os.environ["ADMIN_FINANCIAL_PREFECT_DEPLOYMENT_ID"] = str(deployment)
            os.execvp(
                "uvicorn", ["uvicorn", "app.admin_main:app", "--host", "0.0.0.0", "--port", "8001"],
            )
    else:
        raise SystemExit("Usage: runtime.py serve|health|admin")


if __name__ == "__main__":
    main()
