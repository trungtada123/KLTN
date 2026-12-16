"""Fresh retrieval-only comparison through V10's existing local search route."""

from copy import deepcopy
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import sys
import time

from finagent_pilot.retrieval import SourceDocument, canonical_hash, file_hash, source_helpers
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from finagent_statement_lane import StatementLaneRetrieval


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/statement_integrated_20261103_a'
CASES = RUN / 'cases.jsonl'
CASES_SHA = 'e1ea266f04fd6f359e41baf5febc0208c1543b221e3b435eda1b5704a158fae6'
OUT = RUN / 'search_only_16_r1'
FAILED_WRAPPER = RUN / 'search_only_16/predictions_lock.json'
DOCS = {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def write(path, value):
    with path.open('x', encoding='utf8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write('\n')


def audit(event, args):
    if event == 'socket.connect' and args[1] != ('127.0.0.1', 8788):
        raise RuntimeError('only the existing loopback V10 endpoint is allowed')
    if event == 'open' and args and isinstance(args[0], (str, bytes)):
        path = args[0].decode(errors='replace') if isinstance(args[0], bytes) else args[0]
        parts = path.replace('\\', '/').casefold().split('/')
        if any(p.startswith(('qa_gold', 'fpt', 'source_expectations')) for p in parts):
            raise RuntimeError('reference/held-out content is not available during search')


def call(method, route, key, payload=None):
    allowed = {('GET', '/v1/query/status'), ('GET', '/v1/runtime/status'), ('POST', '/v1/search')}
    require((method, route) in allowed, 'attempted non-search or non-status request')
    conn = http.client.HTTPConnection('127.0.0.1', 8788, timeout=45)
    try:
        conn.request(method, route, body=json.dumps(payload, ensure_ascii=False).encode('utf8') if payload else None,
                     headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        data = response.read(4_194_305)
        require(len(data) <= 4_194_304, 'search response too large')
        return response.status, json.loads(data)
    finally:
        conn.close()


class FixedResult:
    def __init__(self, result, case_id):
        self.result = result
        self.case_id = case_id

    def retrieve(self, question, request_id):
        require(question == self.result['question'] and request_id == self.case_id, 'search binding drift')
        return {'retrieval_row': {'qa_id': request_id, 'question': question, 'results': deepcopy(self.result['top5'])},
                'retrieval_trace': deepcopy(self.result['retrieval_trace'])}


def main():
    sys.addaudithook(audit)
    require(file_hash(CASES) == CASES_SHA, 'authored input hash drift')
    cases = [json.loads(line) for line in CASES.read_text(encoding='utf8').splitlines()]
    require(len(cases) == len({c['case_id'] for c in cases}) == 16 and all(
        set(c) == {'case_id', 'document_id', 'question'} and c['document_id'] in DOCS for c in cases), 'case pack drift')
    key = json.loads((ROOT / '.runtime_cache/pilot_a_v1/demo_access.json').read_text(encoding='utf8'))['api_key']
    status, version = call('GET', '/v1/query/status', key)
    require(status == 200 and version['version'] == 'pilot-a-v10-dialogue' and version['retrieval_modified'] is False,
            'expected V10 search runtime is not serving')
    status, runtime = call('GET', '/v1/runtime/status', key)
    require(status == 200 and runtime['model_state'] == 'READY' and not runtime['generation_busy'], 'pilot is not idle/ready')
    paths = [Path(__file__), CASES, ROOT / 'configs/pilot_source_manifest.json',
             ROOT / 'src/finagent_statement_lane/__init__.py', ROOT / 'src/finagent_statement_lane/lookup.py',
             ROOT / 'src/finagent_primary_scope/__init__.py']
    failed = json.loads(FAILED_WRAPPER.read_text(encoding='utf8'))
    require(failed['counts'] == {'complete': 0, 'errors': 16, 'changed_top5': 0}, 'previous attempt had usable outcomes')
    paths.append(FAILED_WRAPPER)
    pins = {p.relative_to(ROOT).as_posix(): file_hash(p) for p in paths}
    OUT.mkdir()
    prereg_path = OUT / 'preregistration.json'
    prereg = {'status': 'FROZEN_SEARCH_ONLY_16_FRESH_DEV', 'started_at': datetime.now(timezone.utc).isoformat(),
              'pins': pins, 'case_count': 16, 'K': 5, 'provider_calls_planned': 0,
              'method': 'Actual V10 /v1/search on original text + isolated pure statement lane projection. No interpretation, generation, or deployment.',
              'score_only_after_lock': True}
    write(prereg_path, prereg)
    docs = {}
    resolve = source_helpers(ROOT)['resolver'].resolve_source_context
    outcomes = OUT / 'outcomes.jsonl'
    counts = {'complete': 0, 'errors': 0, 'changed_top5': 0}
    with outcomes.open('x', encoding='utf8') as stream:
        for case in cases:
            q, doc, identity = (case[k] for k in ('question', 'document_id', 'case_id'))
            began = time.monotonic()
            try:
                code, envelope = call('POST', '/v1/search', key, {'document_id': doc, 'query': q, 'max_results': 5})
                if code != 200:
                    row = {**case, 'status': 'HTTP_ERROR', 'http_status': code}
                else:
                    require(envelope['document_id'] == doc and envelope['delivery_mode'] == 'SOURCE_SEARCH_CANDIDATES',
                            'unexpected search envelope')
                    base = envelope['result']
                    tr = base['retrieval_trace']
                    require(base['answer_generated'] is False and len(base['top5']) == 5
                            and tr['query_embedding_fresh'] is True and not tr['saved_query_results_read'],
                            'not fresh original-text search')
                    if doc not in docs:
                        docs[doc] = SourceDocument(ROOT, doc)
                    require(docs[doc].catalog_identity == base['catalog_identity'], 'registered source identity drift')
                    lane = StatementLaneRetrieval(FixedResult(base, identity), docs[doc], resolve)
                    token = ANSWER_SCOPE.set({'document_id': doc, 'original_question': q, 'clarifications': ()})
                    try:
                        projected = lane.retrieve(q, identity)
                    finally:
                        ANSWER_SCOPE.reset(token)
                    updated = projected['retrieval_trace']
                    require(all(canonical_hash(tr[k]) == canonical_hash(updated[k]) for k in
                                ('dense_top20', 'bm25_top20', 'pool', 'ranking')), 'raw lane changed')
                    row = {**case, 'status': 'COMPLETE', 'http_status': code,
                           'baseline_top5': tr['top5_ids'], 'candidate_top5': updated['top5_ids'],
                           'retrieval_trace_sha256': canonical_hash(tr), 'raw_pool_ids': [r['chunk_id'] for r in tr['pool']],
                           'query_embedding_sha256': tr['query_embedding_sha256'],
                           'lane': updated['statement_catalog_lane']}
            except Exception as exc:
                row = {**case, 'status': 'OPERATIONAL_ERROR', 'error_type': type(exc).__name__,
                       'error': str(exc) if type(exc) is ValueError else None,
                       'missing_key': exc.args[0] if type(exc) is KeyError else None}
            counts['complete' if row['status'] == 'COMPLETE' else 'errors'] += 1
            if row['status'] == 'COMPLETE' and row['baseline_top5'] != row['candidate_top5']:
                counts['changed_top5'] += 1
            row['seconds'] = round(time.monotonic() - began, 3)
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
            stream.flush()
            print(identity, row['status'], flush=True)
    require(all(file_hash(ROOT / p) == h for p, h in pins.items()), 'source code changed during test')
    lock = {'status': 'LOCKED_SEARCH_ONLY_16_FRESH_DEV', 'preregistration_sha256': file_hash(prereg_path),
            'outcomes_sha256': file_hash(outcomes), 'counts': counts, 'provider_calls': 0,
            'Gold_reads': 0, 'FPT_reads': 0, 'answer_accuracy_measured': False}
    write(OUT / 'predictions_lock.json', lock)
    print(json.dumps(lock))


if __name__ == '__main__':
    main()
