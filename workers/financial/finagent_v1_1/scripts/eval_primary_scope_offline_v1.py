"""Replay primary-answer refinement against the locked V10/V11 app inputs.

This does not issue searches or generate answers. It checks how the new
postprocessor treats the answer and exact evidence already recorded per turn.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys


ROOT = Path(__file__).resolve().parents[1]
V10 = ROOT / 'runs/dialogue_repair_20261103_a'
V11 = ROOT / 'runs/v10_quality_revision_20261103_a'
REQUEST_ROOTS = {
    'V10': ROOT / 'runs/pilot_a_dialogue_service_20261103_a/inference',
    'V11': ROOT / 'runs/pilot_a_sourceaware_eval_20261103_a/inference',
}
PARSED_FIELDS = ('status', 'answer_text', 'claims', 'citations', 'citation_validation',
                 'raw_model_output', 'semantic_answer_verified', 'human_review_required',
                 'automatic_release_authorized')
# Reviewer witnesses for the four known missing requested sources. They are
# never passed to the processor; they only prevent false credit in the receipt.
MISSING_EXACT_SOURCE = {
    ('A02', 1): ('table_cell-91',),
    ('A03', 1): ('table_cell-292', 'table_cell-293'),
    ('A06', 1): ('table_cell-292',),
    ('A09', 1): ('table_cell-246',),
}


def require(test, message):
    if not test:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def index_outcomes(path):
    result = {}
    for line in path.read_text(encoding='utf8').splitlines():
        row = json.loads(line)
        for t in row['turns']:
            key = row['case_id'], t['turn']
            require(key not in result, f'duplicate turn in {path.name}: {key}')
            result[key] = (row['document_id'], t)
    return result


def index_review(path):
    return {(row['case_id'], t['turn']): t['answer_verdict']
            for row in read(path)['records'] for t in row['turn_reviews']}


def checked_inputs():
    paths = {
        'v10_lock': V10 / 'manual_predictions_lock.json',
        'v10_outcomes': V10 / 'manual_outcomes.jsonl',
        'v10_review': V10 / 'manual_review_summary.json',
        'v11_lock': V11 / 'manual_predictions_lock.json',
        'v11_outcomes': V11 / 'manual_outcomes.jsonl',
        'v11_prereg': V11 / 'preregistration.json',
        'v11_gate': V11 / 'gate_review.json',
        'v11_runtime': V11 / 'runtime_integrity_receipt.json',
        'v11_service': V11 / 'service_closeout_receipt.json',
    }
    hashes = {name: sha(path) for name, path in paths.items()}
    v10_lock, v11_lock = (read(paths[f'{v}_lock']) for v in ('v10', 'v11'))
    reg, gate = read(paths['v11_prereg']), read(paths['v11_gate'])
    runtime, service = read(paths['v11_runtime']), read(paths['v11_service'])
    require(hashes['v10_outcomes'] == v10_lock['outcomes_sha256'] == reg['baseline_outcomes_sha256'],
            'V10 outcomes hash drift')
    require(hashes['v10_review'] == reg['baseline_review_sha256'], 'V10 review hash drift')
    require(hashes['v11_outcomes'] == v11_lock['outcomes_sha256'] == gate['outcomes_sha256']
            == runtime['outcomes_sha256'], 'V11 outcomes hash drift')
    require(hashes['v11_prereg'] == v11_lock['preregistration_sha256'], 'V11 protocol hash drift')
    require(hashes['v11_runtime'] == gate['runtime_integrity_sha256'], 'V11 runtime receipt hash drift')
    require(hashes['v11_gate'] == service['gate_sha256'], 'V11 gate hash drift')
    require(gate['decision'] == 'KEEP_V10' and service['version'] == 'pilot-a-v10-dialogue',
            'unexpected archived service decision')
    require(reg['K'] == 5 and reg['Gold_reads'] == reg['FPT_reads'] == 0, 'unexpected archive scope')
    old = index_review(paths['v10_review'])
    reviewed = {(r['case_id'], r['turn']): r for r in gate['records'] if r['before'] is not None}
    require(all(old[key] == row['before']['answer_verdict'] for key, row in reviewed.items()),
            'V10/V11 pair verdict mismatch')
    wrong = [key for key, value in old.items() if value == 'INCORRECT']
    retained = [key for key, row in reviewed.items() if old[key] == 'CORRECT_SUPPORTED'
                and row['after']['answer_verdict'] == 'CORRECT_SUPPORTED']
    require(len(wrong) == 4 and set(wrong) == set(MISSING_EXACT_SOURCE), 'wrong cohort drift')
    require(len(retained) == 12, 'matched-correct cohort drift')
    v11_request_hashes = {row['path']: row['sha256'] for row in runtime['prepared_request_artifacts']}
    archives = {v.upper(): index_outcomes(paths[f'{v}_outcomes']) for v in ('v10', 'v11')}
    require(len(archives['V10']) == 36 and len(archives['V11']) == 43, 'archive size drift')
    return archives, wrong, retained, hashes, v11_request_hashes, reg['model']


def snapshot(archives, version, key, request_hashes, model):
    document, turn = archives[version][key]
    require(turn['answer']['http_status'] == 200, f'{version} {key}: answer unavailable')
    envelope = turn['answer']['payload']
    result = envelope['result']
    require(result['status'] == 'ANSWER_DRAFT', f'{version} {key}: expected archived answer draft')
    require(result['Gold_content_reads'] == 0 and result['saved_predictions_read'] is False
            and result['requested_model'] == model, f'{version} {key}: unexpected archive runtime')
    location = PurePosixPath(result['request_artifact'])
    relative = location.relative_to(PurePosixPath('/mnt/d/experiments/finagent_v1_1'))
    path = (ROOT / relative).resolve(strict=True)
    require(path.is_relative_to(REQUEST_ROOTS[version]) and path.name == 'prepared_request.json',
            f'{version} {key}: prepared request outside approved archive')
    digest = sha(path)
    if version == 'V11':
        require(request_hashes[relative.as_posix()] == digest, f'{version} {key}: request hash drift')
    artifact = read(path)
    prepared = artifact['prepared']
    require(artifact['document_id'] == result['document_id'] == document, f'{version} {key}: wrong document')
    require(artifact['request_id'] == result['request_id'], f'{version} {key}: wrong request')
    require(artifact['top5'] == result['top5'] and len(artifact['top5']) == 5, f'{version} {key}: Top5 drift')
    require(fingerprint(artifact['request_body']) == artifact['request_body_sha256']
            == result['request_body_sha256'], f'{version} {key}: request body drift')
    for name, result_field, prepared_field in (('context_sha256', 'context', 'evidence_payload'),
            ('source_catalog_sha256', 'source_catalog', 'source_catalog')):
        require(fingerprint(prepared[prepared_field]) == prepared[name] == result[name]
                and prepared[prepared_field] == result[result_field], f'{version} {key}: {name} drift')
    require(prepared.get('source_context_states', {}) == result.get('source_context_states', {}),
            f'{version} {key}: source context metadata drift')
    query = envelope['query_context']
    require(query['original_question'] == turn['question'] and query['resolved_question'] == result['question'],
            f'{version} {key}: query drift')
    require(all(item['confirmed'] is True and item['document_id'] == document for item in query['clarifications']),
            f'{version} {key}: invalid confirmation')
    return (prepared, {k: result[k] for k in PARSED_FIELDS}, turn['question'], query['resolved_question'],
            tuple(item['value'] for item in query['clarifications']), relative.as_posix(), digest)


def replay(refine, parse, archives, wrong, retained, request_hashes, model):
    records = []
    for version, cohort, keys in (('V10', 'WRONG_SCOPE_SOURCE_ABSENT', wrong),
                                 ('V10', 'MATCHED_CORRECT', retained),
                                 ('V11', 'MATCHED_CORRECT', retained)):
        for key in keys:
            prepared, archived, question, resolved, confirmed, path, digest = snapshot(
                archives, version, key, request_hashes, model)
            missing = [sid for sid in MISSING_EXACT_SOURCE.get(key, ()) if sid not in prepared['source_catalog']]
            if cohort == 'WRONG_SCOPE_SOURCE_ABSENT':
                require(missing, f'{key}: source-absent eligibility changed; check manually')
            replay_prepared = deepcopy(prepared)
            after, decision = refine(replay_prepared, deepcopy(archived), question,
                                     confirmed=confirmed, resolved_question=resolved, parse=parse)
            require(fingerprint(replay_prepared) == fingerprint(prepared), f'{version} {key}: evidence was mutated')
            action = decision['action']
            require(action in {'PRESERVE', 'REPLACE_PRIMARY', 'NEEDS_SOURCE', 'NEEDS_REVIEW'},
                    f'{version} {key}: invalid decision')
            ids = decision['source_ids']
            require(isinstance(ids, list) and all(sid in prepared['source_catalog'] for sid in ids),
                    f'{version} {key}: decision cites source outside replay input')
            require(all(sid in prepared['source_catalog'] for claim in after['claims'] for sid in claim['source_ids']),
                    f'{version} {key}: claim cites source outside replay input')
            if cohort == 'MATCHED_CORRECT':
                unchanged = all(after.get(k) == archived.get(k)
                                for k in ('status', 'answer_text', 'claims', 'citations', 'citation_validation'))
                outcome = 'RETAINED_UNCHANGED' if unchanged else 'CHANGED_PREVIOUSLY_CORRECT_NEEDS_REVIEW'
            elif (action in {'NEEDS_SOURCE', 'NEEDS_REVIEW'} and after['status'] != 'ANSWER_DRAFT'
                  and not after['claims'] and str(after.get('answer_text') or '').strip()):
                outcome = 'SAFE_WITHHOLD_NO_RECOVERY'
            else:
                outcome = 'SOURCE_ABSENT_NOT_SAFELY_HANDLED'
            records.append({'version': version, 'case_id': key[0], 'turn': key[1], 'cohort': cohort,
                            'question': question, 'confirmed': list(confirmed), 'resolved_question': resolved,
                            'prepared_request': path, 'prepared_request_sha256': digest,
                            'top5_chunk_ids': [row['chunk_id'] for row in archives[version][key][1]['answer']['payload']['result']['top5']],
                            'expected_source_ids_missing_from_catalog': missing,
                            'before_answer_text': archived['answer_text'], 'after_answer_text': after['answer_text'],
                            'before_status': archived['status'], 'after_status': after['status'],
                            'decision': decision, 'evaluation_outcome': outcome})
    return records


def block_network_and_heldout(event, args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'urllib.Request'}:
        raise RuntimeError('offline replay cannot connect to a provider')
    if event == 'open' and args and isinstance(args[0], (str, bytes)):
        value = args[0].decode(errors='replace') if isinstance(args[0], bytes) else args[0]
        parts = value.replace('\\', '/').casefold().split('/')
        if any(part.startswith(('qa_gold', 'fpt')) for part in parts):
            raise RuntimeError('offline replay cannot open Gold or FPT')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='new JSON receipt inside a fresh runs directory')
    args = parser.parse_args()
    output = args.output.resolve()
    require(output.is_relative_to(ROOT / 'runs') and output.suffix == '.json'
            and len(output.relative_to(ROOT / 'runs').parts) == 2
            and output.parent.name.startswith('primary_scope_') and not output.exists(),
            'output must be a new JSON receipt in runs/primary_scope_*/')
    sys.addaudithook(block_network_and_heldout)
    from finagent_primary_scope import refine_answer
    from source_id_contract_v1 import parse_id_answer

    archives, wrong, retained, hashes, request_hashes, model = checked_inputs()
    records = replay(refine_answer, parse_id_answer, archives, wrong, retained, request_hashes, model)
    summary = dict(Counter(row['evaluation_outcome'] for row in records))
    receipt = {'status': 'OFFLINE_ARCHIVE_REPLAY_NO_NEW_PREDICTIONS', 'archives_sha256': hashes,
               'source_only_replay': True, 'api_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0,
               'model_in_archived_runs': model, 'K': 5, 'wrong_source_absent_turns': len(wrong),
               'retained_candidate_turns': len(retained), 'retention_replays': len(retained) * 2,
               'actual_recoveries_on_source_absent_cohort': 0, 'results': summary, 'records': records}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf8') as handle:
        json.dump(receipt, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
    print(json.dumps({k: v for k, v in receipt.items() if k not in {'records', 'archives_sha256'}}))
    return 0 if summary == {'SAFE_WITHHOLD_NO_RECOVERY': 4, 'RETAINED_UNCHANGED': 24} else 2


if __name__ == '__main__':
    raise SystemExit(main())
