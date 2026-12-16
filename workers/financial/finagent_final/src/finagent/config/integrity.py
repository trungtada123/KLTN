"""Final source/config lock, never refreshed implicitly to hide drift."""

import json
from pathlib import Path
from finagent.io.artifacts import file_hash, IntegrityFailure


REQUIRED_DEV_CHECKS = {
    "tables", "c1_rows", "c3_rows", "source_registry", "provenance",
    "r0_top5", "r1_top5", "r2_top5", "dense_top20_reference_replay", "bm25_top20_reference_replay",
    "expected_dense_top20_reference_validates_saved_top5", "atomic_candidate_payload", "structure_candidate_payload",
    "atomic_S2_order_5", "atomic_S2_order_20", "atomic_S2_order_full", "trace", "structured_plans",
    "e1_plans", "cardinality_hints", "p3_predictions", "c2_predictions", "constraint_audit", "assignment_audit",
    "rendered_production_prompts",
}


def verify_package_manifest(package_root):
    root = Path(package_root).resolve()
    manifest = json.loads((root / "FINAL_PIPELINE_MANIFEST.json").read_bytes())
    hashes = manifest.get("package_hashes")
    if not isinstance(hashes, dict) or not hashes:
        raise IntegrityFailure("Final package manifest has no source pins")
    required = set()
    for folder in ("src", "configs", "scripts"):
        required.update(path.relative_to(root).as_posix() for path in (root / folder).rglob("*")
                        if path.is_file() and "__pycache__" not in path.parts
                        and not any(part.endswith(".egg-info") for part in path.parts))
    required.update(name for name in ("pyproject.toml", "requirements.in", "requirements.lock", "requirements.linux.in",
                                     "requirements.linux.lock", "requirements.cuda.in", "requirements.cuda.lock") if (root / name).is_file())
    if not required.issubset(hashes):
        raise IntegrityFailure("Final package source/config coverage incomplete")
    checks = []
    for relative, expected in manifest["package_hashes"].items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise IntegrityFailure("Unsafe final package pin")
        actual = file_hash(path)
        checks.append({"path": relative, "expected": expected, "actual": actual, "passed": actual == expected})
    if not all(item["passed"] for item in checks):
        raise IntegrityFailure("Final package drift; do not update expected hash to force PASS")
    return checks
