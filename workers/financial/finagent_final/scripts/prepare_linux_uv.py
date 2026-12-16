"""Materialize official PyPI uv binary under the isolated runtime cache."""

import hashlib
import io
import json
from pathlib import Path
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parents[1]


def main():
    metadata = json.load(urllib.request.urlopen("https://pypi.org/pypi/uv/0.9.26/json", timeout=60))
    filename = "uv-0.9.26-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
    matches = [item for item in metadata["urls"] if item["filename"] == filename]
    assert len(matches) == 1
    record = matches[0]
    data = urllib.request.urlopen(record["url"], timeout=120).read()
    assert hashlib.sha256(data).hexdigest() == record["digests"]["sha256"]
    wheel = zipfile.ZipFile(io.BytesIO(data))
    names = [name for name in wheel.namelist() if name.endswith("/uv")]
    assert len(names) == 1
    binary = wheel.read(names[0])
    directory = ROOT / ".runtime_cache/uv_linux"
    directory.mkdir(exist_ok=True)
    target = directory / "uv"
    if target.exists():
        assert target.read_bytes() == binary
    else:
        target.write_bytes(binary)
    receipt = {"package": "uv", "version": "0.9.26", "source": "OFFICIAL_PYPI_WHEEL",
               "wheel_sha256": record["digests"]["sha256"], "binary_sha256": hashlib.sha256(binary).hexdigest(),
               "path": str(target.relative_to(ROOT))}
    (ROOT / "runs/linux_uv_receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
