"""Source-pinned cell20 ablation adapter; no retrieval, Gold, or key loading."""

import ast
import copy
import hashlib
import json
from pathlib import Path
import time
import types


OWN = Path(__file__).resolve().parents[1]
MANIFEST_SHA256 = "d498cb78b5a2f8b4739bb29935a1c580a0264ef2995bad944ec15b81fd246b5f"
CONTRACT_RELATIVE = "phase9_9_reconstruction_audit/blocker_resolution/verbalization_contract_v1.json"
CONTRACT_SHA256 = "d40070d0a90a92905f8063582cfe9e8df51c555228dfee37fff85e0e5a4da864"
ABLATION_RELATIVE = "src/finagent/verbalization/ablation.py"
S1_ATOMIC = "HISTORICAL_S1_ATOMIC_TOP5"
S1_RAW = "NEW_RAW_TOP5_DIAGNOSTIC"
S2_PLAN = "HISTORICAL_S2_STRUCTURED_PLAN"
S2_VARIANT = "S2_CARDINALITY_CANDIDATE"
ARMS = (S1_RAW, S1_ATOMIC, S2_PLAN, S2_VARIANT)


def require(condition, message):
    if not condition:
        raise ValueError("SOURCE_ROW_S1_PILOT: " + message)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def json_sha(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8"))


def reject_annotations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            folded = str(key).casefold()
            require(not folded.startswith("gold") and folded not in {
                "category", "expected_answer", "expected_trace", "routing_label",
                "calculation_trace", "information_required", "top5_support_label",
                "answer_components", "trap_note", "source_context"},
                "Gold or evaluation annotation in generation inputs")
            reject_annotations(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            reject_annotations(item)


def _functions(source):
    hashes = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            segment = ast.get_source_segment(source, node)
            hashes[node.name] = sha(segment.encode("utf-8"))
    return hashes


def _verified_module(project_root):
    project = Path(project_root).resolve()
    frozen = project / "finagent_final"
    manifest_path = frozen / "FINAL_PIPELINE_MANIFEST.json"
    require(sha(manifest_path.read_bytes()) == MANIFEST_SHA256, "frozen manifest drift")
    pins = json.loads(manifest_path.read_bytes())["package_hashes"]
    require(len(pins) == 95, "frozen package entry count differs")
    for relative, expected in pins.items():
        path = (frozen / relative).resolve()
        require(path.is_relative_to(frozen) and sha(path.read_bytes()) == expected,
                "frozen package drift: " + relative)
    contract_path = project / CONTRACT_RELATIVE
    contract_bytes = contract_path.read_bytes()
    require(sha(contract_bytes) == CONTRACT_SHA256, "forward verbalization contract drift")
    contract = json.loads(contract_bytes)
    source_path = frozen / ABLATION_RELATIVE
    source = source_path.read_text(encoding="utf-8")
    module = types.ModuleType("_source_pinned_finagent_ablation")
    module.__file__ = str(source_path)
    # Execute verified bytes, never an existing pyc or an unverified finagent import.
    exec(compile(source, str(source_path), "exec"), module.__dict__)
    for label, value in (("ablation_s1", module.S1_SYSTEM), ("ablation_s2", module.S2_SYSTEM)):
        require(sha(value.encode("utf-8")) == contract["ablation"][label]["system_prompt_sha256"],
                "frozen system prompt drift")
    identity = {
        "classification": "EXACT_CELL20_PROMPT_AND_ENGINE_WITH_RESEARCH_BACKEND_INPUTS",
        "historical_fact_claim_for_new_predictions": False,
        "frozen_pipeline_manifest_sha256": MANIFEST_SHA256,
        "frozen_package_pins": pins,
        "frozen_package_files_verified": len(pins),
        "forward_contract_path": CONTRACT_RELATIVE,
        "forward_contract_sha256": CONTRACT_SHA256,
        "ablation_source_path": ABLATION_RELATIVE,
        "ablation_source_sha256": pins[ABLATION_RELATIVE],
        "packaged_function_source_hashes": _functions(source),
        "packaged_function_hash_design": "SHA256 exact ast.get_source_segment UTF-8; separate from historical source hashes",
        "historical_prompt_function_hashes": {
            name: contract["ablation"][name]["user_prompt_function_source_sha256"]
            for name in ("ablation_s1", "ablation_s2")},
        "system_prompt_hashes": {"S1": sha(module.S1_SYSTEM.encode("utf-8")),
                                  "S2": sha(module.S2_SYSTEM.encode("utf-8"))},
        "s1_input_contract": "First five atomic S2-ranked candidates rendered by exact render_candidate; NOT raw whole chunks; no C2/E1/Decimal",
        "raw_diagnostic_contract": "NEW input substitution: same S1 prompt function and engine, complete ordered raw Top5 content; not historical S1",
        "s2_input_contract": "Exact prompt_s2 fields from the caller-pinned structured plan; no production cell18 prompt/guard",
        "request_policy": {"model_preference": list(module.MODEL_PREFERENCE),
            "model_selection": "Strict ListModels success, first supported preferred model, one shared selected model, no fallback during generation",
            "temperature": module.TEMPERATURE, "max_output_tokens": module.MAX_OUTPUT_TOKENS,
            "request_timeout_seconds": module.REQUEST_TIMEOUT,
            "attempts_total_max": module.MAX_RETRIES,
            "retry_429_seconds": "15*(attempt+1)", "retry_5xx_seconds": "5*(attempt+1)",
            "retry_exception_seconds": "3*(attempt+1)",
            "inter_call_sleep_seconds": module.INTER_CALL_SLEEP,
            "response_fields": ["answer_text"], "citation_guard": "NONE",
            "json_parser": "Exact frozen parser including codefence/brace-substring fallback; no added repair"},
    }
    return module, identity


def verify_source(project_root=OWN.parent):
    return _verified_module(project_root)[1]


def _select(rows, qa_ids, label):
    require(isinstance(rows, list), label + " must be a list")
    reject_annotations(rows)
    identifiers = [row.get("qa_id") for row in rows]
    require(len(identifiers) == len(set(identifiers)), label + " has duplicate QA IDs")
    by_id = {row["qa_id"]: row for row in rows}
    require(all(qa_id in by_id for qa_id in qa_ids), label + " missing pilot QA")
    return [copy.deepcopy(by_id[qa_id]) for qa_id in qa_ids]


def build_inputs(plans, candidate_sets, rankings, raw_rows, qa_ids, *,
                 variant_plans=None, project_root=OWN.parent):
    """Render paired, Gold-free prompts without reading source data or using APIs."""
    require(isinstance(qa_ids, list) and qa_ids and all(isinstance(x, str) and x for x in qa_ids)
            and len(set(qa_ids)) == len(qa_ids), "pilot QA IDs must be unique")
    module, identity = _verified_module(project_root)
    plans = _select(plans, qa_ids, "plans")
    candidates = _select(candidate_sets, qa_ids, "candidate sets")
    rankings = _select(rankings, qa_ids, "rankings")
    raw = _select(raw_rows, qa_ids, "raw rows")
    variants = _select(variant_plans, qa_ids, "variant plans") if variant_plans is not None else None
    client = module.AblationVerbalizer(plans, candidates, rankings, api_key="")
    raw_evidence = {}
    for plan, row in zip(plans, raw):
        require(plan["question"] == row.get("question"), "raw question differs from plan")
        results = row.get("results")
        require(isinstance(results, list) and len(results) == 5, "raw diagnostic requires exact five chunks")
        require([r.get("rank") for r in results] == list(range(1, 6)), "raw rank order drift")
        require(len({r.get("chunk_id") for r in results}) == 5, "duplicate raw chunks")
        require(all(isinstance(r.get("chunk_id"), str) and r["chunk_id"]
                    and isinstance(r.get("content"), str) and r["content"] for r in results),
                "raw chunk content missing; no truncation/substitution allowed")
        raw_evidence[plan["qa_id"]] = [{"evidence_id": r["chunk_id"], "page": r.get("page"),
                                       "text": r["content"]} for r in results]
    if variants is not None:
        require(all(a["question"] == b["question"] for a, b in zip(plans, variants)),
                "variant question differs")
    prepared = {"qa_ids": list(qa_ids), "plans": plans, "candidate_sets": candidates,
                "rankings": rankings, "raw_evidence_by_qa": raw_evidence,
                "variant_plans": variants, "identity": identity}
    clients = _clients(module, prepared, api_key="", transport=None, clock=time)
    prompts = []
    for qa_id in qa_ids:
        for arm, engine in clients.items():
            system = module.S1_SYSTEM if arm in (S1_RAW, S1_ATOMIC) else module.S2_SYSTEM
            user = engine.prompt_s1(qa_id) if arm in (S1_RAW, S1_ATOMIC) else engine.prompt_s2(qa_id)
            prompts.append({"qa_id": qa_id, "arm": arm, "system_prompt": system,
                            "user_prompt": user, "system_prompt_sha256": sha(system.encode("utf-8")),
                            "user_prompt_sha256": sha(user.encode("utf-8"))})
    prepared["prompts"] = prompts
    prepared["payload_sha256"] = json_sha({k: v for k, v in prepared.items() if k != "identity"})
    return prepared


def _clients(module, prepared, api_key, transport, clock):
    client = module.AblationVerbalizer(prepared["plans"], prepared["candidate_sets"],
                                      prepared["rankings"], api_key=api_key,
                                      transport=transport, clock=clock)
    raw = copy.copy(client)
    raw.rag_evidence_by_qa = copy.deepcopy(prepared["raw_evidence_by_qa"])
    result = {S1_RAW: raw, S1_ATOMIC: client, S2_PLAN: client}
    if prepared["variant_plans"] is not None:
        variant = copy.copy(client)
        variant.plan_by_qa = {p["qa_id"]: p for p in prepared["variant_plans"]}
        result[S2_VARIANT] = variant
    return result


def _redact(value, secret):
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]") if secret else value
    if isinstance(value, list):
        return [_redact(x, secret) for x in value]
    if isinstance(value, dict):
        return {k: _redact(v, secret) for k, v in value.items()}
    return value


class ObservedTransport:
    """Observe exact requests/responses; caller owns scheduling and global budget."""

    def __init__(self, base, secret):
        self.base, self.secret, self.calls = base, secret, []

    def get(self, *args, **kwargs):
        return self._call("get", *args, **kwargs)

    def post(self, *args, **kwargs):
        return self._call("post", *args, **kwargs)

    def _call(self, method, *args, **kwargs):
        url = str(args[0] if args else kwargs.get("url", ""))
        row = {"sequence": len(self.calls) + 1, "method": method.upper(),
               "url": _redact(url, self.secret), "timeout_seconds": kwargs.get("timeout"),
               "request_body_sha256": json_sha(kwargs["json"]) if "json" in kwargs else None}
        self.calls.append(row)
        started = time.perf_counter()
        try:
            response = getattr(self.base, method)(*args, **kwargs)
        except Exception as error:
            row.update(error_type=type(error).__name__, error=_redact(str(error), self.secret))
            raise
        else:
            try:
                row["http_status"] = response.status_code
                row["response_text_sha256"] = sha(str(response.text).encode("utf-8"))
                payload = response.json()
                if isinstance(payload, dict):
                    row.update(actual_model_version=_redact(payload.get("modelVersion"), self.secret),
                               usage_metadata=_redact(payload.get("usageMetadata"), self.secret),
                               provider_error=_redact(payload.get("error"), self.secret))
            except Exception as error:
                row["observation_error_type"] = type(error).__name__
            return response
        finally:
            row["elapsed_seconds"] = time.perf_counter() - started


class PilotSession:
    """One strict model discovery shared by all arms. No fallback or extra retry."""

    def __init__(self, prepared, *, api_key, project_root=OWN.parent,
                 transport=None, clock=None, test_double=False):
        require(bool(api_key), "API key missing; adapter never loads credentials")
        require(test_double or (transport is None and clock is None),
                "injected transport/clock requires test_double=True")
        self.module, identity = _verified_module(project_root)
        require(identity == prepared["identity"], "prepared source identity differs")
        payload = {k: v for k, v in prepared.items() if k not in {"identity", "payload_sha256"}}
        require(json_sha(payload) == prepared["payload_sha256"], "prepared payload mutated")
        reject_annotations(prepared)
        if transport is None:
            import requests
            transport = requests
        self.secret = api_key
        self.transport = ObservedTransport(transport, api_key)
        self.clock = clock if clock is not None else time
        self.clients = _clients(self.module, prepared, api_key, self.transport, self.clock)
        self.qa_ids = list(prepared["qa_ids"])
        self.prompts = {(r["qa_id"], r["arm"]): r for r in prepared["prompts"]}
        self.selected_model = None
        self.completed = set()
        self.test_double = test_double

    def prepare(self):
        require(self.selected_model is None, "model discovery already performed")
        discovery = self.clients[S1_ATOMIC].prepare()
        self.selected_model = discovery["model"]
        for client in self.clients.values():
            client.selected_model = self.selected_model
        return {**discovery, "same_selected_model_all_arms": True,
                "source_classification": "CELL20_ABLATION_NOT_PRODUCTION_CELL18",
                "test_double": self.test_double,
                "discovery_calls": copy.deepcopy(self.transport.calls)}

    def run_one(self, qa_id, arm, *, on_outcome=None):
        require(self.selected_model is not None, "prepare must succeed before generation")
        require(qa_id in self.qa_ids and arm in self.clients, "unknown QA or arm")
        require((qa_id, arm) not in self.completed, "selective rerun prohibited within this attempt")
        engine = self.clients[arm]
        require(engine.selected_model == self.selected_model, "shared model selection drift")
        first = len(self.transport.calls)
        strategy = "S1_RAG_ONLY" if arm in (S1_ATOMIC, S1_RAW) else "S2_FULL_FINAGENT"
        original = engine.run_strategy(qa_id, strategy)
        calls = copy.deepcopy(self.transport.calls[first:])
        parsed_failure = not original.get("api_ok") and calls and calls[-1].get("http_status", 0) in range(200, 300)
        status = ("ANSWERED" if original.get("api_ok") and original.get("answer_text") else
                  "EMPTY" if original.get("api_ok") else "PARSE_FAILURE" if parsed_failure else "API_FAILURE")
        row = {"qa_id": qa_id, "arm": arm, "frozen_strategy": strategy,
               "selected_model": self.selected_model, "terminal_status": status,
               "historical_output": _redact(original, self.secret), "http_calls": calls,
               "system_prompt_sha256": self.prompts[(qa_id, arm)]["system_prompt_sha256"],
               "user_prompt_sha256": self.prompts[(qa_id, arm)]["user_prompt_sha256"],
               "test_double": self.test_double, "json_repair_added": False,
               "production_guard_used": False}
        self.completed.add((qa_id, arm))
        if on_outcome is not None:
            on_outcome(copy.deepcopy(row))
        self.clock.sleep(self.module.INTER_CALL_SLEEP)
        return row


def create_session(prepared, **kwargs):
    return PilotSession(prepared, **kwargs)
