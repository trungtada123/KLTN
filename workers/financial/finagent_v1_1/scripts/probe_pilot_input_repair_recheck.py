"""Three bounded synthetic availability checks, no financial inputs or retries."""
from datetime import datetime, timezone
import getpass
import http.client
import json
from pathlib import Path
import re
import time
import warnings


MODEL = 'gemini-3.5-flash-lite'
RUN = Path(__file__).resolve().parents[1] / 'runs/pilot_input_repair_recheck_20261105_a'


def main():
    path = RUN / 'availability_probe.json'
    if path.exists():
        raise SystemExit('Probe receipt already exists')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('Authorized Gemini credential (hidden): ').strip()
    if not key or not key.isascii() or any(c.isspace() for c in key):
        raise SystemExit('Invalid credential shape')
    results = []
    for count in (1, 128, 640):
        if results:
            time.sleep(7)
        ids = [f'placeholder-{i:04d}' for i in range(count)]
        body = {'contents': [{'role': 'user', 'parts': [{'text': 'Synthetic availability check; no financial input. Return {"status":"ABSTAIN","claims":[]}.\n' + '\n'.join(ids)}]}],
            'generationConfig': {'temperature': 0, 'maxOutputTokens': 2048,
                'responseFormat': {'text': {'mimeType': 'APPLICATION_JSON', 'schema': {'type': 'object',
                    'additionalProperties': False,
                    'properties': {'status': {'type': 'string', 'enum': ['ANSWER', 'ABSTAIN']},
                        'claims': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                            'properties': {'text': {'type': 'string'}, 'source_ids': {'type': 'array',
                                'items': {'type': 'string', 'enum': ids}}}, 'required': ['text', 'source_ids']}}},
                    'required': ['status', 'claims']}}}}}
        row = {'synthetic_ids': count, 'http_status': None, 'expected_json': False}
        conn = http.client.HTTPSConnection('generativelanguage.googleapis.com', timeout=35)
        start = time.monotonic()
        try:
            conn.request('POST', '/v1beta/models/' + MODEL + ':generateContent', body=json.dumps(body),
                headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
            response = conn.getresponse()
            row['http_status'] = response.status
            payload = json.loads(response.read(262144))
            if response.status == 200:
                content = payload['candidates'][0]['content']['parts']
                value = json.loads(''.join(p.get('text', '') for p in content if not p.get('thought')))
                row['expected_json'] = value == {'status': 'ABSTAIN', 'claims': []}
            else:
                error = payload.get('error', {})
                status = error.get('status', '')
                row['provider_status'] = status if re.fullmatch(r'[A-Z_]{1,50}', status) else None
                row['high_demand_reported'] = 'high demand' in str(error.get('message', '')).casefold()
        except Exception as error:
            row['error_type'] = type(error).__name__
        finally:
            conn.close()
        row['seconds'] = round(time.monotonic() - start, 3)
        results.append(row)
        if row['http_status'] != 200 or not row['expected_json']:
            break
    del key
    receipt = {'status': 'PASS' if len(results) == 3 and all(r['expected_json'] for r in results) else 'HOLD',
        'model': MODEL, 'at': datetime.now(timezone.utc).isoformat(),
        'http_statuses': [r['http_status'] for r in results], 'results': results,
        'financial_data_sent': False, 'automatic_retry': False, 'secret_saved': False}
    RUN.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
    print(json.dumps(receipt))
    return 0 if receipt['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
