"""No-network checks using admitted source payloads, never answer fixtures."""
import hashlib
import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ARTIFACT_ROOT = next(
    (parent / "experiments" for parent in ROOT.parents
     if (parent / "experiments/exports/FinAgent_KLTN_Handoff_20261106").is_dir()),
    ROOT.parent / "experiments",
)
ADAPTER = run_path(str(ROOT / "scripts/financial-r2/source_labels.py"))


def bind_test_question(prepared, question):
    """Prepare a controlled question variant with the unchanged admitted PDF."""
    prepared["evidence_payload"]["user_request"].update(
        original_question=question, confirmed_clarifications=[],
    )
    prepared["context_sha256"] = hashlib.sha256(json.dumps(
        prepared["evidence_payload"], ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("value,expected", [
    ("tien gui cua khach hang", "tien gui khach hang"),
    ("tien gui khach hang", "tien gui khach hang"),
    ("tien gui tai ngan hang nha nuoc", "tien gui tai ngan hang nha nuoc"),
    ("tien gui va vay cac tctd khac", "tien gui va vay cac tctd khac"),
    ("tai san rieng", "tai san rieng"),
    ("tai san hop nhat", "tai san hop nhat"),
])
def test_only_standalone_possessive_is_optional(value, expected):
    assert ADAPTER["possessive_alias"](value) == expected


@pytest.fixture(scope="module")
def payload():
    # A separately installed artifact permits the same archived-input check in
    # the worker environment; generic installations skip this integration layer.
    base = ARTIFACT_ROOT / "financial_runtime_lifetime_20261108/after"
    snapshot = base / "ACB-total.json"
    if not snapshot.is_file():
        pytest.skip("Local admitted-payload artifact is not installed")
    catalog = os.getenv("FINAGENT_R2_TEST_CATALOG")
    if not catalog:
        pytest.skip("Set FINAGENT_R2_TEST_CATALOG to run against the staged R2 catalog")
    runtime = Path(catalog)
    if not runtime.is_dir():
        pytest.skip("Pinned source registry is not installed")
    sys.path.insert(0, str(runtime))
    from integration.portability import activate_bundle

    activate_bundle(runtime)
    latest = runtime / (
        "workspace/finagent_v1_1/.runtime_cache/handoff/"
        "1b50710d5887443882375620653c8212/inference/acb_dev2"
    )
    file = next(latest.glob("*/prepared_request.json"), None)
    if file is None:
        pytest.skip("Archived admitted source payload is not installed")
    ADAPTER["install_source_label_aliases"]()
    return json.loads(file.read_text())["prepared"]


@pytest.mark.parametrize("metric", ["tiền gửi khách hàng", "tiền gửi của khách hàng"])
def test_optional_possessive_selects_same_verified_total(payload, metric):
    from finagent_pilot_flash31_scope import refine_answer

    prepared = deepcopy(payload)
    question = (f"Trong bảng rủi ro tiền tệ của ACB, tổng {metric} bằng ngoại tệ "
                "tại 30/06/2025 là bao nhiêu triệu VND? Lấy cột Tổng cộng.")
    bind_test_question(prepared, question)
    before = deepcopy(prepared)
    result, selection = refine_answer(
        prepared, {"status": "ABSTAIN", "claims": []}, question,
    )
    assert result["status"] == "ANSWER_DRAFT"
    assert selection["primary_cell_id"] == "table_cell-3647"
    assert "16.766.953" in result["answer_text"]
    assert "1.190.986" not in result["answer_text"]
    assert prepared == before
    assert result["citation_validation"]["valid"] is True


@pytest.mark.parametrize("change", ["wrong_period", "balance_sheet", "two_metrics"])
def test_alias_never_substitutes_period_table_or_independent_metric(payload, change):
    from finagent_pilot_flash31_scope import refine_answer

    question = ("Trong bảng rủi ro tiền tệ của ACB, tổng tiền gửi khách hàng bằng ngoại tệ "
                "tại 30/06/2025 là bao nhiêu triệu VND?")
    if change == "wrong_period":
        question = question.replace("30/06/2025", "30/06/2035")
    elif change == "balance_sheet":
        question = question.replace("bảng rủi ro tiền tệ", "bảng cân đối kế toán riêng")
    else:
        question += " Đồng thời lấy tiền gửi và vay các TCTD khác."
    prepared = deepcopy(payload)
    bind_test_question(prepared, question)
    result, _ = refine_answer(prepared, {"status": "ABSTAIN", "claims": []}, question)
    assert result["status"] != "ANSWER_DRAFT"


def test_service_adapter_does_not_modify_dependency_sources(payload):
    import finagent_primary_scope_v2 as primary

    assert primary.verify_dependencies()
    # Installation is idempotent; no recursive wrapper accumulation.
    from finagent_pilot_flash31_scope import refine_answer
    ADAPTER["install_source_label_aliases"]()
    from finagent_pilot_flash31_scope import refine_answer as again
    assert refine_answer is again
