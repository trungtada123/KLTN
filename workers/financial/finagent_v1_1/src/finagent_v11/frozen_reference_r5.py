"""Parameterised DEV composition of the accepted notebook-derived v1 exports.

This module does not replace or modify the frozen package. Replay is explicitly
not fresh inference; the live route ends before any cloud verbalization call.
"""

from contextlib import contextmanager
import gc
import hashlib
import importlib
import json
from pathlib import Path
import sys


FROZEN_PIPELINE_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
REPLAY_CLASSIFICATION = "RECORDED_INTERMEDIATE_REPLAY_NOT_FRESH_INFERENCE"
LIVE_CLASSIFICATION = "DEV_PARAMETERIZED_EXACT_V1_COMPOSITION_NOT_PRODUCTION"
HISTORICAL_SOURCE_STATUS = "SOURCE_NOT_RECOVERED"
GLUE_CLASSIFICATION = "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE"


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_frozen_package(project_root):
    """Pin the manifest and every package entry before executing frozen code."""
    root = Path(project_root).resolve() / "finagent_final"
    manifest_path = root / "FINAL_PIPELINE_MANIFEST.json"
    if _digest(manifest_path) != FROZEN_PIPELINE_SHA256:
        raise ValueError("FROZEN_REFERENCE_DRIFT: manifest hash differs")
    manifest = json.loads(manifest_path.read_bytes())
    hashes = manifest.get("package_hashes")
    if not isinstance(hashes, dict) or not hashes:
        raise ValueError("FROZEN_REFERENCE_DRIFT: empty package pins")
    for relative, expected in hashes.items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or path == root or _digest(path) != expected:
            raise ValueError("FROZEN_REFERENCE_DRIFT: " + relative)
    return root, dict(hashes)


def _check_loaded_modules(root, pins):
    for name, module in tuple(sys.modules.items()):
        if name != "finagent" and not name.startswith("finagent."):
            continue
        filename = getattr(module, "__file__", None)
        if filename is None:
            raise ValueError("Unverifiable existing frozen module: " + name)
        path = Path(filename).resolve()
        if not path.is_relative_to(root / "src" / "finagent"):
            raise ValueError("Foreign finagent package already imported: " + name)
        relative = path.relative_to(root).as_posix()
        if relative not in pins or _digest(path) != pins[relative]:
            raise ValueError("Loaded frozen module is not pinned: " + name)


@contextmanager
def _frozen_imports(root, pins):
    _check_loaded_modules(root, pins)
    source = str(root / "src")
    previous_path, previous_bytecode = list(sys.path), sys.dont_write_bytecode
    sys.path.insert(0, source)
    sys.dont_write_bytecode = True
    try:
        integrity = importlib.import_module("finagent.config.integrity")
        integrity.verify_package_manifest(root)
        yield
        _check_loaded_modules(root, pins)
    finally:
        sys.path[:] = previous_path
        sys.dont_write_bytecode = previous_bytecode


def _questions(questions):
    if not isinstance(questions, list) or not questions:
        raise ValueError("Inference questions must be a nonempty list")
    ids = []
    for row in questions:
        if not isinstance(row, dict) or set(row) != {"qa_id", "question"}:
            raise ValueError("Questions allow only qa_id and question")
        if not all(isinstance(row[key], str) and row[key].strip() for key in row):
            raise ValueError("Question identifiers and text must be nonempty strings")
        ids.append(row["qa_id"])
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate inference question identifiers")
    return ids


def _prompts(integrated):
    prompts = importlib.import_module("finagent.verbalization.prompts")
    return [{"qa_id": plan["qa_id"], "system_prompt": prompts.SYSTEM_PROMPT,
             "user_prompt": prompts.plan_to_prompt(plan)}
            for plan in integrated["structured_plans"]]


def _provenance(root, pins, classification):
    return {"classification": classification,
            "historical_phase9_5_source_status": HISTORICAL_SOURCE_STATUS,
            "integration_adapter": GLUE_CLASSIFICATION,
            "frozen_package_root": str(root),
            "frozen_pipeline_manifest_sha256": FROZEN_PIPELINE_SHA256,
            "frozen_package_pins": pins,
            "production_verbalization_called": False, "gemini_calls": 0,
            "gold_files_opened_by_wrapper": False,
            "caller_access_guard_required": True,
            "automatic_release_authorized": False}


