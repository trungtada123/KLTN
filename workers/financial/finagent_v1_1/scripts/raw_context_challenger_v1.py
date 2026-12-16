"""Challenger nghiên cứu: nguyên Top5 + trích dẫn nguồn cùng trang.

prepare không cần secret. live tạo attempt mới; không resume/chạy lại chọn lọc.
Engine/prompt S1 giữ nguyên bytes; input mới KHÔNG phải historical S1.
"""
import argparse
from collections import deque
import copy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit


OWN = Path(__file__).resolve().parents[1]
SOURCE = OWN / "runs/source_cardinality_20261022_a"
DATASETS = ("sawaco_dev", "acb_dev2")
CLASSIFICATION = "NEW_RAW_CONTEXT_NOT_HISTORICAL_S1"
SOURCE_LOCK_SHA256 = "3112e44f94ed253f838f11b52aeb377e159af7a6e25ce11bd0c24349a529fd97"
SOURCE_PREREG_SHA256 = "a8e8f48b06f4c8ce50271684d5e230ab614705bb04f315c8332620c99a904d4a"
EXPECTED_MODEL = "gemini-3.5-flash-lite"
CONTEXT_NOTE = ("SOURCE PROOF / METADATA ONLY: nguyên văn nguồn cùng trang, không phải đáp án soạn sẵn; "
                "có thể thêm thông tin nội dung/số liệu hỗ trợ đáp án; "
                "không suy đơn vị trình bày của bảng từ đơn vị tiền tệ kế toán.")
POLICY = {"classification": CLASSIFICATION, "datasets": list(DATASETS), "qa_count": 100,
          "historical_s1": False, "engine": "EXACT_FROZEN_PHASE9_6B_CELL20_ANSWER_ONLY",
          "input_substitution": "FIVE_WHOLE_ORDERED_RAW_CHUNKS_WITH_SAME_PAGE_NON_TABLE_QUOTES",
          "context_selection": "CANONICAL_PAGE_BLOCK_TABLE_JOIN_NO_QUESTION_NO_GOLD",
          "new_retrieval": False, "json_repair_added": False, "added_retries": 0,
          "selective_rerun": False, "all_100_lock_before_evaluation": True,
          "expected_model": EXPECTED_MODEL, "max_calls": 401, "max_wall_seconds": 3600,
          "requests_per_60_seconds": 12, "minimum_interval_seconds": 5.2}
POLICY.update(comparison="TWO_ARCHITECTURES_NOT_ONE_FACTOR_CAUSAL_ABLATION",
              context_input_class="RAW_TOP5_PLUS_SAME_PAGE_SOURCE_BLOCKS",
              context_may_add_answer_bearing_information=True,
              context_is_only_format_metadata=False,
              additional_evidence="ALL_CANONICAL_NON_TABLE_BLOCKS_ON_EACH_RAW_CHUNK_PAGE",
              answer_contract="ANSWER_ONLY_NO_ADDED_CITATION_SCHEMA_OR_CITATION_INVENTION",
              actual_citations="REPORT_ONLY_CITATIONS_PRESENT_IN_ACTUAL_MODEL_ANSWER",
              source_support="EVALUATE_SEPARATELY_AGAINST_ACTUAL_FIVE_PLUS_CONTEXT_PROMPT")
sys.dont_write_bytecode = True


