"""Materialize the pinned demo only. Never import code from the input archive."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
LOCK = json.loads((HERE / "demo.lock.json").read_bytes())
WRAPPER = HERE.parents[1] / "backend/scripts/financial_catalog_worker.py"
CATALOG = "worker/catalog.tar.gz"
BASE = "build/"
RELEASE = "release/bundle/"
FILES = dict(LOCK["files"])
for relative in LOCK["release_shared"]:
    FILES[RELEASE + relative] = FILES[BASE + relative]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check(path, expected):
    if path.is_symlink() or not path.is_file() or digest(path) != expected:
        raise ValueError(f"Missing or changed file: {path}")


def sources():
    for name, sha in LOCK["sources"].items():
        check(HERE / name, sha)
    check(WRAPPER, FILES[RELEASE + "integration/worker.py"])


def archive(root):
    # R2 hashes the compressed bytes, including the gzip header and PAX timestamps.
    with (root / CATALOG).open("xb") as out, gzip.GzipFile(
            "catalog.tar", "wb", compresslevel=3,
            fileobj=out, mtime=1794026438) as gz:
        with tarfile.open(mode="w|", fileobj=gz, format=tarfile.PAX_FORMAT) as dst:
            for name, mtime in sorted(LOCK["mtime"].items()):
                path = root / BASE / name
                if name in LOCK["overrides"]:
                    path = HERE / LOCK["overrides"][name]
                elif name == "BUNDLE_MANIFEST.json":
                    path = root / "worker" / name
                entry = tarfile.TarInfo(name)
                entry.size = path.stat().st_size
                entry.mtime = mtime
                entry.uname = entry.gname = "root"
                with path.open("rb") as stream:
                    dst.addfile(entry, stream)


def verify(root):
    sources()
    expected = set(FILES) | {"manifest.json", "checksums.sha256"}
    actual = set()
    for f in root.rglob("*"):
        if f.is_symlink():
            raise ValueError(f"Unexpected link: {f}")
        if f.is_file():
            actual.add(f.relative_to(root).as_posix())
    if actual != expected:
        raise ValueError(f"Unexpected or missing files: {sorted(actual ^ expected)[:3]}")
    cache = root / RELEASE / "workspace/finagent_v1_1/.runtime_cache"
    if not cache.is_dir():
        raise ValueError("Missing Docker worker cache mount point")
    manifest = json.loads((root / "manifest.json").read_bytes())
    check(root / "manifest.json", (root / "checksums.sha256").read_text().split()[0])
    for key, sha in FILES.items():
        check(root / key, sha)
    if manifest != metadata(root):
        raise ValueError("Demo manifest mismatch")


def metadata(root):
    return {**LOCK["metadata"], "financial_lock_sha256": digest(HERE / "demo.lock.json"),
            "files": {k: [(root / k).stat().st_size, sha] for k, sha in FILES.items()}}


def build(source, target):
    sources()
    if target.exists():
        raise FileExistsError("Choose a new output directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        root = Path(temp) / "demo"
        with zipfile.ZipFile(source) as z:
            for key in LOCK["data"]:
                if Path(key).suffix not in {".md", ".json", ".jsonl", ".pdf", ".npy",
                                            ".dump", ".tar", ""}:
                    raise ValueError(key)
                f = root / key
                f.parent.mkdir(parents=True, exist_ok=True)
                with z.open(key) as src, f.open("xb") as out:
                    shutil.copyfileobj(src, out)
                check(f, FILES[key])
        for key in sorted(FILES):
            path = root / key
            if key in LOCK["data"] or key == CATALOG:
                continue
            if key == RELEASE + "integration/worker.py":
                src = WRAPPER
            elif key.startswith(RELEASE):
                src = root / BASE / key.removeprefix(RELEASE)
            else:
                name = key.removeprefix(BASE).removeprefix("worker/").removeprefix("workspace/")
                if name not in LOCK["sources"]:
                    raise ValueError(key)
                src = HERE / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, path)
        (root / RELEASE / "workspace/finagent_v1_1/.runtime_cache").mkdir()
        archive(root)
        manifest = root / "manifest.json"
        manifest.write_bytes(json.dumps(metadata(root), sort_keys=True).encode())
        (root / "checksums.sha256").write_bytes((digest(manifest) + "  manifest.json\n").encode())
        verify(root)
        os.rename(root, target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["build", "verify", "sources"])
    parser.add_argument("directory", nargs="?", type=Path)
    parser.add_argument("--data", type=Path)
    args = parser.parse_args()
    if args.action == "sources":
        sources()
    elif not args.directory:
        parser.error("Provide a demo directory")
    elif args.action == "verify":
        verify(args.directory)
    elif args.data:
        build(args.data, args.directory)
    else:
        parser.error("Provide --data ZIP")
    print("Verified financial", args.action, digest(HERE / "demo.lock.json"))
