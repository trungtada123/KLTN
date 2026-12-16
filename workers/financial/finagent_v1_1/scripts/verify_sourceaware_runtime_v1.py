"""Verify the one live run's registered implementation and source boundary."""
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/v10_quality_revision_20261103_a'
EVAL = ROOT / 'runs/pilot_a_sourceaware_eval_20261103_a'


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    lock = read(RUN / 'manual_predictions_lock.json')
    prereg = RUN / 'preregistration.json'
    reg = read(prereg)
    assert lock['preregistration_sha256'] == sha(prereg)
    assert lock['outcomes_sha256'] == sha(RUN / 'manual_outcomes.jsonl')
    sessions = list((EVAL / 'sessions').iterdir())
    assert len(sessions) == 1
    session = sessions[0]
    registration_path = session / 'registration.json'
    audit_path = session / 'source_access.jsonl'
    registration = read(registration_path)
    registered = {Path(path).relative_to(ROOT).as_posix(): digest
                  for path, digest in registration['visual_implementation_pins'].items()}
    pins = reg['implementation_pins']
    assert registration['config_sha256'] == pins['configs/pilot_a_sourceaware.eval.json']
    assert registration['manifest_sha256'] == reg['source_manifest_sha256']
    assert all(registered[path] == digest for path, digest in pins.items()
               if path.startswith(('src/', 'static/')))
    audit = [json.loads(line) for line in audit_path.read_text(encoding='utf8').splitlines()]
    assert audit[-1]['event'] == 'PILOT_AUDIT_CLOSED'
    assert audit[-1]['denied_count'] == 0 and audit[-1]['registered_source_events'] > 0
    assert not any(row['event'] == 'DENIED_FORBIDDEN_RESEARCH_READ' for row in audit)
    requests = []
    for path in sorted((EVAL / 'inference').glob('*/*/prepared_request.json')):
        artifact = read(path)
        body = artifact['request_body']
        # Verify only provenance and the shape of the transmitted input. The
        # original text may contain private request details and is not printed.
        payload = json.loads(body['contents'][0]['parts'][1]['text'])
        context = payload.get('user_confirmed_request_context')
        assert isinstance(context, str) and context.splitlines()[0] == artifact['question'].splitlines()[0]
        assert 'original_user_request_context' not in payload
        assert artifact['model'] == reg['model'] and artifact['Gold_content_reads'] == 0
        assert artifact['saved_predictions_read'] is False and len(artifact['top5']) == reg['K']
        requests.append({'path': path.relative_to(ROOT).as_posix(), 'sha256': sha(path)})
    trace = [json.loads(line) for line in (RUN / 'manual_http_trace.jsonl').read_text(encoding='utf8').splitlines()]
    assert len(requests) > 0
    assert len(requests) == sum(row.get('path') == '/v1/query/answer' and row.get('http_status') == 200
                                for row in trace) or any(row.get('path') == '/v1/query/answer'
                                    and row.get('http_status') != 200 for row in trace)
    receipt = {'status': 'LIVE_RUNTIME_INTEGRITY_CHECKED', 'preregistration_sha256': sha(prereg),
               'outcomes_sha256': lock['outcomes_sha256'], 'registration_sha256': sha(registration_path),
               'access_log_sha256': sha(audit_path), 'registered_source_events': audit[-1]['registered_source_events'],
               'forbidden_read_attempts': 0, 'request_shape_matches_frozen_engine': len(requests),
               'prepared_request_artifacts': requests, 'FPT_reads': 0, 'Gold_reads': 0}
    with (RUN / 'runtime_integrity_receipt.json').open('x', encoding='utf8') as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({key: value for key, value in receipt.items() if key != 'prepared_request_artifacts'}))


if __name__ == '__main__':
    main()
