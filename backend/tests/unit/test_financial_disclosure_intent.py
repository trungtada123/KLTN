"""Verify the actual disclosure normalizer without model calls or source edits."""
import os
import sys
from copy import deepcopy
from pathlib import Path
from runpy import run_path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ADAPTER = run_path(str(ROOT / "scripts/financial-r2/disclosure_intent.py"))


@pytest.fixture(scope="module")
def normalizer():
    bundle_path = os.getenv("FINAGENT_R2_TEST_CATALOG")
    if not bundle_path:
        pytest.skip("Set FINAGENT_R2_TEST_CATALOG to run against the staged R2 catalog")
    bundle = Path(bundle_path)
    revision = bundle.parent / "assets/revision"
    if not bundle.is_dir() or not revision.is_dir():
        pytest.skip("Staged R2 source registry is not installed")
    sys.path.insert(0, str(bundle))
    from integration.portability import activate_bundle

    activate_bundle(bundle)
    ADAPTER["install_disclosure_intent"](revision)
    return sys.modules["dialogue_maintenance"].normalize_disclosure


def proposal(question):
    return {"action": "CLARIFY", "original_question": question, "missing_fields": ["period"],
            "intent": {"task": "lookup", "metrics": ["giá trị hợp lý"], "periods": []}}


CONTEXT = {"document_id": "example", "source_document_id": "source-example", "source_only": True,
           "report_period": {"start": "2025-01-01", "end": "2025-06-30"}}


def test_qualitative_valuation_does_not_require_selecting_numeric_period(normalizer):
    question = "Báo cáo HPG nói gì về việc xác định giá trị hợp lý của các công cụ tài chính?"
    raw = proposal(question)
    before = deepcopy(raw)
    result = normalizer(raw, question, CONTEXT)
    assert result["action"] == "SEARCH"
    assert result["intent"]["task"] == "narrative"
    assert result["intent"]["periods"] == []
    assert result["resolved_question"] == question
    assert result["disclosure_period_role"]["financial_answer_generated"] is False
    assert raw == before


@pytest.mark.parametrize("suffix", [
    " Giá trị là bao nhiêu?", " So sánh với kỳ trước.", " Tăng hay giảm?",
    " Tại ngày 31/12/2035.",
])
def test_numeric_temporal_requirements_still_require_guard(normalizer, suffix):
    question = "Báo cáo nói gì về việc xác định giá trị hợp lý của công cụ tài chính?" + suffix
    raw = proposal(question)
    assert normalizer(raw, question, CONTEXT) is raw


def test_other_missing_field_is_not_silently_confirmed(normalizer):
    question = "Báo cáo nói gì về việc xác định giá trị hợp lý?"
    raw = {**proposal(question), "missing_fields": ["metric", "period"]}
    assert normalizer(raw, question, CONTEXT) is raw
