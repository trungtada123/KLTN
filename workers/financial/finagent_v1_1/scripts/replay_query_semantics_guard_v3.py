"""Revalidate prior raw AI proposals against source facts; zero model calls."""
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json

from finagent_pilot.retrieval import SourceDocument
from finagent_query_dialogue import core as previous
from finagent_query_source_semantics import core as candidate

ROOT = Path(__file__).resolve().parents[1]
PRIOR = ROOT / 'runs/statement_context_20261103_b/operational_restart_002'
OUT = ROOT / 'runs/query_semantics_source_20261103_c/offline_guard_replay_final.json'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def main():
    lock = read(PRIOR / 'live_attempt_001/predictions_lock.json')
    assert hashlib.sha256((PRIOR / 'live_attempt_001/paired_outcomes.jsonl').read_bytes()).hexdigest() == lock['outcomes_sha256']
    terminals = [read(path) for path in (PRIOR / 'live_attempt_001/provider/records').glob('*/terminal.json')]
    contexts = {}
    for doc in ('acb_dev2', 'sawaco_dev', 'hpg_dev3'):
        document = SourceDocument(ROOT, doc, manifest=ROOT / 'configs/pilot_source_manifest.json')
        engine = SimpleNamespace(document=document, source_document_id=document.source_document_id,
                                 document_id=doc, title=document.config['display_name'], verify=document.verify)
        contexts[doc] = candidate.build_context(engine)
    rows, stage = [], None
    for event in map(json.loads, (PRIOR / 'execution_journal.jsonl').read_text(encoding='utf8').splitlines()):
        if event['event'] == 'APP_STAGE_STARTED':
            stage = event
        elif event['event'] == 'APP_STAGE_COMPLETED' and stage:
            start = datetime.fromisoformat(stage['at']).timestamp()
            end = datetime.fromisoformat(event['at']).timestamp()
            request = stage.get('body') or {}
            if stage['route'] != '/v1/query/interpret':
                continue
            matches = [x for x in terminals if x.get('api_ok') and start <= x['completed_epoch'] <= end]
            assert len(matches) <= 1, 'ambiguous captured proposal identity'
            if not matches:
                continue
            terminal = matches[0]
            doc, question = request['document_id'], request['question']
            raw = json.loads(terminal['text'])
            if not isinstance(raw, dict) or not {'action', 'intent', 'grounding'} <= set(raw):
                continue
            result = {'document_id': doc, 'question': question, 'provider_record_id': terminal['record_id']}
            for name, implementation in [('old_guard', previous), ('source_guard', candidate)]:
                try:
                    parsed = implementation.validate_reply(raw, question, contexts[doc])
                    result[name] = {'action': parsed['action'], 'intent': parsed.get('ai_interpretation', {}).get('intent'),
                                    'reason_codes': parsed.get('intent_confirmation', {}).get('reason_codes', [])}
                except Exception as error:
                    result[name] = {'error': type(error).__name__ + ':' + str(error)}
            rows.append(result)
            stage = None
    assert len(rows) >= 30, 'not enough matched prior proposal records'
    changed = [x for x in rows if x['old_guard'] != x['source_guard']]
    receipt = {'status': 'LOCKED_OLD_PROPOSALS_REVALIDATED_OFFLINE', 'prior_outcomes_sha256': lock['outcomes_sha256'],
        'proposal_count': len(rows), 'changed_count': len(changed), 'rows': rows,
        'causality': 'Same actual raw model proposal; compare only validation/guard using fresh source-owned context. This is not new generation or answer accuracy.',
        'provider_calls': 0, 'FPT_reads': 0, 'Gold_reads': 0}
    with OUT.open('x', encoding='utf8') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    print(json.dumps({'proposal_count': len(rows), 'changed_count': len(changed),
                     'changes': [{k: x[k] for k in ('document_id', 'question', 'old_guard', 'source_guard')} for x in changed]}, ensure_ascii=False))


if __name__ == '__main__':
    main()
