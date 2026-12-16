"""Pin actual V2 service identity before any live answer smoke."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import requests

from finagent_query_confirm_fixed import experiment_policy

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/query_confirm_fixed_pilot_20261102_a'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    prereg = read(RUN / 'preregistration.json')
    gate = read(RUN / 'gate_review.json')
    assert gate.get('gate') == 'PASS', 'Do not activate after a failed gate'
    assert all(sha(ROOT / name) == value for name, value in prereg['implementation_pins'].items())
    assert experiment_policy() == prereg['policy']
    sessions = ROOT / 'runs/pilot_a_confirm_fixed_service_20261102_a/sessions'
    session = sorted(path for path in sessions.iterdir() if path.is_dir())[-1]
    registration = read(session / 'registration.json')
    assert registration['viewer_version'] == 'pilot-a-v8-confirm-fixed'
    assert registration['credential_source'] == 'EXISTING_LOCAL_DEMO_ACCESS_RETAINED'
    assert registration['clarification_mode'] == 'AI_WITH_BACKEND_ASSUMPTION_CONFIRMATION_V3_1'
    access = read(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    client = requests.Session()
    client.trust_env = False
    client.headers['Authorization'] = 'Bearer ' + access['api_key']
    response = client.get(access['url'].rstrip('/') + '/v1/ai-interpretation/status', timeout=10)
    response.raise_for_status()
    assert response.json()['version'] == 'pilot-a-v8-confirm-fixed'
    value = {'status': 'QUERY_CONFIRM_LOCAL_PILOT_ACTIVATED_PENDING_LIVE_SMOKE',
        'created_at': datetime.now(timezone.utc).isoformat(), 'service_session': str(session.relative_to(ROOT)),
        'runtime_registration_sha256': sha(session / 'registration.json'),
        'gate_review_sha256': sha(RUN / 'gate_review.json'),
        'preregistration_sha256': sha(RUN / 'preregistration.json'),
        'AI_policy': experiment_policy(), 'implementation_pins': prereg['implementation_pins'],
        'shared_interpreter_and_answer_provider': True, 'credentials_retained': True,
        'retriever_modified': False, 'financial_quality_human_accepted': False,
        'production_approved': False, 'runtime_status': response.json(),
        'pin_design': 'External activation receipt supplements the visual-only runtime registration and pins confirmation core/prompt/schema before any bound-answer smoke.'}
    with (RUN / 'activation_manifest.json').open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({'status': value['status'], 'service_session': value['service_session'],
                      'implementation_pins_checked': len(value['implementation_pins'])}))


if __name__ == '__main__':
    main()
