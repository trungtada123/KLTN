"""Chuẩn bị packet review sau joint lock 100 QA; không generation/API.

Gold chỉ lấy từ packet adjudication đã có, sau khi toàn bộ live gate hợp lệ.
Input có sẵn không được giả làm nguồn model đã dùng hoặc citation model đã phát.
"""
import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys


OWN = Path(__file__).resolve().parents[1]
OLD_REVIEW = OWN / "runs/answer_branch_adjudication_20261026_b"
DATASETS = ("sawaco_dev", "acb_dev2")
CLASSIFICATION = "NEW_RAW_CONTEXT_NOT_HISTORICAL_S1"
EXPECTED_MODEL = "gemini-3.5-flash-lite"
VERDICTS = ["CORRECT", "PARTIAL", "INCORRECT", "ABSTAIN", "OPERATIONAL_ERROR", "UNRESOLVED_REVIEW"]
SUPPORT = ["COMPLETE", "PARTIAL", "NONE", "CONTRADICTS", "NOT_APPLICABLE", "UNRESOLVED"]
RUBRIC = {
    "content_verdicts": VERDICTS, "support_values": SUPPORT,
    "content": "Chấm nguyên answer theo cùng question, Gold và canonical source facts; giữ riêng runtime failure.",
    "input_support": "Payload raw Top5 + source context thực tế có đủ chứng cứ cho claim hay không; dẫn exact quote/source ID.",
    "citation_support": "Chỉ chấm citation model thực sự phát trong answer. Không lấy danh sách input làm citation hoặc model-used evidence.",
    "answer_only_contract": "Engine chỉ trả answer_text, không có structured used labels/citation schema; kiểm tra text thủ công.",
    "no_explicit_citation": "Answer có claim nhưng không phát citation: citation_support=NONE; không nâng thành COMPLETE vì input đủ.",
    "source_refs": "Source refs của reviewer là chứng cứ chấm, không phải citation do model phát.",
    "architecture": "So sánh hai kiến trúc; context có thể thêm thông tin hỗ trợ đáp án, không phải causal one-factor ablation.",
    "authority": "AI_ASSISTED_PROVISIONAL_NOT_HUMAN_ACCEPTANCE"}
sys.dont_write_bytecode = True


def require(ok, message):
    if not ok:
        raise ValueError("RAW_CONTEXT_REVIEW: " + message)


def local(path):
    value = str(path).replace("\\", "/")
    if os.name == "nt" and re.match(r"^/mnt/[A-Za-z]/", value):
        value = value[5] + ":/" + value[7:]
    elif os.name != "nt" and re.match(r"^[A-Za-z]:/", value):
        value = "/mnt/" + value[0].lower() + value[2:]
    return Path(value).resolve()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text_sha(value):
    return hashlib.sha256(value.encode("utf8")).hexdigest()


class Reader:
    def __init__(self):
        self.stage, self.reads = "VERIFY_LOCK_BEFORE_REFERENCE_GOLD", []

    def raw(self, path, role):
        path = Path(path)
        data = path.read_bytes()
        self.reads.append({"path": str(path.resolve()), "sha256": hashlib.sha256(data).hexdigest(),
                           "role": role, "stage": self.stage})
        return data

    def read(self, path, jsonl=False, role="metadata"):
        data = self.raw(path, role).decode("utf-8-sig")
        return [json.loads(x) for x in data.splitlines() if x.strip()] if jsonl else json.loads(data)

    def verify(self, path, expected):
        require(isinstance(expected, str) and len(expected) == 64
                and hashlib.sha256(self.raw(path, "LOCKED_ARTIFACT_HASH_ONLY")).hexdigest() == expected,
                "artifact drift: " + str(path))


def child(root, relative):
    root, candidate = Path(root).resolve(), (Path(root) / relative).resolve()
    require(not Path(relative).is_absolute() and candidate != root and candidate.is_relative_to(root), "pin path escape")
    require(not candidate.is_symlink(), "symlink artifact forbidden")
    return candidate


def verify_artifacts(reader, root, pins, required):
    require(isinstance(pins, dict) and set(required).issubset(pins), "required artifact pins missing")
    for name, pin in pins.items():
        expected = pin.get("sha256") if isinstance(pin, dict) else pin
        reader.verify(child(root, name), expected)


