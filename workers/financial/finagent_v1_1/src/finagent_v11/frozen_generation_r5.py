"""Fresh R5 calls through the accepted, unmodified production cell18 export.

Only persistence and transport observation are new. Model discovery, fallback,
retry, parsing, deterministic abstention, and diagnostic guard remain frozen.
The caller owns the process-level input allowlist and global prediction lock.
"""

from datetime import datetime, timezone
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import time

from .frozen_reference_r5 import _frozen_imports, verify_frozen_package


LIVE_CLASSIFICATION = "FRESH_EXACT_FROZEN_PRODUCTION_VERBALIZATION_NOT_PRODUCTION_ACCEPTED"
TEST_CLASSIFICATION = "TEST_DOUBLE_NOT_LIVE_PRODUCTION_VERBALIZATION"
PLAN_KEYS = frozenset({"qa_id", "question", "frozen_route", "answer_mode", "status",
                       "allowed_evidence", "allowed_evidence_labels", "allowed_evidence_ids",
                       "canonical_direct_value", "calculation", "verbalization_contract",
                       "plan_fingerprint"})
SOURCE_FILES = (
    "src/finagent/verbalization/production.py", "src/finagent/verbalization/prompts.py",
    "src/finagent/verbalization/diagnostics.py", "src/finagent/verbalization/common.py",
    "src/finagent/verbalization/plans.py", "src/finagent/verbalization/source_lineage.json",
    "src/finagent/config/runtime.py",
)


def _sha_bytes(value):
    return hashlib.sha256(value).hexdigest()


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _write_json(directory, name, value):
    path = directory / name
    with path.open("xb") as handle:
        handle.write(_json_bytes(value))
    return _sha_bytes(path.read_bytes())


def _load_secret(root):
    runtime = importlib.import_module("finagent.config.runtime")
    runtime.load_environment_secrets(root)
    return os.environ.get("GEMINI_API_KEY")


def _redact(value, secret):
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]") if secret else value
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item, secret) for key, item in value.items()}
    return value


