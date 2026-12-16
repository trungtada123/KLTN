"""Explicit first final package freeze before fresh DEV/held-out evaluation."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import argparse


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--supersede-assembly-before-heldout", action="store_true")
    args = parser.parse_args()
    target = ROOT / "FINAL_PIPELINE_MANIFEST.json"
    previous = None
    if target.exists():
        if not args.supersede_assembly_before_heldout:
            raise RuntimeError("Existing final package manifest; do not silently refresh expected hashes")
        assert not (ROOT / "runs/acb_heldout/predictions").exists(), "No source package edits after heldout inference starts"
        original = target.read_bytes()
        previous = hashlib.sha256(original).hexdigest()
        archive = ROOT / "runs/package_assembly_history"
        archive.mkdir(exist_ok=True)
        saved = archive / ("manifest_" + previous + ".json")
        with saved.open("xb") as stream:
            stream.write(original)
        assert saved.read_bytes() == original
        target.rename(archive / ("superseded_manifest_" + previous + ".json"))
    sources = []
    for folder in ("src", "configs", "scripts"):
        sources.extend(path for path in (ROOT / folder).rglob("*") if path.is_file() and "__pycache__" not in path.parts and not any(part.endswith('.egg-info') for part in path.parts))
    sources.extend(ROOT / name for name in ("pyproject.toml", "requirements.in", "requirements.lock", "requirements.linux.in", "requirements.linux.lock", "requirements.cuda.in", "requirements.cuda.lock") if (ROOT / name).is_file())
    hashes = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(sources)}
    model = json.loads((ROOT / "configs/model_revision.json").read_bytes())
    value = {"schema_version": "finagent_final_package_v1", "status": "FINAL_PACKAGE_PINNED_PENDING_LIVE_REGRESSION",
             "timestamp": datetime.now(timezone.utc).isoformat(), "package_hashes": hashes,
             "hash_design": "Manifest pins package/config/dependency files, excluding itself and mutable runs/status/cache; prediction manifest pins actual outputs separately.",
             "frozen_algorithm_modified": False, "historical_phase9_5_source_status": "SOURCE_NOT_RECOVERED",
             "integration_adapter": "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE", "model": model,
             "historical_dependency_lock": "UNKNOWN_NOT_PINNED", "runtime_lock": "requirements.lock",
             "parser_boundary": "SAVED_REPORT_STRUCTURE_NOT_LANDINGAI_RERUN",
             "approved_input_guard_exception": "Human approved retain empty BM25 token document, diagnostic instead of nonempty assertion; scoring/tokenizer/ranking unchanged.",
             "low_memory_loading": "low_cpu_mem_usage/tokenizer-first/single-device placement allocation-only; original cuda-if-available policy, float32/revision/batches/sequence lengths unchanged",
             "heldout_gold_reads_before_predictions_locked": 0}
    value["superseded_assembly_manifest_sha256"] = previous
    value["assembly_revision_reason"] = "Pre-heldout reconstruction support fixes (IO tracking, runtime allocation, evaluator schema adapter); not tuning frozen research decisions or updating original source/Gold expected hashes."
    with target.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"package_files_pinned": len(hashes), "manifest_sha256": hashlib.sha256(target.read_bytes()).hexdigest()}, indent=2))


if __name__ == "__main__":
    main()
