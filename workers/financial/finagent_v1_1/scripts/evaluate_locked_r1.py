"""Evaluation-only canonical path cache; original locked inference stays untouched."""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
from finagent_v11 import matched_benchmark
from finagent_v11.storage import digest, read_json, resolve_sources, write_json


class CanonicalEvaluationResolver:
    """Resolve only pinned canonical files; never rescan unregistered PDF aliases."""

    def __init__(self, project, contexts, registration_pins=None):
        self.project = Path(project).resolve()
        self._contexts = deepcopy(contexts)
        self._registration_pins = deepcopy(registration_pins or {})
        self.calls = 0

    def __call__(self, project, dataset):
        if Path(project).resolve() != self.project:
            raise ValueError("canonical resolver project changed")
        if dataset not in self._contexts:
            raise ValueError("canonical resolver dataset not registered")
        matched_benchmark.verify_pins(self._registration_pins)
        context = self._contexts[dataset]
        matched_benchmark.verify_pins({path: context["source_hashes"][name]
                                       for name, path in context["sources"].items()})
        manifest = read_json(context["sources"]["manifest"])
        if manifest["source_document_id"] != context["source_document_id"]:
            raise ValueError("canonical source identity drift")
        if "pdf" in context["sources"]:
            if (context["source_hashes"]["pdf"] != manifest["pdf"]["sha256"] or
                    context["source_document_id"] != "doc_" + manifest["pdf"]["sha256"][:24]):
                raise ValueError("canonical PDF/source identity drift")
        self.calls += 1
        return deepcopy(context)


def make_canonical_resolver(project, contexts, registration_pins=None):
    return CanonicalEvaluationResolver(project, contexts, registration_pins)


def evaluate_with_canonical_contexts(project, local_root, cloud_root, local_module=None):
    project, local_root, cloud_root = map(lambda p: Path(p).resolve(), (project, local_root, cloud_root))
    if (local_root != OWN / "runs/metadata_queryspec_local_r1" or
            cloud_root != OWN / "runs/metadata_queryspec_matched_r1"):
        raise ValueError("evaluation I/O adapter boundary changed")
    prereg = read_json(local_root / "preregistration.json")
    matched_benchmark.verify_pins(prereg["implementation_pins"])
    matched_benchmark.verify_pins(prereg["dependency_pins"])
    registration_path = OWN / "configs/datasets.json"
    registration_pins = {str(registration_path): prereg["dependency_pins"][str(registration_path)]}
    contexts = {dataset: resolve_sources(project, dataset) for dataset in matched_benchmark.DATASETS}
    resolver = make_canonical_resolver(project, contexts, registration_pins)
    for dataset in contexts:
        resolver(project, dataset)
    if local_module is None:
        spec = importlib.util.spec_from_file_location("local_queryspec_locked_runner", OWN / "scripts/run_local_queryspec_ablation.py")
        local_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(local_module)
    original_local, original_matched = local_module.resolve_sources, matched_benchmark.resolve_sources
    local_module.resolve_sources = resolver
    matched_benchmark.resolve_sources = resolver
    try:
        result = local_module.evaluate_local(project, local_root, cloud_root)
    finally:
        local_module.resolve_sources = original_local
        matched_benchmark.resolve_sources = original_matched
    receipt = {
        "classification": "EVALUATION_ONLY_CANONICAL_PATH_IO_ADAPTER_NOT_INFERENCE_CHANGE",
        "reason": "PDF alias enumeration conflicted with strict canonical-file allowlist before Gold access",
        "original_inference_source_modified": False, "original_locked_runner_modified": False,
        "predictions_modified_or_rerun": False, "expected_hashes_updated": False,
        "cached_contexts_returned_as_independent_copies": True,
        "registration_and_source_pins_reverified_on_every_resolution": True,
        "canonical_resolution_calls": resolver.calls,
        "helper_sha256": digest(__file__),
        "original_runner_sha256": digest(OWN / "scripts/run_local_queryspec_ablation.py"),
        "source_documents": {dataset: {"source_document_id": context["source_document_id"],
                                        "canonical_pdf_sha256": context["source_hashes"]["pdf"]}
                             for dataset, context in contexts.items()},
        "gold_access_policy": "UNCHANGED_ALL_LOCAL_CLOUD_BASELINE_LOCKS_FIRST",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    write_json(local_root / "evaluation/evaluation_io_adapter.json", receipt)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, default=OWN.parent)
    args = parser.parse_args()
    result = evaluate_with_canonical_contexts(args.project_root, OWN / "runs/metadata_queryspec_local_r1",
                                             OWN / "runs/metadata_queryspec_matched_r1")
    print(json.dumps(result, ensure_ascii=False, indent=2))