def replay_downstream(questions, structure_rows, ranking_rows, *, project_root):
    """Replay exact C2/E1/Decimal/plan/prompt rules from saved intermediates.

    Inputs must be inference-only artifacts. The caller owns input hash and
    access-log verification. This function never reads saved final predictions,
    Gold, encoder weights, or cloud credentials.
    """
    _questions(questions)
    root, pins = verify_frozen_package(project_root)
    with _frozen_imports(root, pins):
        integration = importlib.import_module("finagent.orchestration")
        if (integration.CLASSIFICATION != GLUE_CLASSIFICATION
                or integration.HISTORICAL_SOURCE_STATUS != HISTORICAL_SOURCE_STATUS):
            raise ValueError("Frozen integration classification changed")
        integrated = integration.reconstruct(questions, structure_rows, ranking_rows)
        prompts = _prompts(integrated)
    return {"integrated": integrated, "production_prompts": prompts,
            "provenance": _provenance(root, pins, REPLAY_CLASSIFICATION)}


class FrozenReferenceR5:
    """Exact v1 algorithms behind a new, document-neutral DEV input boundary."""

    def __init__(self, project_root):
        self.project_root = Path(project_root).resolve()
        self.root, self.pins = verify_frozen_package(self.project_root)

    def run_document(self, report_structure, pdf_sha256, questions, output_directory,
                     *, model_loader=None, test_double=False):
        """Build live raw/atomic predictions, deterministic plans, and prompts.

        Default model loading is the pinned original factory, called once for
        raw and once for atomic, with no fallback. An injected loader is solely
        a labelled test seam, never a valid live scientific run. No cloud call
        is implemented here. The caller must install an access guard and lock
        the returned predictions before evaluation.
        """
        _questions(questions)
        root, pins = verify_frozen_package(self.project_root)
        if pins != self.pins:
            raise ValueError("Frozen package changed after wrapper construction")
        if model_loader is not None and not test_double:
            raise ValueError("Injected model loader requires explicit test_double=True")
        output = Path(output_directory).resolve()
        allowed = self.project_root / "finagent_v1_1" / "runs"
        if not output.is_relative_to(allowed) or output == allowed:
            raise ValueError("New reference outputs must stay under v1.1/runs")
        if output.exists() and any(output.iterdir()):
            raise ValueError("New reference output directory must be empty")
        with _frozen_imports(root, pins):
            upstream_module = importlib.import_module("finagent.chunking")
            raw_module = importlib.import_module("finagent.retrieval.engine")
            atomic_module = importlib.import_module("finagent.atomic")
            integration = importlib.import_module("finagent.orchestration")
            model_module = importlib.import_module("finagent.retrieval.models")
            config = json.loads((root / "configs/frozen_pipeline.json").read_bytes())
            model_lock = root / "configs/model_revision.json"
            if not model_lock.is_file():
                raise ValueError("Pinned model revision is required; no new revision discovery")
            upstream = upstream_module.reconstruct_upstream(report_structure, pdf_sha256)
            loader = model_loader or model_module.load_bge_model
            output.mkdir(parents=True, exist_ok=True)
            model = raw = None
            try:
                model = loader(model_lock, atomic=False)
                raw = raw_module.RawRetriever(
                    model, config["human_approved_empty_bm25_input_guard_exception"]["approved"])
                raw.build(upstream["c1_rows"], output)
                raw_predictions = raw.predict(questions)
                raw_audit = dict(raw.audit)
            finally:
                model = None
                if raw is not None:
                    raw.release_model()
                gc.collect()
            try:
                model = loader(model_lock, atomic=True)
                atomic = atomic_module.run_atomic_pipeline(upstream, raw_predictions["r2"], model)
            finally:
                model = None
                gc.collect()
            integrated = integration.reconstruct(questions, atomic["candidates"], atomic["rankings"])
            prompts = _prompts(integrated)
        provenance = _provenance(root, pins, "TEST_DOUBLE_NOT_FRESH_FROZEN_INFERENCE"
                                 if test_double else LIVE_CLASSIFICATION)
        provenance.update(model_loader_is_frozen_factory=model_loader is None,
                          model_factory_pin=pins["src/finagent/retrieval/models.py"],
                          model_revision_pin=pins["configs/model_revision.json"],
                          raw_input_guard=raw_audit, model_loads=2,
                          document_specific_count_assertions_removed_from_boundary=True,
                          scientific_algorithms_changed=False)
        return {"upstream": upstream, "raw": raw_predictions, "atomic": atomic,
                "integrated": integrated, "production_prompts": prompts,
                "provenance": provenance}
