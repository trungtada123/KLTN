"""Replay three locked answer requests once each; measure transport and structure only."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import http.client
import json
from pathlib import Path
import re
import time
import warnings

from citation_transport_v1 import canonical_hash
from source_id_contract_v1 import parse_id_answer, validate_prepared_input


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/pilot_final_real_preflight_20261105_a'
MODEL = 'gemini-3.5-flash-lite'
CASES = (
    ('SRC_E_SAW_03', 'pilot_input_repair_recheck_20261105_a', 'live_attempt_001',
     'sawaco_dev', '9d31cb2e6de64802ad2f6572b14457a3'),
    ('A02_FX_SUBTOTAL', 'pilot_input_repair_20261104_b', 'live_attempt_002',
     'acb_dev2', '66de1f51488749fcb45055e4d8d8998e'),
    ('SRC_E_HPG_03', 'pilot_input_repair_recheck_20261105_a', 'live_attempt_001',
     'hpg_dev3', '9ebfed32fd674fd199276b56e9b21d46'),
)


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def require(ok, label):
    if not ok:
        raise ValueError(label)


def write(path, data):
    with path.open('x', encoding='utf8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def prepare():
    rows = []
    for case, archive, attempt, doc, rid in CASES:
        parent = ROOT / 'runs' / archive
        prereg = read(parent / 'preregistration.json')
        lock_path = parent / attempt / 'predictions_lock.json'
        lock = read(lock_path)
        outcomes = parent / attempt / 'outcomes.jsonl'
        require(sha(outcomes) == lock['outcomes_sha256']
                and sha(parent / 'preregistration.json') == lock['preregistration_sha256']
                and prereg['model'] == MODEL and case in prereg['case_ids'], 'Archive lock mismatch: ' + case)
        matches = [row for line in outcomes.read_text(encoding='utf8').splitlines()
                   if (row := json.loads(line))['case_id'] == case]
        require(len(matches) == 1, 'Outcome is not unique: ' + case)
        outcome = matches[0]
        interpretation = outcome['interpret']['payload']
        path = parent / 'live_attempt_001/inference' / doc / rid / 'prepared_request.json'
        artifact = read(path)
        terminal_path = parent / 'provider/records' / rid / 'terminal.json'
        terminal = read(terminal_path)
        body, prepared = artifact['request_body'], artifact['prepared']
        digest = canonical_hash(body)
        user = prepared['evidence_payload']['user_request']
        lower = read(parent / 'live_attempt_001/predictions_lock.json')['at'] if attempt.endswith('002') else prereg['at']
        require(artifact['request_id'] == terminal['record_id'] == rid and artifact['model'] == MODEL
                and digest == artifact['request_body_sha256'] == terminal['request_sha256']
                and outcome['document_id'] == interpretation['document_id'] == artifact['document_id'] == doc
                and outcome['question'] == interpretation['original_question'] == user['original_question']
                and interpretation['resolved_question'] == artifact['question'] == user['resolved_search_query']
                and interpretation['action'] == 'SEARCH' and interpretation.get('session_id')
                and terminal['http_status'] == outcome['answer']['http_status']
                and datetime.fromisoformat(lower).timestamp() < datetime.fromisoformat(artifact['created_at']).timestamp()
                <= terminal['completed_epoch'] <= datetime.fromisoformat(lock['at']).timestamp(),
                'Request identity, timing or session mismatch: ' + case)
        validate_prepared_input(prepared)
        prompt = body['contents'][0]['parts'][0]['text']
        require(prompt == prepared['user_prompt']
                and json.loads(prompt.split('CITATION INDEX:\n', 1)[1]) == prepared['evidence_payload'],
                'Prompt payload mismatch: ' + case)
        rows.append(({'case_id': case, 'archive_request': path.relative_to(ROOT).as_posix(),
                      'archive_request_sha256': sha(path), 'archive_terminal_sha256': sha(terminal_path),
                      'prediction_lock_sha256': sha(lock_path), 'request_body_sha256': digest,
                      'top5': [hit['chunk_id'] for hit in artifact['top5']],
                      'input_token_estimate': artifact['input_token_estimate']}, body, prepared))
    return rows


def probe(key, body, prepared):
    row = {'started_at': utc(), 'http_status': None, 'citation_contract_valid': False,
           'financial_verdict': 'NOT_GRADED'}
    start = time.monotonic()
    conn = http.client.HTTPSConnection('generativelanguage.googleapis.com', timeout=120)
    try:
        encoded = json.dumps(body, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf8')
        conn.request('POST', '/v1beta/models/' + MODEL + ':generateContent', body=encoded,
                     headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
        response = conn.getresponse()
        row['http_status'] = response.status
        raw = response.read(262145)
        require(len(raw) <= 262144, 'Provider response exceeds bounded receipt size')
        payload = json.loads(raw)
        if response.status == 200:
            candidate = payload['candidates'][0]
            value = ''.join(p.get('text', '') for p in candidate['content']['parts'] if not p.get('thought'))
            require(key not in value, 'Response contained credential; not retained')
            result = parse_id_answer(value, prepared)
            row.update(finish_reason=candidate.get('finishReason'), answer_status=result['status'],
                       citation_contract_valid=result['citation_validation']['valid'],
                       claims=result['claims'], answer_text=result['answer_text'],
                       citation_validation=result['citation_validation'])
        else:
            error = payload.get('error') or {}
            status = error.get('status', '')
            row['provider_status'] = status if isinstance(status, str) and re.fullmatch(r'[A-Z_]{1,50}', status) else None
            row['high_demand_reported'] = 'high demand' in str(error.get('message', '')).casefold()
    except Exception as error:
        row['error_type'] = type(error).__name__
    finally:
        conn.close()
    row['seconds'] = round(time.monotonic() - start, 3)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', help='send the three exact archived request bodies')
    args = parser.parse_args()
    rows = prepare()
    if not args.run:
        print(json.dumps({'status': 'OFFLINE_ARCHIVES_VERIFIED', 'cases': [r[0] for r in rows], 'provider_calls': 0}))
        return 0
    require(not RUN.exists(), 'Probe directory already exists')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('Authorized Gemini credential (hidden): ').strip()
    require(key and key.isascii() and not any(c.isspace() for c in key), 'Invalid credential shape')
    RUN.mkdir(parents=True)
    write(RUN / 'probe_plan.json', {'at': utc(), 'model': MODEL, 'cases': [r[0] for r in rows],
          'scope': 'One answer request per archived case; no retrieval, retries or semantic release decision.',
          'maximum_provider_calls': 3, 'automatic_retry': False, 'secret_saved': False})
    results = []
    for meta, body, prepared in rows:
        if results:
            time.sleep(6.5)
        write(RUN / (meta['case_id'] + '_request.json'), body)
        row = {**meta, **probe(key, body, prepared)}
        write(RUN / (meta['case_id'] + '_result.json'), row)
        results.append(row)
        print(json.dumps({k: row.get(k) for k in ('case_id', 'http_status', 'answer_status',
              'citation_contract_valid', 'high_demand_reported', 'seconds', 'error_type')}), flush=True)
    del key
    receipt = {'at': utc(), 'model': MODEL, 'results': results, 'provider_calls': len(results),
               'http_statuses': [r['http_status'] for r in results], 'automatic_retry': False,
               'status': ('TRANSPORT_AND_CITATION_CONTRACT_PASS_SEMANTIC_REVIEW_REQUIRED'
                          if all(r['http_status'] == 200 and r['citation_contract_valid'] for r in results) else 'HOLD'),
               'financial_verdict': 'NOT_GRADED', 'pilot_release_authorized': False}
    write(RUN / 'availability_probe.json', receipt)
    return 0 if receipt['status'] != 'HOLD' else 1


if __name__ == '__main__':
    raise SystemExit(main())
