import asyncio
import json
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest
from app.contexts.financial.application.report_publication import file_hash

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.fixture
def explicit_feature():
    extension = run_path(str(SCRIPTS / "financial_worker_explicit.py"))
    normal_calls = []

    class Interpreter:
        def __call__(self, question, engine, history=(), *, record_id=None):
            normal_calls.append((question, engine, history, record_id))
            return {"action": "CLARIFY"}

    class Feature:
        @staticmethod
        def methods():
            return ("interpret", "answer")

        def _request(self, method, path, body):
            assert (method, path) == ("POST", "/v1/query/interpret")

            async def invoke():
                return await asyncio.to_thread(
                    Interpreter(), body["question"], {"document_id": body["document_id"]},
                )

            return asyncio.run(invoke())

    extension["apply_explicit_interpretation"](Feature, Interpreter)
    return Feature(), Interpreter(), extension, normal_calls


def test_private_explicit_ticket_crosses_async_worker_thread_and_resets(explicit_feature):
    feature, interpreter, _, normal_calls = explicit_feature
    question = "Theo thuyết minh HPG, hàng tồn kho được ghi nhận theo nguyên tắc nào?"
    proposal = feature.interpret_explicit("hpg", question)
    assert proposal["action"] == "SEARCH" and proposal["resolved_question"] == question
    assert proposal["facts"]["intent_origin"] == "HOST_EXPLICIT_REPORT_REQUEST"
    assert proposal["facts"]["explicit_request"]["interpreter_provider_called"] is False
    assert not normal_calls
    assert feature.methods() == ("interpret", "answer", "interpret_explicit")
    assert interpreter("Lợi nhuận?", {"document_id": "hpg"}) == {"action": "CLARIFY"}
    assert len(normal_calls) == 1


@pytest.mark.parametrize("mismatch", ["document", "question", "history"])
def test_explicit_ticket_cannot_authorize_other_document_text_or_history(
    explicit_feature, mismatch,
):
    _, interpreter, extension, normal_calls = explicit_feature
    context = extension["_EXPLICIT_REQUEST"]
    token = context.set(("hpg", "original"))
    try:
        with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
            interpreter(
                "other" if mismatch == "question" else "original",
                SimpleNamespace(document_id="other" if mismatch == "document" else "hpg"),
                [{"confirmed": True}] if mismatch == "history" else (),
            )
    finally:
        context.reset(token)
    assert not normal_calls


def test_ordinary_interpreter_rebinding_is_preserved(explicit_feature):
    _, interpreter, _, normal_calls = explicit_feature
    # The staging wrapper keeps the original function globals available to the
    # revision overlay and retains keyword-only defaults and closures.
    assert interpreter.__call__.__kwdefaults__ == {"record_id": None}
    history = [{"kind": "user_clarification", "value": "trước thuế"}]
    interpreter("Lợi nhuận?", {"document_id": "hpg"}, history, record_id="x")
    assert normal_calls == [("Lợi nhuận?", {"document_id": "hpg"}, history, "x")]


def test_staging_explicit_extension_is_opt_in_and_hashes_all_modified_files(tmp_path):
    stage = run_path(str(SCRIPTS / "stage_financial_worker_usage.py"))["stage"]
    base = tmp_path / "base"
    integration = base / "integration"
    integration.mkdir(parents=True)
    files = {
        "worker.py": "# original catalog worker\n",
        "worker_base.py": "ALLOWED_METHODS = frozenset({\n"
        "    'interpret', 'resolve', 'answer',\n})\n",
        "client.py": "_METHODS = frozenset({'interpret', 'resolve', 'answer'})\n"
        "class FinAgentClient:\n    def resolve(self):\n        pass\n",
    }
    for name, value in files.items():
        (integration / name).write_text(value, encoding="utf-8")
    manifest = {
        "files": [{"path": f"integration/{name}", "sha256": file_hash(integration / name),
                   "size_bytes": (integration / name).stat().st_size} for name in files],
    }
    (base / "BUNDLE_MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    default = stage(base, tmp_path / "default")
    explicit = stage(base, tmp_path / "explicit", explicit_intent=True)
    assert not (default / "integration/financial_worker_explicit.py").exists()
    assert "interpret_explicit" not in (default / "integration/client.py").read_text()
    result = json.loads((explicit / "BUNDLE_MANIFEST.json").read_text())
    assert result["worker_explicit_intent"] == "HOST_EXPLICIT_REPORT_REQUEST"
    for item in result["files"]:
        path = explicit / item["path"]
        assert path.stat().st_size == item["size_bytes"]
        assert file_hash(path) == item["sha256"]
    assert "def interpret_explicit" in (explicit / "integration/client.py").read_text()
    assert "interpret_explicit" in (explicit / "integration/worker_base.py").read_text()
    for name, value in files.items():
        assert (integration / name).read_text() == value
    with pytest.raises(ValueError, match="underlying"):
        stage(explicit, tmp_path / "double-overlay", explicit_intent=True)
