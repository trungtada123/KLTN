"""Configure the existing BCTC worker with Docker-mounted releases and caches."""

import os
import subprocess
import sys
from pathlib import Path

from bootstrap import EXPECTED, digest, extract_catalog, write_worker_shim
from releases import read_json, serving_environment, validate_release

R2_SCRIPTS = Path("/opt/astrofi-financial-r2")
RELEASE = Path("/srv/financial/release")
R2_WORKER = Path("/srv/financial/r2-worker")
WORKER = Path("/var/lib/astrofi/financial-worker")
PYTHON_VERSION = "3.11.14"
MODEL_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
MODEL_CACHE = Path(os.environ["SENTENCE_TRANSFORMERS_HOME"])
TOKENIZER_CACHE = Path(os.environ["TIKTOKEN_CACHE_DIR"])
TOKENIZER_FILE = "9b5ad71b2ce5302211f9c61530b329a4922fc6a4"


def active_release(*, verify_pdfs=False):
    descriptor = read_json(RELEASE / "release.json")
    if descriptor.get("bundle") != "bundle" or descriptor.get("exact_index") != "exact-lookup.json":
        raise ValueError("Financial release must contain bundle/ and exact-lookup.json")
    return validate_release(descriptor, RELEASE, verify_pdfs=verify_pdfs)


def initialize_worker(release):
    for name, expected in EXPECTED.items():
        path = R2_WORKER / name
        if path.is_symlink() or not path.is_file() or digest(path) != expected:
            raise ValueError(f"Pinned R2 worker file missing or changed: {name}")
    extract_catalog(R2_WORKER / "catalog.tar.gz", WORKER / "catalog")

    requirements = Path(release["bundle"]) / "integration/runtime-requirements.txt"
    stamp = WORKER / "runtime-version"
    fingerprint = f"{PYTHON_VERSION}/torch-2.5.1+cpu/{digest(requirements)}\n"
    venv = WORKER / "venv"
    python = venv / "bin/python"
    if not (python.is_file() and stamp.is_file() and stamp.read_text() == fingerprint):
        stamp.unlink(missing_ok=True)
        subprocess.run(["uv", "python", "install", PYTHON_VERSION], check=True)
        subprocess.run(
            ["uv", "venv", "--clear", "--python", PYTHON_VERSION, venv], cwd=WORKER, check=True
        )
        install = ["uv", "pip", "install", "--python", python]
        subprocess.run(
            [
                *install,
                "--index",
                "https://download.pytorch.org/whl/cpu",
                "torch==2.5.1+cpu",
            ],
            check=True,
        )
        subprocess.run([*install, "--requirements", requirements], check=True)
        subprocess.run(
            [python, "-I", "-c", "import torch; assert torch.version.cuda is None"], check=True
        )
        stamp.write_text(fingerprint)

    write_worker_shim(
        WORKER / "worker-python",
        python,
        R2_SCRIPTS / "worker_pool.py",
        R2_WORKER / "revision/revision_worker.py",
        dense_shadow=Path("/app/backend/scripts/financial_qdrant_worker.py"),
    )
    return python


def ensure_model_cache(python):
    snapshot = MODEL_CACHE / "models--BAAI--bge-m3/snapshots" / MODEL_REVISION
    if os.environ.get("BCTC_DOWNLOAD_MODELS", "false") == "true":
        subprocess.run(
            [
                python,
                "-I",
                "-c",
                "from huggingface_hub import snapshot_download; import tiktoken, sys; "
                "snapshot_download('BAAI/bge-m3', revision=sys.argv[1], cache_dir=sys.argv[2], "
                "allow_patterns=['*.json', '*.model', 'pytorch_model.bin', '1_Pooling/*']); "
                "tiktoken.get_encoding('cl100k_base')",
                MODEL_REVISION,
                MODEL_CACHE,
            ],
            check=True,
        )
    files = (
        "config.json",
        "pytorch_model.bin",
        "modules.json",
        "1_Pooling/config.json",
        "tokenizer.json",
    )
    if (
        not all((snapshot / name).is_file() for name in files)
        or not (TOKENIZER_CACHE / TOKENIZER_FILE).is_file()
    ):
        raise ValueError(
            "Financial model cache is incomplete. Seed it or set BCTC_DOWNLOAD_MODELS=true"
        )


def serve():
    release = active_release()
    os.environ.update(
        FINANCIAL_REPORTS_BUNDLE=release["bundle"],
        FINANCIAL_REPORTS_EXACT_INDEX=release["exact_index"],
        FINANCIAL_REPORTS_EXACT_INDEX_SHA256=release["exact_index_sha256"],
        FINANCIAL_REPORTS_LEGACY_BUNDLE=str(WORKER / "catalog"),
        FINANCIAL_REPORTS_LEGACY_EXACT_INDEX=str(R2_WORKER / "exact-lookup.json"),
        FINANCIAL_REPORTS_LEGACY_EXACT_INDEX_SHA256=EXPECTED["exact-lookup.json"],
    )
    os.environ.update(serving_environment(release))
    if "serving" in release:
        os.environ["FINANCIAL_REPORTS_PREWARM"] = "true"
    os.execvp("uvicorn", ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"])


if __name__ == "__main__":
    if sys.argv[1:] == ["init"]:
        release = active_release(verify_pdfs=True)
        ensure_model_cache(initialize_worker(release))
    elif sys.argv[1:] == ["serve"]:
        serve()
    else:
        raise SystemExit("Usage: runtime.py init|serve")
