"""Preregister the assumption-confirmation revision before new model outputs."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from finagent_query_confirm import build_context, experiment_policy, make_request
from finagent_pilot.engine import CandidateAEngine

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_confirm_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def rows(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line.strip()]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    RUN.mkdir(exist_ok=True)
    assert sha(RUN / 'fresh_cases.jsonl') == '8e9aa0dea0d9006a94c38759feae2cf15d73492fc2e3bdd82b2f65770f6afdec'
    old_run = ROOT / 'runs/ai_query_v2_pilot_20261102_a'
    old_gate = read(old_run / 'gate_review.json')
    failures = {r['case_id'] for r in old_gate['records'] if r['verdict'] != 'PASS'}
    assert len(failures) == 10
    old_cases = rows(ROOT / 'runs/ai_query_interpreter_20261102_a/cases.jsonl') + rows(old_run / 'fresh_cases.jsonl')
    regression = [case for case in old_cases if case['id'] in failures]
    assert len(regression) == 10
    with (RUN / 'regression_cases.jsonl').open('x', encoding='utf8') as stream:
        for case in regression:
            stream.write(json.dumps(case, ensure_ascii=False) + '\n')
    fresh = rows(RUN / 'fresh_cases.jsonl')
    assert len(fresh) == 12
    with (RUN / 'task_inputs.jsonl').open('x', encoding='utf8') as stream:
        for group, cases in (('regression', regression), ('fresh', fresh)):
            for case in cases:
                stream.write(json.dumps({'group': group, **{key: case[key] for key in
                    ('id', 'document_id', 'question', 'prior_question', 'resolution_reply') if key in case}}, ensure_ascii=False) + '\n')
    contexts, measures = {}, []
    for identity in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
        engine = CandidateAEngine(ROOT, identity, source_manifest=ROOT / 'configs/pilot_source_manifest.json')
        context = build_context(engine)
        contexts[identity] = context
        body = make_request('Mình muốn tìm thông tin trong báo cáo này.', context)
        measures.append({'document_id': identity, 'metric_labels': len(context['metric_catalog']),
            'request_bytes': len(json.dumps(body, ensure_ascii=False).encode('utf8')),
            'catalog_identity': engine.catalog_identity})
    write(RUN / 'source_contexts.json', contexts)
    new_paths = [*ROOT.joinpath('src/finagent_query_confirm').glob('*.py'),
                 *ROOT.joinpath('src/finagent_pilot_confirm').glob('*.py'),
                 *ROOT.joinpath('static/pilot_a_v7').glob('*'), ROOT / 'configs/pilot_a_confirm.local.json']
    new_pins = {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path) for path in new_paths if path.is_file()}
    old_prereg = read(old_run / 'preregistration.json')
    assert all(sha(ROOT / name) == digest for name, digest in old_prereg['implementation_pins'].items())
    value = {'status': 'PREREGISTERED_QUERY_ASSUMPTION_CONFIRMATION_PILOT',
        'registered_at': datetime.now(timezone.utc).isoformat(), 'policy': experiment_policy(),
        'provider_policy': read(ROOT / 'configs/pilot_a_confirm.local.json')['provider_policy'],
        'implementation_pins': new_pins, 'old_v2_implementation_pins': old_prereg['implementation_pins'],
        'fresh_cases_sha256': sha(RUN / 'fresh_cases.jsonl'),
        'fresh_case_preregistration_sha256': sha(RUN / 'fresh_case_preregistration.json'),
        'regression_cases_sha256': sha(RUN / 'regression_cases.jsonl'),
        'task_inputs_sha256': sha(RUN / 'task_inputs.jsonl'), 'source_contexts_sha256': sha(RUN / 'source_contexts.json'),
        'source_measures': measures, 'live_case_counts': {'regression_known_failures': 10, 'fresh': 12},
        'offline_replay': {'cases': 42, 'input': str((old_run / 'outcomes.jsonl').relative_to(ROOT)),
            'sha256': sha(old_run / 'outcomes.jsonl'),
            'claim': 'Guard-only diagnostic on frozen V2 proposals; not newly generated predictions or answer accuracy.'},
        'protocol': 'One new model candidate, real provider through isolated v7 API; confirmed history only; one fixed authored reply per CLARIFY. Initial failures retained; no selective retry or prompt changes.',
        'generator_inputs': ['task_inputs.jsonl', 'source-only context', 'server confirmed history'],
        'generator_forbidden': ['expected_action', 'semantic_expectations', 'source targets', 'Gold', 'FPT', 'old outcomes'],
        'gate': {'regression': 'All10 known ambiguities must ask a relevant question initially, and apply the fixed explicit reply to a correct self-contained SEARCH.',
            'fresh': 'At least11/12 complete-intent cases, all3 ambiguous cases ask the missing field and apply reply, all3 followups preserve intent; zero accepted material contradiction.',
            'control': 'Guard-only replay must not newly block any previously correct clear query or followup; report discrepancies separately.',
            'technical': 'API/DOM/source pins pass, no terminal provider/contract errors, no answer generation before confirmed intent.',
            'release': 'Only after gate PASS: retain credentials, switch exact idle local pilot, external full code/config/prompt pin receipt, one real AI clarify-to-answer-to-PDF smoke. Roll back on operational failure.'},
        'candidate_limit': 1, 'financial_answer_accuracy_evaluated': False, 'retriever_modified': False,
        'Gold_reads': 0, 'FPT_reads': 0, 'production_approval': False}
    write(RUN / 'preregistration.json', value)
    print(json.dumps({'status': value['status'], 'cases': 22, 'preregistration_sha256': sha(RUN / 'preregistration.json'),
                      'source_measures': measures}, ensure_ascii=False))


if __name__ == '__main__':
    main()
