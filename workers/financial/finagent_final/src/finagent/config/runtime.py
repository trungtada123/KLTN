"""All writable caches belong to the isolated final runtime."""

import os
from pathlib import Path
import tempfile


def configure_runtime(package_root, cpu=False):
    root = Path(package_root).resolve()
    cache = root / ".runtime_cache"
    targets = {
        "HF_HOME": "huggingface", "HF_HUB_CACHE": "huggingface/hub",
        "SENTENCE_TRANSFORMERS_HOME": "sentence_transformers", "TORCH_HOME": "torch",
        "TORCH_EXTENSIONS_DIR": "torch_extensions", "TORCHINDUCTOR_CACHE_DIR": "torchinductor",
        "CUDA_CACHE_PATH": "cuda", "PIP_CACHE_DIR": "pip", "UV_CACHE_DIR": "uv",
        "TIKTOKEN_CACHE_DIR": "tiktoken", "XDG_CACHE_HOME": "xdg", "TMP": "tmp",
        "TEMP": "tmp", "TMPDIR": "tmp", "WANDB_DIR": "wandb",
    }
    for name, suffix in targets.items():
        path = cache / suffix
        path.mkdir(parents=True, exist_ok=True)
        os.environ[name] = str(path)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    if cpu:
        # Historical DEV used CPU; GPU visibility is an environment choice, not changed batch/precision.
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    tempfile.tempdir = str(cache / "tmp")
    return cache


def load_environment_secrets(package_root):
    from dotenv import load_dotenv
    path = Path(package_root).resolve() / ".env"
    if path.is_file():
        load_dotenv(path, override=False)
    return {"GEMINI_API_KEY_present": bool(os.environ.get("GEMINI_API_KEY"))}