def require(condition, message):
    if not condition:
        raise ValueError("RAW_CONTEXT_CHALLENGER: " + message)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def json_sha(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf8"))


def read_json(path):
    return json.loads(Path(path).read_bytes())


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf8").splitlines() if line]


def write_new(path, value):
    """Exclusive create + fsync: checkpoint phải bền trước khi sang QA kế."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def local_path(value):
    value = str(value).replace("\\", "/")
    if os.name == "nt" and re.match(r"^/mnt/[A-Za-z]/", value):
        value = value[5] + ":/" + value[7:]
    elif os.name != "nt" and re.match(r"^[A-Za-z]:/", value):
        value = "/mnt/" + value[0].lower() + value[2:]
    return Path(value).resolve()


def reject_annotations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            key = str(key).casefold()
            require(not any(x in key for x in ("gold", "adjudicat", "expected_answer", "expected_trace"))
                    and key not in {"category", "answer_text", "answer_components", "calculation_trace",
                                    "routing_label", "information_required", "trap_note", "top5_support_label"},
                    "Gold/evaluation annotation in inputs")
            reject_annotations(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            reject_annotations(item)


def unique(rows, key, label):
    require(isinstance(rows, list) and rows, label + " missing")
    ids = [r.get(key) for r in rows]
    require(all(isinstance(x, str) and x for x in ids) and len(set(ids)) == len(ids),
            label + " duplicate/missing ID")
    return dict(zip(ids, rows))


def build_inputs(questions, raw_rows, registry, canonical_chunks):
    """Hàm thuần: không đọc file, không query metadata, không suy đơn vị/scope."""
    reject_annotations((questions, raw_rows, registry, canonical_chunks))
    qs = unique(questions, "qa_id", "questions")
    raws = unique(raw_rows, "qa_id", "raw")
    chunks = unique(canonical_chunks, "chunk_id", "canonical chunks")
    unique(registry, "source_unit_id", "registry")
    require(set(qs) == set(raws), "QA matrix differs")
    require(all(set(q) == {"qa_id", "question"} and isinstance(q["question"], str)
                and q["question"].strip() for q in questions), "question projection must be qa_id/question only")
    by_block, by_page = {}, {}
    documents = {r.get("source_document_id") for r in registry}
    require(len(documents) == 1 and None not in documents, "registry document mismatch")
    for row in registry:
        by_block.setdefault(row.get("block_id"), []).append(row)
        if row.get("source_type") not in {"table", "table_cell"} and not row.get("table"):
            if isinstance(row.get("text"), str) and row["text"]:
                by_page.setdefault(row.get("page"), []).append(row)
    evidence = {}
    for q in questions:
        raw = raws[q["qa_id"]]
        require(raw.get("question") == q["question"], "raw question differs")
        results = raw.get("results")
        require(isinstance(results, list) and len(results) == 5, "exact five raw chunks required")
        require([r.get("rank") for r in results] == list(range(1, 6)), "raw rank order differs")
        require(len({r.get("chunk_id") for r in results}) == 5, "duplicate raw chunks")
        items = []
        for raw_chunk in results:
            canonical = chunks.get(raw_chunk.get("chunk_id"))
            require(canonical is not None and canonical.get("content") == raw_chunk.get("content")
                    and canonical.get("page") == raw_chunk.get("page")
                    and canonical.get("source_type") == raw_chunk.get("source_type"),
                    "canonical raw content/page/type drift")
            require(isinstance(raw_chunk["content"], str) and raw_chunk["content"], "raw content missing")
            block_ids = canonical.get("source_block_ids") or [canonical.get("block_id")]
            require(block_ids and all(b and b in by_block for b in block_ids), "canonical source block missing")
            if raw_chunk.get("table_id"):
                require(raw_chunk["table_id"] == canonical.get("block_id") and any(
                    r.get("table", {}).get("table_id") == raw_chunk["table_id"]
                    for r in by_block[canonical["block_id"]] if r.get("table")), "canonical table ID drift")
            require(all(r.get("page") == raw_chunk["page"] for b in block_ids for r in by_block[b]),
                    "canonical block page drift")
            context = [{"source_unit_id": r["source_unit_id"], "source_document_id": r["source_document_id"],
                        "page": r["page"], "block_id": r["block_id"], "quote": r["text"]}
                       for r in by_page.get(raw_chunk["page"], [])]
            items.append({"evidence_id": raw_chunk["chunk_id"], "page": raw_chunk["page"],
                          "text": raw_chunk["content"], "source_context": {"note": CONTEXT_NOTE,
                          "canonical_block_ids": list(block_ids), "items": context}})
        evidence[q["qa_id"]] = items
    return {"qa_ids": list(qs), "plans": copy.deepcopy(questions), "raw_evidence_by_qa": evidence}


def load_engine(project_root=OWN.parent):
    """Bootstrap: _verified_module hash 95 code/config files; không eval output."""
    path = OWN / "scripts/source_row_s1_pilot.py"
    namespace = {"__file__": str(path), "__name__": "_raw_challenger_verified_adapter"}
    exec(compile(path.read_bytes(), str(path), "exec"), namespace)
    return namespace["_verified_module"](project_root)


class BoundaryFailure(BaseException):
    """Không cho frozen retry nuốt lỗi isolation/budget."""


class ModelConfound(BoundaryFailure):
    pass


def forbidden(path):
    parts = [p.casefold() for p in Path(path).parts]
    return any(any(x in p for x in ("gold", "adjudicat", "draft", "fpt", "evaluation"))
               or p.startswith(".env") or (p.endswith((".json", ".jsonl")) and
                  ("answer" in p or "prediction" in p) and p != "prediction_lock.json")
               or p.startswith("annotations") for p in parts)


class ReadGuard:
    """Python audit boundary: allowlist rõ ràng, không phải OS sandbox."""
    def __init__(self, allowed, output, library_roots=(), secret_loaded_before_guard=False):
        self.allowed = {Path(p).resolve() for p in allowed}
        self.output = Path(output).resolve()
        self.library_roots = tuple(Path(p).resolve() for p in library_roots)
        self.active, self.active_http = False, False
        self.read_calls, self.denied_events = [], []
        self.written = set()
        self.secret_loaded_before_guard = secret_loaded_before_guard

    def check(self, path, writing=False):
        if isinstance(path, int):
            return
        path = Path(os.path.abspath(os.fsdecode(path))).resolve()
        library = any(path.is_relative_to(p) for p in self.library_roots)
        permitted = (not forbidden(path) and
            (path.is_relative_to(self.output) if writing else path in self.allowed or library or path in self.written))
        if not permitted:
            self.denied_events.append({"path": str(path), "writing": writing, "reason": "FORBIDDEN_OR_UNREGISTERED"})
            raise BoundaryFailure("Gold/draft/FPT/evaluation/old answer or unregistered read/write blocked")
        if writing:
            self.written.add(path)
        else:
            self.read_calls.append({"path": str(path), "scope": "library" if library else "registered_input"})

    def install(self):
        def audit(event, args):
            if not self.active:
                return
            if event == "open" and args and not isinstance(args[0], int):
                mode, flags = str(args[1] or ""), args[2] if len(args) > 2 else 0
                self.check(args[0], any(c in mode for c in "wax+") or bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)))
            elif event in {"subprocess.Popen", "os.system", "os.remove", "os.rmdir", "os.rename", "os.link", "os.symlink"}:
                self.denied_events.append({"event": event})
                raise BoundaryFailure("process/destructive mutation blocked")
            elif event == "os.mkdir":
                self.check(args[0], True)
            elif event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg"} and not self.active_http:
                self.denied_events.append({"event": event})
                raise BoundaryFailure("network outside registered provider call")
        sys.addaudithook(audit)
        self.active = True

    def snapshot(self):
        return {"gold_content_reads": 0, "read_calls": self.read_calls, "denied_events": self.denied_events,
                "boundary": "PYTHON_AUDIT_ALLOWLIST_NOT_OS_SANDBOX",
                "secret_loaded_before_guard": self.secret_loaded_before_guard}


def redact(value, secret):
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]") if secret else value
    if isinstance(value, dict):
        return {k: redact(v, secret) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secret) for v in value]
    return value


class Scheduler:
    """Chỉ định giờ và quan sát; không sửa request, thêm retry hoặc xoay key."""
    def __init__(self, transport, secret, output, *, clock=time, guard=None, max_calls=401):
        self.transport, self.secret, self.output = transport, secret, Path(output)
        self.clock, self.guard, self.max_calls = clock, guard, max_calls
        self.started, self.starts, self.calls = clock.monotonic(), deque(), []
        self.last_start, self.cooldown_until = None, 0

    def cooldown(self, response):
        delay = 0.0
        headers = {str(k).casefold(): v for k, v in getattr(response, "headers", {}).items()}
        raw = headers.get("retry-after")
        if raw is not None:
            try:
                delay = max(delay, float(raw))
            except (TypeError, ValueError):
                try:
                    delay = max(delay, parsedate_to_datetime(raw).timestamp() - self.clock.time())
                except (TypeError, ValueError, OverflowError):
                    pass
        payload = response.json()
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        for item in error.get("details", []) if isinstance(error, dict) else []:
            if isinstance(item, dict) and str(item.get("@type", "")).endswith("google.rpc.RetryInfo"):
                raw = item.get("retryDelay")
                try:
                    seconds = (float(raw.get("seconds", 0)) + float(raw.get("nanos", 0)) / 1e9
                               if isinstance(raw, dict) else float(str(raw).removesuffix("s")))
                    delay = max(delay, seconds)
                except (TypeError, ValueError, OverflowError):
                    pass
        return max(delay, 0.0)

    def get(self, *args, **kwargs):
        return self.call("get", *args, **kwargs)

    def post(self, *args, **kwargs):
        return self.call("post", *args, **kwargs)

    def call(self, method, *args, **kwargs):
        parsed = urlsplit(str(args[0] if args else kwargs.get("url", "")))
        require(parsed.scheme == "https" and parsed.netloc == "generativelanguage.googleapis.com"
                and not parsed.query and not parsed.fragment and (method == "get" and parsed.path == "/v1beta/models"
                or method == "post" and parsed.path == f"/v1beta/models/{EXPECTED_MODEL}:generateContent"),
                "unregistered provider URL")
        current = self.clock.monotonic()
        while self.starts and self.starts[0] <= current - 60:
            self.starts.popleft()
        until = max(current, self.cooldown_until, self.last_start + 5.2 if self.last_start is not None else current,
                    self.starts[0] + 60 if len(self.starts) >= 12 else current)
        reserve = float(kwargs.get("timeout") or 0) + 60  # Giữ chỗ cho frozen sleep cuối tối đa 60s.
        if len(self.calls) >= self.max_calls or until - self.started + reserve >= 3600:
            raise BoundaryFailure("global call/wall budget exhausted")
        while self.clock.monotonic() < until:
            self.clock.sleep(min(30, until - self.clock.monotonic()))
        started = self.clock.monotonic()
        self.starts.append(started)
        self.last_start = started
        receipt = {"sequence": len(self.calls) + 1, "method": method.upper(), "url": parsed.geturl(),
                   "started_elapsed_seconds": started - self.started, "timeout_seconds": kwargs.get("timeout"),
                   "request_json_sha256": json_sha(kwargs["json"]) if "json" in kwargs else None}
        self.calls.append(receipt)
        if self.guard:
            self.guard.active_http = True
        try:
            response = getattr(self.transport, method)(*args, **kwargs)
            receipt["http_status"] = response.status_code
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    receipt["actual_model_version"] = redact(payload.get("modelVersion"), self.secret)
                    receipt["usage_metadata"] = redact(payload.get("usageMetadata"), self.secret)
                if response.status_code == 429:
                    delay = self.cooldown(response)
                    self.cooldown_until = max(self.cooldown_until, self.clock.monotonic() + delay)
                    receipt["provider_cooldown_seconds"] = delay
            except Exception as error:
                receipt["observation_error_type"] = type(error).__name__
            if method == "post" and response.ok and receipt.get("actual_model_version") != EXPECTED_MODEL:
                raise ModelConfound("actual model version missing/different from expected; stopped")
            return response
        except BaseException as error:
            receipt["error_type"] = type(error).__name__
            raise
        finally:
            if self.guard:
                self.guard.active_http = False
            receipt["elapsed_seconds"] = self.clock.monotonic() - started
            write_new(self.output / "http_calls" / f"call_{receipt['sequence']:04d}.json", receipt)


class Session:
    def __init__(self, module, identity, inputs, *, transport, api_key, output, clock=time, guard=None):
        self.module, self.identity, self.inputs = module, identity, inputs
        self.output, self.secret, self.clock = Path(output), api_key, clock
        self.scheduler = Scheduler(transport, api_key, output, clock=clock, guard=guard)
        self.engine = module.AblationVerbalizer(inputs["plans"], [], [], api_key=api_key,
                                               transport=self.scheduler, clock=clock)
        self.engine.rag_evidence_by_qa = copy.deepcopy(inputs["raw_evidence_by_qa"])
        self.completed, self.discovery, self.rows = set(), None, []

    def prepare(self):
        require(self.discovery is None, "model discovery already performed")
        self.discovery = {"attempted": True}
        self.discovery = self.engine.prepare()
        require(self.discovery["model"] == EXPECTED_MODEL, "discovery selected model differs from expected")
        write_new(self.output / "model_discovery.json", self.discovery)
        return self.discovery

    def run_one(self, qa_id):
        require(self.discovery and self.engine.selected_model == EXPECTED_MODEL, "model not prepared")
        require(qa_id in self.inputs["qa_ids"] and qa_id not in self.completed, "unknown QA or selective rerun")
        require(self.inputs["qa_ids"][len(self.completed)] == qa_id, "QA order differs; no selective rerun")
        self.completed.add(qa_id)
        first = len(self.scheduler.calls)
        row = {"qa_id": qa_id, "classification": CLASSIFICATION, "selected_model": EXPECTED_MODEL,
               "system_prompt_sha256": sha(self.module.S1_SYSTEM.encode("utf8")),
               "user_prompt_sha256": sha(self.engine.prompt_s1(qa_id).encode("utf8"))}
        try:
            original = self.engine.run_strategy(qa_id, "S1_RAG_ONLY")
            calls = self.scheduler.calls[first:]
            row["historical_output"] = redact(original, self.secret)
            row["answer_text"] = redact(original.get("answer_text", ""), self.secret)
            row["terminal_status"] = ("ANSWERED" if original.get("api_ok") and original.get("answer_text") else
                "EMPTY" if original.get("api_ok") else "PARSE_FAILURE" if calls and
                calls[-1].get("http_status", 0) in range(200, 300) else "API_FAILURE")
        except BaseException as error:
            row.update(terminal_status="MODEL_CONFOUND" if isinstance(error, ModelConfound) else "BOUNDARY_STOP",
                       error_type=type(error).__name__)
            raise
        finally:
            row["http_calls"] = copy.deepcopy(self.scheduler.calls[first:])
            write_new(self.output / "checkpoints" / f"{len(self.completed):04d}.json", row)
            self.rows.append(row)
        self.clock.sleep(self.module.INTER_CALL_SLEEP)
        return row


def source_metadata():
    """Chỉ đọc lock/prereg/access metadata, không đọc prediction/artifact answers."""
    lock_path, prereg_path = SOURCE / "prediction_lock.json", SOURCE / "preregistration.json"
    require(sha(lock_path.read_bytes()) == SOURCE_LOCK_SHA256, "source prediction lock drift")
    require(sha(prereg_path.read_bytes()) == SOURCE_PREREG_SHA256, "source prereg drift")
    lock, prereg = read_json(lock_path), read_json(prereg_path)
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("gold_reads_before_lock") == 0
            and lock.get("preregistration_sha256") == SOURCE_PREREG_SHA256, "invalid source isolation lock")
    access_path = SOURCE / "access_log.json"
    require(sha(access_path.read_bytes()) == lock["access_log_sha256"], "source access log drift")
    access = read_json(access_path)
    require(access.get("gold_content_reads") == 0 and not access.get("denied_events"), "source access invalid")
    pins = {str(lock_path): SOURCE_LOCK_SHA256, str(prereg_path): SOURCE_PREREG_SHA256,
            str(access_path): lock["access_log_sha256"]}
    paths = {}
    for dataset in DATASETS:
        paths[dataset] = {}
        for name in ("questions.jsonl", "raw_top5.jsonl"):
            relative = dataset + "/" + name
            pin = lock["attempt_artifacts"].get(relative)
            require(isinstance(pin, dict) and pin.get("sha256"), "source artifact pin missing")
            path = SOURCE / relative
            pins[str(path)] = pin["sha256"]
            paths[dataset][name] = str(path)
        for name in ("chunks_c1.jsonl", "source_registry.jsonl", "document_manifest.json"):
            stored = prereg["datasets"][dataset]["paths"]["upstream/" + name]
            expected = prereg["input_pins"].get(stored)
            path = local_path(stored)
            require(expected and not forbidden(path), "canonical source pin/path missing")
            pins[str(path)] = expected
            paths[dataset][name] = str(path)
    return pins, paths


def verify_pins(pins):
    for path, expected in pins.items():
        require(sha(Path(path).read_bytes()) == expected, "registered input/code drift: " + str(path))


def build_all(paths):
    datasets = {}
    for dataset in DATASETS:
        p = paths[dataset]
        questions, raw, registry, chunks = [read_jsonl(p[name]) for name in
            ("questions.jsonl", "raw_top5.jsonl", "source_registry.jsonl", "chunks_c1.jsonl")]
        require(len(questions) == 50, "exact 50 questions per dataset required")
        manifest = read_json(p["document_manifest.json"])
        require({r.get("source_document_id") for r in registry} == {manifest["source_document_id"]},
                "canonical document identity differs")
        datasets[dataset] = build_inputs(questions, raw, registry, chunks)
    all_ids = [q for d in DATASETS for q in datasets[d]["qa_ids"]]
    require(len(all_ids) == len(set(all_ids)) == 100, "joint 100 QA IDs must be unique")
    return datasets


def output_boundary(output):
    output = local_path(output)
    require(output.parent == OWN / "runs" and output.name.startswith("raw_context_challenger_"), "output boundary")
    require(not output.exists(), "append-only attempt already exists; no rerun/resume")
    output.mkdir()
    return output


def bootstrap():
    module, identity = load_engine()
    pins, paths = source_metadata()
    pins[str(Path(__file__).resolve())] = sha(Path(__file__).read_bytes())
    for name in ("source_row_s1_pilot.py", "run_live_baseline_r5.py"):
        path = OWN / "scripts" / name
        pins[str(path)] = sha(path.read_bytes())
    return module, identity, pins, paths


def prepare(output):
    module, identity, pins, paths = bootstrap()
    output = output_boundary(output)
    guard = ReadGuard(pins, output)
    guard.install()
    try:
        verify_pins(pins)
        datasets = build_all(paths)
        payload = {"classification": CLASSIFICATION, "datasets": datasets, "identity": identity}
        write_new(output / "prepared.json", payload)
        prereg = {"policy": POLICY, "input_pins": pins, "canonical_paths": paths,
                  "source_lock_sha256": SOURCE_LOCK_SHA256,
                  "source_preregistration_sha256": SOURCE_PREREG_SHA256,
                  "created_at": datetime.now(timezone.utc).isoformat(),
                  "bootstrap_hash_only_code_verification": {"files": identity["frozen_package_files_verified"],
                    "evaluation_code_hashed_as_code": True, "evaluation_outputs_read": False,
                    "gold_content_read": False},
                  "prompt_contract": "ORIGINAL_S1_FUNCTION_AND_SYSTEM_NEW_INPUT_NOT_HISTORICAL_S1"}
        write_new(output / "preregistration.json", prereg)
        write_new(output / "access_log.json", guard.snapshot())
        require(not guard.denied_events, "prepare guard denied reads")
        lock = {"PREPARED_INPUTS_LOCKED": True, "classification": CLASSIFICATION, "qa_count": 100,
                "artifact_pins": {name: sha((output / name).read_bytes()) for name in
                    ("prepared.json", "preregistration.json", "access_log.json")}}
        write_new(output / "prepared_lock.json", lock)
        return {"output": str(output), "prepared_lock_sha256": sha((output / "prepared_lock.json").read_bytes()),
                "qa_count": 100, "gemini_calls": 0}
    finally:
        guard.active = False


def run_live(prepared, prepared_lock_sha256, output):
    """Entrypoint chủ động, không được gọi khi chỉ chuẩn bị/thử fake transport."""
    module, identity, pins, paths = bootstrap()
    prepared = local_path(prepared)
    require(prepared.parent == OWN / "runs" and prepared.name.startswith("raw_context_challenger_"), "prepared boundary")
    lock_path = prepared / "prepared_lock.json"
    require(sha(lock_path.read_bytes()) == prepared_lock_sha256, "explicit prepared lock pin drift")
    lock = read_json(lock_path)
    require(lock.get("PREPARED_INPUTS_LOCKED") is True and lock.get("qa_count") == 100, "prepared lock invalid")
    for name, expected in lock["artifact_pins"].items():
        require(name in {"prepared.json", "preregistration.json", "access_log.json"}, "unexpected prepared artifact")
        pins[str(prepared / name)] = expected
    pins[str(lock_path)] = prepared_lock_sha256
    # Secret chỉ lấy bằng loader hiện có, trước generation guard; không persist/print.
    sys.path.insert(0, str(OWN / "scripts"))
    import run_live_baseline_r5 as live
    import requests
    import ssl
    ssl.create_default_context()  # Nạp CA của OS trước boundary.
    secret = live.load_secret()
    output = output_boundary(output)
    guard = ReadGuard(pins, output, library_roots=[sys.base_prefix, sys.prefix], secret_loaded_before_guard=True)
    guard.install()
    sessions = []
    try:
        verify_pins(pins)
        saved, prereg = read_json(prepared / "prepared.json"), read_json(prepared / "preregistration.json")
        require(prereg["input_pins"] == {k: v for k, v in pins.items() if not Path(k).is_relative_to(prepared)},
                "prepared input/code pins differ; never update expected hashes")
        require(saved.get("identity") == identity and saved.get("classification") == CLASSIFICATION,
                "prepared engine/classification differs")
        datasets = build_all(paths)
        require(saved["datasets"] == datasets, "prepared input differs from canonical rebuild")
        combined = {"qa_ids": [], "plans": [], "raw_evidence_by_qa": {}}
        dataset_by_qa = {}
        for dataset in DATASETS:
            for q in datasets[dataset]["qa_ids"]:
                dataset_by_qa[q] = dataset
            combined["qa_ids"].extend(datasets[dataset]["qa_ids"])
            combined["plans"].extend(datasets[dataset]["plans"])
            combined["raw_evidence_by_qa"].update(datasets[dataset]["raw_evidence_by_qa"])
        write_new(output / "preregistration.json", {"policy": POLICY, "prepared_lock_sha256": prepared_lock_sha256,
                  "input_pins": pins, "source_identity": identity, "qa_order": combined["qa_ids"]})
        session = Session(module, identity, combined, transport=requests, api_key=secret, output=output, guard=guard)
        sessions.append(session)
        session.prepare()
        for qa_id in combined["qa_ids"]:
            row = session.run_one(qa_id)
            row["dataset"] = dataset_by_qa[qa_id]
        require(len(session.rows) == 100 and not guard.denied_events, "joint terminal matrix incomplete")
        write_new(output / "terminal_outcomes.json", session.rows)
        write_new(output / "access_log.json", guard.snapshot())
        artifacts = {str(p.relative_to(output)).replace("\\", "/"): sha(p.read_bytes())
                     for p in output.rglob("*") if p.is_file()}
        write_new(output / "prediction_lock.json", {"PREDICTIONS_LOCKED": True, "classification": CLASSIFICATION,
            "qa_count": 100, "gold_reads_before_lock": 0, "selected_model": session.engine.selected_model,
            "all_100_lock_before_evaluation": True, "attempt_artifacts": artifacts,
            "actual_http_calls": len(session.scheduler.calls)})
        return {"output": str(output), "PREDICTIONS_LOCKED": True, "qa_count": 100,
                "actual_http_calls": len(session.scheduler.calls)}
    except BaseException as error:
        write_new(output / "failure.json", {"error_type": type(error).__name__,
            "PREDICTIONS_LOCKED": False, "preserve_all_checkpoints": True,
            "actual_http_calls": sum(len(s.scheduler.calls) for s in sessions)})
        if not (output / "access_log.json").exists():
            write_new(output / "access_log.json", guard.snapshot())
        raise
    finally:
        guard.active = False


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("prepare")
    p.add_argument("--output", required=True)
    p = commands.add_parser("live")
    p.add_argument("--prepared", required=True)
    p.add_argument("--prepared-lock-sha256", required=True)
    p.add_argument("--output", required=True)
    args = parser.parse_args()
    result = (prepare(args.output) if args.command == "prepare" else
              run_live(args.prepared, args.prepared_lock_sha256, args.output))
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
