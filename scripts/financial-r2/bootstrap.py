"""Stage and verify the measured R2 worker; never read or copy credentials."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

EXPECTED = {
    "BUNDLE_MANIFEST.json": "6c963f7ba48adda95da927e039289021b9eec10cb57fe527af71396f7ec5f1de",
    "catalog.tar.gz": "77b90b4c3426e3d5827b1e87fc7eb8f98ebff6382c24df951db92ea784ff8993",
    "exact-lookup.json": "1007dc236b77d2d493c9d996abe5b077f9af8ac668bca71080458e06f5327943",
    "revision/dialogue_maintenance.py": "847a0f16d3a72e2d75c6eb615e721baea76566c440e34c96a2917d339b430fff",
    "revision/period_overlay.py": "d084bf5620b6529c5bdddcfd84eb5fda3a97074308ffbc2ba0e507778db44758",
    "revision/revision_worker.py": "514c554dbf6fcf32286d28d1e7a92a61e49fedad22568f046e6af98e2d30d421",
    "revision/statement_overlay.py": "cf52d21eb93c9923e9ba48f2fcdf18ea7c85144e6d2e0f613f2f2feab8a3ad97",
}
DEFAULTS = {
    "gemini_env": None,
    "explicit_fast_path": True,
    "prewarm": False,
    "frontend_port": 5173,
    "backend_port": 8000,
}
HOST_PATHS = ("host_python", "home")
WORKER_PATHS = ("worker_python", "assets_release", "embedding_cache", "tokenizer_cache")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def config(runtime: Path) -> dict:
    local = runtime / "local/machine.json"
    if not local.is_file():
        raise ValueError("Create scripts/financial-r2/local/machine.json from machine.example.json")
    supplied = json.loads(local.read_text(encoding="utf-8-sig"))
    if not isinstance(supplied, dict) or set(supplied) - {
        "distro", *HOST_PATHS, *WORKER_PATHS, *DEFAULTS,
    }:
        raise ValueError("Unknown local machine settings; compare machine.example.json")
    result = {**DEFAULTS, **supplied}
    if not isinstance(result.get("distro"), str) or not result["distro"].strip():
        raise ValueError("Configure the WSL distro in machine.json")
    for key in ("explicit_fast_path", "prewarm"):
        if type(result[key]) is not bool:
            raise ValueError(f"{key} must be boolean")
    for key in ("frontend_port", "backend_port"):
        if type(result[key]) is not int or not 1024 <= result[key] <= 65535:
            raise ValueError(f"{key} must be an integer between 1024 and 65535")
    if result["frontend_port"] == result["backend_port"]:
        raise ValueError("frontend_port and backend_port must be different")
    for key in (*HOST_PATHS, *WORKER_PATHS, "gemini_env"):
        value = result.get(key)
        if value is None and key not in HOST_PATHS:
            continue
        if not isinstance(value, str) or not value.startswith(("/", "~/")):
            raise ValueError(f"Set {key} to an absolute Linux path or a path under ~/ in machine.json")
        # Following a venv/bin/python symlink loses its virtual environment.
        result[key] = Path(value).expanduser().absolute() if key.endswith("python") else Path(value).expanduser().resolve()
    return result


def safe_name(name: str) -> str:
    if "\\" in name or "\x00" in name:
        raise ValueError("Unsafe worker path")
    item = PurePosixPath(name)
    if item.is_absolute() or ".." in item.parts or not item.parts:
        raise ValueError("Unsafe worker path")
    return item.as_posix()


def verify_catalog(root: Path) -> None:
    manifest_path = root / "BUNDLE_MANIFEST.json"
    if manifest_path.is_symlink() or digest(manifest_path) != EXPECTED["BUNDLE_MANIFEST.json"]:
        raise ValueError("Catalog manifest differs from the pinned R2 release")
    manifest = json.loads(manifest_path.read_text())
    seen: set[str] = set()
    for item in manifest["files"]:
        name = safe_name(item["path"])
        file = root / name
        if name in seen or file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(root.resolve()):
            raise ValueError("Unsafe or missing catalog file")
        seen.add(name)
        if file.stat().st_size != item["size_bytes"] or digest(file) != item["sha256"]:
            raise ValueError("Catalog file failed integrity verification")
    if not seen:
        raise ValueError("Empty worker manifest")


def extract_catalog(archive: Path, destination: Path) -> None:
    if destination.exists():
        if destination.is_symlink() or not destination.is_dir():
            raise ValueError("Catalog destination must be a real directory")
        verify_catalog(destination)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".r2-catalog-", dir=destination.parent))
    try:
        with tarfile.open(archive, "r:gz") as bundle:
            members = bundle.getmembers()
            if len(members) > 10000 or sum(m.size for m in members) > 2_000_000_000:
                raise ValueError("Worker archive exceeds supported size")
            seen = set()
            for member in members:
                if member.name.rstrip("/") in {"", "."}:
                    continue
                name = safe_name(member.name)
                if name in seen or not (member.isdir() or member.isfile()):
                    raise ValueError("Duplicate, linked or special archive entry")
                seen.add(name)
                output = staging / name
                if member.isdir():
                    output.mkdir(parents=True, exist_ok=True)
                else:
                    output.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.extractfile(member) as source, output.open("xb") as target:
                        shutil.copyfileobj(source, target)
                    output.chmod(0o600)
        verify_catalog(staging)
        staging.rename(destination)
    finally:
        # Delete only this newly created, bounded staging directory.
        if staging.exists() and not staging.is_symlink() and staging.parent == destination.parent:
            shutil.rmtree(staging)


def write_worker_shim(
    shim: Path, worker_python: Path, adapter: Path, original_worker: Path,
    *, dense_shadow: Path | None = None,
) -> None:
    if not all(path.is_file() for path in (worker_python, adapter, original_worker)):
        raise ValueError("Financial worker launcher dependency is missing")
    shadow_arg = (
        " --dense-shadow " + shlex.quote(str(dense_shadow)) if dense_shadow is not None else ""
    )
    shadow_condition = (
        ' || [ -n "${BCTC_R2_QDRANT_MODE:-}" ]' if dense_shadow is not None else ""
    )
    content = (
        "#!/bin/sh\nset -eu\n"
        '[ "$#" -ge 3 ] && [ "$1" = -I ] && [ "$2" = -B ] || exit 2\n'
        "shift 2\n"
        'if [ -n "${FINAGENT_GEMINI_POOL_CONFIG:-}" ]' + shadow_condition + '; then\n'
        "  exec " + shlex.quote(str(worker_python)) + " -I -B "
        + shlex.quote(str(adapter)) + " --original-worker "
        + shlex.quote(str(original_worker)) + shadow_arg + ' "$@"\nfi\n'
        "exec " + shlex.quote(str(worker_python)) + " -I -B "
        + shlex.quote(str(original_worker)) + ' "$@"\n'
    )
    if shim.is_symlink():
        raise ValueError("Unsafe worker launcher")
    if not shim.exists() or shim.read_text() != content:
        shim.write_text(content, encoding="utf-8", newline="\n")
    shim.chmod(0o700)


def stage(runtime: Path) -> dict:
    cfg = config(runtime)
    os.umask(0o077)
    if missing := [key for key in WORKER_PATHS if not cfg.get(key)]:
        raise ValueError("Set R2 worker paths in machine.json: " + ", ".join(missing))
    for key in ("host_python", "worker_python"):
        if not cfg[key].is_file():
            raise ValueError("Missing runtime dependency: " + key)
    for key in ("embedding_cache", "tokenizer_cache"):
        if not cfg[key].is_dir():
            raise ValueError("Missing runtime cache: " + key)
    home = cfg["home"]
    home.mkdir(parents=True, exist_ok=True)
    assets = home / "assets"
    source = cfg["assets_release"] / "worker"
    if assets.exists():
        if assets.is_symlink() or not assets.is_dir():
            raise ValueError("Unsafe staged asset directory")
        for name, expected in EXPECTED.items():
            path = assets / name
            if path.is_symlink() or not path.is_file() or digest(path) != expected:
                raise ValueError("Pinned R2 assets changed; use a new runtime home")
    else:
        for name, expected in EXPECTED.items():
            path = source / name
            if path.is_symlink() or not path.is_file() or digest(path) != expected:
                raise ValueError("The supplied worker is not the pinned R2 release")
        temporary = Path(tempfile.mkdtemp(prefix=".r2-assets-", dir=home))
        try:
            for name in EXPECTED:
                target = temporary / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / name, target)
                target.chmod(0o600)
            temporary.rename(assets)
        finally:
            if temporary.exists() and not temporary.is_symlink() and temporary.parent == home:
                shutil.rmtree(temporary)
    catalog = home / "catalog"
    extract_catalog(assets / "catalog.tar.gz", catalog)
    index = json.loads((assets / "exact-lookup.json").read_text())
    manifest = catalog / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
    if index["source_manifest_sha256"] != digest(manifest):
        raise ValueError("The exact lookup index belongs to another catalog")
    shim = home / "worker-python"
    write_worker_shim(
        shim, cfg["worker_python"], runtime / "worker_pool.py",
        assets / "revision/revision_worker.py",
        dense_shadow=runtime.parents[1] / "backend/scripts/financial_qdrant_worker.py",
    )
    return {"catalog": str(catalog), "worker_python": str(shim),
            "exact_index": str(assets / "exact-lookup.json"),
            "exact_sha256": EXPECTED["exact-lookup.json"]}
