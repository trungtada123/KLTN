"""Three identical archived document bodies, with only the Gemini model ID changed."""
import argparse
import getpass
import http.client
import json
import re
import time
import warnings

import probe_pilot_real_payloads_20261105 as archived


MODEL = 'gemini-3.1-flash-lite'
RUN = archived.ROOT / 'runs/pilot_flash31_real_preflight_20261105_a'


def probe(key, body, prepared):
    row = {'started_at': archived.utc(), 'http_status': None, 'citation_contract_valid': None}
    start = time.monotonic()
    conn = http.client.HTTPSConnection('generativelanguage.googleapis.com', timeout=120)
    try:
        data = json.dumps(body, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf8')
        conn.request('POST', '/v1beta/models/' + MODEL + ':generateContent', body=data,
                     headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
        response = conn.getresponse()
        row['http_status'] = response.status
        raw = response.read(262145)
        archived.require(len(raw) <= 262144, 'Provider response exceeded bound')
        payload = json.loads(raw)
        if response.status == 200:
            candidate = payload['candidates'][0]
            value = ''.join(p.get('text', '') for p in candidate['content']['parts'] if not p.get('thought'))
            archived.require(key not in value, 'Response contained credential; not retained')
            result = archived.parse_id_answer(value, prepared)
            row.update(actual_model_version=payload.get('modelVersion'), finish_reason=candidate.get('finishReason'),
                       answer_status=result['status'], citation_contract_valid=result['citation_validation']['valid'],
                       claims=result['claims'], answer_text=result['answer_text'],
                       citation_validation=result['citation_validation'])
        else:
            error = payload.get('error') or {}
            status = error.get('status', '')
            row['provider_status'] = status if isinstance(status, str) and re.fullmatch(r'[A-Z_]{1,50}', status) else None
            message = str(error.get('message', ''))
            row['high_demand_reported'] = 'high demand' in message.casefold()
            row['provider_message'] = re.sub(r'(?:AIza|AQ\.)[\w.-]+', '[REDACTED]', message.replace(key, '[REDACTED]'))[:400]
    except Exception as error:
        row['error_type'] = type(error).__name__
    finally:
        conn.close()
    row['seconds'] = round(time.monotonic() - start, 3)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    args = parser.parse_args()
    rows = archived.prepare()
    if not args.run:
        print(json.dumps({'status': 'OFFLINE_ARCHIVES_VERIFIED', 'model': MODEL,
                          'case_ids': [meta['case_id'] for meta, _, _ in rows], 'provider_calls': 0}))
        return
    archived.require(not RUN.exists(), 'Probe directory already exists')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('Authorized Gemini credential (hidden): ').strip()
    archived.require(key and key.isascii() and not any(c.isspace() for c in key), 'Invalid credential shape')
    RUN.mkdir(parents=True)
    archived.write(RUN / 'probe_plan.json', {'at': archived.utc(), 'model': MODEL, 'archive_model': archived.MODEL,
        'cases': [m for m, _, _ in rows], 'maximum_provider_calls': 3, 'automatic_retry': False,
        'scope': 'Same bodies, source IDs and rubric. Answer-only test; no new retrieval, dialogue or deployment.',
        'secret_saved': False})
    results = []
    for meta, body, prepared in rows:
        if results:
            time.sleep(6.5)
        archived.write(RUN / (meta['case_id'] + '_request.json'), body)
        row = {**meta, **probe(key, body, prepared)}
        archived.write(RUN / (meta['case_id'] + '_result.json'), row)
        results.append(row)
        print(json.dumps({k: row.get(k) for k in ('case_id', 'http_status', 'actual_model_version',
            'answer_status', 'citation_contract_valid', 'provider_status', 'seconds', 'error_type')}), flush=True)
    del key
    archived.write(RUN / 'transport_receipt.json', {'at': archived.utc(), 'model': MODEL,
        'http_statuses': [r['http_status'] for r in results], 'results': results,
        'provider_calls': len(results), 'automatic_retry': False, 'financial_verdict': 'NOT_GRADED',
        'pilot_release_authorized': False})


if __name__ == '__main__':
    main()
