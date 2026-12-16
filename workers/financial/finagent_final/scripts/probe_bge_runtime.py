"""Synthetic BGE allocation diagnostic, not DEV/held-out predictions."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[1]


def child(disable_mmap):
    import faulthandler
    faulthandler.enable()
    from finagent.config import configure_runtime
    configure_runtime(ROOT)
    import torch
    from unittest.mock import patch
    from finagent.retrieval.models import load_bge_model
    original = torch.load
    def load(*args, **kwargs):
        if disable_mmap and kwargs.get("mmap"):
            kwargs["mmap"] = False
        return original(*args, **kwargs)
    with patch.object(torch, "load", load):
        model = load_bge_model(ROOT / "configs/model_revision.json")
    print("SYNTHETIC_MODEL_LOADED", flush=True)
    vector = model.encode(["synthetic runtime probe"], batch_size=8, convert_to_numpy=True, normalize_embeddings=True)
    print(json.dumps({"synthetic_vector_shape": list(vector.shape), "dtype": str(vector.dtype),
                      "norm": float((vector[0] ** 2).sum() ** 0.5), "disable_mmap": disable_mmap,
                      "attention_implementation": model[0].auto_model.config._attn_implementation}), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--disable-mmap", action="store_true")
    args = parser.parse_args()
    if args.child:
        child(args.disable_mmap)
        return
    command = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--child"]
    if args.disable_mmap:
        command.append("--disable-mmap")
    start = time.perf_counter()
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    record = {"status": "SYNTHETIC_PROBE_PASS" if result.returncode == 0 else "SYNTHETIC_PROBE_FAILED",
              "returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr,
              "elapsed_seconds": time.perf_counter() - start, "gold_content_reads": 0,
              "heldout_predictions_executed": False, "synthetic_only": True, "disable_mmap": args.disable_mmap}
    out = ROOT / "runs/runtime_diagnostics"
    out.mkdir(exist_ok=True)
    path = out / ("bge_probe_" + str(time.time_ns()) + ".json")
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False, indent=2), flush=True)
    raise SystemExit(0 if result.returncode == 0 else 1)


if __name__ == "__main__":
    main()