def write(path, value, jsonl=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="\n") as handle:
        if jsonl:
            for row in value:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        else:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def load_joint_locked(reader, live, prepared):
    """Gate này hoàn tất trước khi mở bất kỳ packet tham chiếu có Gold."""
    lock = reader.read(live / "prediction_lock.json")
    require(lock.get("PREDICTIONS_LOCKED") is True and lock.get("qa_count") == 100
            and lock.get("gold_reads_before_lock") == 0 and lock.get("all_100_lock_before_evaluation") is True
            and lock.get("classification") == CLASSIFICATION and lock.get("selected_model") == EXPECTED_MODEL,
            "joint 100 lock/model invalid")
    verify_artifacts(reader, live, lock.get("attempt_artifacts"),
                     ["terminal_outcomes.json", "preregistration.json", "access_log.json"])
    prereg = reader.read(live / "preregistration.json")
    access = reader.read(live / "access_log.json")
    require(access.get("gold_content_reads") == 0 and access.get("denied_events") == [], "live access violation")
    reader.verify(prepared / "prepared_lock.json", prereg.get("prepared_lock_sha256"))
    plock = reader.read(prepared / "prepared_lock.json")
    require(plock.get("PREPARED_INPUTS_LOCKED") is True and plock.get("qa_count") == 100, "prepared 100 lock invalid")
    verify_artifacts(reader, prepared, plock.get("artifact_pins"),
                     ["prepared.json", "preregistration.json", "access_log.json"])
    payload = reader.read(prepared / "prepared.json")
    require(payload.get("classification") == CLASSIFICATION and set(payload.get("datasets", {})) == set(DATASETS),
            "prepared classification/datasets invalid")
    prepared_prereg = reader.read(prepared / "preregistration.json")
    rows = reader.read(live / "terminal_outcomes.json", role="LOCKED_ACTUAL_MODEL_OUTCOMES")
    require(isinstance(rows, list) and len(rows) == 100, "terminal count must be 100")
    by_qa, all_ids = {}, []
    for dataset in DATASETS:
        data = payload["datasets"][dataset]
        ids = data.get("qa_ids")
        require(isinstance(ids, list) and len(ids) == len(set(ids)) == 50, "prepared dataset count/duplicate")
        plans = data.get("plans")
        require(isinstance(plans, list) and [q.get("qa_id") for q in plans] == ids, "question order differs")
        for question in plans:
            require(set(question) == {"qa_id", "question"}, "question projection differs")
            by_qa[question["qa_id"]] = {"dataset": dataset, "question": question["question"],
                "evidence": data["raw_evidence_by_qa"][question["qa_id"]]}
        all_ids.extend(ids)
    require(len(by_qa) == 100 and [r.get("qa_id") for r in rows] == all_ids == prereg.get("qa_order"),
            "joint QA matrix/order differs")
    for row in rows:
        require(row.get("dataset") == by_qa[row["qa_id"]]["dataset"], "terminal dataset differs")
        require(row.get("terminal_status") in {"ANSWERED", "EMPTY", "PARSE_FAILURE", "API_FAILURE"},
                "nonterminal/model confound outcome")
        require(row.get("selected_model") == EXPECTED_MODEL
                and row.get("historical_output", {}).get("model") == EXPECTED_MODEL, "outcome model differs")
        require(row.get("answer_text") == row.get("historical_output", {}).get("answer_text"), "answer copies differ")
        calls = row.get("http_calls")
        require(isinstance(calls, list) and 1 <= len(calls) <= 4
                and all(r.get("method") == "POST" for r in calls), "frozen request attempt receipts missing/invalid")
        for receipt in calls:
            if receipt.get("method") == "POST" and receipt.get("http_status", 0) in range(200, 300):
                require(receipt.get("actual_model_version") == EXPECTED_MODEL, "actual model differs")
    reader.stage = "POST_JOINT_100_LOCK_EVALUATION_ONLY"
    return rows, by_qa, prepared_prereg


def answer_mentions(answer, source_ids):
    """Chỉ phát hiện chuỗi explicit; không tự coi mention là citation hợp lệ."""
    matches = []
    for source_id in sorted(set(source_ids)):
        if source_id not in answer:
            continue
        for match in re.finditer(r"(?<![\w-])" + re.escape(source_id) + r"(?![\w-])", answer):
            matches.append({"text": match.group(), "start": match.start(), "end": match.end(),
                "kind": "EXPLICIT_SOURCE_ID_TEXT_MENTION", "source_unit_id": source_id,
                "proves_model_used_source": False})
    for match in re.finditer(r"\b(?:trang|page|p\.)\s*\d+(?:\s*[-–]\s*\d+)?", answer, flags=re.I):
        matches.append({"text": match.group(), "start": match.start(), "end": match.end(),
            "kind": "EXPLICIT_PAGE_TEXT_MENTION", "proves_model_used_source": False})
    return sorted(matches, key=lambda x: (x["start"], x["end"], x["kind"]))


