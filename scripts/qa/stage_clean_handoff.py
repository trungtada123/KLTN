"""Stage current deliverable source without secrets, dependencies or runtime data."""

import hashlib
import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

repo = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output", type=Path, default=Path("artifacts/qa/etl-handoff"))
parser.add_argument("--prefix", default="clean-handoff-")
args = parser.parse_args()
output = (repo / args.output).resolve()
assert output.is_relative_to((repo / "artifacts/qa").resolve())
output.mkdir(parents=True, exist_ok=True)
parent = repo / ".runtime"
parent.mkdir(exist_ok=True)
assert args.prefix and all(c.isalnum() or c in "-_" for c in args.prefix)
target = Path(tempfile.mkdtemp(prefix=args.prefix, dir=parent))
names = (
    subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo,
    )
    .decode()
    .split("\0")
)
hashes = {}
for name in sorted(set(filter(None, names))):
    source = (repo / name).resolve()
    if not source.is_relative_to(repo) or source.is_symlink():
        raise ValueError("Source path escapes checkout")
    if not source.is_file():
        continue
    relative = source.relative_to(repo)
    if (
        relative.parts[0] in {".runtime", "node_modules"}
        or relative.name == ".env"
        or relative.parts[0] == "artifacts"
        and relative.name not in {"README.md", ".gitkeep"}
    ):
        raise ValueError("Private/runtime file unexpectedly included in deliverable")
    destination = target / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    hashes[name] = hashlib.sha256(source.read_bytes()).hexdigest()
for excluded in (
    ".env",
    "backend/.venv",
    "node_modules",
    "scripts/financial-r2/local/machine.json",
):
    assert not (target / excluded).exists(), excluded
result = {
    "checkout": str(target),
    "source_files": len(hashes),
    "content_hash": hashlib.sha256(
        json.dumps(hashes, sort_keys=True).encode()
    ).hexdigest(),
    "files": hashes,
    "excluded": [
        ".env",
        "machine.json",
        "venv",
        "node_modules",
        "database",
        "runtime artifacts",
    ],
}
(output / "staging.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
print(json.dumps({k: v for k, v in result.items() if k != "files"}))
