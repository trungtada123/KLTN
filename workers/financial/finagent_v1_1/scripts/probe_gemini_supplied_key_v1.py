"""One authorized key probe: no customer data, secret persistence or retry."""

from datetime import datetime, timezone
import getpass
import http.client
import json
from pathlib import Path
import re
import sys
import warnings


def main():
    root = Path(__file__).resolve().parents[1]
    run = root / 'runs/primary_scope_20261103_a'
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    path = run / ('supplied_key_probe_' + stamp + '.json')
    # Abort if the terminal cannot suppress echo; do not fall back to stdin echo.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('Gemini credential (hidden): ').strip()
    if not key or not key.isascii() or any(ch.isspace() for ch in key):
        raise ValueError('invalid credential input shape')
    model = 'gemini-3.5-flash-lite'
    result = {'model': model, 'requested_at_utc': datetime.now(timezone.utc).isoformat(),
              'http_attempts': 1, 'financial_document_sent': False, 'test_generation_counted': False,
              'secret_saved': False, 'automatic_retry': False}
    conn = http.client.HTTPSConnection('generativelanguage.googleapis.com', timeout=25)
    try:
        body = json.dumps({'contents': [{'role': 'user', 'parts': [{'text': 'Reply with OK.'}]}],
                           'generationConfig': {'temperature': 0, 'maxOutputTokens': 16}})
        conn.request('POST', '/v1beta/models/' + model + ':generateContent', body=body,
                     headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
        response = conn.getresponse()
        result['http_status'] = response.status
        raw = response.read(131_072)
        payload = json.loads(raw)
        if response.status == 200 and payload.get('candidates'):
            result['status'] = 'KEY_AND_MODEL_RESPONDED'
        else:
            error = payload.get('error') or {}
            label = error.get('status')
            if isinstance(label, str) and re.fullmatch(r'[A-Z_]{1,50}', label):
                result['provider_status'] = label
            ids = [v.get('quotaId') for d in error.get('details', []) if isinstance(d, dict)
                   for v in d.get('violations', []) if isinstance(v, dict)]
            result['quota_ids'] = sorted({v for v in ids if isinstance(v, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,120}', v)})
            result['status'] = 'DAILY_QUOTA_REJECTED' if response.status == 429 and any(
                re.search(r'per[-_]?day|daily', v, re.I) for v in result['quota_ids']) else 'PROVIDER_DID_NOT_GENERATE'
    except Exception as exc:
        result.update(status='PROBE_OPERATIONAL_ERROR', error_type=type(exc).__name__)
    finally:
        conn.close()
        del key
    with path.open('x', encoding='utf8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({**result, 'receipt': str(path.relative_to(root))}))


if __name__ == '__main__':
    main()
