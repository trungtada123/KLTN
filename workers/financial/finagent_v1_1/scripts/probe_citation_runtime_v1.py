"""Chỉ kiểm key/model metadata; không gửi câu hỏi, nguồn hoặc Gold."""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import requests
from dotenv import dotenv_values

OWN=Path(__file__).resolve().parents[1]
MODEL='gemini-3.5-flash-lite'


def main():
    out=OWN/'runs/citation_runtime_probe_20261027_a'
    if out.exists():raise ValueError('append-only runtime probe')
    secret=os.environ.get('GEMINI_API_KEY') or dotenv_values(OWN.parent/'finagent_final/.env').get('GEMINI_API_KEY')
    receipt={'timestamp':datetime.now(timezone.utc).isoformat(),'requested_model':MODEL,
        'Gold_reads':0,'generation_calls':0,'key_persisted':False,'source_data_sent':False}
    out.mkdir()
    if not isinstance(secret,str) or not secret.strip():
        receipt.update(status='BLOCKED_API_SECRET_MISSING')
    else:
        session=requests.Session();session.trust_env=False
        try:
            response=session.get('https://generativelanguage.googleapis.com/v1beta/models/'+MODEL,
                headers={'x-goog-api-key':secret.strip()},timeout=30)
            receipt['http_status']=response.status_code
            payload=response.json()
            if response.status_code==200:
                receipt.update(status='PASS_MODEL_METADATA_NOT_GENERATION_QUALITY',
                    model_metadata={k:payload.get(k) for k in ('name','version','inputTokenLimit','outputTokenLimit','supportedGenerationMethods')})
            else:
                receipt.update(status='BLOCKED_PROVIDER_METADATA',provider_error=payload.get('error',{}))
        except Exception as exc:
            receipt.update(status='BLOCKED_PROVIDER_TRANSPORT',error_type=type(exc).__name__)
        finally:session.close()
    encoded=json.dumps(receipt,ensure_ascii=False,indent=2)
    if isinstance(secret,str) and secret:encoded=encoded.replace(secret,'[REDACTED]')
    with (out/'probe.json').open('x',encoding='utf8') as f:f.write(encoded+'\n')
    print(encoded)


if __name__=='__main__':main()
