"""Second synthetic schema isolation; no report content or inference questions."""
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
from source_id_contract_v1 import RESPONSE_SCHEMA as ID_SCHEMA
from source_decimal_contract_v1 import RESPONSE_SCHEMA as DECIMAL_SCHEMA


def project(value, removed):
    if isinstance(value, dict): return {k: project(v, removed) for k, v in value.items() if k not in removed}
    if isinstance(value, list): return [project(v, removed) for v in value]
    return value


def main():
    out = ROOT / 'runs/source_schema_probe_20261028_b'; out.mkdir(exist_ok=False)
    array_min = {'uniqueItems', 'minItems'}
    bounds = array_min | {'maxItems', 'minLength', 'maxLength', 'minimum', 'maximum'}
    variants = [('id_no_unique_or_minItems', project(ID_SCHEMA, array_min)),
        ('id_no_bounds', project(ID_SCHEMA, bounds)), ('decimal_no_bounds', project(DECIMAL_SCHEMA, bounds)),
        ('decimal_no_unique_or_minItems', project(DECIMAL_SCHEMA, array_min))]
    base = {'systemInstruction': {'parts': [{'text': 'Synthetic schema compatibility test. Return only JSON matching the schema. No real document or financial question is provided.'}]},
        'contents': [{'role': 'user', 'parts': [{'text': 'Return status="ABSTAIN", claims=[], and calculation=null when calculation property exists.'}]}],
        'generationConfig': {'temperature': 0, 'maxOutputTokens': 2048}}
    with (out / 'preregistration.json').open('x', encoding='utf8') as f:
        json.dump({'status': 'SYNTHETIC_SCHEMA_ONLY', 'max_calls': 4, 'cases': variants, 'base_body': base,
            'Gold_content_reads': 0, 'new_QA_predictions': 0, 'created_at': datetime.now(timezone.utc).isoformat()}, f, indent=2)
    key = os.environ.get('GEMINI_API_KEY') or dotenv_values(ROOT.parent / 'finagent_final/.env').get('GEMINI_API_KEY')
    if not isinstance(key, str) or not key.strip(): raise ValueError('SECRET_MISSING')
    session = requests.Session(); session.trust_env = False
    rows = []; last = None
    try:
        for name, schema in variants:
            if last is not None and time.time() - last < 6.5: time.sleep(6.5 - (time.time() - last))
            body = deepcopy(base); body['generationConfig']['responseFormat'] = {'text': {'mimeType': 'APPLICATION_JSON', 'schema': schema}}
            last = time.time()
            response = session.post('https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent',
                headers={'x-goog-api-key': key.strip()}, json=body, timeout=60, allow_redirects=False)
            payload = response.json(); row = {'case': name, 'http_status': response.status_code,
                'provider_response': payload, 'latency_seconds': time.time() - last, 'synthetic_only': True}
            with (out / (name + '.json')).open('x', encoding='utf8') as f:
                f.write(json.dumps(row, ensure_ascii=False, indent=2).replace(key.strip(), '[REDACTED]'))
            rows.append({'case': name, 'http_status': response.status_code, 'error': payload.get('error'),
                         'actual_model_version': payload.get('modelVersion')})
            print(json.dumps(rows[-1], ensure_ascii=True), flush=True)
            if response.status_code in (401, 403, 429) or response.status_code >= 500: break
    finally: session.close()
    with (out / 'summary.json').open('x', encoding='utf8') as f:
        json.dump({'status': 'SYNTHETIC_SCHEMA_OBSERVATION_NOT_QA_PASS', 'rows': rows,
                   'Gold_reads': 0, 'new_QA_predictions': 0}, f, indent=2)


if __name__ == '__main__': main()
