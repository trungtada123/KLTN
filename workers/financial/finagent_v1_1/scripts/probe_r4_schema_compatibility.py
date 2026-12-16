"""Synthetic API schema compatibility only; no document, questions or Gold IO."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

OWN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OWN / "src"))
sys.path.insert(0, str(OWN / "scripts"))
from run_capability_r4 import load_secret
from finagent_v11.grounded_answer import GroundedAnswerContract
from finagent_v11.metric_linking import build_link_request, validate_link_response
from finagent_v11.models import Fact, OperandSpec, QuerySpec
from finagent_v11.storage import write_json
from finagent_v11.structured_cloud_r4 import StructuredCloudR4


def basic_wire(schema):
    if isinstance(schema, list):
        return [basic_wire(item) for item in schema]
    if isinstance(schema, dict):
        return {key: basic_wire(value) for key, value in schema.items()
                if key not in {"minLength", "maxLength", "minItems", "maxItems"}}
    return schema


def run():
    directory = OWN / "runs" / ("capability_r4_schema_probe_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))
    directory.mkdir()
    cloud = StructuredCloudR4(load_secret(), model="gemini-3.5-flash-lite", receipt_directory=directory / "cloud",
                              max_network_calls=12, max_attempts=1, min_interval_seconds=3,
                              timeout_seconds=45, max_wall_seconds=90)
    fact = Fact("synthetic-f1", "synthetic-doc", "synthetic-cell", "synthetic-table", "synthetic-block", 1, 1, 1,
                "123", "123", "Total assets", metric_path=("Assets", "Total assets"),
                column_path=("30/6/2025",), period_end="2025-06-30", period_kind="instant",
                unit="Million VND", scope="separate", basis="as_reported", table_title="Balance sheet",
                grounding={"page": 1, "box": {"xmin": .1, "xmax": .2, "ymin": .1, "ymax": .2}})
    spec = QuerySpec("lookup", (OperandSpec("value", "Total assets", "2025-06-30", unit="Million VND", scope="separate", period_kind="instant"),),
                     question="What are total assets separately at 30/6/2025 in Million VND?")
    by_id, candidates = {fact.fact_id: fact}, {"value": [fact.fact_id]}
    request = build_link_request(spec, candidates, by_id)
    block = {"source_document_id": "synthetic-doc", "source_unit_id": "synthetic-text", "source_type": "text",
             "block_id": "synthetic-block", "page": 1, "grounding": fact.grounding,
             "text": "Công ty áp dụng phương pháp bình quân gia quyền để tính giá hàng tồn kho."}
    narrative = GroundedAnswerContract("Công ty tính giá hàng tồn kho theo phương pháp nào?", [block], source_document_id="synthetic-doc")
    nrequest = narrative.build_request()
    results = []
    for stage, req, validate in (
        ("metric_link", {**request, "user_prompt": json.dumps(request["payload"], ensure_ascii=False)},
         lambda answer: validate_link_response(answer, spec, candidates, by_id)),
        ("narrative", nrequest, narrative.validate),
    ):
        for variant in ("full_application_schema", "wire_without_size_constraints"):
            schema = req["response_schema"] if variant == "full_application_schema" else basic_wire(req["response_schema"])
            try:
                answer = cloud.propose(stage="synthetic_probe", system_prompt=req["system_prompt"],
                                       user_prompt=req["user_prompt"], response_schema=schema)
                proposal = validate(answer)
                results.append({"stage": stage, "variant": variant, "transport_pass": True,
                                "local_full_validation_pass": True, "proposal_status": proposal["status"]})
            except ValueError as error:
                results.append({"stage": stage, "variant": variant, "transport_or_validation_pass": False,
                                "error_type": type(error).__name__})
            print(results[-1], flush=True)
    write_json(directory / "result.json", {"classification": "SYNTHETIC_SCHEMA_COMPATIBILITY_NOT_QUALITY_BENCHMARK",
               "results": results, "network_attempts": cloud.calls, "gold_content_reads": 0,
               "document_reads": 0, "local_backend_constraints_not_relaxed": True})


if __name__ == "__main__":
    run()
