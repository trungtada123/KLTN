"""High-level commands; no user-operated notebook cells."""

import argparse
import importlib.metadata
import json
import platform
from pathlib import Path
import sys


PACKAGE_ROOT = Path(__file__).resolve().parents[2]


def environment(output):
    from .config import configure_runtime
    configure_runtime(PACKAGE_ROOT)
    import faiss
    import numpy as np
    import torch
    from rank_bm25 import BM25Okapi
    from sentence_transformers import SentenceTransformer
    assert sys.version_info[:2] == (3, 11)
    assert np.asarray([1.0], dtype=np.float32).dtype == np.dtype("float32")
    index = faiss.IndexFlatIP(1024)
    assert index.d == 1024
    bm25 = BM25Okapi([["alpha"], [], ["beta"]])
    assert bm25.corpus_size == 3 and bm25.get_scores(["alpha"])[1] == 0
    record = {"environment_ready": True, "python": sys.version, "platform": platform.platform(),
              "torch_cuda_visible": torch.cuda.is_available(), "device_policy": "cuda if available else cpu; same exact batch sizes/float32",
              "faiss_dimensions": index.d, "empty_bm25_native_behavior_verified": True,
              "packages": {n: importlib.metadata.version(n) for n in ("torch", "numpy", "sentence-transformers", "transformers", "faiss-cpu", "rank-bm25", "tiktoken")}}
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(record, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(prog="finagent")
    sub = parser.add_subparsers(dest="command", required=True)
    env = sub.add_parser("environment")
    env.add_argument("--output", required=True)
    dev = sub.add_parser("dev-regression")
    dev.add_argument("--output", default=str(PACKAGE_ROOT / "runs/dev_regression"))
    acb = sub.add_parser("acb-predict")
    acb.add_argument("--output", default=str(PACKAGE_ROOT / "runs/acb_heldout/predictions"))
    for command in ("verbalize", "evaluate"):
        item = sub.add_parser(command)
        item.add_argument("--dataset", choices=("dev", "acb"), required=True)
        item.add_argument("--output")
    args = parser.parse_args()
    if args.command == "environment":
        environment(args.output)
    elif args.command == "dev-regression":
        from .regression import run_dev
        if run_dev(args.output)["status"] != "PASS_FINAL_DEV_REGRESSION":
            raise SystemExit(2)
    elif args.command == "acb-predict":
        from .pipeline import run_predictions
        run_predictions("acb", args.output)
    elif args.command == "verbalize":
        from .commands import verbalize
        verbalize(args.dataset, args.output)
    elif args.command == "evaluate":
        from .commands import evaluate
        evaluate(args.dataset, args.output)


if __name__ == "__main__":
    main()
