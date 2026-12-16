"""Two synthetic provider checks, never document inference or a benchmark."""

import argparse
import json
from pathlib import Path

import run_capability_r6 as runner
from intent_r6 import contract_sha256, intent_request_r6, parse_intent_r6_with_provenance
from finagent_v11.storage import digest, write_json
from finagent_v11.structured_cloud_r4 import linker_wire_schema


QUESTIONS = (
    ("Tổng tài sản tại ngày 30/6/2025 so với ngày 31/12/2024, kỳ nào lớn hơn? Nêu số liệu của cả hai kỳ bằng Triệu VND.", "comparison", None),
    ("Doanh thu Quý 3 năm 2025 cao hơn Quý 3 năm 2024 bao nhiêu?", "calculation", "difference"),
)


def probe(output, *, wire_size_projection=False):
    output = runner.boundary(output)
    runner.require(not output.exists(), "synthetic probe is append-only")
    secret = runner.r4.load_secret()
    output.mkdir()
    write_json(output / "preregistration.json", {
        "classification": "SYNTHETIC_PROVIDER_COMPATIBILITY_NOT_BENCHMARK", "max_network_calls": 4,
        "documents_read": 0, "gold_content_reads": 0, "request_contract_sha256": contract_sha256(),
        "implementation_sha256": digest(Path(__file__)),
        "intent_source_sha256": digest(Path(__file__).with_name("intent_r6.py")),
        "wire_size_projection": wire_size_projection,
        "questions": [q for q, _task, _operation in QUESTIONS]})
    cloud = runner.QuotaScheduleCloud(secret, model="gemini-3.5-flash-lite", receipt_directory=output / "cloud",
                                       max_network_calls=4, min_interval_seconds=3.0, max_attempts=2,
                                       timeout_seconds=45, max_wall_seconds=90)
    del secret
    outcomes = []
    for index, (question, task, operation) in enumerate(QUESTIONS):
        origin = "provider"
        try:
            request = intent_request_r6(question)
            if wire_size_projection:
                request["response_schema"] = linker_wire_schema(request["response_schema"])
            payload = cloud.propose(**request)
            origin = "validation"
            spec, provenance = parse_intent_r6_with_provenance(payload, question)
            passed = spec.task == task and spec.operation == operation and not spec.clarification_reasons
            if index == 0:
                passed &= len(spec.operands) == 2 and all(o.unit == "Triệu VND" for o in spec.operands)
            record = {"passed": bool(passed), "query_spec": spec.to_dict(), "provenance": provenance}
        except (ValueError, TimeoutError) as error:
            record = {"passed": False, **runner.safe_error("intent", error, origin=origin)}
        outcomes.append(record)
        write_json(output / f"outcome_{index + 1:02d}.json", record)
    result = {"status": "SYNTHETIC_PROBE_PASS" if all(r["passed"] for r in outcomes) else "SYNTHETIC_PROBE_FAILED",
              "network_calls": cloud.calls, "questions": 2, "documents_read": 0, "gold_content_reads": 0,
              "benchmark_predictions_created": False}
    write_json(output / "result.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--wire-size-projection", action="store_true")
    args = parser.parse_args()
    result = probe(args.output, wire_size_projection=args.wire_size_projection)
    raise SystemExit(0 if result["status"] == "SYNTHETIC_PROBE_PASS" else 1)
