"""Bootstrap isolated Linux Python/env using official uv, not global pip."""

import os
import json
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".runtime_cache"


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True, cwd=ROOT, env=os.environ.copy())


def main():
    for name, directory in {"UV_CACHE_DIR": "uv-linux", "UV_PYTHON_INSTALL_DIR": "python-linux", "PIP_CACHE_DIR": "pip-linux", "TMPDIR": "tmp-linux"}.items():
        path = CACHE / directory
        path.mkdir(parents=True, exist_ok=True)
        os.environ[name] = str(path)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    uv = CACHE / "uv_linux/uv"
    uv.chmod(0o755)
    run(uv, "python", "install", "3.11.14")
    environment = ROOT / ".venv"
    if environment.exists() and not (environment / "bin/python").exists():
        raise RuntimeError("Windows .venv must be preserved in runtime cache before Linux setup")
    if not environment.exists():
        run(uv, "venv", "--python", "3.11.14", environment)
    python = environment / "bin/python"
    backend = json.loads((ROOT / "configs/runtime_backend.json").read_bytes())
    cuda = backend.get("torch_build") == "cu124"
    requirements = ROOT / ("requirements.cuda.in" if cuda else "requirements.linux.in")
    lock = ROOT / ("requirements.cuda.lock" if cuda else "requirements.linux.lock")
    index = "https://download.pytorch.org/whl/cu124" if cuda else "https://download.pytorch.org/whl/cpu"
    # CPU distribution preserves torch2.5.1 source/version and FP32; no NVIDIA wheel stack.
    if not lock.is_file():
        run(uv, "pip", "compile", requirements, "--python", python,
            "--extra-index-url", index, "--index-strategy", "unsafe-best-match",
            "--generate-hashes", "--output-file", lock)
    run(uv, "pip", "sync", "--python", python, "--require-hashes", lock,
        "--extra-index-url", index, "--index-strategy", "unsafe-best-match")
    run(uv, "pip", "install", "--python", python, "--no-deps", "--no-build-isolation", "-e", ROOT)
    run(python, "-B", "-X", "utf8", "-m", "finagent", "environment", "--output", ROOT / "runs/environment_linux.json")


if __name__ == "__main__":
    main()