def _reject_gold_annotations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower().startswith("gold_") or key in {
                "category", "trap_note", "answer_components", "source_context"}:
                raise ValueError("Gold annotations are not allowed in structured plans")
            _reject_gold_annotations(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_gold_annotations(item)


def _validate_plans(plans, common):
    if not isinstance(plans, list) or not plans:
        raise ValueError("Canonical structured plans must be a nonempty list")
    identifiers = []
    for plan in plans:
        if not isinstance(plan, dict) or set(plan) != PLAN_KEYS:
            raise ValueError("Noncanonical structured plan fields; Gold annotations are not allowed")
        _reject_gold_annotations(plan)
        if not all(isinstance(plan[key], str) and plan[key].strip() for key in ("qa_id", "question")):
            raise ValueError("Canonical plan identifiers and questions must be nonempty strings")
        original = {key: value for key, value in plan.items() if key != "plan_fingerprint"}
        if common.sha256_object(original) != plan["plan_fingerprint"]:
            raise ValueError("Structured plan fingerprint differs from its frozen contents")
        identifiers.append(plan["qa_id"])
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Duplicate structured plan identifiers")


class _ObservedTransport:
    def __init__(self, base, limit, secret):
        self.base = base
        self.limit = limit
        self.secret = secret
        self.calls = []
        self.budget_exhausted = False
        self.suppressed_attempts = 0

    def get(self, *args, **kwargs):
        return self._call("get", *args, **kwargs)

    def post(self, *args, **kwargs):
        return self._call("post", *args, **kwargs)

    def _call(self, method, *args, **kwargs):
        if len(self.calls) >= self.limit:
            self.budget_exhausted = True
            self.suppressed_attempts += 1
            raise RuntimeError("FROZEN_GENERATION_NETWORK_BUDGET_EXHAUSTED")
        url = str(args[0] if args else kwargs.get("url", ""))
        body = kwargs.get("json")
        receipt = {"sequence": len(self.calls) + 1, "method": method.upper(),
                   "url": _redact(url, self.secret), "timeout_seconds": kwargs.get("timeout"),
                   "requested_model": url.rsplit("/models/", 1)[-1].split(":", 1)[0]
                   if method == "post" else None,
                   "request_json_sha256": _sha_bytes(_json_bytes(body)) if body is not None else None}
        self.calls.append(receipt)
        started = time.perf_counter()
        try:
            response = getattr(self.base, method)(*args, **kwargs)
        except Exception as error:
            receipt["error_type"] = type(error).__name__
            raise
        else:
            # Observation must not turn a frozen request success into a failure.
            try:
                receipt["http_status"] = response.status_code
                receipt["response_text_sha256"] = _sha_bytes(str(response.text).encode("utf-8"))
                payload = response.json()
                if isinstance(payload, dict) and method == "post":
                    receipt["actual_model_version"] = _redact(payload.get("modelVersion"), self.secret)
                    receipt["usage_metadata"] = _redact(payload.get("usageMetadata"), self.secret)
            except Exception as error:
                receipt["observation_error_type"] = type(error).__name__
            return response
        finally:
            receipt["elapsed_seconds"] = time.perf_counter() - started


def _identity(production, prompts, diagnostics, common, pins, plans):
    functions = {"ProductionVerbalizer": production.ProductionVerbalizer,
                 "parse_json_response": production.parse_json_response,
                 "deterministic_abstention": production.deterministic_abstention,
                 "plan_to_prompt": prompts.plan_to_prompt,
                 "diagnose_answers": diagnostics.diagnose_answers}
    for name in ("prepare", "list_available_gemini_models", "build_gemini_url",
                 "extract_gemini_text", "call_gemini_model", "call_llm", "generate"):
        functions["ProductionVerbalizer." + name] = getattr(production.ProductionVerbalizer, name)
    return {
        "source_files": {relative: pins[relative] for relative in SOURCE_FILES},
        "function_hashes": {name: _sha_bytes(inspect.getsource(function).encode("utf-8"))
                            for name, function in functions.items()},
        "function_hash_design": "SHA256 of inspect.getsource UTF-8 bytes; full files separately pinned",
        "system_prompt_sha256": _sha_bytes(prompts.SYSTEM_PROMPT.encode("utf-8")),
        "plan_prompt_hashes": [{"qa_id": plan["qa_id"], "plan_fingerprint": plan["plan_fingerprint"],
                                "user_prompt_sha256": _sha_bytes(prompts.plan_to_prompt(plan).encode("utf-8"))}
                               for plan in plans],
        "structured_plans_sha256": common.sha256_object(plans),
        "protocol": {"request_timeout_seconds": production.REQUEST_TIMEOUT,
                     "temperature": production.TEMPERATURE, "max_output_tokens": production.MAX_TOKENS,
                     "retry_count": production.RETRY_COUNT,
                     "retry_sleep_seconds": production.RETRY_SLEEP_SECONDS,
                     "preferred_models": list(production.PREFERRED_GEMINI_MODELS),
                     "json_response_fields": ["answer_text", "used_evidence_labels", "copied_result"],
                     "model_selection": "EXACT_FROZEN_DISCOVERY_AND_PREFERRED_ORDER",
                     "parsing": "EXACT_FROZEN_PARSE_JSON_RESPONSE"},
    }


def generate_frozen_plans(plans, output_directory, *, project_root, api_key=None,
                          transport=None, clock=None, test_double=False, max_network_calls=None):
    """Persist a fresh generation attempt without changing frozen cell18 behavior.

    ``api_key`` may be supplied by the caller before installing its audit guard.
    Otherwise the frozen environment loader reads only finagent_final/.env.
    Injected transports/clocks require an explicit, non-live test classification.
    A stricter external total call budget can fail the attempt, never make it pass.
    """
    if (transport is not None or clock is not None) and not test_double:
        raise ValueError("Injected transport/clock requires explicit test_double=True")
    project = Path(project_root).resolve()
    output = Path(output_directory).resolve()
    allowed = project / "finagent_v1_1/runs"
    if not output.is_relative_to(allowed) or output == allowed:
        raise ValueError("New generation outputs must stay under v1.1/runs")
    if output.exists() and any(output.iterdir()):
        raise ValueError("New generation output directory must be empty")
    root, pins = verify_frozen_package(project)
    started = time.perf_counter()
    timestamp = datetime.now(timezone.utc).isoformat()
    with _frozen_imports(root, pins):
        production = importlib.import_module("finagent.verbalization.production")
        prompts = importlib.import_module("finagent.verbalization.prompts")
        diagnostics = importlib.import_module("finagent.verbalization.diagnostics")
        common = importlib.import_module("finagent.verbalization.common")
        _validate_plans(plans, common)
        identity = _identity(production, prompts, diagnostics, common, pins, plans)
        before = common.sha256_object(plans)
        maximum = 1 + sum(plan["status"] == "ready" for plan in plans) * len(
            production.PREFERRED_GEMINI_MODELS) * (production.RETRY_COUNT + 1)
        limit = maximum if max_network_calls is None else max_network_calls
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= maximum:
            raise ValueError("Network budget must be a positive integer within the frozen upper bound")
        key = api_key if api_key is not None else _load_secret(root)
        client = production.ProductionVerbalizer(api_key=key, transport=transport, clock=clock)
        observed = _ObservedTransport(client.transport, limit, key)
        if client.transport is not None:
            client.transport = observed
        metadata = client.prepare()
        output.mkdir(parents=True, exist_ok=True)
        artifacts = {}
        artifacts["generation_status.json"] = _write_json(output, "generation_status.json", {
            **_redact(metadata, key), "qa_count": len(plans), "gemini_generation_complete": False})
        answers, guard = [], []
        if client.ready:
            answers = client.generate(plans)
            if common.sha256_object(plans) != before:
                raise ValueError("Frozen generation unexpectedly mutated input plans")
            final = output / "final_answers.jsonl"
            serialized = b"".join((json.dumps(common.json_safe(row), ensure_ascii=False) + "\n").encode("utf-8")
                                  for row in answers)
            if key and key.encode("utf-8") in serialized:
                raise ValueError("Secret literal detected in generated output; refusing persistence")
            with final.open("xb") as handle:
                handle.write(serialized)
            artifacts["final_answers.jsonl"] = _sha_bytes(serialized)
            guard = diagnostics.diagnose_answers(plans, answers)
            artifacts["verbalization_guard_diagnostic.json"] = _write_json(
                output, "verbalization_guard_diagnostic.json", guard)
        complete = (client.ready and not observed.budget_exhausted and len(answers) == len(plans)
                    and all(row.get("api_ok") and row.get("parse_ok", True) for row in answers))
        status = ("GENERATION_COMPLETE" if complete else "GENERATION_INCOMPLETE") if client.ready else metadata["status"]
        actual = sorted({call["actual_model_version"] for call in observed.calls
                         if isinstance(call.get("actual_model_version"), str) and call["actual_model_version"]})
        runtime = {"started_at_utc": timestamp, "elapsed_seconds": time.perf_counter() - started,
                   "calls": observed.calls, "network_call_budget": limit,
                   "exact_frozen_maximum_network_calls": maximum,
                   "network_budget_exhausted": observed.budget_exhausted,
                   "suppressed_attempts_after_budget": observed.suppressed_attempts,
                   "actual_model_versions": actual,
                   "monetary_cost": None, "monetary_cost_note": "No price snapshot; token usage only"}
        artifacts["generation_runtime.json"] = _write_json(output, "generation_runtime.json", runtime)
        artifacts["generation_access_log.json"] = _write_json(output, "generation_access_log.json", {
            "gold_files_opened_by_wrapper": False, "caller_access_guard_required": True,
            "events": [{"action": "read", "path": str(root / relative)} for relative in SOURCE_FILES],
            "inputs": "Caller supplied structured plans in memory; process access audit is caller-owned",
            "secret_value_logged": False, "predictions_modified": False})
        manifest = {**identity, "status": status, "gemini_generation_complete": bool(complete),
                    "classification": TEST_CLASSIFICATION if test_double else LIVE_CLASSIFICATION,
                    "qa_count": len(plans), "generated_answer_count": len(answers),
                    "gemini_network_calls": len(observed.calls), "actual_model_versions": actual,
                    "active_models": list(client.active_models), "model_revision": "UNKNOWN_DYNAMIC_SERVICE",
                    "requested_model_versions_are_not_provider_weight_hashes": True,
                    "network_budget_exhausted": observed.budget_exhausted,
                    "guard": "DIAGNOSTIC_ONLY", "guard_can_gate_retry_repair": False,
                    "contract": "PRODUCTION_CELL18_NOT_ABLATION", "predictions_modified": False,
                    "caller_access_guard_required": True, "automatic_release_authorized": False,
                    "gold_files_opened_by_wrapper": False, "artifacts": artifacts,
                    "final_answers_sha256": artifacts.get("final_answers.jsonl"),
                    "started_at_utc": timestamp, "frozen_source_modified": False,
                    "historical_phase9_5_source_status": "SOURCE_NOT_RECOVERED",
                    "integration_adapter": "RECONSTRUCTED_GLUE_NOT_HISTORICAL_SOURCE"}
        _write_json(output, "generation_manifest.json", manifest)
    return {"manifest": manifest, "answers": answers, "guard_diagnostics": guard,
            "output_directory": str(output)}
