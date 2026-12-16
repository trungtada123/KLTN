"""Replay all locked statement proposals through the new source-only context."""
from collections import Counter
from copy import deepcopy
import argparse
import json
import sys

from finagent_pilot.retrieval import SourceDocument, canonical_hash, file_hash, resolve_path
from finagent_primary_scope import refine_answer
from finagent_statement_context import enrich
from source_id_contract_v1 import parse_id_answer

from run_statement_integrated_eval_v1 import ROOT, RUN_ROOT as PREVIOUS, read, lines, check, exclusive

OUT = ROOT / 'runs/statement_context_20261103_b/offline_replay.json'


def boundary(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'urllib.Request'):
        raise RuntimeError('offline source-context replay cannot use provider')
    if event == 'open' and args and isinstance(args[0], (str, bytes)):
        path = args[0].decode(errors='replace') if isinstance(args[0], bytes) else args[0]
        parts = path.replace('\\', '/').casefold().split('/')
        if any(p.startswith(('qa_gold', 'fpt')) for p in parts):
            raise RuntimeError('Gold/FPT excluded from context replay')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-name', default='offline_replay.json')
    args = parser.parse_args()
    check(args.output_name.endswith('.json') and args.output_name.replace('_', '').replace('.', '').isalnum(),
          'invalid offline receipt name')
    target = OUT.with_name(args.output_name)
    sys.addaudithook(boundary)
    implementation = {str(p.relative_to(ROOT)): file_hash(p) for p in
                      (ROOT / 'src/finagent_statement_context').glob('*.py')}
    attempt = PREVIOUS / 'live_attempt_001'
    lock = read(attempt / 'predictions_lock.json')
    check(file_hash(attempt / 'paired_outcomes.jsonl') == lock['outcomes_sha256'], 'original live outcome drift')
    docs = {}
    rows = []
    for case in lines(attempt / 'paired_outcomes.jsonl'):
        for arm, entry in case['arms'].items():
            result = (((entry.get('answer') or {}).get('payload') or {}).get('result'))
            if not result:
                rows.append({'case_id': case['case_id'], 'arm': arm, 'status': 'NO_ANSWER_TO_REPLAY',
                             'route_status': entry['status']})
                continue
            doc = entry['document_id']
            if doc not in docs:
                docs[doc] = SourceDocument(ROOT, doc)
            req_path = resolve_path(result['request_artifact'], ROOT)
            request = read(req_path)
            check(request['request_body_sha256'] == canonical_hash(request['request_body'])
                  and request['context_sha256'] == result['context_sha256'], 'prepared input drift')
            prepared = request['prepared']
            before_hash = canonical_hash(prepared)
            enriched = enrich(docs[doc], prepared)
            check(canonical_hash(prepared) == before_hash and enriched['evidence_payload']['evidence_top5']
                  == prepared['evidence_payload']['evidence_top5'], 'enrichment changed source/Top5')
            terminal = read(attempt / 'provider/records' / result['request_id'] / 'terminal.json')
            check(terminal['request_sha256'] == request['request_body_sha256'], 'archived live proposal drift')
            parsed = parse_id_answer(terminal['raw_text'], enriched)
            context = entry['answer']['payload']['query_context']
            updated, decision = refine_answer(enriched, parsed, entry['question'],
                confirmed=tuple(c['value'] for c in context['clarifications'] if c['confirmed'] is True),
                resolved_question=result['question'], parse=parse_id_answer)
            rows.append({'case_id': case['case_id'], 'arm': arm, 'status': 'REPLAYED_OFFLINE',
                         'old_answer_status': result['status'], 'new_answer_status': updated['status'],
                         'new_answer': updated['answer_text'], 'new_decision': decision,
                         'new_claims': updated['claims'], 'new_citations': updated['citation_validation'],
                         'enrichment': enriched.get('statement_context_enrichment'),
                         'prepared_request_sha256': file_hash(req_path), 'terminal_sha256': file_hash(
                             attempt / 'provider/records' / result['request_id'] / 'terminal.json')})
    check(all(file_hash(ROOT / p) == digest for p, digest in implementation.items()), 'context code drift during replay')
    receipt = {'status': 'OFFLINE_SOURCE_CONTEXT_REPLAY_NO_NEW_MODEL_PREDICTIONS',
               'implementation_pins': implementation,
               'source_lock_sha256': file_hash(attempt / 'predictions_lock.json'), 'records': rows,
               'counts': dict(Counter(r['status'] for r in rows)), 'API_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0}
    exclusive(target, receipt)
    print(json.dumps({k: v for k, v in receipt.items() if k != 'records'}))


if __name__ == '__main__':
    main()
