"""Replay eight locked interpreter proposals against fresh source-only facts.

This proves guard behavior only. It makes no provider/BGE/financial-answer calls.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from finagent_pilot.retrieval import SourceDocument
from finagent_query_cashflow_semantics import core as previous
from finagent_query_pilot_final import core as candidate

ROOT = Path(__file__).resolve().parents[1]
LOCKED = ROOT / 'runs/source_catalog_v5_20261104_a/live_attempt_001'
OUT = ROOT / 'runs/pilot_final_query_fixes_20261104_a'
RECORDS = [
    ('SRC_E_SAW_03', 'sawaco_dev', 'query_confirm_e6f9c6229b344aefac6e69d2dbf1871b'),
    ('SRC_E_SAW_03', 'sawaco_dev', 'query_confirm_cefed2f0f34f485e8c8e0804daa6720d'),
    ('SRC_E_HPG_01', 'hpg_dev3', 'query_confirm_d0a9ff2f98c74af6a65ca9674ab3873a'),
    ('SRC_E_HPG_01', 'hpg_dev3', 'query_confirm_096aae7e6db64652b387010e8f2ed6c7'),
    ('SRC_E_HPG_03', 'hpg_dev3', 'query_confirm_28b10cfda53b44319c4fd9e9c682c7ac'),
    ('SRC_E_HPG_03', 'hpg_dev3', 'query_confirm_e20cdc14094a4d5b88c463eacf45245f'),
    ('SEM_C_SAW_04', 'sawaco_dev', 'query_confirm_b2b6695845df474e8c0efa2b7d744678'),
    ('SEM_C_SAW_04', 'sawaco_dev', 'query_confirm_c05808b7b84e4b84bd1631319b59822f'),
]


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compact(result):
    return {key: result.get(key) for key in ('action', 'resolved_question', 'original_question',
        'intent_confirmation', 'confirmed_slots', 'literal_user_task_preserved')} | {
        'intent': result['ai_interpretation']['intent']}


def main():
    manifest = ROOT / 'configs/pilot_source_manifest.json'
    cases = ROOT / 'runs/source_catalog_v5_20261104_a/cases.jsonl'
    questions = {row['case_id']: row['question'] for row in map(json.loads,
        cases.read_text(encoding='utf8').splitlines())}
    questions['SEM_C_SAW_04'] = 'Chi phí tài chính của SAWACO tại ngày 30/09/2025 là bao nhiêu?'
    contexts = {}
    for name in ('sawaco_dev', 'hpg_dev3'):
        document = SourceDocument(ROOT, name, manifest=manifest)
        contexts[name] = candidate.build_context(SimpleNamespace(document=document,
            document_id=name, source_document_id=document.source_document_id,
            title=document.config['display_name']))
    pins = {str(path.relative_to(ROOT)).replace('\\', '/'): digest(path)
        for path in [manifest, cases, *sorted((ROOT / 'src/finagent_query_pilot_final').glob('*.py')),
            ROOT / 'tests/test_query_pilot_final_v1.py', Path(__file__).resolve()]}
    rows = []
    for case, document_id, record in RECORDS:
        path = LOCKED / 'provider/records' / record / 'terminal.json'
        pins[str(path.relative_to(ROOT)).replace('\\', '/')] = digest(path)
        terminal = read(path)
        assert terminal['api_ok'] and terminal['status'] == 'RESPONSE_COMPLETE'
        raw = json.loads(terminal['text'])
        question = questions[case]
        old = previous.validate_reply(raw, question, contexts[document_id])
        new = candidate.validate_reply(raw, question, contexts[document_id])
        expected = 'CLARIFY' if case == 'SEM_C_SAW_04' else 'SEARCH'
        assert new['action'] == expected, (case, new['intent_confirmation'])
        if expected == 'SEARCH':
            assert raw['action'] == 'SEARCH' and old['action'] == 'CLARIFY'
            assert new['ai_interpretation']['intent']['metrics'] == raw['intent']['metrics']
            assert new['ai_interpretation']['intent']['periods'] == raw['intent']['periods']
        rows.append({'case_id': case, 'document_id': document_id, 'record_id': record,
                     'raw_proposal': raw, 'previous': compact(old), 'candidate': compact(new)})
    receipt = {'status': 'LOCKED_PROPOSALS_REPLAYED_WITH_FRESH_CANONICAL_SOURCE_FACTS',
        'created_at': datetime.now(timezone.utc).isoformat(), 'candidate_version': candidate.VERSION,
        'scope': 'Backend guard behavior only; no new generation or financial answer accuracy claim.',
        'proposal_count': len(rows), 'defect_proposals_fixed': 6, 'appropriate_clarifications_retained': 2,
        'provider_calls': 0, 'BGE_loads': 0, 'Gold_reads': 0, 'FPT_reads': 0,
        'source_manifest': str(manifest), 'pins': pins,
        'frozen_dependency_pins_verified': candidate.verify_dependencies(), 'rows': rows}
    OUT.mkdir(exist_ok=True)
    output = OUT / 'offline_query_guard_replay.json'
    output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf8')
    print(json.dumps({key: receipt[key] for key in ('status', 'proposal_count',
        'defect_proposals_fixed', 'appropriate_clarifications_retained', 'provider_calls')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
