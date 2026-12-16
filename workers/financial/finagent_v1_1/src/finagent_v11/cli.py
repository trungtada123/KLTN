"""Local development and shadow-service commands, never an automatic release."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import tempfile

from .engine import Copilot
from .experiments import ingest, load_catalog, reevaluate_locked, run_experiment
from .models import QuerySpec
from .storage import ROOT, read_json, verify_v1_integrity, write_json
from .storage import digest


def _output(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def _write_demo_credential(root, value):
    root = Path(root).resolve()
    directory = root / ".runtime_cache"
    if directory.is_symlink() or not directory.resolve().is_relative_to(root):
        raise ValueError("private credential directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    private = directory / "demo_access.json"
    if private.is_symlink():
        raise ValueError("private credential file must not be a symlink")
    fd, temporary_name = tempfile.mkstemp(prefix=".credential_", suffix=".tmp", dir=directory)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, private)
    finally:
        if temporary.exists():
            temporary.unlink()
    return private


def serve(config_path, *, local_demo=False):
    import uvicorn
    from .api import ServicePolicy, create_app, credentials_from_environment
    from .reviews import ReviewStore
    config = read_json(config_path)
    if config.get("host") not in {"127.0.0.1", "::1", "localhost"} or config.get("shadow_only") is not True:
        raise ValueError("current v1.1 release is loopback SHADOW_ONLY")
    engines = {}
    for document in config["documents"]:
        path = (ROOT / document["facts_path"]).resolve()
        if not path.is_relative_to(ROOT):
            raise ValueError("service facts must be in v1.1")
        facts, receipt = load_catalog(path)
        engine = Copilot(facts, candidate_budget=config.get("candidate_budget", 40))
        engine.document_pdf_path = Path(receipt["sources"]["pdf"]["path"]).resolve()
        engine.document_pdf_sha256 = receipt["sources"]["pdf"]["sha256"]
        engine.catalog_identity = {"source_document_id": receipt["source_document_id"],
                                   "facts_sha256": receipt["fact_sha256"],
                                   "facts_manifest_sha256": digest(path.parent / "facts_manifest.json")}
        engines[document["document_id"]] = engine
    if local_demo:
        key = secrets.token_urlsafe(36)
        reviewer_key = secrets.token_urlsafe(36)
        credentials = {key: {"principal_id": "local_demo", "tenant_id": "local",
                             "document_ids": list(engines), "roles": ["analyst", "query_spec_operator"]},
                       reviewer_key: {"principal_id": "local_reviewer", "tenant_id": "local",
                                      "document_ids": list(engines), "roles": ["reviewer"]}}
        private = _write_demo_credential(ROOT, {"api_key": key, "url": f"http://127.0.0.1:{config['port']}",
                                             "reviewer_api_key": reviewer_key,
                                             "mode": "LOCAL_SHADOW_DEMO", "production_verified": False})
        print("Local credential file:", private, flush=True)
    else:
        credentials = credentials_from_environment(config["principals"])
    audit = (ROOT / config.get("audit_path", "runs/service/audit.jsonl")).resolve()
    if not audit.is_relative_to(ROOT):
        raise ValueError("audit output must be in v1.1")
    review_store = None
    if config.get("review_path"):
        review_path = ROOT / config["review_path"]
        review_store = ReviewStore(review_path, allowed_root=ROOT)
    app = create_app(engines, credentials, audit_path=audit, shadow_only=True,
                     review_store=review_store,
                     policy=ServicePolicy(**config.get("policy", {})))
    print(f"SHADOW_ONLY http://127.0.0.1:{config['port']}", flush=True)
    uvicorn.run(app, host=config["host"], port=int(config["port"]), access_log=False, log_level="warning")


def main():
    parser = argparse.ArgumentParser(prog="finagent-copilot")
    parser.add_argument("--project-root", type=Path, default=ROOT.parent)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify-v1")
    ingest_parser = commands.add_parser("ingest")
    ingest_parser.add_argument("--dataset", choices=("sawaco_dev", "acb_dev2"), required=True)
    ingest_parser.add_argument("--output", type=Path, required=True)
    exp_parser = commands.add_parser("experiment")
    exp_parser.add_argument("--dataset", choices=("sawaco_dev", "acb_dev2"), required=True)
    exp_parser.add_argument("--facts", type=Path, required=True)
    exp_parser.add_argument("--output", type=Path, required=True)
    exp_parser.add_argument("--budgets", type=int, nargs="+", default=(10, 20, 40))
    exp_parser.add_argument("--cloud-intent-model", default=None)
    exp_parser.add_argument("--resume-intents-from", type=Path)
    evaluation = commands.add_parser("reevaluate")
    evaluation.add_argument("--dataset", choices=("sawaco_dev", "acb_dev2"), required=True)
    evaluation.add_argument("--attempt", type=Path, required=True)
    evaluation.add_argument("--output", type=Path, required=True)
    ask = commands.add_parser("ask")
    ask.add_argument("--facts", type=Path, required=True)
    ask.add_argument("--question", required=True)
    ask.add_argument("--spec", type=Path)
    service = commands.add_parser("serve")
    service.add_argument("--config", type=Path, required=True)
    service.add_argument("--local-demo", action="store_true")
    args = parser.parse_args()
    if args.command == "verify-v1":
        _output(verify_v1_integrity(args.project_root))
    elif args.command == "ingest":
        _output(ingest(args.project_root, args.dataset, args.output))
    elif args.command == "experiment":
        if len(set(args.budgets)) != len(args.budgets) or any(not 1 <= b <= 200 for b in args.budgets):
            parser.error("budgets must be unique values in 1..200")
        _output(run_experiment(args.project_root, args.dataset, args.facts, args.output, tuple(args.budgets), args.cloud_intent_model, args.resume_intents_from))
    elif args.command == "ask":
        facts, _ = load_catalog(args.facts)
        spec = QuerySpec.from_dict(read_json(args.spec)) if args.spec else None
        if spec and spec.question and spec.question != args.question:
            raise ValueError("query spec question mismatch")
        _output(Copilot(facts).answer(args.question, spec))
    elif args.command == "reevaluate":
        _output(reevaluate_locked(args.project_root, args.dataset, args.attempt, args.output))
    elif args.command == "serve":
        serve(args.config, local_demo=args.local_demo)


if __name__ == "__main__":
    main()
