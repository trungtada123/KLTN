"""Source preflight and preregistration before V2 live verification."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from finagent_pilot.engine import CandidateAEngine
from finagent_query_ai_v2 import build_context, experiment_policy, make_request

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/ai_query_v2_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    RUN.mkdir(exist_ok=True)
    assert sha(RUN / 'fresh_cases.jsonl') == 'ea8fe26da29fcf12fdde778956dc593c3c70e0fa43cf6586e22671d736421760'
    contexts, source_pins, measures = {}, {}, []
    for identity in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
        engine = CandidateAEngine(ROOT, identity, source_manifest=ROOT / 'configs/pilot_source_manifest.json')
        context = build_context(engine)
        contexts[identity] = context
        source_pins[identity] = engine.catalog_identity
        body = make_request('Bạn có thể giúp mình đọc báo cáo này không?', context)
        measures.append({'document_id': identity, 'metric_labels': len(context['metric_catalog']),
            'context_bytes': len(json.dumps(context, ensure_ascii=False).encode('utf8')),
            'request_bytes': len(json.dumps(body, ensure_ascii=False).encode('utf8')),
            'metric_catalog_total_unique': context['metric_catalog_total_unique'],
            'metric_catalog_truncated': context['metric_catalog_truncated']})
        assert len(context['metric_catalog']) >= 20
    write(RUN / 'source_contexts_v2.json', contexts)
    write(RUN / 'source_preflight.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'measurements': measures, 'source_catalogs': source_pins,
        'API_calls': 0, 'retrieval_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0})
    # Development regression cases were previously inspected; keep fresh cases separate.
    regression = [json.loads(line) for line in (ROOT / 'runs/ai_query_interpreter_20261102_a/cases.jsonl').read_text(encoding='utf8').splitlines()]
    fresh = [json.loads(line) for line in (RUN / 'fresh_cases.jsonl').read_text(encoding='utf8').splitlines()]
    inputs = []
    for group, cases in (('regression', regression), ('fresh', fresh)):
        for case in cases:
            inputs.append({'group': group, **{key: case[key] for key in
                ('id', 'document_id', 'question', 'prior_question', 'resolution_reply') if key in case}})
    with (RUN / 'task_inputs.jsonl').open('x', encoding='utf8') as stream:
        for record in inputs:
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')
    paths = [*ROOT.joinpath('src/finagent_query_ai_v2').glob('*.py'),
             *ROOT.joinpath('src/finagent_pilot_ai').glob('*.py'),
             *ROOT.joinpath('static/pilot_a_v6').glob('*'), ROOT / 'configs/pilot_a_ai.local.json']
    pins = {str(path.relative_to(ROOT)).replace('\\', '/'): sha(path) for path in paths if path.is_file()}
    provider_policy = read(ROOT / 'configs/pilot_a_ai.local.json')['provider_policy']
    write(RUN / 'preregistration.json', {'status': 'PREREGISTERED_AI_V2_INTERNAL_PILOT_GATE',
        'registered_at': datetime.now(timezone.utc).isoformat(), 'AI_policy': experiment_policy(),
        'provider_policy': provider_policy, 'implementation_pins': pins,
        'fresh_cases_sha256': sha(RUN / 'fresh_cases.jsonl'),
        'fresh_case_preregistration_sha256': sha(RUN / 'fresh_case_preregistration.json'),
        'regression_cases_path': 'runs/ai_query_interpreter_20261102_a/cases.jsonl',
        'regression_cases_sha256': sha(ROOT / 'runs/ai_query_interpreter_20261102_a/cases.jsonl'),
        'source_contexts_sha256': sha(RUN / 'source_contexts_v2.json'), 'task_inputs_sha256': sha(RUN / 'task_inputs.jsonl'),
        'cases': {'regression': 30, 'fresh': 12},
        'protocol': 'New V2 API via isolated TestClient with real provider, registered source engines and server sessions; no answer/retrieval. Each prior is actually run; no fabricated history. One fixed free-text reply to initial CLARIFY when authored. No selective retry/prompt changes.',
        'generator_does_not_read': ['expected_action', 'semantic_expectations', 'source_target_IDs', 'Gold', 'FPT', 'old outputs'],
        'gate': {'technical': 'Unit/DOM/API checks pass, all source/implementation pins intact, no silent fallback or duplicate answer calls.',
            'fresh': 'At least10/12 complete-intent cases correct by independent review; all3 fresh ambiguities ask relevant clarification and all3 followups preserve metric/period; zero accepted material date/scope/metric contradiction; no contract/provider failures.',
            'regression': 'Complete-intent success strictly exceeds prior AI9/30 and rules14/30; fewer missed ambiguities than rules9; no increase in accepted material contradictions.',
            'release': 'Internal draft copilot only. Gate failure keeps current pilot; no public deployment or production approval.'},
        'after_gate': 'Activate v6 with retained private access, one shared provider for interpretation/answers globally paced; run one real bound-answer smoke and PDF-source verification; rollback to v5 if operational smoke fails.',
        'financial_answer_accuracy_evaluated': False, 'retrieval_changed': False,
        'model': 'gemini-3.5-flash-lite', 'Gold_reads': 0, 'FPT_reads': 0,
        'old_artifacts_modified': False, 'candidate_version_limit': 1})
    print(json.dumps({'status': 'PREREGISTERED_AI_V2_INTERNAL_PILOT_GATE', 'measurements': measures,
        'preregistration_sha256': sha(RUN / 'preregistration.json')}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
