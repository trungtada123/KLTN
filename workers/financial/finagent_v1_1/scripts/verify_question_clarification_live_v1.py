"""Exercise real clarification HTTP endpoints without retrieval or generation."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs/pilot_question_clarification_20261102_a"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def main():
    access = read(ROOT / ".runtime_cache/pilot_a_v1/demo_access.json")
    client = requests.Session()
    client.trust_env = False
    client.headers.update({"Authorization": "Bearer " + access["api_key"]})
    base = access["url"].rstrip("/")
    rows, timings = [], []

    def request(method, path, body=None, expected=200, authenticated=True):
        began = time.monotonic()
        session = client if authenticated else requests.Session()
        if not authenticated:
            session.trust_env = False
        response = session.request(method, base + path, json=body, timeout=45)
        timings.append(time.monotonic() - began)
        rows.append({"method": method, "path": path, "status": response.status_code})
        assert response.status_code == expected, (path, response.status_code, response.text[:200])
        assert response.headers.get("cache-control") == "no-store"
        return response

    assert request("GET", "/v1/clarification/status").json()["version"] == "pilot-a-v5-clarify"
    assert b"/assets/pilot_a_v5/app.js" in request("GET", "/").content
    assert request("GET", "/assets/pilot_a_v5/app.js").headers["content-type"].startswith(("application/javascript", "text/javascript"))
    request("POST", "/v1/query/interpret", {"document_id": "acb_dev2", "question": "Lợi nhuận kỳ này bao nhiêu?"}, expected=401, authenticated=False)
    records = []
    for doc, question in (
        ("sawaco_dev", "Lợi nhuận sau thuế trong quý 3 năm 2025 là bao nhiêu?"),
        ("acb_dev2", "Lợi nhuận sau thuế trong sáu tháng đầu năm 2025 là bao nhiêu?"),
        ("hpg_dev3", "Tổng tài sản tại ngày 30/6/2025 là bao nhiêu?"),
    ):
        result = request("POST", "/v1/query/interpret", {"document_id": doc, "question": question}).json()
        assert result["action"] == "SEARCH", (doc, result)
        assert result["resolved_question"] == question
        records.append({"document_id": doc, "original_question": question, "result": result})

    vague = request("POST", "/v1/query/interpret", {"document_id": "acb_dev2", "question": "Lợi nhuận kỳ này bao nhiêu?"}).json()
    assert vague["action"] == "CLARIFY" and len(vague["options"]) >= 2
    assert not vague.get("resolved_question")
    request("POST", "/v1/query/resolve", {"document_id": "hpg_dev3", "session_id": vague["session_id"],
        "expected_revision": vague["revision"], "free_text": "Lợi nhuận sau thuế sáu tháng đầu năm 2025"}, expected=404)
    option = next(row for row in vague["options"] if "sau thuế" in row["label"].casefold())
    chosen = request("POST", "/v1/query/resolve", {"document_id": "acb_dev2", "session_id": vague["session_id"],
        "expected_revision": vague["revision"], "selected_option_id": option["id"]}).json()
    request("POST", "/v1/query/resolve", {"document_id": "acb_dev2", "session_id": vague["session_id"],
        "expected_revision": vague["revision"], "selected_option_id": option["id"]}, expected=409)
    if chosen["action"] == "CLARIFY":
        chosen = request("POST", "/v1/query/resolve", {"document_id": "acb_dev2", "session_id": chosen["session_id"],
            "expected_revision": chosen["revision"], "free_text": "Lợi nhuận sau thuế sáu tháng đầu năm 2025"}).json()
    assert chosen["action"] == "SEARCH", chosen
    assert "sau thuế" in chosen["resolved_question"].casefold()
    records.append({"case": "click_then_optional_free_text", "original": vague, "resolved": chosen})

    other = request("POST", "/v1/query/interpret", {"document_id": "acb_dev2", "question": "Lợi nhuận kỳ này bao nhiêu?"}).json()
    free = request("POST", "/v1/query/resolve", {"document_id": "acb_dev2", "session_id": other["session_id"],
        "expected_revision": other["revision"], "free_text": "Tôi muốn lợi nhuận trước thuế sáu tháng đầu năm 2025."}).json()
    assert free["action"] == "SEARCH", free
    assert "trước thuế" in free["resolved_question"].casefold()
    records.append({"case": "free_text_instead_of_suggestion", "resolved": free})

    pins = read(OUT / "previous_implementation_pins.json")
    for name, expected in pins.items():
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == expected, name
    result = {"status": "PASS_LIVE_CLARIFICATION_HTTP_NO_GENERATION", "created_at": datetime.now(timezone.utc).isoformat(),
        "requests": rows, "cases": records, "prior_implementation_pins_checked": len(pins),
        "max_request_seconds": max(timings), "retrieval_calls": 0, "Gemini_calls": 0,
        "browser_render_verified": False, "new_answer_accuracy_claim": False}
    with (OUT / "live_http_validation.json").open("x", encoding="utf8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({key: result[key] for key in ("status", "prior_implementation_pins_checked", "retrieval_calls", "Gemini_calls")}))


if __name__ == "__main__":
    main()
