"""Synthetic-only API schema compatibility probe; never reads report or Gold."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / 'src', ROOT / 'scripts'): sys.path.insert(0, str(p))
from dotenv import dotenv_values
import requests
from citation_contract_v1 import PLAIN_RESPONSE_SCHEMA
from source_id_contract_v1 import RESPONSE_SCHEMA as ID_SCHEMA
from source_decimal_contract_v1 import RESPONSE_SCHEMA as DECIMAL_SCHEMA


def main():
    out = ROOT / 'runs/source_schema_probe_20261028_a'
    out.mkdir(exist_ok=False)
    variants = [('known_plain', deepcopy(PLAIN_RESPONSE_SCHEMA)), ('source_id_as_registered', deepcopy(ID_SCHEMA))]
    no_unique = deepcopy(ID_SCHEMA)
    no_unique['properties']['claims']['items']['properties']['source_ids'].pop('uniqueItems')
    variants.append(('source_id_no_uniqueItems', no_unique))
    decimal_no_unique = deepcopy(DECIMAL_SCHEMA)
    decimal_no_unique['properties']['claims']['items']['properties']['source_ids'].pop('uniqueItems')
    variants.append(('decimal_no_uniqueItems', decimal_no_unique))
    base = {'systemInstruction': {'parts': [{'text': 'Synthetic schema compatibility test. Return only JSON matching the schema. No real document or financial question is provided.'}]},
            'contents': [{'role': 'user', 'parts': [{'text': 'Use answer_text="synthetic" for answer-only schema; otherwise return status="ABSTAIN", claims=[], and calculation=null when that property exists.'}]}],
            'generationConfig': {'temperature': 0, 'maxOutputTokens': 2048}}
    prereg = {'status': 'SYNTHETIC_SCHEMA_COMPATIBILITY_ONLY', 'max_calls': 4, 'model': 'gemini-3.5-flash-lite',
        'min_interval_seconds': 6.5, 'new_QA_predictions': 0, 'Gold_content_reads': 0,
        'provider_error_preserved': 'source_id_decimal_suite_20261028_c', 'cases': variants,
        'base_body': base, 'created_at': datetime.now(timezone.utc).isoformat()}
    (out / 'preregistration.json').write_text(json.dumps(prereg, ensure_ascii=False, indent=2), encoding='utf8')
    key = os.environ.get('GEMINI_API_KEY') or dotenv_values(ROOT.parent / 'finagent_final/.env').get('GEMINI_API_KEY')
    if not isinstance(key, str) or not key.strip(): raise ValueError('SECRET_MISSING')
    session = requests.Session(); session.trust_env = False
    rows = []; last = None
    try:
        for name, schema in variants:
            if last is not None:
                remaining = 6.5 - (time.time() - last)
                if remaining > 0: time.sleep(remaining)
            body = deepcopy(base)
            body['generationConfig']['responseFormat'] = {'text': {'mimeType': 'APPLICATION_JSON', 'schema': schema}}
            last = time.time()
            response = session.post('https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent',
                headers={'x-goog-api-key': key.strip()}, json=body, timeout=60, allow_redirects=False)
            payload = response.json()
            row = {'case': name, 'http_status': response.status_code, 'provider_response': payload,
                   'latency_seconds': time.time() - last, 'synthetic_only': True, 'new_QA_predictions': 0}
            encoded = json.dumps(row, ensure_ascii=False, indent=2).replace(key.strip(), '[REDACTED]')
            with (out / (name + '.json')).open('x', encoding='utf8') as f: f.write(encoded)
            rows.append({'case': name, 'http_status': response.status_code, 'error': payload.get('error'),
                         'actual_model_version': payload.get('modelVersion')})
            print(json.dumps(rows[-1], ensure_ascii=True), flush=True)
            if response.status_code in (401, 403, 429) or response.status_code >= 500: break
    finally:
        session.close()
    with (out / 'summary.json').open('x', encoding='utf8') as f:
        json.dump({'status': 'SYNTHETIC_SCHEMA_OBSERVATION_NOT_QA_PASS', 'rows': rows,
                   'Gold_reads': 0, 'new_QA_predictions': 0}, f, ensure_ascii=False, indent=2)


if __name__ == '__main__': main()