def canonical_sources(reader, prereg, *, required):
    paths, pins = prereg.get("canonical_paths", {}), prereg.get("input_pins", {})
    require(not required or set(paths) == set(DATASETS), "canonical source paths missing")
    result = {}
    for dataset, entries in paths.items():
        path = local(entries["source_registry.jsonl"])
        expected = pins.get(str(path))
        require(expected, "canonical registry pin missing")
        reader.verify(path, expected)
        rows = reader.read(path, True, "CANONICAL_REVIEW_SOURCE")
        result[dataset] = {r["source_unit_id"]: r for r in rows}
        require(len(result[dataset]) == len(rows), "duplicate canonical source IDs")
    return result


def load_reference(reader, old_review):
    manifest_path = old_review / "input_manifest.json"
    review_lock_path = old_review / "review_lock.json"
    if review_lock_path.exists():
        lock = reader.read(review_lock_path)
        indexed = {p["path"]: p for p in lock.get("pins", [])}
        require("input_manifest.json" in indexed and "packets.jsonl" in indexed, "old review lock pins missing")
        reader.verify(manifest_path, indexed["input_manifest.json"]["sha256"])
    manifest = reader.read(manifest_path)
    require(manifest.get("qa_count") == 100, "reference packet count differs")
    reader.verify(old_review / "packets.jsonl", manifest.get("packets_sha256"))
    if review_lock_path.exists():
        require(indexed["packets.jsonl"]["sha256"] == manifest["packets_sha256"], "old review packet pins conflict")
    rows = reader.read(old_review / "packets.jsonl", True, "REFERENCE_PACKETS_CONTAIN_GOLD_POST_LOCK_ONLY")
    keys = [(r.get("dataset"), r.get("qa_id")) for r in rows]
    require(len(rows) == len(set(keys)) == 100, "reference packet duplicate/count")
    return dict(zip(keys, rows))


