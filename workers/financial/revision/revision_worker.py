"""Experimental entry point; start the sealed protocol with two local overrides."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import secrets
import sys
import uuid

HERE = Path(__file__).resolve().parent


def create_feature(bundle_root, *, gemini_api_key=None, runtime_dir=None,
                   actor="analyst", warmup=True, offline=False):
    from integration.finagent_feature import MODEL, OfflineProvider, ResearchFeature
    from integration.portability import activate_bundle
    root = activate_bundle(bundle_root)
    if sys.version_info[:2] != (3, 11) or actor not in {"analyst", "reviewer"}:
        raise RuntimeError("revision requires the same isolated worker runtime")
    runtime_dir = Path(runtime_dir).resolve() if runtime_dir else (
        root / ".runtime_cache/handoff" / uuid.uuid4().hex)
    if not runtime_dir.is_relative_to(root) or runtime_dir == root:
        raise ValueError("worker output path must be inside the staged bundle runtime")
    runtime_dir.mkdir(parents=True, exist_ok=True)
    from finagent_pilot.api import ServicePolicy
    from finagent_pilot.retrieval import FrozenModelOwner
    from finagent_pilot.reviews import ReviewStore
    from finagent_pilot_flash31_runtime.api import create_app
    from finagent_pilot_flash31_runtime.engine import Flash31ScopeEngine
    from finagent_pilot_flash31_runtime.model import AIQuestionInterpreterConfirm, CandidateAProvider
    from finagent_pilot_responsive.runtime import MonitoredEngine, RuntimeMonitor
    from period_overlay import parse_periods, wrap_interpreter
    from statement_overlay import FlowStatementRetrieval, preserve_fields

    Base = wrap_interpreter(AIQuestionInterpreterConfirm)

    class Interpreter(Base):
        def __call__(self, question, engine_or_context, history=(), *, record_id=None):
            result = super().__call__(question, engine_or_context, history, record_id=record_id)
            return preserve_fields(result, question)

    manifest = root / "configs/pilot_source_manifest.json"
    documents = list(json.loads(manifest.read_text(encoding="utf8"))["documents"])
    tokens = {role: secrets.token_urlsafe(32) for role in ("analyst", "reviewer")}
    credentials = {tokens[role]: {"principal_id": "handoff_" + role, "tenant_id": "handoff_local",
        "document_ids": documents, "roles": [role]} for role in tokens}
    cfg = json.loads((root / "configs/pilot_a_dialogue.local.json").read_text(encoding="utf8"))
    key = gemini_api_key or os.environ.get("GEMINI_API_KEY")
    if not offline and not key:
        raise ValueError("missing provider credential")
    provider = OfflineProvider() if offline else CandidateAProvider(
        key, runtime_dir / "provider", {**cfg["provider_policy"], "model": MODEL})
    owner, monitor = FrozenModelOwner(root), RuntimeMonitor()
    engines = {}
    names = ("revision_worker.py", "statement_overlay.py", "period_overlay.py", "dialogue_maintenance.py")
    with (runtime_dir / "revision.json").open("x", encoding="utf8") as file:
        json.dump({"revision": "financial_dialogue_maintenance_r2", "model": MODEL,
            "overlays": {n: hashlib.sha256((HERE / n).read_bytes()).hexdigest() for n in names}}, file)
    try:
        for document in documents:
            engine = Flash31ScopeEngine(root, document, source_manifest=manifest,
                provider=provider, model_owner=owner, output_directory=runtime_dir / "inference" / document)
            engine.retrieval = FlowStatementRetrieval(engine.retrieval, engine.document, parse_periods)
            if warmup and not offline:
                engine.retrieval.prepare_index()
            engines[document] = MonitoredEngine(engine, monitor)
        app = create_app(engines, credentials, policy=ServicePolicy(**cfg["policy"]),
            review_store=ReviewStore(runtime_dir / "reviews", allowed_root=root, max_snapshot_bytes=4194304),
            audit_path=runtime_dir / "audit.jsonl", interpreter=Interpreter(provider),
            clarification_journal_path=runtime_dir / "clarifications")
        app.state.runtime = monitor
        if warmup and not offline:
            monitor.warmup(owner)
            if monitor.snapshot()["model_state"] != "READY":
                raise RuntimeError("BGE warmup failed")
        return ResearchFeature(app, engines, provider, monitor, root, runtime_dir, tokens, actor)
    except BaseException:
        provider.close()
        raise


if __name__ == "__main__":
    # FinAgentClient invoked the same isolated protocol, through a local
    # launcher. Only this disposable worker process binds the new factory.
    worker = Path(sys.argv.pop(1)).resolve()
    root = worker.parent.parent
    if worker != root / "integration/worker.py":
        raise SystemExit(2)
    sys.path[:0] = [str(HERE), str(root)]
    from integration import finagent_feature
    finagent_feature.create_feature = create_feature
    runpy.run_path(str(worker), run_name="__main__")
