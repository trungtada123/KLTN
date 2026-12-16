"""Use exact R5 metrics with the preregistered outcome reference boundary."""

import argparse
import json
from pathlib import Path

from r5_outcome_reference_addendum import evaluate


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.project_root, args.output), ensure_ascii=False, indent=2))
