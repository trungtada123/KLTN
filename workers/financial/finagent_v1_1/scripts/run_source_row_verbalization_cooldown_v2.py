"""Operational-only two-hour wrapper; human approval required before live API."""

import argparse
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile


OWN = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
(OWN / ".runtime_cache").mkdir(exist_ok=True)
sys.pycache_prefix = tempfile.mkdtemp(prefix="row_cooldown_v2_", dir=OWN / ".runtime_cache")
sys.path.insert(0, str(OWN / "scripts"))
PROTOCOL = OWN / "docs/source_row_verbalization_cooldown_v2_protocol_20261022.md"
WRAPPER = Path(__file__).resolve()
MAX_WALL_SECONDS = 7200
ORIGINAL_HASHES = {
    "scripts/run_source_row_verbalization.py": "ce5cddd449417e78f19dcaa956e3e820f008d00561dd921297f671f3d2eee81c",
    "scripts/evaluate_source_row_verbalization.py": "529c964a933f51c8a858ff04b3d2f91efe74c43d56f2bb082d6271650492c012",
    "docs/source_row_verbalization_protocol_20261022.md": "f414fd7303ad6cad59597d3c80dddafea0638033aed9bdf6cb965157bc06836b"}


def require(condition, message):
    if not condition:
        raise ValueError("SOURCE_ROW_COOLDOWN_V2: " + message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_original_sources():
    pins = {str(OWN / relative): expected for relative, expected in ORIGINAL_HASHES.items()}
    require(all(digest(path) == expected for path, expected in pins.items()), "original runner/evaluator/protocol drift")
    return pins


def approval_metadata(note=None, *, approved=False, own_root=OWN):
    """The trusted operator supplies the human decision, never a secret value."""
    result = {"human_approved_two_hour_budget": bool(approved),
              "human_acceptance_note_path": None, "human_acceptance_note_sha256": None}
    if note is None:
        require(not approved, "approved live run requires a pinned human acceptance note")
        return result
    root, raw = Path(own_root).resolve(), Path(note)
    raw = root / raw if not raw.is_absolute() else raw
    path = raw.resolve()
    parts = [part.casefold() for part in path.parts]
    require(not raw.is_symlink() and path.is_file()
        and any(path.is_relative_to(root / folder) for folder in ("docs", "runs"))
        and not any(part.startswith(("qa_gold", ".env", "annotations")) or "fpt" in part
            or "hpg" in part or part in {"evaluation", "evaluations"} for part in parts),
        "human acceptance note must be a regular nonsensitive file under own docs/runs")
    require(path.read_bytes().strip(), "empty human acceptance note")
    result.update(human_acceptance_note_path=str(path), human_acceptance_note_sha256=digest(path))
    return result


def policy_for(original_policy, approval):
    policy = deepcopy(original_policy)
    require(policy["operational_schedule"]["max_wall_seconds"] == 3600, "unexpected original wall policy")
    policy["operational_schedule"]["max_wall_seconds"] = MAX_WALL_SECONDS
    policy["operational_addendum"] = {
        "version": "COOLDOWN_V2_TWO_HOUR_START_DEADLINE",
        "classification": "OPERATIONS_ONLY_NOT_HISTORICAL_SOURCE",
        "original_max_wall_seconds": 3600, "max_wall_seconds": MAX_WALL_SECONDS,
        "all_other_generation_and_scoring_behavior_unchanged": True,
        "fresh_all_200_required": True, "reuse_partial_answers": False,
        "resume": False, "selective_retry": False, **approval}
    return policy


@contextmanager
def configured_runner(approval, *, evaluator=None):
    """Patch timing/config bindings in memory, restoring every original binding."""
    original_pins = verify_original_sources()
    runner = importlib.import_module("run_source_row_verbalization")
    previous_policy, previous_protocol = runner.POLICY, runner.PROTOCOL
    previous_scheduler, previous_pins = runner.RequestScheduler, runner.implementation_pins
    evaluator_protocol = evaluator.PROTOCOL if evaluator is not None else None

    class CooldownScheduler(previous_scheduler):
        def __init__(self, *args, **kwargs):
            kwargs.setdefault("max_wall_seconds", MAX_WALL_SECONDS)
            super().__init__(*args, **kwargs)

    def implementation_pins():
        pins = previous_pins()
        additions = {**original_pins, str(WRAPPER): digest(WRAPPER), str(PROTOCOL): digest(PROTOCOL)}
        if approval["human_acceptance_note_path"]:
            path = approval["human_acceptance_note_path"]
            require(digest(path) == approval["human_acceptance_note_sha256"], "human acceptance note drift")
            additions[path] = approval["human_acceptance_note_sha256"]
        return runner.merge_pins(pins, additions)

    runner.POLICY, runner.PROTOCOL = policy_for(previous_policy, approval), PROTOCOL
    runner.RequestScheduler, runner.implementation_pins = CooldownScheduler, implementation_pins
    if evaluator is not None:
        evaluator.PROTOCOL = PROTOCOL
    try:
        yield runner
    finally:
        runner.POLICY, runner.PROTOCOL = previous_policy, previous_protocol
        runner.RequestScheduler, runner.implementation_pins = previous_scheduler, previous_pins
        if evaluator is not None:
            evaluator.PROTOCOL = evaluator_protocol


def run(output, *, stage="preflight", human_approved_two_hour_budget=False, human_acceptance_note=None):
    require(stage in {"preflight", "predict", "evaluate"}, "unsupported stage")
    verify_original_sources()
    if stage == "evaluate":
        original = importlib.import_module("run_source_row_verbalization")
        output = original.boundary(output)
        prereg = json.loads((output / "preregistration.json").read_bytes())
        recorded = prereg.get("policy", {}).get("operational_addendum", {})
        require(recorded.get("human_approved_two_hour_budget") is True, "joint attempt lacks human approval")
        approval = approval_metadata(recorded.get("human_acceptance_note_path"), approved=True)
        require(approval["human_acceptance_note_sha256"] == recorded.get("human_acceptance_note_sha256"),
            "registered human acceptance note drift")
        evaluator = importlib.import_module("evaluate_source_row_verbalization")
        with configured_runner(approval, evaluator=evaluator):
            return evaluator.run(output)
    if stage == "predict":
        require(human_approved_two_hour_budget, "HUMAN_APPROVAL_REQUIRED: --human-approved-two-hour-budget")
    approval = approval_metadata(human_acceptance_note, approved=human_approved_two_hour_budget)
    with configured_runner(approval) as runner:
        return runner.run(output, preflight=stage == "preflight")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stage", choices=("preflight", "predict", "evaluate"), default="preflight")
    parser.add_argument("--human-approved-two-hour-budget", action="store_true")
    parser.add_argument("--human-acceptance-note", type=Path)
    args = parser.parse_args(argv)
    try:
        result = run(args.output, stage=args.stage,
            human_approved_two_hour_budget=args.human_approved_two_hour_budget,
            human_acceptance_note=args.human_acceptance_note)
    except BaseException as error:
        print(json.dumps({"status": "BLOCKED_NOT_SCORED", "error_type": type(error).__name__,
            "exception_message_persisted": False}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
