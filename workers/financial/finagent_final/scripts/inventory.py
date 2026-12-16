"""Repository metadata/source inventory without opening held-out Gold annotations."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FINAL = ROOT / "finagent_final"
EXCLUDED = {"cache", "runtime_cache", ".runtime_cache", ".venv", "__pycache__", "local_validation", "local_test_packages"}
NOTEBOOKS = ["phase_1_2.ipynb", "phase_4_c0_c3.ipynb", "phase_5.ipynb", "phase_6.ipynb", "phase7.ipynb",
             "phase_8.ipynb", "phase_9.ipynb", "phase9_9C_colab_runtime_regression.ipynb", "phase9_9C_colab_runtime_regression (1).ipynb"]


def main():
    inventory = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if any(part in EXCLUDED for part in rel.parts) or not path.is_file():
            continue
        inventory.append({"path": rel.as_posix(), "size_bytes": path.stat().st_size})
    notebooks = []
    for name in NOTEBOOKS:
        path = ROOT / name
        data = path.read_bytes()
        nb = json.loads(data)
        cells = []
        for index, cell in enumerate(nb["cells"]):
            source = "".join(cell.get("source", []))
            output = cell.get("outputs", [])
            cells.append({"index": index, "type": cell["cell_type"], "execution_count": cell.get("execution_count"),
                          "source": source, "source_sha256": hashlib.sha256(source.encode()).hexdigest(), "outputs": output})
        notebooks.append({"path": name, "sha256": hashlib.sha256(data).hexdigest(), "cells": cells})
    out = FINAL / "runs/inventory"
    out.mkdir(parents=True, exist_ok=True)
    for name, value in (("repository_inventory.json", inventory), ("notebook_source_outputs.json", notebooks)):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {"status": "INVENTORY_COMPLETE_NOT_REGRESSION_PASS", "timestamp": datetime.now(timezone.utc).isoformat(),
               "files": len(inventory), "notebooks": [{"path": nb["path"], "cells": len(nb["cells"]), "sha256": nb["sha256"]} for nb in notebooks],
               "heldout_gold_content_reads": 0, "excluded_runtime_paths": sorted(EXCLUDED)}
    (out / "inventory_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