def prepare(live, prepared, output, *, old_review=OLD_REVIEW, check_boundary=True):
    live, prepared, output, old_review = map(local, (live, prepared, output, old_review))
    require(not output.exists(), "append-only review attempt already exists")
    if check_boundary:
        require(output.parent == OWN / "runs" and output.name.startswith("raw_context_review_"), "output boundary")
        require(live.parent == prepared.parent == OWN / "runs" and live.name.startswith("raw_context_challenger_live_")
                and prepared.name.startswith("raw_context_challenger_prepare_"), "locked input boundary")
    reader = Reader()
    rows, by_qa, prereg = load_joint_locked(reader, live, prepared)
    registries = canonical_sources(reader, prereg, required=check_boundary)
    references = load_reference(reader, old_review)
    expected = {(v["dataset"], k) for k, v in by_qa.items()}
    require(set(references) == expected, "reference QA matrix differs")
    packets, source_index = [], []
    prepared_sha = digest(prepared / "prepared.json")
    for row in rows:
        qa_id, dataset = row["qa_id"], row["dataset"]
        source, old = by_qa[qa_id], references[dataset, qa_id]
        require(old.get("question") == source["question"], "saved original question differs; no normalization")
        require(re.fullmatch(r"[A-Za-z0-9_-]+", qa_id) and isinstance(old.get("gold"), dict),
                "unsafe QA ID or reference Gold packet missing")
        evidence = source["evidence"]
        require(isinstance(evidence, list) and len(evidence) == 5
                and len({e.get("evidence_id") for e in evidence}) == 5, "five whole raw chunks required")
        raw_chunks, quotes, source_ids = [], [], []
        for rank, item in enumerate(evidence, 1):
            pointer = f"/datasets/{dataset}/raw_evidence_by_qa/{qa_id}/{rank - 1}"
            raw = {"rank": rank, "chunk_id": item["evidence_id"], "page": item["page"],
                "raw_content_sha256": text_sha(item["text"]), "prepared_json_pointer": pointer,
                "canonical_block_ids": item.get("source_context", {}).get("canonical_block_ids", []),
                "availability_is_not_model_usage": True}
            raw_chunks.append(raw)
            source_ids.append(item["evidence_id"])
            source_index.append({"dataset": dataset, "qa_id": qa_id, "kind": "RAW_CHUNK_AVAILABLE_IN_INPUT", **raw})
            for context in item.get("source_context", {}).get("items", []):
                require(context["page"] == item["page"], "context page differs from raw chunk")
                if dataset in registries:
                    canonical = registries[dataset].get(context["source_unit_id"])
                    require(canonical and canonical.get("text") == context["quote"]
                            and canonical.get("page") == context["page"]
                            and canonical.get("block_id") == context["block_id"]
                            and canonical.get("source_document_id") == context["source_document_id"]
                            and not canonical.get("table")
                            and canonical.get("source_type") not in {"table", "table_cell"}, "context canonical quote drift")
                quote = {"chunk_id": item["evidence_id"], **copy.deepcopy(context)}
                quotes.append(quote)
                source_ids.append(context["source_unit_id"])
                source_index.append({"dataset": dataset, "qa_id": qa_id,
                    "kind": "SOURCE_QUOTE_AVAILABLE_IN_INPUT", **quote, "quote_sha256": text_sha(context["quote"]),
                    "availability_is_not_model_usage": True})
        registry_ids = list(registries.get(dataset, {}))
        mentions = answer_mentions(row["answer_text"], source_ids + registry_ids)
        packet = {"dataset": dataset, "qa_id": qa_id, "question": source["question"],
            "classification": CLASSIFICATION, "answer_text": row["answer_text"],
            "runtime_terminal_status": row["terminal_status"], "runtime_outcome": copy.deepcopy(row),
            "gold": copy.deepcopy(old.get("gold")), "source_views": copy.deepcopy(old.get("source_views", [])),
            "reference_packet_path": str(old_review / "packets" / dataset / (qa_id + ".json")),
            "raw_chunks": raw_chunks, "source_context_quotes": quotes,
            "full_prepared_payload": {"path": str(prepared / "prepared.json"), "sha256": prepared_sha,
                "json_pointer": f"/datasets/{dataset}/raw_evidence_by_qa/{qa_id}"},
            "citation_schema_present": False, "actual_citations": None,
            "explicit_answer_mentions": mentions,
            "actual_citation_status": "TEXT_MENTIONS_REQUIRE_MANUAL_CHECK" if mentions else "NO_EXPLICIT_REFERENCE_DETECTED",
            "input_ids_are_model_used_labels": False,
            "review_template": {"dataset": dataset, "qa_id": qa_id, "arm": "raw_context_challenger",
                "verdict": "UNRESOLVED_REVIEW", "input_support": "UNRESOLVED", "citation_support": "UNRESOLVED",
                "source_refs": [], "actual_answer_citation_refs": [], "rationale": "", "error_stage": "",
                "human_verdict": None}}
        packets.append(packet)
    output.mkdir()
    for packet in packets:
        write(output / "packets" / packet["dataset"] / (packet["qa_id"] + ".json"), packet)
    write(output / "packets.jsonl", packets, True)
    write(output / "source_index.jsonl", source_index, True)
    write(output / "rubric.json", RUBRIC)
    write(output / "input_manifest.json", {"status": "POST_JOINT_100_LOCK_REVIEW_PACKETS_READY",
        "classification": CLASSIFICATION, "qa_count": 100, "created_at": datetime.now(timezone.utc).isoformat(),
        "live": str(live), "live_prediction_lock_sha256": digest(live / "prediction_lock.json"),
        "prepared": str(prepared), "prepared_lock_sha256": digest(prepared / "prepared_lock.json"),
        "reference_review": str(old_review), "packets_sha256": digest(output / "packets.jsonl"),
        "source_index_sha256": digest(output / "source_index.jsonl"), "new_api_calls": 0,
        "source_ids_are_input_availability_not_model_usage": True,
        "annotation_authority": RUBRIC["authority"], "human_review_accepted": False})
    write(output / "access_log.json", {"reads": reader.reads, "gold_reads_stage": "POST_JOINT_100_LOCK_EVALUATION_ONLY",
        "new_api_calls": 0, "new_generation": False, "Gold_mutated": False})
    write(output / "packet_lock.json", {"PACKETS_LOCKED": True, "qa_count": 100,
        "artifact_pins": {p.relative_to(output).as_posix(): digest(p) for p in output.rglob("*") if p.is_file()}})
    return {"output": str(output), "qa_count": 100, "new_api_calls": 0, "PACKETS_LOCKED": True}


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True)
    parser.add_argument("--prepared", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.live, args.prepared, args.output), ensure_ascii=True))


if __name__ == "__main__":
    main()
