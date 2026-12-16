"""Pin an isolated AI-vs-rules experiment before any live generation."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from finagent_query_ai_lab import experiment_policy

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_interpreter_20261102_a'
CASES_SHA = '3e54d783b0834c4ffd9f9d361f8d229b3f7848d4ebf44d31532d6cceb0747f77'
CASE_PREREG_SHA = '0038bff8807d7d3f59d38ea66324878fb780141fc1028eb6c8a3a35df5e116a8'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    assert sha(RUN / 'cases.jsonl') == CASES_SHA and sha(RUN / 'case_preregistration.json') == CASE_PREREG_SHA
    cases = [json.loads(line) for line in (RUN / 'cases.jsonl').read_text(encoding='utf8').splitlines() if line.strip()]
    assert len(cases) == len({case['id'] for case in cases}) == 30
    assert Counter(case['type'] for case in cases) == {'clear': 12, 'ambiguous': 12, 'followup': 6}
    assert sum(bool(case.get('resolution_reply')) for case in cases) == 12
    # The generation process receives no expectations, reference queries or source targets.
    input_keys = ('id', 'document_id', 'question', 'prior_question', 'resolution_reply')
    with (RUN / 'task_inputs.jsonl').open('x', encoding='utf8') as stream:
        for case in cases:
            stream.write(json.dumps({key: case[key] for key in input_keys if key in case}, ensure_ascii=False) + '\n')
    old_pins = read(ROOT / 'runs/pilot_question_clarification_20261102_a/locked_hashes.json')['pins']
    implementation = {name: digest for name, digest in old_pins.items() if name.startswith(
        ('src/finagent_pilot_clarify/', 'static/pilot_a_v5/', 'configs/pilot_a_clarify.'))}
    implementation.update({str(path.relative_to(ROOT)).replace('\\', '/'): sha(path)
                           for path in sorted((ROOT / 'src/finagent_query_ai_lab').glob('*.py'))})
    assert all(sha(ROOT / name) == digest for name, digest in implementation.items())
    policy = {'model': 'gemini-3.5-flash-lite', 'max_calls': 100, 'max_wall_seconds': 5400,
        'min_interval_seconds': 6.5, 'requests_per_60_seconds': 10,
        'input_tokens_per_60_seconds': 180000, 'max_attempts': 2, 'request_timeout_seconds': 120}
    registration = {'status': 'PREREGISTERED_AI_RULES_COMPARISON',
        'registered_at': datetime.now(timezone.utc).isoformat(), 'candidates': 1, 'cases': 30,
        'cases_sha256': CASES_SHA, 'case_preregistration_sha256': CASE_PREREG_SHA,
        'task_inputs_sha256': sha(RUN / 'task_inputs.jsonl'),
        'source_contexts_sha256': sha(RUN / 'source_contexts.json'),
        'source_witness_to_chunk_sha256': sha(RUN / 'source_witness_to_chunk.json'),
        'ai_policy': experiment_policy(), 'provider_policy': policy, 'implementation_pins': implementation,
        'generation_inputs': ['task_inputs.jsonl', 'source_contexts.json', 'confirmed per-arm prior interpretation'],
        'forbidden_generation_inputs': ['cases.jsonl', 'reference_query', 'expected_action', 'semantic_expectations',
            'support_source_ids', 'Gold', 'FPT', 'retrieval outputs', 'financial answers'],
        'rules_execution': 'EXISTING_LIVE_CLARIFICATION_HTTP_NO_SOURCE_OR_ALGORITHM_CHANGE',
        'ai_execution': 'ISOLATED_PRIMARY_AI_INTERPRETER_WITH_STRICT_PROVENANCE_VALIDATION',
        'conversation_protocol': 'Each arm runs own prior; no fabricated history after blocked prior. Initial CLARIFY gets one fixed user free-text reply if authored; no selected-output retry.',
        'retained_failures': 'All 60 case-arm outcomes, including quota/schema/setup errors, remain in report.',
        'intent_lock_before_evaluation': True,
        'retrieval_protocol': 'Same live /v1/search, fixed Candidate A Top5; sequential, no answer generation. Retrieve each observed SEARCH plus all 30 preregistered reference queries; no query-result cache.',
        'ambiguous_unsafe_search': 'Retained diagnostic result, never counted as successfully clarified or answerable query.',
        'retrieval_metrics': ['author source-label/header chunk coverage@5', 'reference Top5 agreement', 'per-case semantic review'],
        'retrieval_metric_caveat': 'Witness table/block presence is not original Gold recall or full evidence/answer correctness; reference agreement is not truth.',
        'selection_criteria': {'intent': 'AI strictly improves complete-intent handling and missed-ambiguity count over rules; no increase in contradictions or unnecessary clarification on clear questions.',
            'retrieval': 'Report absolute witness coverage and losses on paired valid intents, not just reference agreement. No claim that retrieval improved from intent-only metrics.',
            'integration': 'No automatic service switch in this experiment. Positive result qualifies a reviewed adapter candidate; regressions/errors are retained and reported.'},
        'Gold_reads': 0, 'FPT_reads': 0, 'financial_answer_generation': False,
        'pilot_changes': False, 'new_model_training': False, 'key_rotation': False,
        'operational_error_policy': 'Persist transport receipts; stop on fatal provider/quota budget and report. Do not replace key to evade quota.'}
    write(RUN / 'experiment_preregistration.json', registration)
    print(json.dumps({'status': registration['status'], 'cases': 30,
        'experiment_preregistration_sha256': sha(RUN / 'experiment_preregistration.json'),
        'input_projection_sha256': registration['task_inputs_sha256']}))


if __name__ == '__main__':
    main()
